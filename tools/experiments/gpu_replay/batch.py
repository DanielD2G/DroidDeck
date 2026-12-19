"""Execute a bounded matrix of trusted Turnip vertex experiments in an idle guest."""

import json
import re
import statistics
import subprocess
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from pathlib import Path
from uuid import uuid4

from pipeline_vulkan import digest

from . import clocks
from .extract import BINARY, SOURCE

GUEST = Path(__file__).with_name("guest.py").read_text()


ENTRY = """
import ctypes as c,sys
c.CDLL('libvulkan.so.1',mode=c.RTLD_GLOBAL)
sys.exit(c.CDLL('./player.so').run(int(sys.argv[1])))
"""


def plan(cases, repeat):
    if not isinstance(cases, list) or not 1 <= len(cases) <= 512 or not 8 <= repeat <= 2000:
        raise ValueError("require 1-512 variants and 8-2000 iterations")
    names = set()
    for row in cases:
        if not isinstance(row, dict) or row.keys() - {"name", "mode", "merge", "shader", "library"}:
            raise ValueError("invalid case")
        name = row.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,45}", name) or name in names:
            raise ValueError("each case needs a distinct name")
        if row.get("mode") not in ("sysmem", "gmem", "") or type(row.get("merge", False)) is not bool:
            raise ValueError("invalid render mode")
        for key in ("library", "shader"):
            if key in row and (not isinstance(row[key], str) or not row[key]):
                raise ValueError("expected a candidate file path")
        names.add(name)
    if any(key in cases[0] for key in ("library", "shader", "merge")):
        raise ValueError("first case must use the reference driver, shader and streams")
    order = list(range(len(cases)))
    return order + order[::-1]


def analyze(spec, runs):
    cases = spec["cases"]
    baseline = None
    reports = []
    for run in runs:
        if run["code"]:
            raise ValueError(f"failed case {run['index']}: {run['err']}")
    if len(runs) != len(spec["order"]):
        raise ValueError("incomplete replay")
    for expected, run in zip(spec["order"], runs, strict=True):
        if expected != run["index"]:
            raise ValueError(f"failed case {expected}: {run['err']}")
        lines = run["out"].strip().splitlines()
        if len(lines) != spec["repeat"] + 3 or lines[0].split()[0] != "streams":
            raise ValueError("missing replay samples")
        if len(lines[0].split()) != 2 or not 1 <= int(lines[0].split()[1]) <= 11:
            raise ValueError("invalid stream count")
        checks = []
        for line in (lines[1], lines[-1]):
            label, draws, vs, fs, pixels, checksum = line.split()
            if (
                label != "check"
                or min(map(int, (draws, vs, fs, pixels))) <= 0
                or not re.fullmatch("[0-9a-f]{16}", checksum)
            ):
                raise ValueError("empty verification")
            key = (int(draws), int(pixels), checksum)
            if baseline is None:
                baseline = key
            if key != baseline:
                raise ValueError("output mismatch: " + cases[expected]["name"])
            checks.append(dict(vs=int(vs), fs=int(fs)))
        times = []
        end = 0
        for i, line in enumerate(lines[2:-1], 1):
            label, n, a, b, ns = line.split()
            if label != "gpu" or int(n) != i or not end <= int(a) < int(b) or int(ns) <= 0:
                raise ValueError("invalid timing")
            end = int(b)
            if i > spec["warmup"]:
                times.append(int(ns))
        reports.append(
            dict(
                case=cases[expected]["name"],
                streams=int(lines[0].split()[1]),
                checks=checks,
                samples=len(times),
                medianNs=statistics.median(times),
                p95Ns=statistics.quantiles(times, n=20, method="inclusive")[18],
            )
        )
    return dict(
        draws=baseline[0],
        pixels=baseline[1],
        checksum=baseline[2],
        runs=reports,
        scope="Isolated indexed geometry, diagnostic fragment stage. GPU timestamps include render pass. Clocks uncontrolled.",
    )


def verify_probes(cases, probes):
    if probes.get("0", {}).get("vs") != [BINARY]:
        raise ValueError("first case must reproduce the captured Turnip vertex binary")
    for i, case in enumerate(cases):
        probe = probes.get(str(i), {"vs": [], "modes": []})
        expected = {"sysmem": ["false"], "gmem": ["true"]}.get(case["mode"])
        if len(probe["vs"]) != 1 or not probe["modes"] or (expected and probe["modes"] != expected):
            raise ValueError("unverified stage or mode: " + case["name"])


def chunks(cases):
    if len(cases) <= 32:
        yield cases
    else:
        for i in range(1, len(cases), 31):
            yield [cases[0], *cases[i : i + 31]]


def execute(device, args):
    if not 1 <= args.loops <= 78:
        raise ValueError("expected 1-78 draw loops")
    if not 0 <= args.clock_seconds <= 600 or (args.clock_seconds and not args.tp):
        raise ValueError("clock capture requires --tp or TRACE_PROCESSOR and 1-600 seconds")
    if not re.fullmatch(r"[a-zA-Z0-9_.]+", args.package) or not re.fullmatch(
        r"/[a-zA-Z0-9_./+-]+[.]json", args.driver
    ):
        raise ValueError("invalid package or driver")
    cases = json.loads(args.cases.read_text())
    plan(cases, args.repeat)
    if len(cases) <= 32:
        return run_chunk(device, args, cases)
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    manifest = []
    for i, rows in enumerate(chunks(cases)):
        part = copy(args)
        part.out = args.out / f"batch-{i:02d}"
        result = run_chunk(device, part, [row.copy() for row in rows])
        entry = {k: result[k] for k in ("driverSha256", "checksum", "pixels", "draws")}
        if manifest and entry != manifest[0]["reference"]:
            raise ValueError("reference changed between batches")
        manifest.append({"folder": part.out.name, "reference": entry})
        (args.out / "batches.json").write_text(json.dumps(manifest, indent=2))


def run_chunk(device, args, cases):
    root = args.folder.resolve()
    order = plan(cases, args.repeat)
    files = {k: root / k for k in ["draws.bin", "vs.spv", "verify.spv", "player.so"]}
    if args.mrt:
        files["mrt.spv"] = root / "mrt.spv"
    if digest(files["vs.spv"]) != SOURCE:
        raise ValueError("unexpected vertex module")
    for i, case in enumerate(cases):
        for field, suffix in [("shader", ".spv"), ("library", ".so")]:
            if field in case:
                src = (args.cases.parent / case[field]).resolve(strict=True)
                key = f"variant{i}{suffix}"
                files[key] = src
                case[field] = key
    spec = dict(
        loops=args.loops,
        mrt=args.mrt,
        driver=args.driver,
        cases=cases,
        repeat=args.repeat,
        warmup=min(64, args.repeat // 4),
        order=order,
        files={k: digest(v) for k, v in files.items()},
        entry=ENTRY,
    )
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    (args.out / "plan.json").write_text(json.dumps(spec, indent=2))
    if device("state")["session"]["phase"] != "IDLE":
        raise ValueError("requires Steam IDLE")
    base = f"/sdcard/Android/data/{args.package}/files/dd-geometry-{uuid4().hex}"
    adb = ["adb", "-s", device.serial]
    result = args.out / "runs.json"
    try:
        for key, path in files.items():
            subprocess.run([*adb, "push", path, base + "-" + key], check=True, stdout=subprocess.DEVNULL)
        if device("state")["session"]["phase"] != "IDLE":
            raise ValueError("session changed")
        with ThreadPoolExecutor(max_workers=1) as pool:
            trace = (
                pool.submit(clocks.record, adb, args.out, args.clock_seconds) if args.clock_seconds else None
            )
            checksum = device.native(GUEST, base, json.dumps(spec), timeout=min(600, 60 + len(order) * 40))
        subprocess.run([*adb, "pull", base + "-runs.json", result], check=True, stdout=subprocess.DEVNULL)
        if digest(result) != checksum:
            raise ValueError("result mismatch")
    finally:
        subprocess.run(
            [*adb, "shell", "rm", "-f", *[base + "-" + name for name in (*files, "runs.json")]], check=True
        )
    raw = json.loads(result.read_text())
    report = analyze(spec, raw["runs"])
    verify_probes(cases, raw["probes"])
    report["loops"] = args.loops
    report["mrt"] = args.mrt
    report["probes"] = {c["name"]: raw["probes"][str(i)] for i, c in enumerate(cases)}
    if trace:
        report["byClock"] = clocks.report(args.tp, trace.result(), spec, raw["runs"])
    report["driverSha256"] = raw["driver"]
    (args.out / "summary.json").write_text(json.dumps(report, indent=2))
    print(args.out / "summary.json")
    return report
