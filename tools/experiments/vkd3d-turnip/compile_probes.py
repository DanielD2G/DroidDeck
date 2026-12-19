"""Compile DroidDeck's compute passes through a local Turnip DRM shim and print pipeline statistics."""

import json
from pathlib import Path
import re
from statistics import median
import subprocess
import sys


def bindings(source):
    result = {}
    for line in source.splitlines():
        match = re.match(r"\s*layout\s*\(([^)]*binding\s*=\s*(\d+)[^)]*)\)(.*)", line)
        if not match:
            continue
        desc, index, kind = match.groups()
        if not re.search(r"set\s*=\s*0\b", desc) or index in result:
            raise ValueError(line)
        if "sampler" in kind:
            result[index] = 1
        elif "image" in kind:
            result[index] = 3
        elif "buffer" in kind:
            result[index] = 7
        elif "uniform" in kind:
            result[index] = 6
        else:
            raise ValueError(line)
    return [f"{i}:{t}" for i, t in result.items()]


def run(probe, path):
    binary = path.with_suffix(".comp.spv")
    args = bindings(path.read_text())
    output = subprocess.check_output([probe, binary, *args], text=True)
    timing = []
    stats = {}
    for line in output.splitlines():
        if line.startswith("record_ns "):
            timing.append(float(line.split()[1]))
        else:
            name, number = line.split("=")
            stats[name] = int(number)
    if timing:
        stats["recordNs"] = median(timing)
    if not stats.get("Instruction Count"):
        raise ValueError(path)
    return stats


if __name__ == "__main__":
    paths = sorted(Path(sys.argv[2]).glob("*.comp"))
    if not paths:
        sys.exit("missing compute sources")
    print(json.dumps({p.stem: run(sys.argv[1], p) for p in paths}, indent=2))
