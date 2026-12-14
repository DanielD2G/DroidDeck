"""Compare paired Vulkan command-buffer durations for the dependency chain."""

import argparse
import csv
import io
import json
from pathlib import Path
import statistics
import subprocess


def output(path):
    data = json.loads(path.read_text())
    if (
        not data["ok"]
        or data["timedOut"]
        or data["exitCode"] != 0
        or data["stdout"].get("truncated")
    ):
        raise ValueError("failed or truncated probe")
    return data["stdout"]["text"]


def frequency_ranges(rows, khz):
    ranges = []
    previous = None
    for row in rows:
        start = int(row["start"])
        if previous is not None and start != previous:
            raise ValueError("discontinuous clock track")
        end = int(row["end"])
        if start > end:
            raise ValueError("invalid clock interval")
        if int(row["khz"]) == khz:
            if ranges and ranges[-1][1] == start:
                start = ranges.pop()[0]
            ranges.append((start, end))
        previous = end
    return ranges


def frequencies(tool, trace, khz):
    sql = """
        WITH samples AS (
            SELECT c.ts AS start,
                   lead(c.ts) OVER (PARTITION BY c.track_id ORDER BY c.ts) AS end,
                   CAST(c.value AS int) AS khz
            FROM counter c JOIN counter_track t ON t.id = c.track_id
            WHERE t.name = 'gpufreq'
        )
        SELECT start, end, khz FROM samples WHERE end IS NOT NULL ORDER BY start
    """
    data = subprocess.run(
        [tool, "query", "--no-agent", trace, sql],
        capture_output=True,
        text=True,
        check=True,
    )
    return frequency_ranges(csv.DictReader(io.StringIO(data.stdout)), khz)


def summarize(body, ranges=None):
    lines = body.splitlines()
    if (
        len(lines) != 642
        or not lines[0].endswith("vendor=5143 id=44050a31")
        or lines[-1] != "checked=2376192 errors=0"
    ):
        raise ValueError("unexpected device, sample count or verification result")
    report = []
    last = 0
    for pos, size in enumerate([1, 32, 512, 4096]):
        before, after = [], []
        pair = [0, 0]
        for index in range(160):
            groups, turn, scoped, start, end, duration = map(
                int, lines[pos * 160 + index + 1].split()
            )
            if (groups, turn, scoped) != (size, index, (index ^ (index >> 1)) & 1):
                raise ValueError("invalid order")
            if start < last or not 0 < duration <= (end - start) * 1.01:
                raise ValueError("invalid timestamps")
            last = end
            if index == 32:
                first = start
            if index < 32:
                continue
            pair[scoped] = duration
            if index % 2 == 0:
                pair_start = start
            elif ranges is None or any(a <= pair_start and end <= b for a, b in ranges):
                before.append(pair[0])
                after.append(pair[1])
        diffs = [(a - b) / 255 for a, b in zip(before, after, strict=True)]
        report.append(
            dict(
                groups=size,
                start=first,
                end=last,
                global_us=statistics.median(before) / 1000 if diffs else None,
                buffer_us=statistics.median(after) / 1000 if diffs else None,
                saved_ns=statistics.median(diffs) if diffs else None,
                wins=sum(v > 0 for v in diffs),
                pairs=len(diffs),
            )
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--khz", type=int)
    parser.add_argument("--processor", default="trace_processor_shell")
    args = parser.parse_args()
    for path in args.files:
        ranges = None
        if args.khz is not None:
            ranges = frequencies(args.processor, path.with_suffix(".pftrace"), args.khz)
        print(json.dumps(summarize(output(path), ranges)))
