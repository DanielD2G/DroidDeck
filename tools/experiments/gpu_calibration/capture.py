"""Collect one fixed-camera calibration with an already running local game."""

import argparse
import base64
import hashlib
import zlib
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gpu_replay.clocks import record
from pipeline_run import Device
from pipeline_capture import device_samples


HERE = Path(__file__).resolve().parent

SLICE = """
import base64, hashlib, json, sys, zlib
from pathlib import Path
path,offset,limit = sys.argv[1:]
with Path(path).open("rb") as stream:
    data = stream.read(int(limit) or -1)
if not int(limit):
    data = data[:data.rindex(b"\\n")+1]
part = data[int(offset):int(offset)+65536]
print(json.dumps([len(data),hashlib.sha256(data).hexdigest(),base64.b64encode(zlib.compress(part)).decode()]))
"""


def export_queue(device, root, folder, schedule):
    name = schedule["file"]
    if (
        Path(name).name != name
        or not name.startswith(f"queue-{schedule['pid']}-")
        or not name.endswith(".csv")
    ):
        raise ValueError("unexpected log name")
    path = str(Path(root) / name)
    buf = bytearray()
    total, digest = 0, None
    while not total or len(buf) < total:
        n, h, part = device.native(SLICE, path, str(len(buf)), str(total))
        if not 0 < n <= 32 * 1024 * 1024 or (total and (total, digest) != (n, h)):
            raise ValueError("queue snapshot changed")
        total, digest = n, h
        block = zlib.decompress(base64.b64decode(part, validate=True))
        if not block:
            raise ValueError("short queue snapshot")
        buf.extend(block)
    if len(buf) != total or hashlib.sha256(buf).hexdigest() != digest:
        raise ValueError("queue digest mismatch")
    with (folder / "queue.csv").open("xb") as log:
        log.write(buf)


SCREEN_ORDER = "AXXAABBAXAAX"


def check_thermal(reading, initial=False):
    temp = reading.get("batteryC")
    if reading["status"] != 0 or temp is None or temp >= 45 or (initial and temp > 41.5):
        raise ValueError(f"outside calibration window: {temp} C, status {reading['status']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--app", type=int, required=True)
    parser.add_argument("--root", required=True)
    parser.add_argument("--order", default="AAAAABBABAAB")
    parser.add_argument("--seconds", type=int, default=10)
    parser.add_argument("--units", type=int, required=True, help="0 to estimate pulse size")
    args = parser.parse_args()
    if not (
        1 <= len(args.order) <= 16
        and len(args.order) % 4 == 0
        and (
            (args.order == SCREEN_ORDER and args.units > 0)
            or all(
                args.order[i : i + 4] in ("AAAA", "ABBA", "BAAB", "CAAC", "ACCA", "ADDA", "DAAD")
                for i in range(0, len(args.order), 4)
            )
        )
        and ("D" not in args.order or args.units <= 384)
        and 3 <= args.seconds <= 15
        and 0 <= args.units <= 768
    ):
        parser.error("invalid schedule")
    device = Device(args.serial)
    adb = ["adb", "-s", args.serial]

    def save(name, obj):
        (args.out / (name + ".json")).write_text(json.dumps(obj, indent=2))
        return obj

    def inspect(tag):
        session = save("state-" + tag, device("state")["session"])
        if session["phase"] != "READY" or session["focus"]["focusedApp"] != args.app:
            raise ValueError("game out of focus")
        check_thermal(save("thermal-" + tag, device("thermal")), initial=tag == "before")
        return session["id"]

    def blocks():
        code = "import os; os.chdir(" + repr(args.root) + ")\n" + (HERE / "blocks.py").read_text()
        result = None
        for i in range(0, len(args.order) if args.units else 4, 4):
            if i and inspect(str(i)) != initial:
                raise ValueError("session changed")
            part = device.native(
                code,
                str(args.pid),
                args.order[i : i + 4],
                str(args.units),
                str(args.seconds),
                str(int(args.order == SCREEN_ORDER)),
                str(int(i == 0)),
                timeout=4 * args.seconds + 25,
            )
            if result is None:
                result = part
            else:
                if part["file"] != result["file"]:
                    raise ValueError("presenting device changed")
                result["blocks"].extend(part["blocks"])
            save("schedule", result)
        return result

    duration = len(args.order) * args.seconds + 11 + 4 * (len(args.order) // 4 - 1)
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    initial = inspect("before")
    if not args.units:
        print(blocks())
        return

    def pacing():
        return save(
            "pacing", device("pacing", "--seconds", str(duration), "--target-fps", "30", "--present-series")
        )

    def samples():
        return save("device", device_samples(args.serial, duration))

    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = [
            pool.submit(record, adb, args.out, duration + 1),
            pool.submit(pacing),
            pool.submit(samples),
            pool.submit(blocks),
        ]
        for task in tasks:
            task.result()
    if inspect("after") != initial:
        raise ValueError("session changed")
    export_queue(device, args.root, args.out, tasks[-1].result())
    print(args.out)


if __name__ == "__main__":
    main()
