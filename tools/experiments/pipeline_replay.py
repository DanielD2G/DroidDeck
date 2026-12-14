"""Replay measured serial GPU work with optional reductions to individual regions."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
from statistics import mean

import turnip_pacing


def counters(regions, tracks, error, period):
    ends = [end - error for _, end, _ in regions]
    result = {}
    for track_id, track in tracks.items():
        samples = track["samples"]
        sums = defaultdict(Counter)
        accepted = 0
        for (a, _), (b, v) in zip(samples, samples[1:]):
            if not 0 < b - a <= 2 * period:
                continue
            i = bisect_right(ends, b - 1)
            if i == len(regions) or a < regions[i][0] + error:
                continue
            name = regions[i][2]
            sums[name].update(samples=1, ns=b - a, total=v)
            accepted += 1
        result[track_id] = dict(
            name=track["name"],
            unit=track["unit"],
            accepted=accepted,
            unassigned=len(samples) - accepted,
            regions={
                k: dict(samples=v["samples"], coveredNs=v["ns"], mean=v["total"] / v["samples"])
                for k, v in sums.items()
            },
        )
    return dict(
        scope="device; adjacent sample intervals contained in one region, not isolated shader counters",
        guardNs=error,
        maxSpacingNs=period * 2,
        tracks=result,
    )


def workload(frames, regions, offset, lo, hi):
    names = {}
    rows = []
    cursor = 0
    previous = None
    for frame in sorted(frames):
        commands = []
        for cmd in frames[frame]:
            stop = cursor + sum(cmd.dispatches.values())
            commands.append((cmd, regions[cursor:stop]))
            cursor = stop
        for cmd, parts in sorted(commands, key=lambda c: (c[0].start, c[0].end)):
            start = cmd.start + offset
            end = cmd.end + offset
            if previous is not None and start < previous:
                raise ValueError("GPU execution is not serial in frame order")
            previous = end
            now = start
            stages = []
            for a, b, name in parts:
                if not now <= a <= b <= end:
                    raise ValueError("GPU region outside command")
                if a > now:
                    stages.append([names.setdefault("other", len(names)), a - now])
                stages.append([names.setdefault(name, len(names)), b - a])
                now = b
            if end > now:
                stages.append([names.setdefault("other", len(names)), end - now])
            rows.append([frame, start, end, stages])
    if cursor != len(regions):
        raise ValueError("unassigned GPU regions")
    return dict(version=1, windowNs=[lo, hi], names=list(names), commands=rows)


def replay(data, target, region=None, reduction=0):
    if data["version"] != 1 or not 0 <= reduction <= 100 or target <= 0:
        raise ValueError("invalid replay configuration")
    names = data["names"]
    if region is not None and region not in names or reduction and region is None:
        raise ValueError("unknown region")
    lo, hi = data["windowNs"]
    totals = Counter()
    blits = Counter()
    points = []
    last = serial = fixed = None
    last_id = None
    for frame, start, end, stages in data["commands"]:
        if last is None:
            serial = fixed = last = start
            last_id = frame
        if frame not in (last_id, last_id + 1) or start < last or end < start:
            raise ValueError("unordered or missing commands")
        last_id = frame
        serial += start - last
        fixed = max(fixed, start)
        now = start
        for index, ns in stages:
            if not 0 <= index < len(names) or ns < 0:
                raise ValueError("invalid stage")
            name = names[index]
            if name == region:
                cost = round(ns * (100 - reduction) / 100)
            else:
                cost = ns
            serial += cost
            fixed += cost
            totals[name] += max(0, min(hi, now + ns) - max(lo, now))
            now += ns
            if name == "blit_image:None" and lo <= now <= hi:
                blits[frame] += 1
                points.append((frame, now, serial, fixed))
        if now != end:
            raise ValueError("command duration mismatch")
        last = end
    if len(points) < 2 or len(blits) != points[-1][0] - points[0][0] + 1 or max(blits.values()) != 1:
        raise ValueError("need one output blit per consecutive frame")

    def metrics(k):
        intervals = [b[k] - a[k] for a, b in zip(points, points[1:])]
        if min(intervals) < 0 or sum(intervals) == 0:
            raise ValueError("invalid replay interval")
        width = 60
        windows = [sum(intervals[i : i + width]) for i in range(len(intervals) - width + 1)]
        return dict(
            count=len(intervals),
            intervalMs=turnip_pacing.stats(intervals),
            meanNs=mean(intervals),
            overBudget=sum(t * target > 10**9 for t in intervals),
            worst60Fps=width * 1e9 / max(windows) if windows else None,
        )

    return dict(
        scope="GPU output blit timings, no presentation or CPU feedback",
        observed=metrics(1),
        preserveGaps=metrics(2),
        fixedCommandStarts=metrics(3),
        region=region,
        reductionPct=reduction,
        regionNs=dict(totals.most_common(40)),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload", type=Path)
    parser.add_argument("--region", help="exact region name from regionNs or the workload dictionary")
    parser.add_argument("--reduce-pct", type=float, default=0)
    parser.add_argument("--fps", type=int, default=30)
    args = parser.parse_args()
    with gzip.open(args.workload, "rt") as src:
        print(json.dumps(replay(json.load(src), args.fps, args.region, args.reduce_pct), indent=2))


if __name__ == "__main__":
    main()
