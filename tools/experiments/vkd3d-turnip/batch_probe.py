"""Control a Turnip VKD3D experiment and summarize a stopped capture."""

import argparse
from collections import Counter
import itertools
import json
from pathlib import Path
import statistics
import struct


HEADER = struct.Struct("<5I12x")
BATCH = struct.Struct("<8Q")
COUNT = 16384
SIZE = HEADER.size + BATCH.size * COUNT


def create(path):
    with path.open("xb") as file:
        file.write(HEADER.pack(2, 0, 16, 0, 0))
        file.truncate(SIZE)


def header(file):
    if file.seek(0, 2) != SIZE:
        raise ValueError("unexpected VKD3D probe size")
    file.seek(0)
    mode, count, threshold, ready, rates = HEADER.unpack(file.read(HEADER.size))
    return dict(
        mode=mode, count=count, threshold=threshold, ready=bool(ready), rateBinds=rates
    )


def select(path, mode, threshold):
    if mode not in range(1, 12) or not 0 < threshold < 2**32:
        raise ValueError("invalid mode or cost threshold")
    with path.open("r+b", buffering=0) as file:
        if not header(file)["ready"]:
            raise ValueError("probe is not mapped")
        file.seek(8)
        file.write(struct.pack("<I", threshold))
        file.seek(0)
        file.write(struct.pack("<I", mode))


def summarize(path):
    with path.open("rb") as file:
        result = header(file)
        count = result["count"]
        rows = list(BATCH.iter_unpack(file.read()))
    begin = max(0, count - COUNT)
    ordered = (rows[i % COUNT] for i in range(begin, count))
    runs = []
    for mode, block in itertools.groupby(ordered, key=lambda row: row[5]):
        samples = list(block)
        if not all(row[0] and row[4] in (1, 2, 3) for row in samples):
            raise ValueError("incomplete batch, stop the game before reading the ring")
        waits = sorted(row[1] / 1e6 for row in samples)
        runs.append(
            dict(
                mode=mode,
                batches=len(samples),
                depth=dict(Counter(row[4] for row in samples)),
                waitMeanMs=statistics.mean(waits),
                waitP95Ms=waits[(95 * len(waits) - 1) // 100],
            )
        )
    return dict(result, overwritten=begin, runs=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("create")
    sub.add_parser("status")
    sub.add_parser("report")
    change = sub.add_parser("select")
    change.add_argument("mode", type=int)
    change.add_argument("--threshold", type=int, default=16)
    args = parser.parse_args()
    if args.action == "report":
        print(json.dumps(summarize(args.path), indent=2))
        return
    if args.action == "create":
        create(args.path)
    if args.action == "select":
        select(args.path, args.mode, args.threshold)
    with args.path.open("rb") as file:
        print(json.dumps(header(file)))


if __name__ == "__main__":
    main()
