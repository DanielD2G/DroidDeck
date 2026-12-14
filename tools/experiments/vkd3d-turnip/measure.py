"""Interleave independent ICD processes. Record commands without submitting any GPU work."""

import json
import os
from pathlib import Path
from statistics import median
import sys

from compile_probes import run

VARIANT = os.environ.get("DD_VARIANT", "candidate")
if VARIANT not in {"candidate", "compact"}:
    sys.exit("expected candidate or compact")
MODES = ("control", VARIANT)


def measure(build, results, probes):
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    for mode in MODES:
        lib = results / mode / "libvulkan_freedreno.so"
        icd = {
            "file_format_version": "1.0.0",
            "ICD": {"library_path": str(lib), "api_version": "1.4.0"},
        }
        (runtime / (mode + ".json")).write_text(json.dumps(icd))

    def probe(mode, shader, *flags):
        for flag in ["INDIRECT", "ALIGNED", "BASE", "PACKETS", "RECORD"]:
            key = "DD_" + flag
            if flag in flags:
                os.environ[key] = "1"
            else:
                os.environ.pop(key, None)
        os.environ["VK_DRIVER_FILES"] = str(runtime / (mode + ".json"))
        return run(build / "probe", probes / (shader + ".comp"))

    packets = {}
    for shader in ["grid", "read"]:
        for base in [(), ("BASE",)]:
            for dispatch in [(), ("INDIRECT",), ("INDIRECT", "ALIGNED")]:
                name = "-".join((shader, *base, *dispatch))
                rows = {}
                for mode in MODES:
                    stats = probe(mode, shader, "RECORD", "PACKETS", *base, *dispatch)
                    rows[mode] = {
                        k: stats[k]
                        for k in ["direct", "indirect", "ib", "copy", "idle"]
                    }
                old, new = rows.values()
                assert old["indirect"] == new["indirect"] == (8 if dispatch else 0), (
                    rows
                )
                assert old["direct"] == new["direct"] == (0 if dispatch else 8), rows
                assert old["ib"] - new["ib"] == 8, rows
                fast = dispatch and (
                    shader == "grid" or ("ALIGNED" in dispatch and not base)
                )
                assert old["copy"] - new["copy"] == (24 if fast else 0), rows
                assert old["idle"] - new["idle"] == (16 if fast else 0), rows
                packets[name] = rows
    shaders = sorted(
        p.stem for p in probes.glob("*.comp") if p.stem not in {"grid", "read"}
    )
    results_by_mode = {mode: {} for mode in MODES}
    for pair in range(12):
        for mode in MODES[:: (-1 if pair % 2 else 1)]:
            for shader in shaders + ["grid", "read"]:
                flags = {
                    "grid": ("RECORD", "INDIRECT"),
                    "read": ("RECORD", "INDIRECT"),
                    "scatter": ("RECORD",),
                }
                stats = probe(mode, shader, *flags.get(shader, ()))
                entry = results_by_mode[mode].setdefault(
                    shader, {"compileNs": [], "recordNs": []}
                )
                entry["compileNs"].append(stats.pop("compileNs"))
                if "recordNs" in stats:
                    entry["recordNs"].append(stats.pop("recordNs"))
                assert entry.setdefault("stats", stats) == stats, shader
    for mode, rows in results_by_mode.items():
        for shader, row in rows.items():
            row["coldMedianNs"] = median(row["compileNs"])
            if row["recordNs"]:
                row["recordMedianNs"] = median(row["recordNs"])
            if shader in {"grid", "read", "scatter", "fsr4_builtin_pre"}:
                print(mode, shader, row["coldMedianNs"], row.get("recordMedianNs"))
    report = {"packets": packets, "shaders": results_by_mode}
    (results / (VARIANT + "-metrics.json")).write_text(
        json.dumps(report, indent=2) + "\n"
    )


if __name__ == "__main__":
    if not os.environ.get("LD_PRELOAD", "").endswith("libfreedreno_noop_drm_shim.so"):
        sys.exit("run under freedreno's DRM shim")
    measure(*(Path(p).resolve() for p in sys.argv[1:]))
