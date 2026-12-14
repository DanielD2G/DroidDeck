"""Match complete display intervals and GPU pulse submissions within fixed blocks."""

import argparse
from collections import Counter
from itertools import accumulate
import json
import math
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pacing_compare
import pipeline_profile
from gpu_replay import clocks

MS = 1_000_000


def read_queue(lines, pid):
    head = next(lines).strip().split(",")
    if head[:2] != ["start", str(pid)]:
        raise ValueError("wrong game process")
    rows = []
    for line in lines:
        if not line.endswith("\n"):
            raise ValueError("truncated queue")
        kind, seq, ts, size, cost = line.strip().split(",")
        rows.append((int(ts), kind, int(seq), int(size), int(cost)))
    return rows


def clock_mix(events, start, end):
    times = Counter()
    if len({r["track_id"] for r in events}) > 1:
        raise ValueError("multiple GPU clocks")
    for r in events:
        if not r["stop"].isdigit():
            continue
        length = min(int(r["stop"]), end) - max(start, int(r["ts"]))
        if length > 0:
            times[int(r["khz"])] += length
    return {k: 100 * v / (end - start) for k, v in times.items()}


def blocks(schedule, queue, pacing, events, samples):
    events = list(events)
    identity, last, intervals = pacing_compare.read_run(pacing)
    edges = list(accumulate(intervals, initial=last - sum(intervals)))
    result = []
    previous = 0
    for row in schedule["blocks"]:
        start, stop = row["start"], row["end"]
        begin = start["boot"] + 1500 * MS
        end = stop["boot"] - 500 * MS
        a, b = start["mono"] + 1500 * MS, stop["mono"] - 500 * MS
        if a >= b or start["mono"] < previous or abs((b - a) - (end - begin)) > MS:
            raise ValueError("discontinuous clocks")
        previous = stop["mono"]
        if a < edges[0] or b > edges[-1]:
            raise ValueError("incomplete display capture")
        screen = [x / MS for t, x in zip(edges, intervals) if t >= a and t + x <= b]
        active = [r for r in queue if begin <= r[0] <= end]
        if len(screen) < 16 or abs(len(active) - len(screen)) > 5:
            raise ValueError("unmatched frames")
        bypass = row["name"] == "C"
        if bypass != (row["units"] == 2**32 - 2):
            raise ValueError("incorrect bypass")
        if any(
            r[1] != ("bypass" if bypass else "gpu")
            or r[3] != row["units"]
            or (r[4] != 0 if bypass else r[4] <= 0)
            for r in active
        ) or any(y[2] != x[2] + 1 or y[0] <= x[0] for x, y in zip(active, active[1:])):
            raise ValueError("invalid pulse series")
        if (row["name"] in ("A", "X")) != (row["units"] == 0):
            raise ValueError("unexpected control")
        costs = [r[4] / MS for r in active]
        vm = [r for r in samples if begin <= r["ts"] <= r["end"] <= end]
        counters = {
            key: vm[-1][key] - vm[0][key]
            for key in ("pgmajfault", "pswpin", "pswpout", "workingset_refault_file")
            if len(vm) > 1 and all(key in r for r in vm)
        }
        mean = statistics.mean(screen)
        result.append(
            dict(
                name=row["name"],
                beginBootNs=begin,
                endBootNs=end,
                units=row["units"],
                passMs=row["passMedianNs"] / MS if row.get("passSamples", 0) >= 16 else None,
                frames=len(screen),
                pulses=len(costs),
                frameMs=mean,
                fps=1000 / mean,
                p95Ms=sorted(screen)[math.ceil(0.95 * len(screen)) - 1],
                late50=sum(x > 50 for x in screen),
                over50PlusHalfRefresh=sum(x * MS > 50 * MS + 0.5 * identity["periodNs"] for x in screen),
                pulseMs=statistics.mean(costs),
                pulseMedianMs=statistics.median(costs),
                clocksPct=clock_mix(events, begin, end),
                vmstat=counters,
                vmSeconds=(vm[-1]["ts"] - vm[0]["ts"]) / 1e9 if vm else 0,
            )
        )
    return identity, result


def compare(rows):
    order = "".join(row["name"] for row in rows)
    if order not in ("AAAA", "ABBA", "BAAB", "CAAC", "ACCA", "ADDA", "DAAD", "AXXA", "XAAX"):
        raise ValueError("need balanced quartets")

    def diff(key):
        a, b, c, d = [row[key] for row in rows]
        if order[0] != "A":
            a, b, c, d = b, a, d, c
        return [(b - a), (c - d)]

    frame, pulse = diff("frameMs"), diff("pulseMs")
    return dict(
        order=order,
        deltaMs=statistics.mean(frame),
        passDeltaMs=statistics.mean(diff("passMs")) if all(r.get("passMs") for r in rows) else None,
        pulseDeltaMs=statistics.mean(pulse),
        pairsMs=frame,
        repeatSpreadMs=max(abs(rows[i]["frameMs"] - rows[3 - i]["frameMs"]) for i in (0, 1)),
        rangeMs=max(r["frameMs"] for r in rows) - min(r["frameMs"] for r in rows),
    )


def report(folder, tp):
    def load(name):
        return json.loads((folder / (name + ".json")).read_text())

    before, after = [load("state-" + tag) for tag in ("before", "after")]
    if (
        before["phase"] != "READY"
        or after["phase"] != "READY"
        or any(before[k] != after[k] for k in ("id", "output"))
        or before["focus"]["focusedApp"] != after["focus"]["focusedApp"]
    ):
        raise ValueError("game changed")
    tags = [str(i) for i in (4, 8, 12) if (folder / f"thermal-{i}.json").exists()]
    thermal = [load("thermal-" + tag) for tag in ("before", *tags, "after")]
    if any(t["status"] != 0 for t in thermal):
        raise ValueError("thermal alert")
    schedule = load("schedule")
    with (folder / "queue.csv").open() as f:
        queue = read_queue(f, schedule["pid"])
    events = pipeline_profile.query(tp, folder / "android.pftrace", clocks.SQL)
    identity, rows = blocks(schedule, queue, load("pacing"), events, load("device"))
    if any(t["deviceSerial"] != identity["device"] for t in thermal):
        raise ValueError("different devices")
    if not rows or len(rows) % 4:
        raise ValueError("incomplete quartets")
    return dict(
        session=before["id"],
        pid=schedule["pid"],
        app=before["focus"]["focusedApp"],
        output=before["output"],
        surface=identity,
        thermal=thermal,
        blocks=rows,
        comparisons=[compare(rows[i : i + 4]) for i in range(0, len(rows), 4)],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--tp", required=True)
    args = parser.parse_args()
    print(json.dumps(report(args.folder, args.tp), indent=2))
