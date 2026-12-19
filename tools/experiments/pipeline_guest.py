"""Read-only in-guest sampler. The host supplies the SHMStats decoder."""

import json
from pathlib import Path
import sys
import time


def process(proc):
    stat = (proc / "stat").read_text().rsplit(") ", 1)[1].split()
    return dict(start=int(stat[19]), minor=int(stat[7]), major=int(stat[9]))


def boot():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def jit_memory(proc):
    return [
        line.split()[0]
        for line in (proc / "maps").read_text().splitlines()
        if line.endswith("[anon:FEXMemJIT]") and "x" in line.split()[1]
    ]


def monitor(pid, duration, hz, decoder, calibrate):
    proc = Path("/proc") / str(pid)
    shm = Path(f"/dev/shm/fex-{pid}-stats")
    if not shm.exists():
        for line in (proc / "maps").read_text().splitlines():
            if line.endswith("/guest-runtime/shm/" + shm.name):
                shm = Path(line.split(None, 5)[5])
                break
    fields = (
        b"MESA_GPU_TRACES=",
        b"TU_GPU_TRACEPOINT=",
        b"VKD3D_QUEUE_PROFILE_ABSOLUTE=",
        b"TU_DEBUG=",
        b"SteamAppId=",
        b"DD_ZRAM=",
    )
    env = dict(
        s.decode(errors="replace").split("=", 1)
        for s in (proc / "environ").read_bytes().split(b"\0")
        if s.startswith(fields)
    )
    readings = []
    clocks = {}
    if "print_csv" in env.get("MESA_GPU_TRACES", "").split(","):
        clocks["pre"] = calibrate()
    jit = jit_memory(proc)
    begin = boot()
    fex = {}
    for index in range(duration * 2 + 1):
        target = begin + index * 500_000_000
        if target > boot():
            time.sleep(max(0, (target - boot()) / 1e9))
        row = dict(ts=boot(), **process(proc))
        if index == 0 or index == duration * 2:
            try:
                with shm.open("rb") as fp:
                    data = fp.read(4 << 20)
                if index == 0:
                    first = data
                elif not fex:
                    fex = decoder(first, data, hz or 1)
                    if not hz:
                        for key in ("cntfrq", "aggregateJitMs", "maxThreadJitMs"):
                            del fex[key]
            except (OSError, ValueError) as error:
                fex = dict(unavailable=str(error))
        row["end"] = boot()
        readings.append(row)
    if len({r["start"] for r in readings}) != 1:
        raise ValueError("process restarted")
    if clocks:
        clocks["post"] = calibrate()
    return dict(
        pid=pid,
        env=env,
        moduleIds=globals()["mapped_ids"](proc),
        jitRanges=sorted(set(jit).intersection(jit_memory(proc))),
        samples=readings,
        fex=fex,
        clocks=clocks,
    )


if __name__ == "__main__":
    print(json.dumps(monitor(*map(int, sys.argv[1:]), globals()["delta"], globals()["capture"])))
