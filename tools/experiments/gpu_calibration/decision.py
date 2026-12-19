"""Screen interleaved contrasts within one game session. Quartets are observations."""

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
from statistics import mean, stdev

# Two-sided 95% Student critical values. Cap the degrees of freedom conservatively.
T95 = (
    None,
    12.7062,
    4.30265,
    3.18245,
    2.77645,
    2.57058,
    2.44691,
    2.36462,
    2.306,
    2.26216,
    2.22814,
    2.20099,
    2.17881,
    2.16037,
    2.14479,
    2.13145,
    2.11991,
    2.10982,
    2.10092,
    2.09302,
    2.08596,
)


def interval(values):
    if len(values) < 2:
        return None
    margin = T95[min(len(values) - 1, len(T95) - 1)] * stdev(values) / math.sqrt(len(values))
    return [mean(values) - margin, mean(values) + margin]


def screen(run, khz):
    parts = run["comparisons"]
    if [p["order"] for p in parts] != ["AXXA", "ABBA", "XAAX"]:
        return "not-applicable"
    temps = run["thermal"]
    if (
        len(temps) != 4
        or any(t["batteryC"] is None or t["status"] != 0 or t["batteryC"] >= 45 for t in temps)
        or temps[0]["batteryC"] > 41.5
    ):
        return "thermal"
    for b in run["blocks"]:
        if not 7.95e9 <= b["endBootNs"] - b["beginBootNs"] <= 8.05e9:
            return "duration"
        if float(b["clocksPct"].get(str(khz), b["clocksPct"].get(khz, 0))) < 98:
            return "frequency"
    if any(p["repeatSpreadMs"] > 1 for p in parts):
        return "drift"
    x, pulse, y = parts
    if not 0.9 <= pulse["deltaMs"] <= 1.6 or not 0.93 <= pulse["pulseDeltaMs"] <= 1.07:
        return "pulse"
    if x["passDeltaMs"] is None or y["passDeltaMs"] is None:
        return "missing-pass"
    left, right = x["deltaMs"], y["deltaMs"]
    if max(left, right) <= -0.75 and abs(left - right) <= 0.5 and max(x["passDeltaMs"], y["passDeltaMs"]) < 0:
        return "retest"
    if max(abs(left), abs(right)) < 0.5 and min(x["passDeltaMs"], y["passDeltaMs"]) >= 0:
        return "below-resolution"
    return "inconclusive"


def summary(reports, khz):
    groups = defaultdict(list)
    bad = []
    last = 0
    key = None
    unit = None
    width = None
    controls = defaultdict(list)
    for run in reports:
        surface = run["surface"]
        current = (
            run["session"],
            run["pid"],
            run["app"],
            run["output"],
            surface["device"],
            surface["periodNs"],
            surface["layer"],
        )
        if key and key != current:
            raise ValueError("cannot pool across sessions, games or outputs")
        key = current
        if len(run["blocks"]) != 4 * len(run["comparisons"]):
            raise ValueError("missing blocks")
        for i, c in enumerate(run["comparisons"]):
            rows = run["blocks"][4 * i : 4 * i + 4]
            for row in rows:
                if row["beginBootNs"] < last:
                    raise ValueError("overlapping or reordered captures")
                last = row["endBootNs"]
                length = round((last - row["beginBootNs"]) / 1e9)
                if width is not None and width != length:
                    raise ValueError("different block lengths")
                width = length
                if row["name"] in ("B", "D"):
                    size = row["units"] / (2 if row["name"] == "D" else 1)
                    if unit is not None and unit != size:
                        raise ValueError("different pulse sizes")
                    unit = size
            minimum = min(float(b["clocksPct"].get(str(khz), b["clocksPct"].get(khz, 0))) for b in rows)
            if minimum < 98:
                bad.append(dict(order=c["order"], minPct=minimum, beginBootNs=rows[0]["beginBootNs"]))
                continue
            for b in rows:
                controls[b["name"]].append(b["frameMs"])
            name = next((letter for letter in c["order"] if letter != "A"), "A")
            groups[name].append(c)
    stats = {}
    for label, contrasts in groups.items():
        values = [c["deltaMs"] for c in contrasts]
        directions = {c["order"] for c in contrasts}
        limits = interval(values)
        stats[label] = dict(
            n=len(values),
            estimateMs=mean(values),
            ci95Ms=limits,
            orders=sorted(directions),
            gpuDeltaMs=mean(c["pulseDeltaMs"] for c in contrasts),
            blockMeanMs=mean(controls[label]),
            deltasMs=values,
        )

    def test(label, minimum, check):
        row = stats.get(label)
        if not row or row["n"] < minimum or len(row["orders"]) < 2:
            return "insufficient"
        return "pass" if check(*row["ci95Ms"]) else "inconclusive"

    checks = dict(
        bypassEquivalent=test("C", 8, lambda a, b: a >= -0.3 and b <= 0.3),
        pulseDetected=test("B", 8, lambda a, b: a > 0),
    )
    if checks["pulseDetected"] == "pass":
        a, b = stats["B"]["ci95Ms"]
        checks["unitSlopeCompatible"] = a <= stats["B"]["gpuDeltaMs"] <= b
        if "D" in stats and stats["D"]["n"] >= 4 and len(stats["D"]["orders"]) == 2:
            error = stats["D"]["estimateMs"] - 2 * stats["B"]["estimateMs"]
            checks["doubleResidualMs"] = error
            checks["doubleWithinTolerance"] = abs(error) <= 0.5
    if key is None:
        raise ValueError("missing reports")
    return dict(
        session=key[0],
        khz=khz,
        rejected=bad,
        contrasts=stats,
        checks=checks,
        screens=[screen(run, khz) for run in reports],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--khz", type=int, default=902000)
    args = parser.parse_args()
    print(json.dumps(summary([json.loads(p.read_text()) for p in args.reports], args.khz), indent=2))
