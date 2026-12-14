"""Run a trusted GFXReconstruct workload inside a local DroidDeck rootfs."""

import hashlib
import json
import re
import subprocess
from uuid import uuid4

PLAY = """
from pathlib import Path
import os,sys,time,subprocess,hashlib,json,tempfile,shutil
player,trace,player_sha,trace_sha,driver,count=sys.argv[1:]
def digest(path):
    h=hashlib.sha256()
    with open(path,'rb') as stream:
        for chunk in iter(lambda:stream.read(1048576),b''):h.update(chunk)
    return h.hexdigest()
with tempfile.TemporaryDirectory(dir='/root/.cache') as folder:
    binary=Path(folder)/'gfxrecon-replay'
    shutil.copyfile(player,binary)
    binary.chmod(0o700)
    if digest(binary)!=player_sha or digest(trace)!=trace_sha:
        raise ValueError('workload transfer mismatch')
    runs=[]
    for _ in range(int(count)):
        tracefile=str(Path(folder)/str(_))+"-%p-%i.csv"
        start=time.monotonic_ns()
        r=subprocess.run([binary,'--wsi','headless',trace],env=dict(os.environ,VK_DRIVER_FILES=driver,
                VK_ICD_FILENAMES=driver,MESA_GPU_TRACES="print_csv",MESA_GPU_TRACEFILE=tracefile,TU_GPU_TRACEPOINT="cmd_buffer"),cwd=folder,text=True,capture_output=True,timeout=60)
        log=r.stdout+'\\n'+r.stderr
        elapsed=time.monotonic_ns()-start
        completed=0
        for path in Path(folder).glob(str(_)+"-*.csv"):
            with path.open() as fp:
                completed+=sum(",end_cmd_buffer," in line for line in fp)
        runs.append(dict(completedCommands=completed,elapsedNs=elapsed,exitCode=r.returncode,log=log[-1500:]))
        if not completed or r.returncode or 'FATAL' in log or 'ERROR' in log:break
    print(json.dumps(runs))
"""


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def replay(device, args):
    if device("state")["session"]["phase"] != "IDLE":
        raise ValueError("replay needs IDLE")
    if not re.fullmatch("[A-Za-z0-9_.]+", args.package) or not args.driver.startswith("/"):
        raise ValueError("invalid package or guest driver path")
    base = f"/sdcard/Android/data/{args.package}/files/dd-replay-{uuid4().hex}"
    adb = ["adb", "-s", device.serial]
    files = []
    hashes = [digest(f) for f in (args.player, args.trace)]
    try:
        for src, suffix in ((args.player, ".bin"), (args.trace, ".gfxr")):
            files.append(base + suffix)
            subprocess.run([*adb, "push", src, files[-1]], check=True, stdout=subprocess.DEVNULL)
        runs = device.native(
            PLAY, *files, *hashes, args.driver, str(args.repeat), timeout=65 * args.repeat + 15
        )
    finally:
        if files:
            subprocess.run([*adb, "shell", "rm", "-f", *files], check=True)
    print(
        json.dumps(
            dict(
                playerSha256=hashes[0],
                traceSha256=hashes[1],
                driver=args.driver,
                runs=runs,
                scope="whole process time including initialization; no image verification or FPS estimate",
            ),
            indent=2,
        )
    )
    if len(runs) != args.repeat or any(
        not r["completedCommands"] or r["exitCode"] or "ERROR" in r["log"] or "FATAL" in r["log"] for r in runs
    ):
        raise SystemExit("Vulkan replay failed")
