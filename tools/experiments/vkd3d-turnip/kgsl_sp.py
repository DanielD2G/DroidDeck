"""Sample global Adreno 8xx SP counters via the public KGSL profiling interface."""

import argparse
import ctypes
from contextlib import ExitStack
import fcntl
import json
import os
import struct
import time

SP = 10
COUNTERS = {
    1: "busy", 2: "aluWorking", 4: "stallTP", 5: "stallUCHE", 6: "stallRB",
    7: "nonExecution", 19: "waveNop", 20: "waveWait", 21: "waveFetch",
    24: "waveLongSync", 25: "waveShortSync", 56: "csInstructions",
    89: "waveAlu", 90: "waveEfu", 91: "waveInt",
}


def call(fd, nr, fmt, *args):
    buf = bytearray(struct.pack("<" + fmt, *args))
    direction = 1 if nr == 0x39 else 3
    fcntl.ioctl(fd, (direction << 30) | (len(buf) << 16) | (9 << 8) | nr, buf)
    return struct.unpack("<" + fmt, buf)


def snapshot(fd, counters):
    records = (ctypes.c_uint64 * (2 * len(counters)))()
    for i, index in enumerate(counters):
        records[i * 2] = SP | (index << 32)
    call(fd, 0x3B, "QI12x", ctypes.addressof(records), len(counters))
    return [records[i * 2 + 1] for i in range(len(counters))]


def sample(fd, seconds):
    maximum = call(fd, 0x3A, "I4xQII8x", SP, 0, 0, 0)[-1]
    if not maximum:
        raise ValueError("SP counters unavailable")
    with ExitStack() as release:
        counters = []
        for index in list(COUNTERS)[:min(maximum, 2 if seconds == 0 else len(COUNTERS))]:
            _, _, lo, hi = call(fd, 0x38, "IIII4x", SP, index, 0, 0)
            release.callback(call, fd, 0x39, "II8x", SP, index)
            if not lo or not hi:
                raise ValueError("SP counter unavailable")
            counters.append(index)
        start = time.monotonic_ns()
        first = snapshot(fd, counters)
        if not seconds:
            return dict(capacity=maximum, readable=len(first))
        time.sleep(seconds)
        last = snapshot(fd, counters)
        elapsed = time.monotonic_ns() - start
        if last[0] == first[0] or any(b < a for a, b in zip(first, last)):
            raise ValueError("empty or reset SP counters")
        return dict(elapsedNs=elapsed, capacity=maximum, globalSP={
            COUNTERS[c]: b - a for c, a, b in zip(counters, first, last)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, choices=range(0, 61), default=0)
    args = parser.parse_args()
    if os.uname().machine != "aarch64" or struct.calcsize("P") != 8:
        parser.error("requires Linux ARM64")
    try:
        with open("/dev/kgsl-3d0", "r+b", buffering=0) as device:
            result = sample(device.fileno(), args.seconds)
    except (OSError, ValueError) as error:
        parser.exit(1, f"KGSL profiling unavailable ({error})\n")
    print(json.dumps(result))
