"""Pair Turnip compute regions across two captures and an IR3 build report."""

import argparse
from collections import Counter
import json
from pathlib import Path


def regions(profile):
    frames = profile["frames"]
    if frames <= 0:
        raise ValueError("empty capture")
    result = {}
    for row in profile["workloads"]["computeShaders"]:
        key = row["event"], row["id"]
        if key in result or row["calls"] <= 0 or row["ns"] < 0:
            raise ValueError(f"invalid compute region {key}")
        result[key] = row["ns"], row["calls"]
    return result


def compare(control, trial, records):
    a, b = regions(control), regions(trial)
    changes = [x for x in records["changes"] if x["before"] != x["after"]]
    old_counts = Counter(x["before"] for x in changes)
    new_counts = Counter(x["after"] for x in changes)
    remap = {x["before"]: x["after"] for x in changes}
    totals = {k: [0, 0] for k in ("changed", "unchanged", "unpaired")}
    pairs = []
    for (kind, code), (ns, calls) in a.items():
        new = remap.get(code, code)
        # A code hash shared by changed and retained modules is ambiguous.
        ambiguous = (
            old_counts[code] > 1
            or new_counts[new] > 1
            or (code != new and ((kind, code) in b or (kind, new) in a))
            or (code == new and new_counts[new])
        )
        if ambiguous or (kind, new) not in b:
            totals["unpaired"][0] += ns
            continue
        other_ns, other_calls = b.pop((kind, new))
        group = "changed" if new != code else "unchanged"
        totals[group][0] += ns
        totals[group][1] += other_ns
        pairs.append(
            dict(
                event=kind,
                before=code,
                after=new,
                group=group,
                beforeCalls=calls,
                afterCalls=other_calls,
                beforeMsPerFrame=ns / control["frames"] / 1e6,
                afterMsPerFrame=other_ns / trial["frames"] / 1e6,
                beforeUsPerCall=ns / calls / 1e3,
                afterUsPerCall=other_ns / other_calls / 1e3,
            )
        )
    totals["unpaired"][1] = sum(ns for ns, _ in b.values())
    return {
        "frames": [control["frames"], trial["frames"]],
        "msPerFrame": {
            group: [left / control["frames"] / 1e6, right / trial["frames"] / 1e6]
            for group, (left, right) in totals.items()
        },
        "pairs": sorted(pairs, key=lambda p: -p["beforeMsPerFrame"]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("control", "trial", "records"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            compare(
                *(
                    json.loads(p.read_text())
                    for p in (args.control, args.trial, args.records)
                )
            ),
            indent=2,
        )
    )
