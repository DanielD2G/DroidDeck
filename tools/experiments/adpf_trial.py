"""Switch Android performance hints around four stationary, uncapped gameplay captures."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import time

import gpu_policy
import pipeline_capture
import pipeline_profile
import pipeline_run
import pipeline_validate


def save(path, value):
    with path.open("x") as file:
        json.dump(value, file, indent=2)


def switch(device, pid):
    status = device("lab-adpf", "on")
    deadline = time.monotonic() + 5
    while status["state"] in ("sampling", "creating", "active"):
        if status["state"] == "active" and status["reports"] >= 15:
            if status["tids"][:1] != [pid]:
                raise ValueError("hinted PID does not match the game")
            return status
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
        status = device("lab-adpf", "status")
    raise ValueError(f"no usable ADPF session: {status}")


def block(device, folder, identity, enabled, package):
    folder.mkdir()
    if device("lab-adpf", "status")["state"] != "off":
        raise ValueError("ADPF already in use")
    try:
        before = (
            switch(device, identity["pid"]) if enabled else device("lab-adpf", "status")
        )
        save(folder / "hints-before.json", before)
        options = argparse.Namespace(
            out=folder / "raw",
            serial=device.serial,
            seconds=10,
            fps=30,
            cntfrq=0,
            cpu_hz=0,
            control=False,
            producer=None,
            counter=[],
            period_ns=5000000,
            scene_check=True,
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            policy = pool.submit(
                gpu_policy.sample, ["adb", "-s", device.serial], package, 14
            )
            pipeline_capture.capture(options)
            save(folder / "policy.json", policy.result())
        after = device("lab-adpf", "status")
        save(folder / "hints-after.json", after)
        if after["state"] != before["state"] or before["tids"] != after["tids"]:
            raise ValueError(f"hint state changed during measurement: {after}")
        if enabled and after["reports"] <= before["reports"]:
            raise ValueError("no new work duration reports")
        if pipeline_profile.read(options.out / "before.json") != identity:
            raise ValueError("game or session changed")
    finally:
        if enabled and device("lab-adpf", "off")["state"] != "off":
            raise ValueError("could not verify ADPF shutdown")


def analyze(folders):
    reports, images, metrics = [], [], []
    for folder in folders:
        raw = folder / "raw"
        pipeline_run.report(raw, folder)
        report = pipeline_profile.read(folder / "profile.json")
        reports.append(report)
        images.append(
            [
                pipeline_validate.scene(raw / f"scene-{side}.png")
                for side in ("before", "after")
            ]
        )
        main = report["cpuResidence"]["game.main"]
        coverage = main["frequencyCoveredMs"] / sum(main["byCoreMs"].values())
        metrics.append(
            dict(
                name=folder.name,
                intervalMs=report["screen"]["all"]["intervalMs"],
                frequencyKHz=main["meanKHz"],
                coverage=coverage,
                tids=pipeline_profile.read(folder / "hints-before.json")["tids"],
            )
        )
    verdict = pipeline_validate.compare(reports, images)
    if any(m["coverage"] < 0.98 or not m["frequencyKHz"] for m in metrics):
        verdict["accepted"] = False
        verdict["reasons"].append("frequencyCoverage")
    deltas = [
        metrics[a]["intervalMs"]["mean"] - metrics[b]["intervalMs"]["mean"]
        for a, b in ((0, 1), (3, 2))
    ]
    return dict(
        validation=verdict,
        blocks=metrics,
        savingsMs=deltas if verdict["accepted"] else None,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--package", required=True)
    args = parser.parse_args()
    os.environ["DROIDDECK_PACKAGE"] = args.package
    device = pipeline_run.Device(args.serial)
    identity = pipeline_capture.focused(device("state"), device("focus")["displays"])
    args.out.mkdir(parents=True, mode=0o700)
    folders = []
    for i, name in enumerate("ABBA"):
        reading = device("thermal")
        temp = reading.get("batteryC")
        if (
            reading["status"] != 0
            or temp is None
            or temp >= 45
            or (i == 0 and temp > 41.5)
        ):
            raise ValueError(f"thermal limit or missing data: {reading}")
        folders.append(args.out / f"{i + 1}-{name}")
        block(device, folders[-1], identity, name == "B", args.package)
    result = analyze(folders)
    save(args.out / "trial.json", result)
    if not result["validation"]["accepted"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
