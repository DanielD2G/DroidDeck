"""Analyze a single-context Turnip print_csv trace with one output blit per frame."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import gzip
from itertools import accumulate
import json
from math import ceil, prod
from pathlib import Path
from statistics import mean


@dataclass
class Buffer:
    start: int
    simultaneous: bool
    end: int = 0
    blits: int = 0
    blit_end: int | None = None
    first_render: int | None = None
    dispatches: Counter = field(default_factory=Counter)
    durations: Counter = field(default_factory=Counter)
    sysmem: dict = field(default_factory=dict)
    grids: dict = field(default_factory=dict)
    indirect: dict = field(default_factory=dict)
    depth: dict = field(default_factory=dict)
    units: dict = field(default_factory=dict)

    def add_units(self, key, count):
        previous = self.units.get(key, 0)
        self.units[key] = None if previous is None or count is None else previous + count


REGIONS = ("compute", "compute_indirect", "render_pass", "blit_image")
PASS_FIELDS = ("width", "height", "attachment_count", "loadCPP", "storeCPP", "ubwc")


def attributes(payload):
    return dict(part.split("=", 1) for part in payload.split(", ") if "=" in part)


def buffers(lines, *, sysmem=False, grids=False, indirect=False, count_units=False, on_region=None):
    frames = defaultdict(list)
    context = None
    current = None
    active = None
    for row in lines:
        frame, batch, timestamp, event, payload = row.rstrip().split(",", 4)
        timestamp = int(timestamp)
        if event == "start_cmd_buffer":
            if current is not None:
                raise ValueError("nested command buffers")
            args = attributes(payload)
            if context is None:
                context = args["ctx"]
            if context != args["ctx"]:
                raise ValueError("multiple contexts")
            key = frame, batch
            latest = region_end = timestamp
            current = Buffer(timestamp, bool(int(args["simultaneousUse"])))
        elif current is None or key != (frame, batch) or timestamp < current.start:
            raise ValueError("invalid command buffer boundary")
        elif event == "end_cmd_buffer":
            if timestamp < latest:
                raise ValueError("invalid command buffer boundary")
            if active is not None:
                raise ValueError(f"incomplete dispatch or pass: {active[0]}")
            current.end = timestamp
            frames[int(frame)].append(current)
            current = None
        elif event.startswith("start_") and event[6:] in REGIONS:
            if active is not None or timestamp < region_end:
                raise ValueError("overlapping GPU regions")
            kind = event[6:]
            if kind == "render_pass":
                draw_start = draw_end = None
                if current.first_render is None:
                    current.first_render = timestamp
                args = attributes(payload)
                identity = tuple(args.get(k) for k in PASS_FIELDS)
                if indirect:
                    has_depth = args["hasDepth"] == "true"
            elif kind == "blit_image":
                current.blits += 1
                identity = None
            else:
                identity = payload.partition("cs_sha1=")[2].partition(",")[0]
                if not identity:
                    raise ValueError("missing compute shader hash")
                if indirect and kind == "compute_indirect":
                    unaligned = bool(int(attributes(payload)["unaligned"]))
                if grids and kind == "compute":
                    args = attributes(payload)
                    shape = tuple(int(args[p + axis]) for p in ("local_size_", "num_groups_") for axis in "xyz")
                    grid = (shape, bool(int(args["unaligned"])), identity)
            active = (kind, identity)
            start = timestamp
        elif sysmem and event in ("start_draw_ib_sysmem", "end_draw_ib_sysmem"):
            if active is None or active[0] != "render_pass":
                raise ValueError("sysmem draw outside pass")
            if event == "start_draw_ib_sysmem":
                if draw_start is not None or timestamp < start:
                    raise ValueError("invalid sysmem draw start")
                draw_start = timestamp
            else:
                if draw_start is None or draw_end is not None or timestamp < draw_start:
                    raise ValueError("invalid sysmem draw end")
                draw_end = timestamp
        elif event.startswith("end_") and event[4:] in REGIONS:
            if active is None or event[4:] != active[0] or timestamp < start:
                raise ValueError("invalid dispatch or pass boundary")
            if active[0] == "render_pass":
                end = attributes(payload)
                active = (active[0], (*active[1], end.get("tiledRender")))
                if count_units:
                    count = end.get("drawCount", "")
                    current.add_units(active, int(count) if count.isdecimal() else None)
                if indirect and has_depth:
                    direction = end["lrzStatus"] if end["lrz"] == "true" else None
                    state = (active[1], end["lrz"], direction, end["lrzWriteDisableReason"])
                    current.depth.setdefault(state, Counter()).update(calls=1, ns=timestamp - start)
                if sysmem:
                    if end.get("tiledRender") != "false" or draw_end is None or draw_end > timestamp:
                        raise ValueError("need one complete sysmem draw IB per pass")
                    parts = current.sysmem.setdefault(active[1], Counter())
                    parts.update(calls=1, draws=int(end["drawCount"]), begin=draw_start - start,
                                 drawIB=draw_end - draw_start, finish=timestamp - draw_end)
            if active[0] == "blit_image":
                current.blit_end = timestamp
            if on_region is not None:
                kind, label = active
                if kind == "render_pass":
                    count = end.get("drawCount", "")
                    bucket = "unknown"
                    if count.isdecimal():
                        draws = int(count)
                        low = 1 << (draws.bit_length() - 1) if draws else 0
                        bucket = str(draws) if draws < 2 else f"{low}-{2 * low - 1}"
                    label = (*label, "draws=" + bucket)
                on_region(start, timestamp, kind, label)
            current.dispatches[active] += 1
            current.durations[active] += timestamp - start
            if grids and active[0] == "compute":
                current.grids.setdefault(grid, Counter()).update(calls=1, ns=timestamp - start)
                if count_units:
                    current.add_units(active, None if grid[1] else prod(grid[0][3:]))
            if indirect and active[0] == "compute_indirect":
                shape = tuple(map(int, attributes(payload)["size"].split("x")))
                if len(shape) != 3 or any(not 0 <= v <= 0xffffffff for v in shape):
                    raise ValueError("invalid indirect grid")
                state = (active[1], unaligned, shape)
                current.indirect.setdefault(state, Counter()).update(calls=1, ns=timestamp - start)
                if count_units:
                    current.add_units(active, None if unaligned else prod(shape))
            region_end = timestamp
            active = None
        # Nested clear events can be printed after the end of their parent draw IB.
        latest = max(latest, timestamp)
    if current is not None:
        raise ValueError("truncated command buffer")
    return frames


def stats(values):
    ms = sorted(value / 1e6 for value in values)
    return dict(mean=round(mean(ms), 3), **{
        f"p{p}": round(ms[ceil(len(ms) * p / 100) - 1], 3) for p in (5, 50, 95, 99)
    })


def workload_report(dispatches, durations, busy, n):
    totals = Counter()
    render, compute = [], []
    for (event, key), elapsed in durations.most_common():
        totals[event] += elapsed
        entry = dict(calls=dispatches[event, key], ns=elapsed,
                     msPerFrame=round(elapsed / n / 1e6, 5))
        if event == "render_pass":
            render.append(dict(zip((*PASS_FIELDS, "tiledRender"), key, strict=True), **entry))
        elif event.startswith("compute"):
            compute.append(dict(event=event, id=key, **entry))
    totals["otherInBuffers"] = busy - sum(totals.values())
    return dict(msPerFrame={k: round(totals[k] / n / 1e6, 5)
                           for k in (*REGIONS, "otherInBuffers")},
                renderPasses=render, computeShaders=compute)


def sysmem_report(parts, critical, fps):
    n = len(critical)
    totals = sum(parts.values(), Counter())

    def describe(values):
        return dict(calls=values["calls"], draws=values["draws"],
                    msPerFrame={k: round(values[k] / n / 1e6, 5) for k in ("begin", "drawIB", "finish")})

    return dict(**describe(totals), computeAndDrawMs=stats(critical),
                computeAndDrawOverBudget=sum(t * fps > 1_000_000_000 for t in critical),
                renderPasses=[dict(zip((*PASS_FIELDS, "tiledRender"), k, strict=True), **describe(v))
                              for k, v in sorted(parts.items(), key=lambda item: -item[1]["drawIB"])])


def budget_report(samples, costs, first, fps, window):
    """Required time reduction with other regions fixed, ignoring presentation queues."""
    if not 1 <= window <= len(samples):
        raise ValueError("budget window must fit the complete frames")

    def windows(values):
        prefix = list(accumulate(values, initial=0))
        return [prefix[i] - prefix[i - window] for i in range(window, len(prefix))]

    elapsed = windows(s["frame"] for s in samples)
    busy = windows(s["inBuffers"] for s in samples)
    limit = window * 1_000_000_000

    def describe(times):
        ordered = sorted(times)
        worst = ordered[-1]
        return dict(withinBudget=sum(t * fps <= limit for t in times),
                    fastestMsPerFrame=round(ordered[0] / window / 1e6, 4),
                    slowestMsPerFrame=round(worst / window / 1e6, 4),
                    slowestStart=first + times.index(worst))

    def required(times, affected):
        # A null percentile means even eliminating this entire region would fall short.
        fractions = []
        impossible = 0
        for total, cost in zip(times, affected, strict=True):
            deficit = max(0, total * fps - limit)
            if deficit > cost * fps:
                impossible += 1
            else:
                fractions.append(deficit / (cost * fps) if deficit else 0)
        fractions.sort()

        def percentile(p):
            index = ceil(len(times) * p / 100) - 1
            return round(100 * fractions[index], 3) if index < len(fractions) else None

        return dict(impossible=impossible, p50=percentile(50), p95=percentile(95), worst=percentile(100))

    compute = windows(c["compute"] + c["compute_indirect"] for c in costs)
    render = windows(c["render_pass"] for c in costs)
    categories = dict(compute=compute, render=render, computeAndRender=[c + r for c, r in zip(compute, render)])
    return dict(windowFrames=window, windows=len(elapsed), observed=describe(elapsed), noGaps=describe(busy),
                requiredCutPercent={key: required(elapsed, values) for key, values in categories.items()},
                requiredCutPercentNoGaps={key: required(busy, values) for key, values in categories.items()})


def window_costs(frames, samples, first, window, *, busy=False):
    """Compare the same two ranges for every category."""
    if not 1 <= window <= len(samples):
        raise ValueError("cost window must fit the complete frames")
    metric = "inBuffers" if busy else "frame"
    prefix = list(accumulate((s[metric] for s in samples), initial=0))
    totals = [prefix[i + window] - prefix[i] for i in range(len(samples) - window + 1)]
    fast, slow = (first + totals.index(bound) for bound in (min(totals), max(totals)))

    def collect(start):
        times, calls, stages, units = Counter(), Counter(), Counter(), Counter()
        missing = set()
        previous = max(cmd.end for cmd in frames[start - 1])
        for frame in range(start, start + window):
            for index, cmd in enumerate(sorted(frames[frame], key=lambda c: c.start)):
                if not busy:
                    stages["intraFrameGap" if index else "initialGap"] += cmd.start - previous
                else:
                    for key, count in cmd.units.items():
                        if count is None:
                            missing.add(key)
                        else:
                            units[key] += count
                previous = cmd.end
                stages["otherInBuffers"] += cmd.end - cmd.start - sum(cmd.durations.values())
                times.update(cmd.durations)
                calls.update(cmd.dispatches)
        for (event, _), ns in times.items():
            stages[event] += ns
        if sum(stages.values()) != totals[start - first] or min(stages.values()) < 0:
            raise ValueError("inconsistent window costs")
        for key in missing:
            units.pop(key, None)
        return times, calls, stages, units

    def delta(a, b):
        return dict(fastNs=a, slowNs=b, deltaMsPerFrame=round((b - a) / window / 1e6, 6))

    a, ac, astages, au = collect(fast)
    b, bc, bstages, bu = collect(slow)
    stages = {name: delta(astages[name], bstages[name]) for name in sorted(astages.keys() | bstages.keys())}
    regions = []
    for key in sorted(a.keys() | b.keys(), key=lambda k: (a[k] - b[k], str(k))):
        event, identity = key
        if event == "render_pass":
            fields = dict(zip((*PASS_FIELDS, "tiledRender"), identity, strict=True))
        elif event.startswith("compute"):
            fields = dict(id=identity)
        else:
            continue
        if busy and (not ac[key] or key in au) and (not bc[key] or key in bu):
            fields.update(unit="draws" if event == "render_pass" else "groups",
                          fastUnits=au[key], slowUnits=bu[key])
            if au[key] and bu[key]:
                fields.update(fastNsPerUnit=round(a[key] / au[key], 5), slowNsPerUnit=round(b[key] / bu[key], 5))
        regions.append(dict(event=event, **fields, fastCalls=ac[key], slowCalls=bc[key], **delta(a[key], b[key])))
    return dict(windowFrames=window, fastestStart=fast, slowestStart=slow,
                sharedFrames=max(0, window - abs(slow - fast)), total=delta(min(totals), max(totals)),
                stages=stages, regions=regions)


def indirect_report(commands, n):
    shaders, depth = defaultdict(Counter), defaultdict(Counter)
    for cmd in commands:
        for (shader, unaligned, shape), counts in cmd.indirect.items():
            shaders[shader, unaligned, 0 in shape].update(counts)
            shaders[shader, unaligned, 0 in shape]["gridProduct"] += prod(shape) * counts["calls"]
        for state, counts in cmd.depth.items():
            depth[state].update(counts)

    dispatches = []
    for (shader, unaligned, empty), counts in sorted(shaders.items(), key=lambda item: -item[1]["ns"]):
        dispatches.append(dict(id=shader, unaligned=unaligned, empty=empty, **counts,
                               msPerFrame=round(counts["ns"] / n / 1e6, 6)))
    passes = []
    for (key, valid, direction, reason), counts in sorted(depth.items(), key=lambda item: -item[1]["ns"]):
        passes.append(dict(zip((*PASS_FIELDS, "tiledRender"), key, strict=True),
                           lrz=valid, lrzStatus=direction, lrzWriteDisableReason=reason,
                           **counts, msPerFrame=round(counts["ns"] / n / 1e6, 6)))
    return dict(dispatches=dispatches, depthPasses=passes)


def analyze(lines, fps=30, *, workloads=False, sysmem=False, grids=False, budget_window=None,
            timeline=False, indirect_env=None, cost_window=None, busy_window=None):
    indirect = indirect_env is not None
    if indirect:
        # Without this flag Mesa fills every indirect field with zeros.
        modes = indirect_env.get("MESA_GPU_TRACES", "").split(",")
        if not {"print_csv", "indirects"}.issubset(modes):
            raise ValueError("need MESA_GPU_TRACES=print_csv,indirects from the traced process")
    frames = buffers(lines, sysmem=sysmem, grids=grids, indirect=indirect, count_units=busy_window is not None)
    ids = sorted(frames)
    if len(ids) < 3 or ids[-1] - ids[0] + 1 != len(ids):
        raise ValueError("need at least three consecutive frames")
    if fps <= 0:
        raise ValueError("target fps must be positive")
    # Snapshot boundaries may cut a frame. Use the first only as a time anchor.
    previous = max(frames[ids[0]], key=lambda c: c.end)
    if sum(c.blits for c in frames[ids[0]]) != 1:
        raise ValueError("missing or ambiguous output in anchor")
    samples = []
    boundaries = []
    costs = []
    parts = defaultdict(Counter)
    grids_by_shader = defaultdict(Counter)
    critical = []
    dispatches, durations = Counter(), Counter()
    for frame in ids[1:-1]:
        commands = sorted(frames[frame], key=lambda c: c.start)
        if sum(c.blits for c in commands) != 1:
            raise ValueError(f"expected one blit in frame {frame}")
        first_render = min((c.first_render for c in commands if c.first_render is not None), default=None)
        if first_render is None:
            raise ValueError(f"no render pass in frame {frame}")
        origin = previous.end
        if timeline:
            gaps = []
        busy = early = after_reusable = reusable = 0
        for cmd in commands:
            gap = cmd.start - previous.end
            if gap < 0:
                raise ValueError("overlapping buffers require a multi-queue analysis")
            if timeline:
                gaps.append([previous.end, cmd.start, previous.simultaneous])
            if cmd.start <= first_render:
                early += gap
                if previous.simultaneous:
                    after_reusable += gap
            busy += cmd.end - cmd.start
            if cmd.simultaneous:
                reusable += cmd.end - cmd.start
            dispatches.update(cmd.dispatches)
            durations.update(cmd.durations)
            for key, values in cmd.grids.items():
                grids_by_shader[key].update(values)
            previous = cmd
        total = previous.end - origin
        if timeline:
            boundaries.append(dict(frame=frame, startNs=origin, endNs=previous.end,
                                   blitEndNs=next(c.blit_end for c in commands if c.blits),
                                   gapsNs=gaps))
        if sysmem or budget_window is not None:
            cost = Counter()
            for cmd in commands:
                for (event, _), duration in cmd.durations.items():
                    cost[event] += duration
            if budget_window is not None:
                costs.append(cost)
        if sysmem:
            compute = cost["compute"] + cost["compute_indirect"]
            draw = 0
            for cmd in commands:
                for key, counts in cmd.sysmem.items():
                    parts[key].update(counts)
                    draw += counts["drawIB"]
            critical.append(compute + draw)
        samples.append(dict(frame=total, inBuffers=busy, simultaneousBuffers=reusable, gaps=total - busy,
                            preRenderGaps=early, preRenderGapsAfterSimultaneous=after_reusable,
                            laterGaps=total - busy - early))
    n = len(samples)
    slow = sorted(samples, key=lambda sample: sample["frame"])[-ceil(n / 20):]
    shaders = []
    for kind in ("compute", "compute_indirect"):
        hot = [key for key in durations if key[0] == kind]
        for key in sorted(hot, key=durations.get, reverse=True)[:5]:
            shaders.append(dict(event=kind, id=key[1], calls=dispatches[key],
                                msPerFrame=round(durations[key] / n / 1e6, 4)))
    frequent = Counter({k: v for k, v in dispatches.items() if k[0].startswith("compute")}).most_common(1)
    result = dict(frames=n, first=ids[1], last=ids[-2], targetFps=fps,
                buffersOverBudget=sum(s["inBuffers"] * fps > 1_000_000_000 for s in samples),
                ms={k: stats(s[k] for s in samples) for k in samples[0]},
                slowest5PercentMeanMs={k: round(mean(s[k] for s in slow) / 1e6, 3) for k in samples[0]},
                mostFrequent=[dict(event=k[0], id=k[1], calls=count,
                                   msPerFrame=round(durations[k] / n / 1e6, 4)) for k, count in frequent],
                expensiveShaders=shaders)
    if workloads:
        result["workloads"] = workload_report(
            dispatches, durations, sum(s["inBuffers"] for s in samples), n)
    if indirect:
        result["indirect"] = indirect_report((cmd for i in ids[1:-1] for cmd in frames[i]), n)
    if timeline:
        result["timeline"] = boundaries
    if sysmem:
        result["sysmem"] = sysmem_report(parts, critical, fps)
    if budget_window is not None:
        result["budget"] = budget_report(samples, costs, ids[1], fps, budget_window)
    if cost_window is not None:
        result["windowCosts"] = window_costs(frames, samples, ids[1], cost_window)
    if busy_window is not None:
        result["busyWindowCosts"] = window_costs(frames, samples, ids[1], busy_window, busy=True)
    if grids:
        result["directDispatches"] = [
            dict(local=shape[:3], groups=shape[3:], unaligned=unaligned, id=shader,
                 calls=values["calls"], ns=values["ns"])
            for (shape, unaligned, shader), values in sorted(grids_by_shader.items(), key=lambda v: -v[1]["ns"])
        ]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--budget-window", type=int, metavar="FRAMES",
                        help="Estimate the reduction in GPU time needed in each rolling window")
    parser.add_argument("--cost-window", type=int, metavar="FRAMES",
                        help="Attribute the time difference between the slowest and fastest rolling windows")
    parser.add_argument("--busy-window", type=int, metavar="FRAMES",
                        help="Compare the heaviest and lightest spans by time inside command buffers")
    parser.add_argument("--workloads", action="store_true",
                        help="Rank exclusive compute, render and blit regions by total GPU time")
    parser.add_argument("--sysmem", action="store_true",
                        help="Split each sysmem pass at the draw IB timestamps. Reject tiled or incomplete passes")
    parser.add_argument("--grids", action="store_true", help="Group direct compute by grid and binary")
    parser.add_argument("--indirect-env", type=Path, metavar="JSON",
                        help="Read the traced process env object to enable indirect grid and LRZ analysis")
    parser.add_argument("--timeline", action="store_true",
                        help="Include raw GPU times for buffer gaps, output blits and frame boundaries")
    args = parser.parse_args()
    indirect_env = None
    if args.indirect_env is not None:
        indirect_env = json.loads(args.indirect_env.read_text())["env"]
        if not isinstance(indirect_env, dict):
            parser.error("expected a JSON object with an env dictionary")
    reader = gzip.open if args.trace.suffix == ".gz" else open
    with reader(args.trace, "rt") as source:
        print(json.dumps(analyze(source, args.fps, workloads=args.workloads, sysmem=args.sysmem,
                                 grids=args.grids, budget_window=args.budget_window,
                                 timeline=args.timeline, indirect_env=indirect_env, cost_window=args.cost_window,
                                 busy_window=args.busy_window), indent=2))
