"""Break down an already validated turnip_pacing trace by pass shape and draw count."""

from collections import defaultdict
import gzip
import json
from pathlib import Path
from statistics import median
import sys


def report(lines, profile):
    groups = defaultdict(lambda: defaultdict(list))
    frames = profile["frames"]
    if frames < 1 or profile["last"] - profile["first"] + 1 != frames:
        raise ValueError("inconsistent frame range")
    start = None
    for row in lines:
        if ",start_render_pass," not in row and ",end_render_pass," not in row:
            continue
        frame, batch, time, event, data = row.rstrip().split(",", 4)
        if not profile["first"] <= int(frame) <= profile["last"]:
            continue
        args = dict(field.split("=", 1) for field in data.split(", ") if "=" in field)
        if event == "start_render_pass":
            if start is not None:
                raise ValueError("nested pass")
            start, owner = int(time), (frame, batch)
            key = tuple(args[k] for k in ("width", "height", "clearCPP", "loadCPP", "storeCPP", "ubwc"))
        elif event == "end_render_pass":
            if start is None or int(time) < start or owner != (frame, batch):
                raise ValueError("invalid pass boundary")
            draws = int(args["drawCount"])
            mode = {"true": "gmem", "false": "sysmem"}[args["tiledRender"]]
            groups[(*key, draws >= 32)][mode].append((int(time) - start, draws))
            start = None
    if start is not None:
        raise ValueError("incomplete pass")
    results = []
    for key, modes in groups.items():
        total = sum(ns for entries in modes.values() for ns, _ in entries)
        result = dict(shape=key[:-1], large=key[-1], msPerFrame=total / frames / 1e6)
        for mode, entries in modes.items():
            times, counts = zip(*entries)
            result[mode] = dict(calls=len(entries), medianUs=median(times) / 1000, medianDraws=median(counts))
        results.append(result)
    return sorted(results, key=lambda r: -r["msPerFrame"])


if __name__ == "__main__":
    trace, profile = map(Path, sys.argv[1:])
    with gzip.open(trace, "rt") as source:
        print(json.dumps(report(source, json.loads(profile.read_text())), indent=2))
