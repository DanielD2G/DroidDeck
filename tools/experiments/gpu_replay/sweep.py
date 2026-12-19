"""Parallel compiler experiments. These tools do not time GPU execution."""

import json
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pipeline_vulkan import digest

from .extract import SOURCE

PASSES = (
    "simplify-instructions",
    "redundancy-elimination",
    "ccp",
    "if-conversion",
    "eliminate-dead-code-aggressive",
    "vector-dce",
    "combine-access-chains",
)


def parser(actions):
    cmd = actions.add_parser("sweep", help="screen shaders in parallel on the host, without ADB or Steam")
    cmd.add_argument("source", type=Path, help="original vs.spv")
    cmd.add_argument("--out", required=True, type=Path)
    cmd.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    cmd.add_argument("--count", type=int, default=30)
    cmd.add_argument("--tools", type=Path, help="NDK shader-tools directory for SPIR-V")
    cmd.add_argument("--timeout", type=int, default=90)


def run(command, folder, timeout):
    with (folder / "compiler.log").open("ab") as log:
        subprocess.run(command, cwd=folder, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=timeout)


def spirv(args, folder, case):
    flags = [f"--{p}" for i, p in enumerate(PASSES) if case & (1 << i)]
    output = folder / "vs.spv"
    if case:
        run(
            [
                args.opt,
                "--scalar-block-layout",
                "--target-env=vulkan1.3",
                *flags,
                "--compact-ids",
                args.source,
                "-o",
                output,
            ],
            folder,
            args.timeout,
        )
    else:
        shutil.copyfile(args.source, output)
    run([args.val, "--scalar-block-layout", "--target-env", "vulkan1.3", output], folder, args.timeout)
    return dict(id=case, flags=flags, sha256=digest(output), bytes=output.stat().st_size)


def execute(args):
    if not 1 <= args.jobs <= 32 or not 1 <= args.timeout <= 600:
        raise ValueError("require 1-32 workers and 1-600 seconds")
    args.source = args.source.resolve(strict=True)
    args.out = args.out.resolve()
    if not 1 <= args.count <= 127 or digest(args.source) != SOURCE:
        raise ValueError("expected the captured vs.spv and 1-127 candidates")

    def tool(name):
        if args.tools:
            return (args.tools / name).resolve(strict=True)
        found = shutil.which(name)
        if found:
            return Path(found).resolve()
        ndk = Path.home() / "Library/Android/sdk/ndk"
        paths = sorted(ndk.glob("*/shader-tools/darwin-*/" + name))
        if not paths:
            raise ValueError("set --tools to a directory containing spirv-opt and spirv-val")
        return paths[-1]

    args.opt, args.val = tool("spirv-opt"), tool("spirv-val")
    binaries = [args.opt, args.val]
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    started = time.monotonic()

    def process(i):
        folder = args.out / f"case-{i:03d}"
        folder.mkdir(mode=0o700)
        try:
            return spirv(args, folder, i)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return {"id": i, "error": str(exc)}

    control = process(0)
    if "error" in control:
        raise ValueError(f"invalid reference, see {args.out}/case-000/compiler.log")
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(process, range(1, args.count + 1)))
    field = "sha256"
    seen = {control[field]: 0}
    cases = [dict(name="control", mode="sysmem")]
    for row in rows:
        if "error" in row:
            continue
        if row[field] in seen:
            row["duplicateOf"] = seen[row[field]]
            continue
        seen[row[field]] = row["id"]
        name = f"case-{row['id']:03d}"
        cases.append(dict(name=name, mode="sysmem", shader=name + "/vs.spv"))
    failures = sum("error" in row for row in rows)
    summary = dict(
        stage="spirv",
        candidates=len(rows),
        jobs=args.jobs,
        uniqueAlternatives=len(seen) - 1,
        errors=failures,
        elapsedSeconds=round(time.monotonic() - started, 3),
    )
    report = dict(
        summary=summary,
        source=digest(args.source),
        binaries={p.name: digest(p) for p in binaries},
        control=control,
        results=rows,
    )
    (args.out / "summary.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(summary))
    if failures:
        raise ValueError("candidate failures, see summary.json")
    (args.out / "cases.json").write_text(json.dumps(cases, indent=2))
