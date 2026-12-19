import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

base, manifest = sys.argv[1:]
spec = json.loads(manifest)


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for part in iter(lambda: f.read(1024**2), b""):
            h.update(part)
    return h.hexdigest()


with tempfile.TemporaryDirectory(dir="/root/.cache") as temp:
    root = Path(temp)
    for key, val in spec["files"].items():
        dest = root / key
        shutil.copyfile(base + "-" + key, dest)
        if sha(dest) != val:
            raise ValueError("digest mismatch: " + key)
    driver = Path(spec["driver"])
    library = driver.parent / json.loads(driver.read_text())["ICD"]["library_path"]
    control = sha(library)
    runs = []
    probes = {}
    for index in spec["order"]:
        case = spec["cases"][index]
        icd = driver
        if "library" in case:
            library_path = root / case["library"]
            icd = root / "candidate.json"
            icd.write_text(
                json.dumps(
                    {
                        "file_format_version": "1.0.0",
                        "ICD": {"library_path": str(library_path), "api_version": "1.3.0"},
                    }
                )
            )
        else:
            library_path = library
        env = dict(
            os.environ,
            VK_DRIVER_FILES=str(icd),
            VK_ICD_FILENAMES=str(icd),
            VK_LOADER_LAYERS_DISABLE="~implicit~",
            DISABLE_GAMESCOPE_WSI="1",
            TU_DEBUG=case["mode"],
            DD_DRAW_LOOPS=str(spec["loops"]),
            DD_ICD_LIBRARY=str(library_path),
            DD_SHADER=case.get("shader", "vs.spv"),
        )
        for key in (
            "MESA_GPU_TRACES",
            "MESA_GPU_TRACEFILE",
            "DD_DRAW_CAPTURE",
            "DD_MERGE_STREAMS",
            "TU_DEBUG_FILE",
        ):
            env.pop(key, None)
        env.pop("DD_MRT", None)
        if spec["mrt"]:
            env["DD_MRT"] = "1"
        if case.get("merge"):
            env["DD_MERGE_STREAMS"] = "1"
        if index not in probes:
            trace = dict(
                env,
                MESA_GPU_TRACES="print_csv",
                MESA_GPU_TRACEFILE=str(root / "%p-%i.csv"),
                TU_GPU_TRACEPOINT="cmd_buffer,render_pass,draw",
            )
            subprocess.run(
                ["/usr/bin/python3", "-u", "-c", spec["entry"], "2"],
                env=trace,
                cwd=root,
                stdout=subprocess.DEVNULL,
                check=True,
                timeout=40,
            )
            text = ""
            for csv in root.glob("*.csv"):
                text += csv.read_text()
                csv.unlink()
            probes[index] = dict(
                vs=sorted(set(re.findall(r"vs_sha1=([0-9a-f]{64})", text))),
                modes=sorted(set(re.findall(r"tiledRender=(true|false)", text))),
            )
        proc = subprocess.run(
            ["/usr/bin/python3", "-u", "-c", spec["entry"], str(spec["repeat"])],
            env=env,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=40,
        )
        runs.append(dict(index=index, code=proc.returncode, out=proc.stdout, err=proc.stderr[-2000:]))
        if proc.returncode:
            break
    dest = Path(base + "-runs.json")
    with dest.open("x") as f:
        json.dump({"driver": control, "runs": runs, "probes": probes}, f)
    dest.chmod(0o644)
    print(json.dumps(sha(dest)))
