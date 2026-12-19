"""Compare top-level A8xx command streams for four independent rendering passes."""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess

ROOT = Path(__file__).resolve().parent
EMPTY = ("depth0", "color1", "color5")
REAL = ("msaa", "hole", "depth")
FIELDS = {"color", "depth", "invalidate", "idle", "blit", "ib"}


def build(folder, out):
    entries = json.loads((folder / "compile_commands.json").read_text())
    item = next(e for e in entries if e["file"].endswith("/tu_cmd_buffer.cc"))
    args = shlex.split(item["command"])
    obj = out / "resolve.o"
    subprocess.run([*args[:args.index("-MD")], "-c", ROOT / "resolve.cc", "-o", obj],
                   cwd=item["directory"], check=True)
    subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "-O2", "-DDD_INSPECT",
                    ROOT / "resolve.c", obj, "-lvulkan", "-o", out / "resolve"], check=True)


def check(data):
    for mode in EMPTY + REAL:
        base, skip, switch, control = (data[mode][k] for k in ("base", "skip", "switch", "control"))
        for row in (base, skip, switch, control):
            if set(row) != FIELDS or any(type(v) is not int or v < 0 for v in row.values()):
                raise ValueError(f"{mode} invalid counters")
        if base != control or skip != switch:
            raise ValueError(f"{mode} debug switch disagrees with standalone binaries")
        if base["blit"] != (4 if mode in REAL else 0) or base["ib"] != 4:
            raise ValueError(f"{mode} unexpected rendering or resolve count")
        expected = base.copy()
        if mode in EMPTY:
            for key in ("color", "invalidate", "idle"):
                expected[key] -= 4
        if expected != skip:
            raise ValueError(f"{mode} expected {expected}, got {skip}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("build", "base", "skip", "switch", "out"):
        parser.add_argument(name, type=lambda s: Path(s).resolve())
    args = parser.parse_args()
    args.out.mkdir()
    build(args.build, args.out)
    shim = args.build / "src/freedreno/drm-shim/libfreedreno_noop_drm_shim.so"
    if not shim.is_file():
        raise FileNotFoundError(shim)
    env = dict(os.environ, XDG_RUNTIME_DIR="/tmp", MESA_SHADER_CACHE_DISABLE="true",
               FD_CHIP_ID="0xffff44050A31", LD_PRELOAD=str(shim), VK_LOADER_LAYERS_DISABLE="~implicit~")
    for key in ("TU_DEBUG_FILE", "MESA_LOG_FILE", "VK_INSTANCE_LAYERS"):
        env.pop(key, None)
    data = {k: {} for k in EMPTY + REAL}
    for kind in ("base", "skip", "switch", "control"):
        icd = args.out / f"{kind}.json"
        lib = args.switch if kind == "control" else getattr(args, kind)
        icd.write_text(json.dumps({"file_format_version": "1.0.0",
                                   "ICD": {"library_path": str(lib), "api_version": "1.4.0"}}))
        env.update(VK_DRIVER_FILES=str(icd), VK_ICD_FILENAMES=str(icd),
                   TU_DEBUG="sysmem,keep_empty_resolve" if kind == "control" else "sysmem")
        for mode in data:
            result = subprocess.run([args.out / "resolve", mode], env=env, capture_output=True,
                                    text=True, timeout=15)
            (args.out / f"{mode}-{kind}.log").write_text(result.stderr + result.stdout)
            result.check_returncode()
            device, counters = result.stdout.strip().splitlines()
            if f"vendor=5143 id=44050a31 mode={mode} passes=4" not in device:
                raise ValueError(device)
            data[mode][kind] = {k: int(v) for k, v in (f.split("=") for f in counters.split())}
    (args.out / "counts.json").write_text(json.dumps(data, indent=2) + "\n")
    check(data)
    print("24 PM4 recordings verified")


if __name__ == "__main__":
    main()
