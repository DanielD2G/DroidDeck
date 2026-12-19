"""Check one positive and two negative SSBO cases with the Turnip DRM shim."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def stats(probe, binary, manifest):
    env = dict(os.environ, VK_DRIVER_FILES=str(manifest), MESA_SHADER_CACHE_DISABLE="true")
    txt = subprocess.check_output([probe, binary, "0:7", "1:7"], env=env, text=True)
    return {key: int(value) for key, value in (line.split("=") for line in txt.splitlines())
            if key != "compileNs"}


def check(probe, control, candidate):
    with tempfile.TemporaryDirectory() as tmp:
        for kind in ("BOUND", "CONDITIONAL", "VARYING"):
            binary = Path(tmp) / "shader.spv"
            subprocess.run(["glslangValidator", "-V", "-D" + kind, Path(__file__).with_name("bound.comp"),
                            "-o", binary], check=True)
            a, b = (stats(probe, binary, path) for path in (control, candidate))
            if a["cat5 instructions"] != 3:
                raise ValueError(f"{kind} must start with 3 main-program reads")
            if kind == "BOUND":
                if (b["cat5 instructions"] != 0 or b["Early preamble"] or
                        b["Preamble Instruction Count"] <= a["Preamble Instruction Count"] or
                        b["Instruction Count"] >= a["Instruction Count"]):
                    raise ValueError(f"failed to hoist reads safely: {b}")
            elif a != b:
                raise ValueError(f"{kind} affected by hoist: {a} vs {b}")
            print(kind, a["Instruction Count"], b["Instruction Count"])


if __name__ == "__main__":
    check(*(Path(name).resolve(strict=True) for name in sys.argv[1:]))
