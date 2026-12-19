"""Build an IR3 NIR test against a local, trusted Mesa Ninja build."""

import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


def run(build, name="subgroup"):
    if name not in ("subgroup", "record", "lanes", "wave-div", "shared3", "square", "common", "rows"):
        raise ValueError("unknown IR3 test")
    test = Path(__file__).with_name(f"{name}.c").resolve()
    commands = json.loads((build / "compile_commands.json").read_text())
    compile_c, = (shlex.split(row["command"]) for row in commands if row["file"].endswith("/ir3_nir.c"))
    target = "src/freedreno/ir3/ir3_delay_test"
    steps = subprocess.check_output(
        ["ninja", "-t", "commands", target], text=True, cwd=build,
    )
    link = shlex.split(steps.splitlines()[-1])
    if link[1:3] != ["-o", target] or not link[3].endswith("tests_delay.c.o"):
        raise RuntimeError("unexpected link command")
    with tempfile.TemporaryDirectory() as tmp:
        obj = str(Path(tmp) / f"{name}.o")
        exe = str(Path(tmp) / name)
        args = compile_c[:compile_c.index("-o")]
        if "-MD" in args:
            args = args[:args.index("-MD")]
        subprocess.run([*args, "-o", obj, "-c", test], cwd=build, check=True)
        subprocess.run([link[0], "-o", exe, obj, *link[4:]], cwd=build, check=True)
        subprocess.run([exe], check=True)


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(), *sys.argv[2:])
