"""Collect bounded, launch-scoped Turnip and VKD3D sidecars."""

import gzip
import json
import os
import re
import subprocess
from uuid import uuid4

import pipeline_capture
import pipeline_profile

DRIVER = """
import hashlib,json,os,sys
from pathlib import Path
manifest=Path(sys.argv[1])
library=(manifest.parent/json.loads(manifest.read_text())['ICD']['library_path']).resolve(strict=True)
st=library.stat()
if len(sys.argv)>2:
    maps=Path('/proc',sys.argv[2],'maps').read_text().splitlines()
    def matches(line):
        _,perms,_,device,inode,*_=line.split(None,5)
        major,minor=map(lambda x:int(x,16),device.split(':'))
        return 'x' in perms and int(inode)==st.st_ino and os.makedev(major,minor)==st.st_dev
    if not any(map(matches,maps)):
        raise RuntimeError('requested ICD library not mapped in game')
print(json.dumps(dict(manifest=str(manifest),library=str(library),sha256=hashlib.sha256(library.read_bytes()).hexdigest())))
"""

SNAPSHOT = """
from pathlib import Path
import json,sys
base,pid,queue=sys.argv[1:]
paths=list(Path(base).glob(pid+"-*.csv"))+[Path(queue)]
print(json.dumps({str(p):[p.stat().st_ino,p.stat().st_size] for p in paths if p.is_file()}))
"""
EXPORT = """
import sys,os,gzip,hashlib,json
path,inode,start,end,temp=sys.argv[1:]
with open(path,"rb") as src:
    if os.fstat(src.fileno()).st_ino!=int(inode):
        raise ValueError("source rotated")
    src.seek(int(start))
    with open(temp,"xb") as dst,gzip.GzipFile(fileobj=dst,mode="wb",compresslevel=1) as fp:
        left=int(end)-int(start)
        while left:
            buf=src.read(min(left,1048576))
            if not buf: raise ValueError("truncated source")
            fp.write(buf)
            left-=len(buf)
os.chmod(temp,0o644)
with open(temp,"rb") as f:
    h=hashlib.sha256()
    for chunk in iter(lambda:f.read(1048576),b""): h.update(chunk)
print(json.dumps(h.hexdigest()))
"""
CLEAN = """
from pathlib import Path
import json,re,sys
root,queue=map(Path,sys.argv[1:])
paths=list(root.iterdir())
if any(not (re.fullmatch(r"[0-9]+-[0-9]+[.]csv",f.name) or f.name=="%p-%i.csv") or not f.is_file() for f in paths):
    raise ValueError("unexpected files in trace directory")
for f in paths: f.unlink()
root.rmdir()
queue.unlink(missing_ok=True)
print("true")
"""


def trim(src, dst, kind):
    with gzip.open(src, "rb") as f, gzip.open(dst, "xb", compresslevel=1) as out:
        f.readline()
        previous = None
        active = None
        count = 0
        for line in f:
            if previous is not None:
                if kind == "queue":
                    out.write(previous)
                    count += 1
                elif b",start_cmd_buffer," in previous:
                    if active is not None:
                        raise ValueError("nested command")
                    active = [previous]
                elif active is not None:
                    active.append(previous)
                    if b",end_cmd_buffer," in previous:
                        out.writelines(active)
                        count += 1
                        active = None
            previous = line
    if not count:
        raise ValueError("no complete sidecar records")


def transfer(device, dest, kind, path, before, after):
    inode, start = before[path]
    new_inode, end = after[path]
    if inode != new_inode or not 0 < start < end:
        raise ValueError("missing, rotated or empty trace")
    package = os.environ["DROIDDECK_PACKAGE"]
    if not re.fullmatch(r"[a-zA-Z0-9_.]+", package):
        raise ValueError("invalid package")
    temp = f"/sdcard/Android/data/{package}/files/dd-trace-{uuid4().hex}.gz"
    sha = device.native(EXPORT, path, str(inode), str(start), str(end), temp)
    from pipeline_vulkan import digest

    raw = dest / (kind + "-raw.gz")
    try:
        subprocess.run(["adb", "-s", device.serial, "pull", temp, raw], check=True, timeout=100)
        if digest(raw) != sha:
            raise ValueError("trace transfer failed")
    finally:
        device.native("import os,sys;os.unlink(sys.argv[1]);print('true')", temp)
    output = dest / (kind + ".gz")
    trim(raw, output, kind)
    return output


def run(device, args, steps, dest, cfg):
    if args.app <= 0 or device("state")["session"]["phase"] != "IDLE":
        raise ValueError("run requires a Steam app ID and an idle session")
    if args.deep and not args.close:
        raise ValueError("pass --close to bound trace growth and stop the launched session")
    if any(cmd[0] in {"start", "stop", "launch", "quit"} for cmd in steps):
        raise ValueError("session commands belong in batch, outside a capture")
    token = "dd-trace-" + uuid4().hex
    base = "/root/.cache/" + token
    queue = f"/root/.local/share/Steam/steamapps/compatdata/{args.app}/pfx/drive_c/{token}.json"
    env = device("env", "list")
    if env["pending"] or env["pendingOverrides"]:
        raise ValueError("pending session overrides")
    driver = getattr(args, "driver", None)
    overrides = []
    if driver is not None:
        if not args.close or not re.fullmatch(r"/[a-zA-Z0-9_./+-]+[.]json", driver):
            raise ValueError("pass --close with an absolute guest ICD manifest")
        requested = device.native(DRIVER, driver)
        overrides = [f"{key}={driver}" for key in ("DD_VK_DRIVER", "VK_DRIVER_FILES", "VK_ICD_FILENAMES")]
    if args.deep:
        (dest / "paths.json").write_text(json.dumps([base, queue]))
        device.native("import sys,os;os.mkdir(sys.argv[1],0o700);print('true')", base)
        overrides += [
            "MESA_GPU_TRACES=print_csv",
            f"MESA_GPU_TRACEFILE={base}/%p-%i.csv",
            "TU_GPU_TRACEPOINT=cmd_buffer,render_pass,compute,compute_indirect,clear_blit",
            f"VKD3D_QUEUE_PROFILE=C:/{token}.json",
            "VKD3D_QUEUE_PROFILE_ABSOLUTE=1",
        ]
    if overrides:
        pending = device("env", "set", *overrides)
    try:
        device("start", "steam", "--wait", "--timeout", "120")
    except Exception:
        if overrides and device("state")["session"]["phase"] == "IDLE":
            current = device("env", "list")
            if current["pending"] == pending["pending"] and not current["pendingOverrides"]:
                device("env", "clear", "next")
                if args.deep:
                    device.native(CLEAN, base, queue)
        raise
    sid = device("state")["session"]["id"]
    target = str(args.app)

    def check():
        identity = pipeline_capture.focused(device("state"), device("focus")["displays"])
        if identity["app"] != args.app or identity["sessionId"] != sid:
            raise ValueError("focus changed")
        return identity

    def owns_focus():
        session = device("state")["session"]
        return session["id"] == sid and session["focus"]["focusedApp"] == args.app

    engine = None

    def set_engine(value):
        device("drawer", "open", "framegen")
        try:
            result = device("settings", "set", "--here", "--tag", "setting-frame-generation-engine", value)
            if result["setting"]["value"] != value:
                raise ValueError("frame generation setting not applied")
            return result
        finally:
            device("drawer", "close")

    captured = False
    try:
        device("launch", target, "--wait", "--timeout", "120")
        device("wait", "frames", "--count", "120", "--timeout", "90")
        if args.real_frames:
            check()
            engine = set_engine("Off")["previous"]
            (dest / "engine.json").write_text(json.dumps(dict(previous=engine)))
        for step in steps:
            device(*step)
        identity = check()
        if driver is not None:
            if requested != device.native(DRIVER, driver, str(identity["pid"])):
                raise ValueError("driver changed after launch")
            (dest / "driver.json").write_text(json.dumps(requested))
        if args.deep:

            def snapshot():
                return device.native(SNAPSHOT, base, str(identity["pid"]), queue)

            before = snapshot()
            device("wait", "frames", "--count", "40", "--timeout", "30")
        pipeline_capture.capture(cfg)
        if identity != check() or identity != pipeline_profile.read(cfg.out / "before.json"):
            raise ValueError("changed game or output")
        if args.deep:
            device("wait", "frames", "--count", "40", "--timeout", "30")
            after = snapshot()
            (dest / "offsets.json").write_text(json.dumps([before, after]))
        captured = True
    finally:
        # A crash dialog can belong to the same Steam app without a fullscreen game window.
        if engine and engine != "Off" and owns_focus():
            (dest / "restored.json").write_text(json.dumps(set_engine(engine)))
        if args.close and owns_focus():
            if not device("quit", target)["remaining"]:
                device("stop")
                device("wait", "idle", "--timeout", "60")
                if args.deep and not captured:
                    device.native(CLEAN, base, queue)
    sidecars = {}
    if args.deep:
        if device("state")["session"]["phase"] != "IDLE":
            raise ValueError("session changed; check paths.json for remaining traces")
        active = [p for p in before if p != queue and p in after and after[p][1] > before[p][1]]
        if len(active) > 1:
            raise ValueError("multiple active Turnip contexts")
        if active:
            sidecars["turnip"] = transfer(device, dest, "turnip", active[0], before, after)
        if queue in before and queue in after and after[queue][1] > before[queue][1]:
            sidecars["queue"] = transfer(device, dest, "queue", queue, before, after)
        from pipeline_vulkan import digest

        (dest / "sidecars.sha256.json").write_text(json.dumps({k: digest(v) for k, v in sidecars.items()}))
        device.native(CLEAN, base, queue)
        (dest / "sources.json").write_text(json.dumps({k: v.name for k, v in sidecars.items()}))
    return sidecars
