"""Identity-preserving joins for Android display and CPU samples."""

from bisect import bisect_right
from collections import Counter, defaultdict
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

import turnip_pacing

DISPLAY_SQL = """
with latch as (
  select s.ts latch_ns,s.name label,cast(substr(a.name,8) as int) token,a.ts commit_ns,a.track_id
  from slice s join ancestor_slice(s.id) a
  join thread_track tt on tt.id=s.track_id join thread t using(utid) join process p using(upid)
  where p.name='/system/bin/surfaceflinger' and s.name glob 'latchBuffer droiddeck_wayland_game#*'
    and a.name glob 'commit [0-9]*'
)
select l.*,c.ts composite_ns,c.dur composite_dur,t.ts + t.dur present_ns,t.present_type,t.gpu_composition
from latch l left join slice c on c.name='composite '||l.token and c.track_id=l.track_id
left join actual_frame_timeline_slice t on t.display_frame_token=l.token
  and t.layer_name is null and t.dur>0 order by l.latch_ns
"""


def display(window, records, layer, session, uncertainty):
    by_end = defaultdict(list)
    tokens, buffers = Counter(), Counter()
    tolerance = 1000 + uncertainty
    for row in records:
        match = re.fullmatch(r"latchBuffer (droiddeck_wayland_game#\d+) - (\d+)", row["label"])
        if not match or match[1] != layer:
            continue
        token, number = int(row["token"]), int(match[2])
        tokens[token] += 1
        buffers[number] += 1
        if not row["present_ns"].isdigit() or not row["composite_ns"].isdigit():
            continue
        present = int(row["present_ns"])
        index = bisect_right(window.edges, present - tolerance - 1)
        if index < 1 or index >= len(window.edges) or abs(window.edges[index] - present) > tolerance:
            continue
        if index + 1 < len(window.edges) and window.edges[index + 1] <= present + tolerance:
            continue
        by_end[index].append((row, token, number))
    times = []
    composition = Counter()
    for i, frame in enumerate(window.frames, 1):
        if len(by_end[i]) != 1:
            continue
        row, token, number = by_end[i][0]
        if tokens[token] != 1 or buffers[number] != 1 or token <= 0:
            continue
        commit, latch, composite, end = (
            int(row[k]) for k in ("commit_ns", "latch_ns", "composite_ns", "present_ns")
        )
        if not commit <= latch <= composite <= end:
            continue
        frame["displayId"] = f"{session}/{layer}/{number}"
        frame["surface"] = dict(
            buffer=number,
            token=token,
            commitNs=commit,
            latchNs=latch,
            compositeNs=composite,
            presentNs=end,
            timelineDeltaNs=end - frame["endBootNs"],
            type=row["present_type"],
        )
        flag = row.get("gpu_composition")
        if flag in ("0", "1"):
            frame["surface"]["gpuComposition"] = flag == "1"
            composition[flag] += 1
        times.append(end - latch)
    return dict(
        matched=len(times),
        displayGpuComposition=dict(yes=composition["1"], no=composition["0"], unknown=len(times) - sum(composition.values())),
        unmatched=len(window.frames) - len(times),
        toleranceNs=tolerance,
        latchToPresentMs=turnip_pacing.stats(times) if times else None,
    )


def record_cpu(serial, folder, pid, hz, seconds):
    package = os.environ.get("DROIDDECK_PACKAGE", "com.droiddeck.launcher")
    if not re.fullmatch(r"[A-Za-z0-9_.]+", package) or type(pid) is not int or pid <= 0:
        raise ValueError("invalid package or process")
    remote = f"/data/local/tmp/dd-perf-{uuid4().hex}.data"
    adb = ["adb", "-s", serial, "shell"]
    with (folder / "simpleperf.log").open("xb") as log:
        try:
            subprocess.run(
                [
                    *adb,
                    "simpleperf",
                    "record",
                    "--app",
                    package,
                    "-p",
                    str(pid),
                    "--clockid",
                    "boottime",
                    "-e",
                    "cpu-clock:u",
                    "-f",
                    str(hz),
                    "--duration",
                    str(seconds),
                    "-o",
                    remote,
                ],
                check=True,
                timeout=seconds + 40,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            with (folder / "cpu.samples").open("xb") as out:
                subprocess.run(
                    [*adb, "simpleperf", "report-sample", "-i", remote],
                    stdout=out,
                    stderr=log,
                    check=True,
                    timeout=90,
                )
        finally:
            subprocess.run([*adb, "rm", "-f", remote], check=True, timeout=10)


def parse_cpu(lines):
    totals = current = None
    rows = []
    for line in lines:
        if not line.startswith(" "):
            current = {}
            if line.strip() == "sample:":
                rows.append(current)
            if line.strip() == "lost_situation:":
                totals = current
            continue
        key, sep, value = line.strip().partition(": ")
        if sep and current is not None:
            current[key] = value
    if not rows or not totals or int(totals["sample_count"]) != len(rows) or int(totals["lost_count"]):
        raise ValueError("missing, truncated or lost simpleperf samples")
    return rows


def cpu(window, lines, tids, jit=(), resolver=None):
    ranges = [tuple(int(a, 16) for a in pair.split("-")) for pair in jit]
    modules = Counter()
    symbols = Counter()
    indexed = resolved = outside = other = 0
    rows = parse_cpu(lines)
    for r in rows:
        if r["event_type"] != "cpu-clock:u":
            raise ValueError("unexpected simpleperf event")
        stamp = int(r["time"])
        tid = int(r["thread_id"])
        i = bisect_right(window.edges, stamp) - 1
        if not 0 <= i < len(window.frames):
            outside += 1
            continue
        if tid not in tids:
            other += 1
            continue
        module = Path(r.get("file", "")).name or "[unknown]"
        if module == "unknown" and any(a <= int(r["vaddr_in_file"], 16) < b for a, b in ranges):
            module = "FEXMemJIT"
        symbol = r.get("symbol", "")
        if not symbol or symbol.startswith(("*", "[unknown]", "0x")):
            addr = r.get("vaddr_in_file", "?")
            symbol = (
                resolver.lookup(r.get("file"), int(addr, 16))
                if resolver and re.fullmatch("[a-fA-F0-9]+", addr)
                else None
            )
            if symbol:
                indexed += 1
                resolved += 1
            else:
                symbol = "+0x" + addr
        else:
            resolved += 1
        modules[module] += 1
        symbols[module, symbol] += 1
        window.frames[i].setdefault("cpuSamples", Counter())[module] += 1
    return dict(
        indexed=indexed,
        samples=sum(modules.values()),
        outside=outside,
        unknownThread=other,
        resolved=resolved,
        modules=dict(modules.most_common()),
        hotspots=[dict(module=m, symbol=s, samples=n) for (m, s), n in symbols.most_common(60)],
    )
