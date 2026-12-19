"""Keep submissions fully enclosed by two GPU frequency events on the boot clock."""

import subprocess
from bisect import bisect_right
from collections import defaultdict
from statistics import median

import pipeline_profile

SQL = """
SELECT ts, lead(ts) OVER (PARTITION BY track_id ORDER BY ts) AS stop,
       cast(value AS INT) AS khz, track_id
FROM counter c JOIN counter_track t ON c.track_id=t.id
WHERE t.name='gpufreq' ORDER BY ts
"""


def record(adb, folder, seconds):
    config = f"""
buffers {{ size_kb: 4096 fill_policy: RING_BUFFER }}
duration_ms: {seconds * 1000}
data_sources {{ config {{ name: "linux.ftrace" ftrace_config {{ ftrace_events: "power/gpu_frequency" }} }} }}
"""
    path = folder / "android.pftrace"
    with path.open("xb") as trace, (folder / "perfetto.log").open("xb") as log:
        subprocess.run(
            [*adb, "shell", "-T", "perfetto", "--txt", "-c", "-", "-o", "-"],
            input=config.encode(),
            stdout=trace,
            stderr=log,
            timeout=seconds + 30,
            check=True,
        )
    return path


def by_clock(spec, runs, rows):
    spans = []
    tracks = set()
    for row in rows:
        tracks.add(row["track_id"])
        if row["stop"].isdigit():
            spans.append((int(row["ts"]), int(row["stop"]), int(row["khz"])))
    if len(tracks) > 1:
        raise ValueError("ambiguous GPU clock tracks")
    starts = [s[0] for s in spans]
    groups = []
    for run in runs:
        buckets = defaultdict(list)
        for line in run["out"].splitlines()[2 + spec["warmup"] : -1]:
            _, _, a, b, ns = line.split()
            i = bisect_right(starts, int(a) - 1000) - 1
            if i >= 0:
                _, stop, khz = spans[i]
                if int(b) + 1000 <= stop and khz > 0:
                    buckets[khz].append(int(ns))
        groups.append(buckets)
    common = set.intersection(*(set(b) for b in groups))
    comparisons = {}
    for i, case in enumerate(spec["cases"][1:], 1):
        pair = (groups[0], groups[i], groups[-1], groups[-1 - i])
        usable = set.intersection(*({k for k, v in bucket.items() if len(v) >= 20} for bucket in pair))
        comparisons[case["name"]] = {
            str(k): [
                round(100 * (median(trial[k]) / median(base[k]) - 1), 3)
                for base, trial in (pair[:2], pair[2:])
            ]
            for k in sorted(usable)
        }
    return {
        "sharedKHz": sorted(common),
        "minSamplesPerRun": 20,
        "medianDeltaPctForwardReverse": comparisons,
        "runs": [{str(k): {"n": len(v), "medianNs": median(v)} for k, v in b.items()} for b in groups],
    }


def report(tp, trace, spec, runs):
    return by_clock(spec, runs, pipeline_profile.query(tp, trace, SQL))
