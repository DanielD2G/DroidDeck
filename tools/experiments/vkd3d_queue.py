"""Summarize a gameplay slice from VKD3D_QUEUE_PROFILE, in host time."""

import argparse
from bisect import bisect_left
from collections import defaultdict
import gzip
import json
from math import ceil, isfinite
from pathlib import Path
from statistics import mean


def events(lines):
    for line in lines:
        line = line.strip().rstrip(",")
        if line in ("", "[", "]"):
            continue
        event = json.loads(line)
        if event["ph"] not in ("X", "i"):
            raise ValueError("unexpected timeline event")
        start = event["ts"]
        duration = event["dur"] if event["ph"] == "X" else 0
        if not isfinite(start) or not isfinite(duration) or duration < 0:
            raise ValueError("invalid timestamp or duration")
        yield event


def stats(values):
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "meanMs": mean(ordered) / 1000,
        "p50Ms": ordered[ceil(len(ordered) * 0.5) - 1] / 1000,
        "p95Ms": ordered[ceil(len(ordered) * 0.95) - 1] / 1000,
        "maxMs": ordered[-1] / 1000,
    }


def covered(intervals):
    elapsed = 0
    end = None
    for start, stop in sorted(intervals):
        elapsed += stop - start if end is None else max(0, stop - max(start, end))
        end = stop if end is None else max(stop, end)
    return elapsed


def category(event):
    pid, tid, name = event["pid"], event["tid"], event["name"]
    if pid == "IDXGISwapChain::Present()":
        return "presentBlock"
    if pid == "present" and tid == "wait":
        return "presentWaitWorker"
    if pid == "pso":
        return "pipelineCompilation"
    if tid == "regions":
        return name
    if tid == "overhead":
        return "submitOverhead"
    if tid == "event":
        return "fenceEvent"
    return None


def ghost_phases(rows):
    """Measure the observed order in Ghost, without assuming that an event blocks the CPU."""
    queues = defaultdict(set)
    for row in rows:
        tid = row["tid"].split(", ")
        if len(tid) >= 2 and tid[0].startswith("family "):
            queues[tid[1]].add(row["pid"])
    if len(queues["DIRECT"]) != 1 or len(queues["COMPUTE"]) != 1:
        raise ValueError("expected one direct and one compute queue")
    direct, = queues["DIRECT"]
    compute, = queues["COMPUTE"]
    presents = sorted((r["ts"], r["name"]) for r in rows if category(r) == "presentBlock")
    submits = sorted(r["ts"] for r in rows if r["pid"] == direct and r["tid"] == "cpu"
                     and r["name"].startswith("SUBMIT #") and r["ph"] == "i")
    fences = [r for r in rows if r["pid"] == compute and r["tid"] == "event"]
    if len({r["name"].split(", value")[0] for r in fences}) != 1:
        raise ValueError("expected a single compute event and fence")
    signals = sorted(r["ts"] + r["dur"] for r in fences)
    blits = {}
    for row in rows:
        if row["pid"] == direct and row["name"].endswith(" (blit)"):
            name = row["name"].removesuffix(" (blit)")
            if name in blits:
                raise ValueError("duplicate present id")
            blits[name] = row["ts"] + row["dur"]
    frames = []
    for (start, name), (end, _) in zip(presents[1:-2], presents[2:-1]):
        i = bisect_left(signals, start)
        j = bisect_left(submits, start)
        if bisect_left(signals, end) != i + 1 or j == len(submits):
            raise ValueError("missing or ambiguous compute event or direct submission")
        signal, submit = signals[i], submits[j]
        blit = blits.get(name)
        if blit is None or blit < start or not signal <= submit < end:
            raise ValueError("unexpected blit, event or submission order")
        frames.append(dict(
            interval=end - start,
            presentToComputeEvent=signal - start,
            computeEventToDirectSubmit=submit - signal,
            directSubmitToNextPresent=end - submit,
            blitToDirectSubmit=submit - blit,
            presentToBlit=blit - start,
            computeEventToBlit=blit - signal,
        ))
    if not frames:
        raise ValueError("insufficient Present calls")
    slow = sorted(frames, key=lambda f: f["interval"], reverse=True)[:ceil(len(frames) / 20)]
    return {
        "intervals": len(frames),
        "submittedBeforeBlit": sum(frame["blitToDirectSubmit"] < 0 for frame in frames),
        "slowestCount": len(slow),
        "meanMs": {k: mean(frame[k] for frame in frames) / 1000 for k in frames[0]},
        "slowestMeanMs": {k: mean(frame[k] for frame in slow) / 1000 for k in frames[0]},
    }


def analyze(rows):
    complete = [event for event in rows if event["ph"] == "X"]
    presents = [event for event in complete if category(event) == "presentBlock"]
    if len(presents) < 4 or len({event["tid"] for event in presents}) != 1:
        raise ValueError("expected one Present thread and at least four calls")
    stamps = sorted(event["ts"] for event in presents)
    if len(set(stamps)) != len(stamps):
        raise ValueError("duplicate Present timestamp")
    # Workers flush asynchronously. Discard the intervals at both cut points.
    stamps = stamps[1:-1]
    lo, hi = stamps[0], stamps[-1]
    count = len(stamps) - 1
    spans = defaultdict(list)
    for event in complete:
        key = category(event)
        start = event["ts"]
        end = start + event["dur"]
        if key and start < hi and (end > lo or start >= lo):
            spans[key].append((max(start, lo), min(end, hi)))
    regions = {
        key: {
            **stats(stop - start for start, stop in intervals),
            "unionMsPerInterval": covered(intervals) / (count * 1000),
        }
        for key, intervals in sorted(spans.items())
    }
    return {
        "presentIntervals": stats(b - a for a, b in zip(stamps, stamps[1:])),
        "windowMs": (hi - lo) / 1000,
        "regions": regions,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--ghost", action="store_true", help="require the single-fence Ghost frame sequence")
    args = parser.parse_args()
    opener = gzip.open if args.trace.suffix == ".gz" else open
    with opener(args.trace, "rt", encoding="utf-8") as source:
        rows = list(events(source))
    result = analyze(rows)
    if args.ghost:
        result["ghost"] = ghost_phases(rows)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
