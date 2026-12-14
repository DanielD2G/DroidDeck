"""Capture one bounded interval of an already running, focused local game."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
from pathlib import Path
import subprocess

import pipeline_counters
import pipeline_detail
import pipeline_uid

HERE = Path(__file__).resolve().parent


def config(seconds, producer=None, counters=(), period=5_000_000):
    extra = ""
    if producer or counters:
        if (
            not producer
            or type(period) is not int
            or period <= 0
            or not re.fullmatch(r"gpu\.counters(?:\.[\w.-]+)?", producer)
            or not counters
            or any(type(n) is not int or not 0 <= n < 2**32 for n in counters)
        ):
            raise ValueError("need a GPU counter producer and its unsigned counter IDs")
        ids = " ".join(f"counter_ids: {i}" for i in sorted(set(counters)))
        extra = f'data_sources {{ config {{ name: "{producer}" gpu_counter_config {{ counter_period_ns: {period} {ids} }} }} }}'

    return f"""
buffers {{ size_kb: 65536 fill_policy: DISCARD }}
duration_ms: {seconds * 1000}
{extra}
data_sources {{ config {{
  name: "linux.ftrace"
  ftrace_config {{
    ftrace_events: "sched/sched_switch"
    ftrace_events: "sched/sched_waking"
    ftrace_events: "sched/sched_process_exit"
    ftrace_events: "task/task_newtask"
    ftrace_events: "task/task_rename"
    ftrace_events: "power/gpu_frequency"
    ftrace_events: "power/gpu_work_period"
    ftrace_events: "power/cpu_frequency"
    atrace_categories: "input"
    atrace_categories: "gfx"
    compact_sched {{ enabled: true }}
  }}
}} }}
data_sources {{ config {{
  name: "linux.process_stats"
  process_stats_config {{ scan_all_processes_on_start: true }}
}} }}
data_sources {{ config {{ name: "android.surfaceflinger.frametimeline" }} }}
"""


def focused(state, displays):
    s = state["session"]
    app = s["focus"]["focusedApp"]
    if not app or s["phase"] != "READY" or s["suspended"] or s["pip"]:
        raise ValueError("need a focused game")
    pids = {
        w["pid"]
        for group in displays.values()
        for w in group
        if w.get("appId") == app
        and w.get("map") == "viewable"
        and not w.get("inputOnly")
        and w.get("geometry") == [0, 0, *s["output"]]
    }
    if len(pids) != 1:
        raise ValueError("need one fullscreen game process")
    (pid,) = pids
    if type(pid) is not int or pid < 1:
        raise ValueError("invalid game pid")
    return dict(
        sessionId=s["id"],
        device=state["deviceSerial"],
        app=app,
        output=s["output"],
        pid=pid,
        refreshHz=s["refreshHz"],
        apk=state["apkCommit"],
    )


def guest_script():
    sources = [HERE / "pipeline_symbols.py", HERE / "fex_stats.py", HERE / "vkd3d-turnip/kgsl_clock.py"]
    return "\n".join(
        [
            "__name__ = 'support'",
            *(p.read_text() for p in sources),
            "__name__ = '__main__'",
            (HERE / "pipeline_guest.py").read_text(),
        ]
    )


def device_samples(serial, seconds):
    script = """
        i=0
        while [ "$i" -le COUNT ]; do
            read t rest < /proc/uptime || exit 1
            echo "time $t"
            grep -E '^(pswpin|pswpout|pgmajfault|workingset_refault_file) ' /proc/vmstat 2>/dev/null
            if read busy total < /sys/class/kgsl/kgsl-3d0/gpubusy 2>/dev/null; then
                echo "busy $busy"
                echo "total $total"
            fi
            read stop rest < /proc/uptime || exit 1
            echo "stop $stop"
            i=$((i+1))
            if [ "$i" -le COUNT ]; then sleep 1; fi
        done
    """.replace("COUNT", str(seconds))
    raw = subprocess.check_output(["adb", "-s", serial, "shell", script], text=True, timeout=seconds + 15)
    rows = []
    for line in raw.splitlines():
        key, value = line.split()
        if key == "time":
            rows.append(dict(ts=round(float(value) * 1e9)))
        elif key == "stop":
            rows[-1]["end"] = round(float(value) * 1e9) + 10_000_000
        else:
            rows[-1][key] = int(value)
    if len(rows) != seconds + 1 or any("end" not in r for r in rows):
        raise ValueError("incomplete device sample")
    return rows


def capture(args):
    folder = args.out
    folder.mkdir(parents=True, exist_ok=False)

    def save(name, data):
        (folder / name).write_text(json.dumps(data, indent=2) + "\n")

    def ctl(*command):
        raw = subprocess.check_output(
            [HERE.parent / "droiddeckctl", "--serial", args.serial, *command], timeout=args.seconds + 60
        )
        reply = json.loads(raw)
        if not reply.get("ok") or reply.get("exitCode", 0):
            raise ValueError(str(reply.get("stderr", "controller failed")))
        return reply

    def identity():
        return focused(ctl("state"), ctl("focus")["displays"])

    if args.producer:
        sources = pipeline_counters.discover(args.serial)
        selected = pipeline_counters.select(sources, args.producer, args.counter, args.period_ns)
        save("counters.json", selected)

    before = identity()
    save("before.json", before)
    save("thermal-before.json", ctl("thermal"))

    def screenshot(when):
        if getattr(args, "scene_check", False):
            ctl("screenshot", str((folder / ("scene-" + when + ".png")).resolve()))

    screenshot("before")

    def trace():
        settings = config(args.seconds + 3, args.producer, args.counter, args.period_ns)
        (folder / "config.pbtxt").write_text(settings)
        with (folder / "android.pftrace").open("xb") as output, (folder / "perfetto.log").open("xb") as log:
            subprocess.run(
                ["adb", "-s", args.serial, "shell", "-T", "perfetto", "--txt", "-c", "-", "-o", "-"],
                input=settings.encode(),
                stdout=output,
                stderr=log,
                timeout=args.seconds + 40,
                check=True,
            )

    def guest():
        script = guest_script()
        result = ctl(
            "native",
            "--timeout",
            str(args.seconds + 15),
            "--",
            "/usr/bin/python3",
            "-c",
            script,
            str(before["pid"]),
            str(args.seconds + 1),
            str(args.cntfrq),
        )
        save("guest.json", json.loads(result["stdout"]["text"]))

    def device():
        save("device.json", device_samples(args.serial, args.seconds + 1))

    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [] if args.control else [pool.submit(trace), pool.submit(guest), pool.submit(device)]
        if args.cpu_hz:
            jobs.append(
                pool.submit(
                    pipeline_detail.record_cpu,
                    args.serial,
                    folder,
                    before["pid"],
                    args.cpu_hz,
                    args.seconds + 2,
                )
            )
            save("sampling.json", dict(hz=args.cpu_hz, pid=before["pid"], clock="boottime"))
        save(
            "pacing.json",
            ctl("pacing", "--seconds", str(args.seconds), "--target-fps", str(args.fps), "--present-series"),
        )
        for job in jobs:
            job.result()
    save("thermal-after.json", ctl("thermal"))
    if not args.control:
        try:
            dump = subprocess.check_output(
                ["adb", "-s", args.serial, "shell", "dumpsys", "SurfaceFlinger"], timeout=8
            )
            save("composition-after.json", pipeline_uid.composition(dump.decode(errors="replace")))
        except (OSError, subprocess.SubprocessError):
            save("composition-after.json", [])
    screenshot("after")
    after = identity()
    save("after.json", after)
    if before != after:
        raise ValueError("session, focus, display or process changed")
    save("hashes.json", {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--seconds", type=int, default=12, choices=range(3, 31))
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument(
        "--cntfrq", type=int, default=0, help="verified ARM counter Hz, otherwise keep raw ticks"
    )
    parser.add_argument(
        "--control", action="store_true", help="same screen sampling without Perfetto or guest metrics"
    )
    parser.add_argument("--producer", help="exact Perfetto gpu.counters producer name")
    parser.add_argument(
        "--counter", type=int, action="append", default=[], help="advertised counter ID, repeatable"
    )
    parser.add_argument("--period-ns", type=int, default=5_000_000, help="GPU counter period in ns")
    parser.add_argument(
        "--cpu-hz", type=int, default=0, help="simpleperf user PC sampling frequency, 1 to 500 Hz"
    )
    args = parser.parse_args()
    if not 0 <= args.cpu_hz <= 500 or args.cpu_hz and args.control:
        parser.error("CPU sampling requires a profile and 1 to 500 Hz")
    if args.period_ns != 5_000_000 and not args.producer:
        parser.error("--period-ns needs GPU counters")
    if args.control and (args.producer or args.counter):
        parser.error("control takes no hardware counters")
    config(args.seconds + 3, args.producer, args.counter, args.period_ns)
    if args.cntfrq < 0 or args.fps <= 0:
        parser.error("invalid frequency")
    capture(args)
