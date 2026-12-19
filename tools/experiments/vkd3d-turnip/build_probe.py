"""Compile the PM4 reader with the same private command-buffer ABI as local Mesa."""

import json
from pathlib import Path
import shlex
import subprocess
import sys


def build(folder):
    src = Path(__file__).resolve().parent
    entries = json.loads((folder / "compile_commands.json").read_text())
    item = next(e for e in entries if e["file"].endswith("/tu_cmd_buffer.cc"))
    args = shlex.split(item["command"])
    flags = args[: args.index("-MD")]
    subprocess.run(
        [*flags, "-c", src / "packets.cc", "-o", "packets.o"], cwd=folder, check=True
    )
    subprocess.run(
        [
            "cc",
            "-Wall",
            "-Werror",
            "-O2",
            "-DDD_INSPECT",
            src / "probe.c",
            "packets.o",
            "-lvulkan",
            "-o",
            "probe",
        ],
        cwd=folder,
        check=True,
    )


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve())
