"""One-shot profiler and command recipes for local DroidDeck sessions."""

import argparse
from datetime import datetime
from contextlib import contextmanager
import time
import json
import os
from pathlib import Path
import subprocess
import sys
import shutil
from uuid import uuid4

import pipeline_capture
import pipeline_counters
import pipeline_profile
import pipeline_validate
import pipeline_symbols

HERE = Path(__file__).resolve().parent
LAB = Path.home() / ".local/share/droiddeck-lab"
COMMANDS = {
    "wait",
    "drawer",
    "settings",
    "input",
    "screenshot",
    "state",
    "focus",
    "thermal",
    "steam",
    "ui",
    "launch",
    "quit",
    "start",
    "stop",
    "displays",
}


@contextmanager
def gpu_source(serial, folder, enabled):
    adb = ["adb", "-s", serial, "shell"]

    def running():
        return subprocess.run(
            [*adb, "pidof", "gpu_counter_producer"], capture_output=True, text=True, timeout=10
        ).stdout.split()

    if not enabled or pipeline_counters.discover(serial) or running():
        yield
        return
    log = folder / "producer.log"
    with log.open("xb") as f:
        proc = subprocess.Popen(
            [*adb, "echo $$; exec gpu_counter_producer -f"], stdout=f, stderr=subprocess.STDOUT
        )
        try:
            deadline = time.monotonic() + 5
            while proc.poll() is None and time.monotonic() < deadline:
                if pipeline_counters.discover(serial):
                    break
                try:
                    proc.wait(timeout=0.15)
                except subprocess.TimeoutExpired:
                    pass
            yield
        finally:
            pid = log.read_bytes().splitlines()[:1]
            if proc.poll() is None and pid and pid[0].isdigit() and pid[0].decode() in running():
                subprocess.run([*adb, "kill", "-TERM", pid[0].decode()], check=True, timeout=10)
            proc.wait(timeout=10)


class Device:
    def __init__(self, serial):
        self.serial = serial

    def __call__(self, *args):
        result = json.loads(
            subprocess.check_output([HERE.parent / "droiddeckctl", "--serial", self.serial, *args])
        )
        if not result["ok"] or result.get("exitCode", 0):
            raise ValueError(f"controller failed for {args[0]}: {result.get('stderr', '')}")
        return result

    def native(self, code, *args, timeout=100):
        result = self("native", "--timeout", str(timeout), "--", "/usr/bin/python3", "-c", code, *args)
        return json.loads(result["stdout"]["text"])


def recipe(path):
    commands = pipeline_profile.read(path)
    if not isinstance(commands, list) or not commands:
        raise ValueError("expected a nonempty list of commands")
    for cmd in commands:
        if (
            not isinstance(cmd, list)
            or not cmd
            or not all(isinstance(v, str) for v in cmd)
            or cmd[0] not in COMMANDS
        ):
            raise ValueError(f"unsupported recipe command {cmd!r}")
    return commands


def batch(device, commands):
    for cmd in commands:
        result = device(*cmd)
        print(json.dumps(result), flush=True)


def options(args, out):
    producer = None
    counters = []
    if not args.control and not args.no_gpu:
        sources = pipeline_counters.discover(args.serial)
        if "gpu.counters" in sources:
            available = sources["gpu.counters"]["counters"]
            counters = args.counter or [
                k
                for k, v in available.items()
                if v["name"]
                in (
                    "Clocks / Second",
                    "GPU % Utilization",
                    "% Shaders Busy",
                    "% Time Shading Fragments",
                    "% Time Shading Vertices",
                    "% Time Compute",
                    "GPU % Bus Busy",
                    "% Texture Fetch Stall",
                    "% Texture L1 Miss",
                    "% Texture L2 Miss",
                    "% Stalled on System Memory",
                    "% Shaders Stalled",
                    "% Shader ALU Capacity Utilized",
                    "% Time ALUs Working",
                    "% Texture Pipes Busy",
                    "% Wave Context Occupancy",
                    "Read Total (Bytes/sec)",
                    "Write Total (Bytes/sec)",
                    "% Global Buffer Read L2 Hit",
                    "% Image Read L2 Hit",
                )
            ]
            if counters:
                producer = "gpu.counters"
        if args.counter and not producer:
            raise ValueError("requested GPU counters unavailable")
    return argparse.Namespace(
        out=out,
        serial=args.serial,
        seconds=args.seconds,
        fps=args.fps,
        cntfrq=args.cntfrq,
        cpu_hz=0 if args.control else args.cpu_hz,
        control=args.control,
        producer=producer,
        counter=counters,
        period_ns=args.period_ns,
        scene_check=args.scene_check,
    )


def report(folder, out, turnip=None, queue=None, clock=None):
    from pipeline_html import render

    if not os.getenv("TRACE_PROCESSOR") and not shutil.which("trace_processor_shell"):
        candidates = list((Path.home() / ".local/share/perfetto/prebuilts").glob("trace_processor_shell-*"))
        if len(candidates) == 1:
            os.environ["TRACE_PROCESSOR"] = str(candidates[0])
    out.mkdir(parents=True, exist_ok=True)
    args = [sys.executable, HERE / "pipeline_profile.py", folder]
    if turnip:
        args.extend(["--turnip", turnip, "--workload", out / "workload.json.gz"])
    if queue:
        if clock is None:
            tp = os.getenv("TRACE_PROCESSOR") or shutil.which("trace_processor_shell")
            guest = pipeline_profile.read(folder / "guest.json")
            if not tp or guest["env"].get("VKD3D_QUEUE_PROFILE_ABSOLUTE") != "1":
                raise ValueError("absolute VKD3D timestamps and TRACE_PROCESSOR required")
            rows = list(
                pipeline_profile.query(
                    tp,
                    folder / "android.pftrace",
                    "select clock_name, ts-clock_value as offset from clock_snapshot where clock_name in ('MONOTONIC','MONOTONIC_RAW')",
                )
            )
            if len({r["clock_name"] for r in rows}) != 2:
                raise ValueError("need --queue-to-boot-ns for this clock domain")
            clock, _ = pipeline_profile.clocks(rows)
        args.extend(["--queue", queue, "--queue-to-boot-ns", str(clock)])
    data = json.loads(subprocess.check_output(args))
    if (folder.parent / "driver.json").is_file():
        data["sessionDriver"] = pipeline_profile.read(folder.parent / "driver.json")
    if (folder.parent / "engine.json").is_file():
        data["temporaryEngine"] = pipeline_profile.read(folder.parent / "engine.json")
    if (folder.parent / "paths.json").is_file() and not turnip:
        data["validation"]["warnings"].append("Sin traza activa de Turnip")
    if (folder.parent / "paths.json").is_file() and not queue:
        data["validation"]["warnings"].append("Sin traza activa de VKD3D")
    with (out / "profile.json").open("x") as f:
        json.dump(data, f, ensure_ascii=False)
    with (out / "index.html").open("x") as f:
        f.write(render(data))
    print(out.resolve() / "index.html")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    actions = p.add_subparsers(dest="action", required=True)
    offline = actions.add_parser("report", help="reanalyze a sealed capture without ADB")
    offline.add_argument("folder", type=Path)
    offline.add_argument("--out", type=Path, required=True)
    offline.add_argument("--turnip", type=Path)
    offline.add_argument("--queue", type=Path)
    offline.add_argument("--queue-to-boot-ns", type=int)
    commands = actions.add_parser("batch", help="execute a local JSON recipe")
    commands.add_argument("recipe", type=Path)
    launch = actions.add_parser("run", help="launch a Steam game from idle and capture")
    launch.add_argument("app", type=int)
    launch.add_argument("--deep", action="store_true")
    launch.add_argument("--close", action="store_true")
    launch.add_argument("--driver", help="guest ICD manifest for this session only, requires --close")
    attach = actions.add_parser("capture", help="attach to an already focused game")
    vulkan = actions.add_parser("vulkan", help="headless GPU replay of a local GFXReconstruct trace")
    vulkan.add_argument("trace", type=Path)
    vulkan.add_argument(
        "--player", type=Path, required=True, help="trusted ARM64 Linux gfxrecon-replay executable"
    )
    vulkan.add_argument("--driver", required=True, help="ICD manifest in the guest")
    vulkan.add_argument("--repeat", type=int, choices=range(1, 6), default=1)
    vertex = actions.add_parser("vertex", help="repeat a private indexed geometry capture with Steam closed")
    vertex.add_argument("folder", type=Path, help="trusted player and packed capture directory")
    vertex.add_argument("--driver", required=True, help="guest control ICD manifest")
    vertex.add_argument("--cases", type=Path, required=True, help="trusted experiment matrix")
    vertex.add_argument("--out", type=Path, required=True)
    vertex.add_argument("--repeat", type=int, default=256)
    vertex.add_argument("--loops", type=int, default=1, help="synthetic repetitions inside one pass")
    vertex.add_argument("--mrt", action="store_true", help="five color targets and seeded depth")
    vertex.add_argument("--clock-seconds", type=int, default=0, help="optional Perfetto duration, 1-600 s")
    vertex.add_argument("--tp", default=os.getenv("TRACE_PROCESSOR", shutil.which("trace_processor_shell")))
    for parser in (commands, attach, launch, vulkan, vertex):
        parser.add_argument(
            "--serial", default=os.getenv("ANDROID_SERIAL"), required=not os.getenv("ANDROID_SERIAL")
        )
        parser.add_argument("--package", default=os.getenv("DROIDDECK_PACKAGE", "com.droiddeck.launcher"))
    for parser in (attach, launch):
        parser.add_argument("--recipe", type=Path)
        parser.add_argument("--out", type=Path)
        parser.add_argument("--seconds", type=int, choices=range(3, 31), default=8)
        parser.add_argument("--fps", type=int, default=30)
        parser.add_argument("--cpu-hz", type=int, default=0)
        parser.add_argument("--cntfrq", type=int, default=0)
        parser.add_argument("--control", action="store_true")
        parser.add_argument(
            "--adreno",
            action="store_true",
            help="temporarily start the official GPU counter producer if needed",
        )
        parser.add_argument("--no-gpu", action="store_true")
        parser.add_argument("--counter", type=int, action="append")
        parser.add_argument("--period-ns", type=int, default=5_000_000)
        parser.add_argument("--capture-only", action="store_true")
        parser.add_argument(
            "--scene-check", action="store_true", help="save before and after screenshots for validation"
        )
    launch.add_argument(
        "--real-frames", action="store_true", help="temporarily turn off DroidDeck frame generation"
    )
    check = actions.add_parser("validate", help="check comparability of stationary captures")
    check.add_argument("folders", type=Path, nargs="+")
    check.add_argument("--max-temperature", type=float, default=1.0)
    check.add_argument("--max-distance", type=float, default=0.065)
    symbols = actions.add_parser("symbols", help="index an AArch64 ELF by build ID")
    symbols.add_argument("binaries", type=Path, nargs="+")
    symbols.add_argument("--nm", default="llvm-nm")
    from gpu_replay import sweep, transfer

    sweep.parser(actions)
    transfer.parser(actions)
    args = p.parse_args()
    if args.action == "transfer":
        return transfer.execute(args)
    if args.action == "sweep":
        return sweep.execute(args)
    if args.action == "symbols":
        for binary in args.binaries:
            print(pipeline_symbols.index(binary, args.nm, LAB / "symbols"))
        return
    if args.action == "validate":
        runs = []
        images = []
        for folder in args.folders:
            identity, _, files = pipeline_profile.verify(folder / "raw")
            r = pipeline_profile.read(folder / "profile.json")
            if identity != r["identity"]:
                raise ValueError("analysis for a different game")
            runs.append(r)
            images.append(
                [
                    pipeline_validate.scene(folder / "raw" / name) if name in files else None
                    for name in ("scene-before.png", "scene-after.png")
                ]
            )
        verdict = pipeline_validate.compare(runs, images, args.max_temperature, args.max_distance)
        print(json.dumps(verdict, indent=2))
        if not verdict["accepted"]:
            raise SystemExit(2)
        return
    if args.action == "report":
        if (args.folder / "raw/hashes.json").is_file() and not (args.folder / "sources.json").exists():
            args.folder = args.folder / "raw"
        if (args.folder / "sources.json").exists():
            paths = pipeline_profile.read(args.folder / "sources.json")
            if (args.folder / "sidecars.sha256.json").is_file():
                from pipeline_vulkan import digest

                for key, sha in pipeline_profile.read(args.folder / "sidecars.sha256.json").items():
                    if key not in ("turnip", "queue") or digest(args.folder / (key + ".gz")) != sha:
                        raise ValueError("changed sidecar")
            for key in ("turnip", "queue"):
                if key in paths and paths[key] != key + ".gz":
                    raise ValueError("unexpected trace path")
                if key in paths and getattr(args, key) is None:
                    setattr(args, key, args.folder / paths[key])
            args.folder = args.folder / "raw"
        return report(args.folder, args.out, args.turnip, args.queue, args.queue_to_boot_ns)
    os.environ["DROIDDECK_PACKAGE"] = args.package
    device = Device(args.serial)
    if args.action == "vertex":
        from gpu_replay.batch import execute

        return execute(device, args)
    if args.action == "vulkan":
        import pipeline_vulkan

        return pipeline_vulkan.replay(device, args)
    steps = recipe(args.recipe) if args.recipe else []
    if args.action == "batch":
        return batch(device, steps)
    if not 0 <= args.cpu_hz <= 500 or args.fps <= 0 or args.cntfrq < 0 or args.period_ns <= 0:
        p.error("invalid frequency")
    if (
        (args.no_gpu or args.control)
        and args.counter
        or args.control
        and (args.cpu_hz or getattr(args, "deep", False))
    ):
        p.error("conflicting capture options")
    dest = args.out or LAB / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6])
    dest.mkdir(parents=True, exist_ok=False, mode=0o700)
    print(dest.resolve(), flush=True)
    sidecars = {}
    with gpu_source(args.serial, dest, args.adreno and not args.no_gpu and not args.control):
        cfg = options(args, dest / "raw")
        if args.action == "capture":
            batch(device, steps)
            pipeline_capture.capture(cfg)
        else:
            from pipeline_sources import run

            sidecars = run(device, args, steps, dest, cfg)
    if not args.capture_only:
        report(cfg.out, dest, **sidecars)


if __name__ == "__main__":
    main()
