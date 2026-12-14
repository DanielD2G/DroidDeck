"""Run inside a private guest directory for one VKD3D device."""

import json
import os
import statistics
import struct
import sys
import time
from pathlib import Path


BYPASS = 2**32 - 2


def stamp():
    return {"mono": time.monotonic_ns(), "boot": time.clock_gettime_ns(time.CLOCK_BOOTTIME)}


def select(fd, mode):
    if (mode != BYPASS and not 0 <= mode <= 768) or os.pwrite(fd, struct.pack("<I", mode), 0) != 4:
        raise ValueError("invalid pulse size")
    return stamp()


def observations(path, start, mode):
    rows = []
    with path.open() as stream:
        for line in stream:
            if not line.endswith("\n"):
                break
            if line.startswith("start,"):
                continue
            if not line.startswith(("gpu,", "skip,", "bypass,")):
                raise ValueError("probe failed")
            label, seq, boot, size, cost = line.rstrip().split(",")
            if int(boot) < start:
                continue
            if label != ("bypass" if mode == BYPASS else "gpu") or int(size) != mode:
                raise ValueError("pulse not acknowledged")
            rows.append([int(seq), int(boot), int(cost)])
    if len(rows) < 16:
        raise ValueError(f"only {len(rows)} pulses")
    return rows


def trial(fd, path, mode, seconds):
    start = select(fd, mode)
    time.sleep(seconds)
    end = stamp()
    rows = observations(path, start["boot"] + 400000000, mode)
    return dict(
        start=start, end=end, units=mode, count=len(rows), medianNs=statistics.median(row[2] for row in rows)
    )


def measured_pass(path, start, stop, expected):
    costs = []
    with path.open() as stream:
        for line in stream:
            if not line.endswith("\n"):
                break
            ts, enabled, cost = map(int, line.split(","))
            if start <= ts <= stop:
                if enabled != expected or cost <= 0:
                    raise ValueError("unacknowledged candidate")
                costs.append(cost)
    if len(costs) < 16:
        raise ValueError("missing pass evidence")
    return dict(passSamples=len(costs), passMedianNs=statistics.median(costs))


def main(pid, order, mode, seconds, candidate=False, lead=True):
    if (
        not pid.isdecimal()
        or not 1 <= len(order) <= 16
        or set(order) - set("ABCDX")
        or not 3 <= seconds <= 15
    ):
        raise ValueError("invalid schedule")
    paths = list(Path.cwd().glob(f"queue-{pid}-*.csv"))
    if not paths:
        raise ValueError("no VKD3D device")
    active = []
    for path in paths:
        rows = path.read_text().splitlines()
        if (
            rows
            and rows[-1].startswith(("gpu,", "bypass,"))
            and len(rows[-1].split(",")) == 5
            and 0 <= stamp()["boot"] - int(rows[-1].split(",")[2]) < 1500000000
        ):
            active.append(path)
    (path,) = active
    fd = os.open("control", os.O_RDWR | os.O_NOFOLLOW)
    switch = None
    blocks = []
    try:
        if mode == 0:
            size = 64
            for _ in range(4):
                row = trial(fd, path, size, 2.0)
                blocks.append(row)
                cost = row["medianNs"]
                if 930000 <= cost <= 1070000:
                    break
                size = max(1, min(768, round(size * 1000000 / max(1, cost))))
        else:
            if candidate:
                switch = os.open("candidate", os.O_RDWR | os.O_NOFOLLOW)
                if os.pread(switch, 4, 0) != bytes(4):
                    os.close(switch)
                    switch = None
                    raise ValueError("candidate already active")
            if lead:
                time.sleep(3)
            for name in order:
                if candidate:
                    select(switch, int(name == "X"))
                row = trial(fd, path, {"A": 0, "B": mode, "C": BYPASS, "D": 2 * mode, "X": 0}[name], seconds)
                if candidate:
                    row.update(
                        measured_pass(
                            Path(f"pass-{pid}.csv"),
                            row["start"]["boot"] + 1500000000,
                            row["end"]["boot"] - 500000000,
                            int(name == "X"),
                        )
                    )
                blocks.append(dict(name=name, **row))
    finally:
        if switch is not None:
            select(switch, 0)
            os.close(switch)
        select(fd, 0)
        os.close(fd)
    print(json.dumps({"file": path.name, "pid": pid, "blocks": blocks}))


if __name__ == "__main__":
    main(
        sys.argv[1], sys.argv[2], int(sys.argv[3]), float(sys.argv[4]), sys.argv[5] == "1", sys.argv[6] == "1"
    )
