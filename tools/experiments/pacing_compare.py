"""Compare four chronological droiddeckctl pacing --present-series captures."""

import argparse
from itertools import accumulate
import json
from pathlib import Path


def read_run(data, *, allow_refresh_change=False):
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    pacing = data.get("pacing", data)
    if not isinstance(pacing, dict) or pacing.get("ok") is not True or data.get("valid", True) is not True:
        raise ValueError("invalid capture")
    sample = pacing.get("sampledPresents", {})
    if not isinstance(sample, dict):
        raise ValueError("missing sampledPresents")
    values = sample.get("intervalsNs")
    if (not isinstance(values, list) or not values or len(values) != sample.get("intervals")
            or any(type(x) is not int or x <= 0 for x in values)):
        raise ValueError("need a complete --present-series capture")
    if sample.get("historyGaps") != 0 or sample.get("gapOffsets") != []:
        raise ValueError("missing presentation history")
    periods = sample.get("refreshPeriodsNs", [])
    if (not isinstance(periods, list) or not periods or (len(periods) != 1 and not allow_refresh_change)
            or any(type(p) is not int or p <= 0 for p in periods)):
        raise ValueError("need one refresh period per capture")
    target = sample.get("targetFps")
    if type(target) is not int or target <= 0 or pacing.get("targetFps", target) != target:
        raise ValueError("need a consistent --target-fps")
    end = sample.get("lastPresentNs")
    if type(end) is not int or end < sum(values) or not isinstance(sample.get("layer"), str) or not sample["layer"]:
        raise ValueError("missing layer or invalid presentation timestamp")
    identity = dict(layer=sample["layer"], periodNs=periods[0] if len(periods) == 1 else None, targetFps=target,
                    device=pacing.get("deviceSerial", data.get("deviceSerial")), app=data.get("app"),
                    output=data.get("output"), session=data.get("sessionId"))
    return identity, end, values


def metrics(runs, target, width):
    deadlines = 0
    longest = windows = perfect = 0
    samples = []
    for run in runs:
        if len(run) < width:
            raise ValueError("each capture must contain at least one complete window")
        samples.extend(run)
        times = list(accumulate(run, initial=0))
        streak = 0
        for i, ns in enumerate(run, 1):
            good = abs(ns * target - 10**9) <= 10**6 * target
            deadlines += good
            streak = streak + 1 if good else 0
            if i >= width:
                longest = max(longest, times[i] - times[i - width])
                windows += 1
                perfect += streak >= width
    n, total = len(samples), sum(samples)
    return dict(intervals=n, elapsedNs=total, fps=round(n * 1e9 / total, 5),
                meanMs=round(total / n / 1e6, 5), p99Ms=round(sorted(samples)[(99 * n - 1) // 100] / 1e6, 3),
                onTimePct=round(100 * deadlines / n, 3), perfectWindows=perfect, windows=windows,
                worstFps=round(width * 1e9 / longest, 5),
                meanDeficitMs=round(max(0, total / n / 1e6 - 1000 / target), 5),
                worstDeficitMs=round(max(0, longest / width / 1e6 - 1000 / target), 5))


def compare(captures, order, window=None):
    if order not in ("ABBA", "BAAB") or len(captures) != 4:
        raise ValueError("expected four captures in ABBA or BAAB order")
    parsed = [read_run(c) for c in captures]
    identity = parsed[0][0]
    target = identity["targetFps"]
    width = target * 2 if window is None else window
    if type(width) is not int or width <= 0:
        raise ValueError("window must be positive")
    groups = {"A": [], "B": []}
    runs = []
    last = 0
    for label, data, (context, end, values) in zip(order, captures, parsed, strict=True):
        if identity != context:
            mismatch = ", ".join(k for k in identity if identity[k] != context[k])
            raise ValueError(f"capture mismatch in {mismatch}")
        if end - sum(values) < last:
            raise ValueError("duplicate, overlapping or out-of-order captures")
        last = end
        groups[label].append(values)
        limits = list(data.get("maxPolicy6kHz") or [])
        limits.extend(row.get("cap") for row in data.get("systemVmstat") or [])
        runs.append(dict(label=label, **metrics([values], target, width),
                         temperatureC=data.get("temperatureC"),
                         histogramRefreshHz=data.get("pacing", data).get("refreshRates", []),
                         observedCpuCapsKHz=sorted({v for v in limits if type(v) is int and v > 0}),
                         gpuBusyMedianPct=data.get("gpuBusyMedianPct")))
    control, candidate = [metrics(groups[k], target, width) for k in ("A", "B")]

    def avg(metrics):
        return metrics["elapsedNs"] / metrics["intervals"] / 1e6

    pairs = [(avg(runs[i]) - avg(runs[i+1])) * (1 if order[i] == "A" else -1) for i in (0, 2)]
    caps = {v for run in runs for v in run["observedCpuCapsKHz"]}
    drift = max(abs(avg(runs[i]) - avg(runs[3-i])) for i in (0, 1))
    saving = sum(pairs) / len(pairs)
    durations = [r["elapsedNs"] for r in runs]
    flags = []
    if (max(durations) - min(durations)) * target > 10**9:
        flags.append("durationSpreadOverOneFrame")
    if any(len(r["histogramRefreshHz"] or []) > 1 for r in runs):
        flags.append("multipleHistogramRates")
    if len(caps) > 1:
        flags.append("cpuCapChanged")
    if any(not run["observedCpuCapsKHz"] for run in runs):
        flags.append("cpuCapUnavailable")
    if abs(saving) <= drift:
        flags.append("withinRepeatSpread")
    if pairs[0] * pairs[1] < 0:
        flags.append("oppositePairDirections")
    return dict(context=identity, windowIntervals=width, order=order, control=control, candidate=candidate,
                savedMs=round(saving, 5), pooledSavedMs=round(avg(control) - avg(candidate), 5),
                pairSavingsMs=[round(p, 5) for p in pairs],
                repeatSpreadMs=round(drift, 5), observedCpuCapsKHz=sorted(caps), flags=flags, runs=runs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", nargs=4, type=Path)
    parser.add_argument("--order", choices=("ABBA", "BAAB"), required=True, help="A is the control")
    parser.add_argument("--window", type=int, help="frames per window (default twice the target FPS)")
    args = parser.parse_args()
    try:
        report = compare([json.loads(path.read_bytes()) for path in args.captures], args.order, args.window)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))
