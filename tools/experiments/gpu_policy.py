"""Record Android GPU frequency, thermal constraints and foreground policy without changing settings."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess

from gpu_replay import clocks
import pipeline_profile

SCRIPT = r"""
cd /sys/class/thermal || exit 1
sensors=""
for dir in cooling_device* thermal_zone*; do
    read -r name <"$dir/type" || continue
    case "$name" in
        kgsl|gpu|cpufreq-*|cpu-cluster*|ddr-cdev|display-fps|thermal-pause-*|pause-cpu*)
            sensors="$sensors $dir/cur_state"
            read -r max <"$dir/max_state"
            echo "sensor $dir $name $max";;
        gpuss-*|cpu-*|ddr|quiet-therm|batt-pack-therm)
            test -r "$dir/temp" || continue
            sensors="$sensors $dir/temp"
            echo "sensor $dir $name -";;
    esac
done
cores=""
for path in /sys/devices/system/cpu/cpu*/core_ctl/active_cpus; do
    test -r "$path" || continue
    dir=${path%/core_ctl/active_cpus}
    for attr in active_cpus need_cpus max_cpus; do
        test -r "$dir/core_ctl/$attr" || continue
        cores="$cores $dir/core_ctl/$attr"
    done
done
tick() {
    read -r now rest </proc/uptime
    echo "${now%.*}${now#*.}"
}
start=$(tick)
end=$((start + SECONDS_TO_RUN * 100))
next=$start
battery_at=$start
while [ "$next" -lt "$end" ]; do
    echo "begin $(tick)"
    for path in $sensors /sys/devices/system/cpu/cpufreq/policy*/scaling_max_freq; do
        if read -r val <"$path"; then
            key=${path%/*}
            echo "${key##*/} $val"
        fi
    done
    for path in $cores; do
        if read -r val <"$path"; then
            dir=${path%/core_ctl/*}
            echo "core_ctl.${dir##*/}.${path##*/} $val"
        fi
    done
    if [ "$next" -ge "$battery_at" ]; then
        dumpsys battery | sed -n '
            s/^  \([A-Za-z]*\) powered: /battery.powered.\1 /p
            s/^  status: /battery.status /p
            s/^  Max charging current: /battery.maxChargingUA /p'
        path=/sys/class/power_supply/battery/current_now
        if test -r "$path" && read -r val <"$path"; then
            echo "battery.currentNowUA $val"
        fi
        battery_at=$((next+100))
    fi
    dumpsys window displays | sed -n 's/.*mCurrentFocus=.* u[0-9]* \([^/ ]*\)\/.*/focus \1/p'
    cmd game list-modes PACKAGE | sed -n 's/^.*current mode: \([^,]*\),.*/mode \1/p'
    settings list global | grep -E "^(game_helper_game_mode|key_game_assistant_game_mode|key_game_assistant_game_advanced_performance)=" | sed "s/=/ /"
    dumpsys thermalservice | sed -n 's/.*Temperature{mValue=\([^,]*\),.*mName=skin,.*/skin \1/p;s/^Thermal Status: /status /p'
    now=$(tick)
    echo "end $now"
    next=$((next+25))
    if [ "$now" -gt "$next" ]; then next=$now; fi
    delay=$((next-now))
    if [ "$delay" -gt 0 ]; then sleep "$(printf '0.%02d' "$delay")"; fi
done
"""


def parse(raw):
    sensors = {}
    records = []
    row = None
    for line in raw.splitlines():
        key, value = line.split(" ", 1)
        if key == "sensor":
            ident, name, maximum = value.split()
            sensors[ident] = dict(name=name, max=None if maximum == "-" else int(maximum))
        elif key == "begin":
            if row is not None:
                raise ValueError("overlapping samples")
            row = dict(ts=int(value) * 10_000_000, skin=[], focus=[])
        elif row is None:
            raise ValueError("invalid sample")
        elif key == "end":
            row["end"] = (int(value) + 1) * 10_000_000
            if row["end"] <= row["ts"]:
                raise ValueError("clock moved backwards")
            records.append(row)
            row = None
        elif key == "skin":
            row["skin"].append(float(value))
        elif key == "focus":
            row["focus"].append(value)
        elif key == "mode":
            row[key] = value
        else:
            row[key] = int(value) if value.lstrip("-").isdigit() else value
    if row is not None or not records:
        raise ValueError("truncated sample stream")
    return dict(sensors=sensors, samples=records)


def sample(adb, package, seconds):
    if not re.fullmatch(r"[a-zA-Z0-9_.]+", package) or not 1 <= seconds <= 600:
        raise ValueError("invalid input")
    script = SCRIPT.replace("SECONDS_TO_RUN", str(int(seconds))).replace("PACKAGE", package)
    raw = subprocess.check_output([*adb, "shell", "-T", script], text=True, timeout=seconds + 20)
    return parse(raw)


def capture(adb, package, seconds, folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        trace = pool.submit(clocks.record, adb, folder, seconds + 1)
        data = sample(adb, package, seconds)
        (folder / "policy.json").write_text(json.dumps(data))
        trace.result()
    return data


def residency(events, windows):
    events = list(events)
    if len({r["track_id"] for r in events}) > 1:
        raise ValueError("multiple clocks")
    counts = Counter()
    last = -1
    duration = 0
    for start, end in windows:
        if type(start) is not int or type(end) is not int or start < 0 or start < last or end <= start:
            raise ValueError("invalid workload windows")
        last = end
        duration += end - start
        prior = start
        for r in events:
            if not r["stop"].isdigit():
                continue
            a, b = max(start, int(r["ts"])), min(end, int(r["stop"]))
            if b <= a:
                continue
            if a < prior:
                raise ValueError("overlapping frequency spans")
            prior = b
            counts[int(r["khz"])] += b - a
    if not duration:
        raise ValueError("empty workload")
    counts["unknown"] = duration - sum(counts.values())
    return {str(k): round(100 * ns / duration, 3) for k, ns in counts.items()}


def report(folder, processor, windows=None):
    data = json.loads((folder / "policy.json").read_text())
    samples = data["samples"]
    if windows is None:
        windows = [(samples[0]["ts"], samples[-1]["end"])]
    rows = [r for r in samples if any(a <= r["ts"] and r["end"] <= b for a, b in windows)]
    if not rows:
        raise ValueError("no telemetry in window")
    tracks = pipeline_profile.query(processor, folder / "android.pftrace", clocks.SQL)
    result = dict(
        samples=len(rows),
        residencyPct=residency(tracks, windows),
        focus=sorted({x for r in rows for x in r["focus"]}),
        missingFocus=sum(not r["focus"] for r in rows),
    )
    for k in [
        "policy0",
        "policy6",
        "mode",
        "game_helper_game_mode",
        "key_game_assistant_game_mode",
        "key_game_assistant_game_advanced_performance",
        "status",
    ]:
        result[k] = sorted({r[k] for r in rows if k in r})

    def limits(values):
        return [min(values), max(values)] if values else None

    for key in sorted({k for r in rows for k in r if k.startswith("core_ctl.")}):
        result[key] = limits([r[key] for r in rows if key in r])
    for key in sorted({k for r in rows for k in r if k.startswith("battery.")}):
        values = [r[key] for r in rows if key in r]
        if key.endswith("UA"):
            values = [v for v in values if type(v) is int]
            result[key] = limits(values)
        else:
            result[key] = sorted(set(values))
    result["skin"] = limits([v for r in rows for v in r["skin"]])
    for key, meta in data["sensors"].items():
        name = meta["name"]
        if name.startswith("cpu-hw-trip"):
            continue
        if name.startswith("cpu-") and not name.startswith("cpu-cluster"):
            name = "cpu"
        if name.startswith("gpuss-"):
            name = "gpuss"
        if name.startswith("thermal-pause-"):
            name = "thermal-pause"
        values = [r[key] for r in rows if key in r]
        if not values:
            continue
        if meta["max"] is None:
            values = [x / 1000 for x in values]
        result[name] = limits((result.get(name) or []) + values)
    return result


if __name__ == "__main__":
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("out", type=Path)
    arg.add_argument("--serial")
    arg.add_argument("--package")
    arg.add_argument("--seconds", type=int, default=20, choices=range(1, 601), metavar="1..600")
    arg.add_argument("--processor", help="trace_processor_shell for a JSON summary")
    arg.add_argument("--report-only", action="store_true", help="read an existing capture without ADB")
    arg.add_argument("--windows", type=Path, help="JSON array of [start, end] pairs in CLOCK_BOOTTIME ns")
    args = arg.parse_args()
    if (args.report_only or args.windows) and not args.processor:
        arg.error("--report-only and --windows require --processor")
    if not args.report_only:
        if not args.serial or not args.package:
            arg.error("capture requires --serial and --package")
        data = capture(["adb", "-s", args.serial], args.package, args.seconds, args.out)
    if args.processor:
        windows = json.loads(args.windows.read_text()) if args.windows else None
        print(json.dumps(report(args.out, args.processor, windows), indent=2))
    else:
        print(len(data["samples"]), "samples")
