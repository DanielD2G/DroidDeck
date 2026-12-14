"""Produce standalone guest ICD archives and ARM64X overlays for local A/B use."""

import json
from pathlib import Path
import re
import subprocess
import sys


def build(source, vkd3d, results, dest, *, trial=None):
    sys.path.insert(0, str(source / "drivers/scripts"))
    import package_bundle as dd

    turnip_only = vkd3d is None
    commit = (
        "34f66dd5a0da928427228f93a0c83e8d87718b98"
        if turnip_only
        else "65315b54f0d58875e756846ba6a3fca8816b77b0"
    )
    if commit not in (source / "NOTICE").read_text():
        sys.exit("wrong DD-Turnip source")
    mesa = (source / "mesa/VERSION").read_text().strip()
    licenses = dd.license_files(source / "mesa")
    dest.mkdir(parents=True, exist_ok=True)
    modes = (
        ["control", "strided"] if turnip_only else ["control", "candidate", "compact"]
    )
    if trial == "lrz":
        modes = ["control", "lrz"]
    elif trial in ("rows", "vertex"):
        modes = ["square-params", trial]
    elif trial == "branches":
        modes = ["square-params", "common", "loop-schedule"]
    elif trial == "square":
        modes = ["hoist", "inline", "square"]
    elif trial == "square-params":
        modes = ["square", trial]
    elif trial in ("invocations", "texture"):
        modes = ["params", trial]
    elif trial == "instance":
        modes = ["hoist", "params", "instance", "reuse"]
    elif trial:
        modes = ["hoist" if trial in ("fragment", "coarse", "subgroup", "record", "lanes", "wave-div", "shared3", "wave-shared", "draws", "occupancy") else "strided", trial]
    for mode in modes:
        library = results / mode / dd.LIBRARY
        digest, _ = dd.verify("linux", library)
        version = ("1.5.0-ir3-" if turnip_only else "1.4.2-ghost-") + mode
        meta = dd.driver_meta("linux", version, mesa, commit, digest)
        versions = subprocess.check_output(["readelf", "-VW", library], text=True)
        minimum = max(
            tuple(map(int, v.split(".")))
            for v in re.findall(r"Name: GLIBC_([0-9.]+)", versions)
        )
        meta.update(
            name=("Turnip IR3 " if turnip_only else "Turnip Ghost ") + mode,
            kind="linux-vulkan-icd",
            author="DroidDeck, local experimental build",
            minGlibc=".".join(map(str, minimum)),
        )
        files = {
            "meta.json": json.dumps(meta, indent=2).encode(),
            dd.LIBRARY: library.read_bytes(),
            "NOTICE": b"Local experimental Linux-only rebuild. Base release follows.\n"
            + (source / "NOTICE").read_bytes(),
            **licenses,
        }
        dd.write_zip(dest / ("turnip-" + mode + ".zip"), files)
        if turnip_only or mode == "compact":
            continue
        prefix = "lib/wine/vkd3d-proton/aarch64-windows/"
        overlay = {
            prefix + name: (results / mode / name).read_bytes()
            for name in ("d3d12.dll", "d3d12core.dll")
        }
        overlay["LICENSES/vkd3d-proton.txt"] = (vkd3d / "LICENSE").read_bytes()
        dd.write_zip(dest / ("vkd3d-" + mode + ".zip"), overlay)


if __name__ == "__main__":
    source, vk, results, dest = sys.argv[1:]
    trials = ("--lrz", "--select", "--tile", "--paired", "--hoist", "--fragment", "--coarse", "--subgroup",
              "--record", "--lanes", "--wave-div", "--shared3", "--wave-shared", "--draws", "--occupancy", "--square", "--square-params", "--instance", "--invocations", "--texture", "--branches", "--rows", "--vertex")
    build(
        Path(source),
        None if vk == "--strided" or vk in trials else Path(vk),
        Path(results),
        Path(dest),
        trial=vk[2:] if vk in trials else None,
    )
