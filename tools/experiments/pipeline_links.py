"""Preserve producer identifiers and distinguish measured edges from timing hypotheses."""

from bisect import bisect_right
from collections import Counter, defaultdict
import re
import turnip_pacing


def record(events, event, start, end):
    match = re.fullmatch(r"(PRESENT|WAIT) \(id = (\d+)\)( \(blit\))?", event["name"])
    if not match:
        return
    key = "blit" if match[3] else match[1].lower()
    if key == "present" and event["pid"] != "IDXGISwapChain::Present()":
        return
    if key == "wait" and event["pid"] != "present":
        return
    events[int(match[2])][key].append((start, end))


def paths(window, session, pid, error):
    events = getattr(window, "presents", {})
    outputs = getattr(window, "outputs", [])
    scope = f"{session}/{pid}"
    unique = {
        n: {k: v[0] for k, v in group.items()}
        for n, group in events.items()
        if all(len(v) == 1 for v in group.values())
    }
    gpu = [ts for ts, _ in outputs]
    bound = 2_000_000
    evidence = Counter()
    pairs = {}
    for n, g in unique.items():
        if "blit" not in g:
            continue
        stop = g["blit"][1]
        left = bisect_right(gpu, stop - bound - 1)
        if left + 1 != bisect_right(gpu, stop + bound):
            continue
        ts, frame = outputs[left]
        evidence[n - frame] += 1
        pairs[n] = (ts, frame)
    offset = next(iter(evidence)) if len(evidence) == 1 and sum(evidence.values()) >= 3 else None
    ids = []
    for n, g in sorted(unique.items()):
        if not {"present", "blit"} <= g.keys():
            continue
        start = g["present"][0]
        stop = g["blit"][1]
        if not window.edges[0] <= start < stop <= window.edges[-1]:
            continue
        node = dict(id=f"{scope}/present/{n}", present=n, host=g)
        if offset is not None and n in pairs and pairs[n][0] >= start + error:
            ts, frame = pairs[n]
            node.update(turnipFrame=frame, gpuEndNs=ts, hostBlitDeltaNs=stop - ts)
        ids.append(node)

    candidates = 0
    for prev, row in zip(window.frames, window.frames[1:]):
        if "surface" not in prev or "surface" not in row:
            continue
        a, b = prev["surface"], row["surface"]
        if b["buffer"] != a["buffer"] + 1:
            continue
        i = bisect_right(gpu, a["latchNs"] + error)
        j = bisect_right(gpu, b["latchNs"] - error)
        if (
            j != i + 1
            or i != bisect_right(gpu, a["latchNs"] - error)
            or j != bisect_right(gpu, b["latchNs"] + error)
        ):
            continue
        candidates += 1
        row["outputCandidate"] = dict(
            turnipFrame=outputs[i][1],
            blitToLatchNs=b["latchNs"] - gpu[i],
            evidence="single output between latches; unverified",
        )
    by_gpu = {node["turnipFrame"]: node for node in ids if "turnipFrame" in node}
    for row in window.frames:
        if "outputCandidate" in row:
            candidate = row["outputCandidate"]
            node = by_gpu.get(candidate["turnipFrame"])
            if node:
                candidate["presentId"] = node["id"]
    return dict(
        presents=ids,
        ambiguousIds=sum(any(len(v) > 1 for v in g.values()) for g in events.values()),
        inferredOffset=offset,
        offsetVotes=dict(evidence),
        maxHostDistanceNs=bound,
        gpuMatches=len(by_gpu),
        singleOutputWindows=candidates,
        sharedDisplayToken=False,
        scope="Exact VKD3D IDs within one swapchain. GPU matches require consistent sequence and time. Latch candidates are not causal IDs.",
    )


def scheduler_graph(rows, labels):
    # A runnable transition is a causal edge only when Perfetto records a waker.
    by_thread = defaultdict(list)
    for tid, start, end, state, waker in rows:
        by_thread[tid].append((start, end, state, waker))
    ends = {}
    for tid, states in by_thread.items():
        states.sort()
        ends[tid] = [b for a, b, _, _ in states]
    paths = []
    for tid, states in by_thread.items():
        if not labels[tid].startswith("game.submit."):
            continue
        for a, b, state, waker in states:
            if state != "R" or labels.get(waker) != "game.main":
                continue
            chain = [dict(thread=labels[tid], startNs=a, endNs=b, state="runnable")]
            seen = set()
            while waker in by_thread and waker not in seen:
                seen.add(waker)
                j = bisect_right(ends[waker], a - 1)
                prev = by_thread[waker]
                if j >= len(prev) or prev[j][2] != "Running" or prev[j][0] > a:
                    break
                start = prev[j][0]
                chain.append(dict(thread=labels[waker], startNs=start, endNs=a, state="running"))
                if j == 0 or prev[j - 1][1] != start or prev[j - 1][2] != "R":
                    break
                a, _, _, source = prev[j - 1]
                chain.append(dict(thread=labels[waker], startNs=a, endNs=start, state="runnable"))
                waker = source
            if len(chain) > 1:
                paths.append(dict(ns=b - chain[-1]["startNs"], nodes=chain[::-1]))
    paths.sort(key=lambda p: -p["ns"])
    return dict(
        matched=len(paths),
        longest=paths[:10],
        ms=turnip_pacing.stats(p["ns"] for p in paths) if paths else None,
        scope="Observed wake chain to SubmitThread. Stops at missing wake edges, preemption or cycles.",
    )


def critical_paths(workload, presents):
    by_frame = {node["turnipFrame"]: node for node in presents if "turnipFrame" in node}
    names = workload["names"]
    guard = workload["calibrationNs"] + 1000
    previous = None
    paths = []
    for frame, start, end, parts in workload["commands"]:
        now = start
        for index, duration in parts:
            if names[index] == "blit_image:None" and frame in by_frame and previous is not None:
                host = by_frame[frame]
                release = host["host"]["present"][0]
                if release <= now + guard:
                    delta = previous - release
                    gate = (
                        "unresolved" if abs(delta) <= guard else "priorGpuWork" if delta > 0 else "presentEntry"
                    )
                    paths.append(
                        dict(
                            id=host["id"],
                            priorGpuEndNs=previous,
                            presentEntryNs=release,
                            gate=gate,
                            blitStartNs=now,
                            blitEndNs=now + duration,
                            unassignedNs=max(0, now - max(previous, release)),
                        )
                    )
            now += duration
            if duration:
                previous = now
    return dict(
        scope="Model at the output blit only. Entry to Present and preceding serial GPU work are lower bounds; unassigned time includes unobserved dependencies.",
        gates=Counter(r["gate"] for r in paths),
        paths=paths,
        unassignedMs=turnip_pacing.stats(p["unassignedNs"] for p in paths) if paths else None,
    )
