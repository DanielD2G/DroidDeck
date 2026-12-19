"""Sample the Turnip KGSL device clock and Linux clocks in the Steam guest."""

import ctypes
import fcntl
import json
import os
import struct
import time


def sample(fd):
    domains = (ctypes.c_uint32 * 2)(0, 1)
    stamps = (ctypes.c_uint64 * 2)()
    req = bytearray(struct.pack("<QQQII", ctypes.addressof(domains), ctypes.addressof(stamps), 0, 2, 0))
    start = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    fcntl.ioctl(fd, 0xC0200960, req)
    end = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    deviation = struct.unpack_from("<Q", req, 16)[0]
    ticks, mono = stamps
    if not ticks or not mono or end < start or deviation > end - start:
        raise ValueError("invalid calibrated timestamps")
    # Match fd_ticks_to_ns in freedreno_common.h, including integer truncation.
    gpu = ticks * 1_000_000_000 // 19_200_000
    return dict(startNs=start, endNs=end, ticks=ticks, gpuNs=gpu, monotonicNs=mono,
                deviationNs=deviation, gpuToBootNs=(start + end) // 2 - gpu,
                uncertaintyNs=(end - start + 1) // 2 + 53)


def capture():
    fd = os.open("/dev/kgsl-3d0", os.O_RDWR | os.O_CLOEXEC)
    try:
        return [sample(fd) for _ in range(12)]
    finally:
        os.close(fd)


if __name__ == "__main__":
    if os.uname().machine != "aarch64" or struct.calcsize("P") != 8:
        raise SystemExit("requires Linux ARM64")
    try:
        print(json.dumps(capture()))
    except (OSError, ValueError) as error:
        raise SystemExit(f"KGSL calibration unavailable ({error})") from error
