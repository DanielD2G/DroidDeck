"""Summarize completed pairs of Vulkan submissions without comparing clocks across queues."""

import argparse
import json
import math
from pathlib import Path
import re
import statistics


METADATA = re.compile(
    r"gpu=(.+) vendor=([\da-f]+) id=([\da-f]+) mode=(serial|free|peer|dedicated) "
    r"queues=(\d+):(\d+),(\d+):(\d+) bits=(\d+),(\d+) period=([0-9.e+-]+) clocks=(both|host)"
)


def output(path):
    if path.suffix != ".json":
        return path.read_text()
    meta = json.loads(path.read_bytes())
    if (
        not meta["ok"]
        or meta["exitCode"] != 0
        or meta["timedOut"]
        or meta["stdout"].get("truncated")
    ):
        raise ValueError(f"{path} did not finish cleanly")
    return meta["stdout"]["text"]


def metrics(samples):
    return {
        "mean": round(statistics.mean(samples) / 1e6, 5),
        "median": round(statistics.median(samples) / 1e6, 5),
        "p95": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1] / 1e6, 5),
    }


def summarize(text, *, software=False):
    lines = text.splitlines()
    passes, warmup = (3, 0) if software else (191, 31)
    if len(lines) != passes + 2 or lines[-1] != "checked=16588800 errors=0,0":
        raise ValueError("incomplete run or incorrect output")
    match = METADATA.fullmatch(lines[0])
    if not match:
        raise ValueError("missing queue metadata")
    gpu, vendor, device, mode, f0, i0, f1, i1, g_bits, c_bits, ns, clocks = (
        match.groups()
    )
    observed = "dedicated" if f0 != f1 else "peer" if i0 != i1 else "single"
    if observed != (mode if mode in ("dedicated", "peer") else "single"):
        raise ValueError("unexpected queue topology")
    period = float(ns)
    bits = int(g_bits), int(c_bits)
    if clocks == "both" and not (
        all(36 <= width <= 64 for width in bits)
        and math.isfinite(period)
        and period > 0
    ):
        raise ValueError("invalid timestamp precision")
    masks = [(1 << width) - 1 for width in bits] if clocks == "both" else []
    previous = 0
    wall, graphics, compute, first_submit = [], [], [], []
    for index, line in enumerate(lines[1:-1]):
        row, start, middle, end, *ticks = map(int, line.split())
        if row != index or not (previous <= start <= middle <= end and end > start):
            raise ValueError(f"invalid submission sequence at {index}")
        previous = end
        if clocks == "host" and ticks:
            raise ValueError("unexpected GPU queries")
        if clocks == "both":
            g0, g1, c0, c1 = ticks
            times = [((g1 - g0) & masks[0]) * period, ((c1 - c0) & masks[1]) * period]
            if (
                min(g0, g1, c0, c1) < 0
                or min(times) <= 0
                or max(times) > end - start + period * 2
            ):
                raise ValueError(f"invalid device interval at {index}")
        if index < warmup:
            continue
        if not wall:
            begin = start
        wall.append(end - start)
        first_submit.append(middle - start)
        if clocks == "both":
            graphics.append(times[0])
            compute.append(times[1])
    return {
        "gpu": gpu,
        "clocks": clocks,
        "vendor": vendor,
        "device": device,
        "mode": mode,
        "queues": [f"{f0}:{i0}", f"{f1}:{i1}"],
        "n": len(wall),
        "start": begin,
        "end": previous,
        "wallMs": metrics(wall),
        "firstSubmitMs": metrics(first_submit),
        "graphicsMs": metrics(graphics) if graphics else None,
        "computeMs": metrics(compute) if compute else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--software", action="store_true", help="accept three validation pairs"
    )
    parser.add_argument("samples", nargs="+", type=Path)
    args = parser.parse_args()
    for path in args.samples:
        print(
            json.dumps(
                dict(name=path.name, **summarize(output(path), software=args.software))
            )
        )
