"""Intersect measured time spans with actual game-layer presentation intervals."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
from itertools import accumulate
import json
import os
from statistics import mean, median
from math import isfinite
from pathlib import Path
import shutil
import subprocess
import tempfile

import pacing_compare
import pipeline_detail
import pipeline_replay
import pipeline_links
import pipeline_symbols
import pipeline_uid
import pipeline_validate
import turnip_pacing
import vkd3d_queue


def read(path):
    return json.loads(path.read_bytes())


def query(tp, trace, sql):
    with tempfile.TemporaryFile(mode="w+t") as out:
        p = subprocess.run([tp, "query", "--no-agent", trace, sql], stdout=out, stderr=subprocess.PIPE)
        if p.returncode:
            raise ValueError(p.stderr.decode(errors="replace"))
        out.seek(0)
        yield from csv.DictReader(out)


def clocks(rows):
    offsets = [int(row["offset"]) for row in rows]
    if not offsets or max(offsets) - min(offsets) > 1000:
        raise ValueError("unstable or absent MONOTONIC to BOOTTIME offset")
    return (min(offsets) + max(offsets)) // 2, max(offsets) - min(offsets)


def gpu_clock(pre, post):
    if not pre or not post or pre[-1]["endNs"] >= post[0]["startNs"]:
        raise ValueError("need KGSL calibration before and after")
    lo = max(s["gpuToBootNs"] - s["uncertaintyNs"] for s in pre + post)
    hi = min(s["gpuToBootNs"] + s["uncertaintyNs"] for s in pre + post)
    if lo > hi:
        raise ValueError("inconsistent KGSL calibration")
    return (lo + hi) // 2, (hi - lo + 1) // 2


class Windows:
    def __init__(self, pacing, offset, lo, hi, diagnostic=False):
        identity, end, intervals = pacing_compare.read_run(pacing, allow_refresh_change=diagnostic)
        series = pacing["sampledPresents"]
        leads = series.get("readyToPresentNs", [None] * len(intervals))
        if len(leads) != len(intervals):
            raise ValueError("missing presentation entries")
        if any(v is not None and (type(v) is not int or v < 0) for v in leads):
            raise ValueError("invalid ready times")
        first = end - sum(intervals)
        self.staleReady = 0
        leads = list(leads)
        for i, ts in enumerate(accumulate(intervals, initial=first)):
            if i and leads[i - 1] is not None and ts - leads[i - 1] <= first:
                leads[i - 1] = None
                self.staleReady += 1
        self.target = identity["targetFps"]
        self.refresh = series["refreshPeriodsNs"]
        self.gaps = []
        self.edges = []
        self.frames = []
        start = end + offset - sum(intervals)
        for i, stop in enumerate(accumulate(intervals, initial=start)):
            if i and start >= lo and stop <= hi:
                if self.frames and leads[i - 2] is not None and leads[i - 1] is not None:
                    ready_interval = stop - start + leads[i - 2] - leads[i - 1]
                else:
                    ready_interval = None
                self.edges.append(start)
                self.frames.append(
                    dict(
                        index=i,
                        endBootNs=stop,
                        intervalNs=stop - start,
                        readyToPresentNs=leads[i - 1],
                        readyIntervalNs=ready_interval,
                        ns=Counter(),
                    )
                )
            start = stop
        if not self.frames:
            raise ValueError("no complete presentation intervals in trace")
        self.edges.append(self.frames[-1]["endBootNs"])

    def intersect(self, start, stop):
        if stop < start:
            raise ValueError("negative span")
        index = max(0, bisect_right(self.edges, start) - 1)
        while index < len(self.frames) and self.edges[index] < stop:
            ns = min(stop, self.edges[index + 1]) - max(start, self.edges[index])
            if ns > 0:
                yield self.frames[index], ns
            index += 1

    def add(self, start, stop, key):
        total = 0
        for frame, duration in self.intersect(start, stop):
            frame["ns"][key] += duration
            total += duration
        return total

    def report(self):
        rows = self.frames
        late = [r for r in rows if (r["intervalNs"] - 1_000_000) * self.target > 10**9]
        rest = [r for r in rows if (r["intervalNs"] - 1_000_000) * self.target <= 10**9]
        spans = sorted({k for r in rows for k in r["ns"]})

        def group(items):
            if not items:
                return None
            total = sum(r["intervalNs"] for r in items)
            leads = [r["readyToPresentNs"] for r in items if r["readyToPresentNs"] is not None]
            ready = [r["readyIntervalNs"] for r in items if r["readyIntervalNs"] is not None]
            sums = {key: sum(r["ns"][key] for r in items) for key in spans}
            return dict(
                count=len(items),
                intervalMs=turnip_pacing.stats(r["intervalNs"] for r in items),
                readySamples=len(leads),
                readyIntervalMs=turnip_pacing.stats(ready) if ready else None,
                readyToPresentMs=turnip_pacing.stats(leads) if leads else None,
                meanMs={k: round(v / len(items) / 1e6, 5) for k, v in sums.items()},
                perWallSecondMs={k: round(1000 * v / total, 4) for k, v in sums.items()},
            )

        return dict(
            staleReadyEntries=self.staleReady,
            all=group(rows),
            late=group(late),
            other=group(rest),
            fromBootNs=self.edges[0],
            toBootNs=self.edges[-1],
            targetFps=self.target,
            refreshPeriodsNs=self.refresh,
            presentationsPerSecond=round(len(rows) * 1e9 / (self.edges[-1] - self.edges[0]), 4),
        )


def role(game, pid, proc, tid, name):
    n = name.lower()
    if pid == game:
        if tid == pid:
            return "game.main"
        for prefix, label in [
            ("vkd3d", "vkd3d"),
            ("dxvk", "dxvk"),
            ("fex:", "fex"),
            ("zr-worker", "zram"),
            ("wine_", "wine"),
            ("submitthread", "submit"),
            ("proxysetsync", "sync"),
            ("jobworker", "worker"),
            ("faudio", "audio"),
            ("directstorage", "storage"),
        ]:
            if n.startswith(prefix):
                return f"game.{label}.{name}"
        return "game.other"
    if proc == "gamescope":
        return "gamescope." + name
    if proc.endswith("/surfaceflinger"):
        return "android.surfaceflinger"
    if n.startswith(("inputreader", "inputdispatcher", "pad-motion", "steam-controlle")):
        return "input." + name
    if n.startswith(("kgsl", "adreno")):
        return "kernel.gpu"
    if n.startswith(("kswapd", "kcompactd", "zram")):
        return "kernel.memory"
    if "wineserver" in proc:
        return "wine.server"
    if "pipewire" in proc or "directaudiorelay" in proc:
        return "audio"
    if proc.startswith("com.") and "droiddeck" in proc:
        return "android." + (name if n in ("renderthread", "frame-gen", "droiddeck-vsync") else "app")
    if "steam" in proc.lower():
        return "steam"
    return "guest.other"


def handoff(window, signals, submits, main):
    if len(signals) < 2 or not submits:
        return None
    signals.sort()
    submits.sort()
    main.sort()
    ends = [b for _, b, _ in main]
    observed = []
    for start, end in zip(signals, signals[1:]):
        index = bisect_right(submits, start)
        if index == len(submits) or submits[index] >= end:
            continue
        stop = submits[index]
        states = Counter()
        j = bisect_right(ends, start)
        while j < len(main) and main[j][0] < stop:
            a, b, state = main[j]
            states[state] += min(b, stop) - max(a, start)
            j += 1
        if sum(states.values()) == stop - start:
            window.add(start, stop, "handoff.fenceWakeToSubmitWake")
            observed.append(
                dict(
                    period=end - start,
                    elapsed=stop - start,
                    mainRunning=states["Running"],
                    mainRunnable=states["R"] + states["R+"],
                    mainSleeping=states["S"],
                )
            )
    return dict(
        cycles=len(signals) - 1,
        matched=len(observed),
        ms={k: turnip_pacing.stats(s[k] for s in observed) for k in observed[0]} if observed else None,
    )


def scheduler(window, query_db, game):
    processes = list(query_db(f"select upid,uid from process where pid={game}"))
    if len(processes) != 1 or not processes[0]["uid"].isdigit():
        raise ValueError("missing or reused game PID")
    uid = int(processes[0]["uid"])
    threads = {}
    for r in query_db(f"""select t.utid,t.tid,t.name,coalesce(p.pid,0) pid,p.name proc
        from thread t left join process p using(upid)
        where p.uid={uid} or p.name='/system/bin/surfaceflinger'
        or t.name in ('InputReader','InputDispatcher') or t.name glob 'kgsl*'
        or t.name glob 'adreno*' or t.name glob 'kswapd*' or t.name glob 'kcompactd*'"""):
        threads[int(r["utid"])] = (role(game, int(r["pid"]), r["proc"], int(r["tid"]), r["name"]), r)
    frequency = defaultdict(list)
    for row in query_db("""select c.ts,cast(c.value as int) khz,t.cpu from counter c
            join cpu_counter_track t on t.id=c.track_id where t.name='cpufreq' order by c.ts"""):
        frequency[row["cpu"]].append((int(row["ts"]), int(row["khz"])))
    by_core = defaultdict(Counter)
    signals, submits, main = [], [], []
    chains = []
    waking = defaultdict(list)
    cpu = Counter()
    gaps = Counter()
    ends = [b for _, b in window.gaps]
    keys = ",".join(map(str, threads))
    for r in query_db(f"""select utid,ts,dur,state,waker_utid,io_wait,cpu from thread_state
        where utid in ({keys}) and dur>0 and ts < {window.edges[-1]} and ts+dur > {window.edges[0]}"""):
        utid, start, dur = int(r["utid"]), int(r["ts"]), int(r["dur"])
        label, _ = threads[utid]
        state = r["state"]
        if label.startswith("game.") and window.edges[0] <= start and start + dur <= window.edges[-1]:
            chains.append(
                (
                    utid,
                    start,
                    start + dur,
                    state,
                    int(r["waker_utid"]) if r.get("waker_utid", "").isdigit() else None,
                )
            )
        if label == "game.main":
            main.append((start, start + dur, state))
        if state == "Running":
            cpu[utid] += window.add(start, start + dur, "cpu." + label)
            core = r["cpu"]
            a, b = max(start, window.edges[0]), min(start + dur, window.edges[-1])
            by_core[label][core] += b - a
            freq = frequency[core]
            j = max(0, bisect_right(freq, (a, float("inf"))) - 1)
            while j + 1 < len(freq) and freq[j][0] < b:
                left, khz = freq[j]
                ns = min(freq[j + 1][0], b) - max(left, a)
                if ns > 0:
                    by_core[label]["observed"] += ns
                    by_core[label]["weighted"] += ns * khz
                j += 1
            i = bisect_right(ends, start)
            while i < len(ends) and window.gaps[i][0] < start + dur:
                a, b = window.gaps[i]
                gaps[label] += min(b, start + dur) - max(a, start)
                i += 1
        elif state in ("R", "R+"):
            window.add(start, start + dur, "runnable." + label)
            if (
                r.get("waker_utid", "").isdigit()
                and window.edges[0] <= start
                and start + dur <= window.edges[-1]
            ):
                source = threads.get(int(r["waker_utid"]))
                if source:
                    waking[source[0] + " -> " + label].append(dur)
                    if source[0] == "game.vkd3d.vkd3d_fence" and label == "game.sync.ProxySetSync":
                        signals.append(start)
                    if source[0] == "game.main" and label == "game.submit.SubmitThread":
                        submits.append(start)
        elif state.startswith("D"):
            window.add(start, start + dur, ("ioWait." if r["io_wait"] == "1" else "blocked.") + label)
        elif label == "game.main":
            window.add(start, start + dur, "sleepOrOther." + label)
    if not any(threads[k][0] == "game.main" for k in cpu):
        raise ValueError("no game main thread running in sample")
    for row in window.frames:
        covered = sum(v for k, v in row["ns"].items() if k.endswith(".game.main"))
        if covered > row["intervalNs"]:
            raise ValueError("overlapping main thread states")
        row["ns"]["unknown.game.main"] = row["intervalNs"] - covered
    return dict(
        wakePaths=pipeline_links.scheduler_graph(chains, {k: v[0] for k, v in threads.items()}),
        proxyToSubmit=handoff(window, signals, submits, main),
        cpuResidence={
            key: dict(
                byCoreMs={c: round(ns / 1e6, 4) for c, ns in values.items() if c.isdigit()},
                frequencyCoveredMs=round(values["observed"] / 1e6, 4),
                meanKHz=round(values["weighted"] / values["observed"]) if values["observed"] else None,
            )
            for key, values in by_core.items()
        },
        cpuMsDuringBufferGaps={k: round(v / 1e6, 4) for k, v in gaps.most_common()} if ends else None,
        topThreads=[
            dict(
                tid=int(threads[k][1]["tid"]),
                name=threads[k][1]["name"],
                role=threads[k][0],
                cpuMs=round(v / 1e6, 3),
            )
            for k, v in cpu.most_common(30)
        ],
        wakeToRunMs={k: dict(count=len(v), **turnip_pacing.stats(v)) for k, v in waking.items()},
    )


def hardware(window, query_db):
    counters = {}
    for r in query_db(f"""select t.name,t.unit,t.id,c.ts,c.value from gpu_counter_track t
        join counter c on c.track_id=t.id where t.name!='gpufreq'
        and c.ts >= {window.edges[0]} and c.ts < {window.edges[-1]} order by c.ts"""):
        series = counters.setdefault(r["id"], dict(name=r["name"], unit=r["unit"], samples=[]))
        series["samples"].append([int(r["ts"]), float(r["value"])])
    for series in counters.values():
        samples = series["samples"]
        values = [value for ts, value in samples]
        if not all(map(isfinite, values)):
            raise ValueError("non-finite GPU counter")
        times = [ts for ts, value in samples]
        gaps = [b - a for a, b in zip(times, times[1:])]
        series["summary"] = dict(
            count=len(values),
            mean=mean(values),
            median=median(values),
            min=min(values),
            max=max(values),
            medianSpacingNs=median(gaps) if gaps else None,
            maxSpacingNs=max(gaps) if gaps else None,
        )
        grouped = defaultdict(list)
        for ts, value in samples:
            grouped[bisect_right(window.edges, ts) - 1].append(value)
        for i, points in grouped.items():
            row = window.frames[i].setdefault("deviceGpu", {})
            row[series["name"]] = dict(samples=len(points), mean=mean(points))
    return counters


def android(window, query_db):
    for r in query_db("""select ts,lead(ts) over (partition by track_id order by ts) stop,cast(value as int) khz
        from counter c join counter_track t on c.track_id=t.id where t.name='gpufreq'"""):
        if r["stop"].isdigit():
            window.add(int(r["ts"]), int(r["stop"]), "device.gpuKHz." + r["khz"])
    for r in query_db("""select ts,dur,case when layer_name is null then 'display'
        else 'gameLayer' end kind from actual_frame_timeline_slice where dur>0
        and (layer_name is null or layer_name glob '*droiddeck_wayland_game#*')"""):
        window.add(int(r["ts"]), int(r["ts"]) + int(r["dur"]), "timeline." + r["kind"])
    for r in query_db("""select s.ts,s.dur,s.name from slice s join thread_track tt on tt.id=s.track_id
        join thread t using(utid) join process p using(upid)
        where s.dur>0 and (p.name='/system/bin/surfaceflinger' or t.name in ('InputReader','InputDispatcher'))
        and (s.name in ('commit','composite','presentDisplay','dispatchOnce','processEvents','validateDisplay',
             'present','prepareFrame','postComposition','onCompositionPresented','getDeviceCompositionChanges',
             'updateLayerSnapshots','setTransactionState') or s.name glob 'HwcPresentOrValidateDisplay *')"""):
        window.add(int(r["ts"]), int(r["ts"]) + int(r["dur"]), "androidSlice." + r["name"])


def gpu(window, lines, offset, uncertainty):
    costs = Counter()
    calls = Counter()
    per_interval = defaultdict(Counter)

    regions = []

    def region(start, stop, kind, identity):
        name = kind + ":" + str(identity)
        regions.append((start + offset, stop + offset, name))
        duration = 0
        for row, ns in window.intersect(start + offset, stop + offset):
            row["ns"]["gpu." + kind] += ns
            per_interval[row["index"]][name] += ns
            duration += ns
        if duration:
            costs[name] += duration
            calls[name] += 1

    frames = turnip_pacing.buffers(lines, on_region=region)
    ids = sorted(frames)
    if not ids or ids[-1] - ids[0] + 1 != len(ids):
        raise ValueError("missing Turnip buffers")
    buffers = sorted((cmd.start + offset, cmd.end + offset) for cmds in frames.values() for cmd in cmds)
    if buffers[0][0] + uncertainty > window.edges[0] or buffers[-1][1] - uncertainty < window.edges[-1]:
        raise ValueError("GPU timestamps do not cover display window")
    last = buffers[0][0]
    for start, stop in buffers:
        if start < last:
            raise ValueError("overlapping GPU buffers require per-queue analysis")
        if window.add(last, start, "gpu.betweenBuffers"):
            window.gaps.append((max(last, window.edges[0]), min(start, window.edges[-1])))
        last = stop
    window.regions = sorted(regions)
    window.workload = pipeline_replay.workload(frames, regions, offset, window.edges[0], window.edges[-1])
    window.outputs = sorted(
        (cmd.blit_end + offset, k)
        for k, cmds in frames.items()
        for cmd in cmds
        if cmd.blits == 1 and sum(c.blits for c in cmds) == 1
    )
    top = costs.most_common(40)
    ranks = {key: rank for rank, (key, _) in enumerate(top, 1)}
    for row in window.frames:
        row["gpuHotspotNs"] = {ranks[k]: v for k, v in per_interval[row["index"]].items() if k in ranks}
        remaining = row["intervalNs"] - sum(v for k, v in row["ns"].items() if k.startswith("gpu."))
        if remaining < 0:
            raise ValueError("double counted GPU time")
        row["ns"]["gpu.otherInBuffers"] = remaining
    return dict(
        offsetNs=offset,
        uncertaintyNs=uncertainty,
        hotspots=[
            dict(rank=ranks[k], region=k, intersectedCalls=calls[k], ms=round(ns / 1e6, 5)) for k, ns in top
        ],
    )


def queue(window, lines, offset):
    spans = defaultdict(list)
    window.presents = defaultdict(lambda: defaultdict(list))
    for event in vkd3d_queue.events(lines):
        if event["ph"] != "X":
            continue
        start = round(event["ts"] * 1000) + offset
        pipeline_links.record(window.presents, event, start, start + round(event["dur"] * 1000))
        name = vkd3d_queue.category(event)
        if name:
            spans[name].append((start, start + round(event["dur"] * 1000)))
    if (
        not spans
        or not any(s <= window.edges[0] for s, e in spans["presentBlock"])
        or not any(e >= window.edges[-1] for s, e in spans["presentBlock"])
    ):
        raise ValueError("no bracketing Present calls, check absolute VKD3D clock")
    for name, group in spans.items():
        last = 0
        for a, b in sorted(group):
            if b > last:
                window.add(max(a, last), b, "vkd3dHost." + name)
                last = b


def memory(window, guest):
    rows = guest["samples"]
    if any(a["end"] >= b["ts"] for a, b in zip(rows, rows[1:])):
        raise ValueError("invalid guest clock order")
    interior = [r for r in rows if r["ts"] >= window.edges[0] and r["end"] <= window.edges[-1]]
    if len(interior) < 2:
        raise ValueError("guest sampler outside display interval")
    first, last = interior[0], interior[-1]
    changes = {
        k: last[k] - first[k]
        for k in ("major", "minor", "pgmajfault", "pswpin", "pswpout", "workingset_refault_file")
        if k in first and k in last
    }
    if len({r.get("start") for r in rows}) != 1 or any(
        b[k] < a[k] for a, b in zip(interior, interior[1:]) for k in changes if k in a and k in b
    ):
        raise ValueError("reset counter or changed process")
    samples = [
        r for r in interior[1:] if "busy" in r and 0 <= r["busy"] <= r.get("total", 0) and r["total"] > 0
    ]
    return dict(
        fromBootNs=first["ts"],
        toBootNs=last["end"],
        deltas=changes,
        deviceGpuSamples=len(samples),
        deviceGpuBusyPct=round(100 * sum(r["busy"] for r in samples) / sum(r["total"] for r in samples), 3)
        if samples
        else None,
    )


def verify(folder):
    files = read(folder / "hashes.json")
    required = {"before.json", "after.json", "pacing.json", "thermal-before.json", "thermal-after.json"}
    if "android.pftrace" in files or "guest.json" in files:
        required.update(("android.pftrace", "guest.json", "config.pbtxt"))
    if not required.issubset(files):
        raise ValueError("incomplete capture")
    for name, digest in files.items():
        if Path(name).name != name or hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"capture hash mismatch: {name}")
    identity = read(folder / "before.json")
    pacing = read(folder / "pacing.json")
    if identity != read(folder / "after.json") or identity["device"] != pacing["deviceSerial"]:
        raise ValueError("changed session or device")
    return identity, pacing, files


def analyze(args):
    report = dict(
        schema=2,
        attribution="Time overlap except for explicit producer IDs. Cross-producer candidates are not causal latency.",
    )
    if args.folder:
        identity, pacing, files = verify(args.folder)
        report["identity"] = identity
        report["thermal"] = [read(args.folder / f"thermal-{when}.json") for when in ("before", "after")]
        if "android.pftrace" not in files:
            if args.turnip or args.queue:
                raise ValueError("screen-only control has no trace clock for sidecars")
            _, end, durations = pacing_compare.read_run(pacing)
            control = Windows(pacing, 0, end - sum(durations), end)
            screen = control.report()
            for bound in ("from", "to"):
                screen[bound + "MonotonicNs"] = screen.pop(bound + "BootNs")
            for row in control.frames:
                row["endMonotonicNs"] = row.pop("endBootNs")
            return dict(
                report,
                mode="screenOnly",
                screen=screen,
                frames=control.frames,
                validation=pipeline_validate.validate(report),
            )
        trace, pid = args.folder / "android.pftrace", identity["pid"]
        guest = read(args.folder / "guest.json")
        if guest["pid"] != pid or int(guest["env"].get("SteamAppId", identity["app"])) != identity["app"]:
            raise ValueError("guest process does not match focus")
    else:
        trace, pid = args.trace, args.pid
        raw = read(args.pacing)
        pacing = raw.get("pacing", raw)
        guest = None
        if args.diagnostic:
            report["diagnosticOnly"] = dict(
                valid=raw.get("valid"), periods=pacing["sampledPresents"]["refreshPeriodsNs"]
            )
        elif not raw.get("valid", True):
            raise ValueError("invalid external capture")
    if not args.tp:
        raise ValueError("set --tp or TRACE_PROCESSOR to trace_processor_shell")

    def db(sql):
        return query(args.tp, trace, sql)

    errors = list(db("select name,value,severity from stats where severity!='info' and value>0"))
    if any(r["severity"] in ("error", "data_loss") for r in errors):
        raise ValueError(f"trace errors: {errors}")
    report["traceNotices"] = errors
    (bounds,) = db("select * from trace_bounds")
    lo, hi = int(bounds["start_ts"]), int(bounds["end_ts"])
    offset, spread = clocks(
        db("select ts-clock_value as offset from clock_snapshot where clock_name='MONOTONIC'")
    )
    report.update(mode="profile", monotonicToBootNs=offset, clockSpreadNs=spread, gamePid=pid)
    if args.turnip:
        if args.pre:
            pre, post = read(args.pre), read(args.post)
        elif guest and guest.get("clocks"):
            pre, post = guest["clocks"]["pre"], guest["clocks"]["post"]
        else:
            raise ValueError("missing Turnip calibration")
        shift, error = gpu_clock(pre, post)
        lo, hi = max(lo, pre[-1]["endNs"]), min(hi, post[0]["startNs"])
    window = Windows(pacing, offset, lo, hi, diagnostic=args.diagnostic)
    report["gpuByUid"] = pipeline_uid.attribution(db, pid, window.edges)
    if args.folder and "composition-after.json" in files:
        report["compositionAfter"] = read(args.folder / "composition-after.json")
    session = identity["sessionId"] if args.folder else trace.stem
    report["displayLink"] = pipeline_detail.display(
        window, db(pipeline_detail.DISPLAY_SQL), pacing["sampledPresents"]["layer"], session, spread
    )
    if args.folder and "sampling.json" in files:
        options = read(args.folder / "sampling.json")
        if options["pid"] != pid or options["clock"] != "boottime" or "cpu.samples" not in files:
            raise ValueError("CPU sample identity mismatch")
        tids = {
            int(row["tid"]) for row in db(f"select tid from thread join process using(upid) where pid={pid}")
        }
        with (args.folder / "cpu.samples").open(errors="replace") as lines:
            symbols = pipeline_symbols.Resolver(
                Path.home() / ".local/share/droiddeck-lab/symbols", guest.get("moduleIds", {})
            )
            report["moduleIds"] = guest.get("moduleIds", {})
            report["cpuSampling"] = options
            report["cpuFunctions"] = pipeline_detail.cpu(
                window, lines, tids, guest.get("jitRanges", []), symbols
            )
    report["excludedIntervals"] = pacing["sampledPresents"]["intervals"] - len(window.frames)
    if args.turnip:
        with gzip.open(args.turnip, "rt") as lines:
            report["turnip"] = gpu(window, lines, shift, error)
    report.update(scheduler(window, db, pid))
    android(window, db)
    report["deviceGpuCounters"] = hardware(window, db)
    if args.folder and "counters.json" in files:
        requested = read(args.folder / "counters.json")
        observed = {s["name"] for s in report["deviceGpuCounters"].values()}
        report["counterRequest"] = requested
        report["missingGpuCounters"] = [
            r["name"] for r in requested["counters"].values() if r["name"] not in observed
        ]
        if args.turnip:
            report["regionCounters"] = pipeline_replay.counters(
                window.regions, report["deviceGpuCounters"], error, requested["periodNs"]
            )
    if guest:
        report["memory"] = memory(window, guest)
        if "device.json" in files:
            report["deviceMemory"] = memory(window, dict(samples=read(args.folder / "device.json")))
        report["fexSampler"] = dict(
            fromBootNs=guest["samples"][0]["ts"], toBootNs=guest["samples"][-1]["end"], **guest["fex"]
        )
        report["guestEnv"] = guest["env"]
    if args.queue:
        with gzip.open(args.queue, "rt") as lines:
            queue(window, lines, args.queue_to_boot_ns)
        report["queueToBootNs"] = args.queue_to_boot_ns
    if args.turnip or args.queue:
        report["frameLinks"] = pipeline_links.paths(window, session, pid, error if args.turnip else 0)
    if args.turnip:
        window.workload.update(session=session, pid=pid, calibrationNs=error)
        if args.queue:
            report["outputPaths"] = pipeline_links.critical_paths(
                window.workload, report["frameLinks"]["presents"]
            )
        if args.workload:
            try:
                report["gpuReplay"] = pipeline_replay.replay(window.workload, window.target)
            except ValueError as exc:
                report["gpuReplay"] = {"unavailable": str(exc)}
            with gzip.open(args.workload, "xt", compresslevel=2) as out:
                json.dump(window.workload, out, separators=(",", ":"))
    report["screen"] = window.report()
    report["frames"] = window.frames
    report["validation"] = pipeline_validate.validate(report)
    if args.folder and "scene-before.png" in files and "scene-after.png" in files:
        try:
            images = [
                pipeline_validate.scene(args.folder / f"scene-{name}.png") for name in ("before", "after")
            ]
            distance = pipeline_validate.difference(*images)
            report["validation"]["sceneDistance"] = distance
            if distance > 0.065:
                report["validation"]["warnings"].append("Cambió la escena durante la captura")
        except ImportError:
            report["validation"]["warnings"].append("Sin Pillow para verificar la escena")
    return report


def overhead(folders):
    runs = []
    order = ""
    common = None
    profile_config = None
    for folder in folders:
        identity, pacing, files = verify(folder)
        if common is not None and identity != common:
            raise ValueError("changes in game, PID, session or output")
        common = identity
        if "android.pftrace" in files:
            if profile_config and profile_config != (
                files["config.pbtxt"],
                files.get("sampling.json"),
                files.get("counters.json"),
            ):
                raise ValueError("different profiler configurations")
            profile_config = (files["config.pbtxt"], files.get("sampling.json"), files.get("counters.json"))
            order += "B"
        else:
            order += "A"
        thermal = [read(folder / f"thermal-{k}.json") for k in ("before", "after")]
        if any(t.get("status") != 0 for t in thermal):
            raise ValueError("thermal intervention")
        runs.append(
            dict(
                pacing=pacing,
                **identity,
                temperatureC=[t.get("batteryC") for t in thermal],
                maxPolicy6kHz=[t.get("cpu", {}).get("policy6", {}).get("maxKHz") for t in thermal],
            )
        )
    comparison = pacing_compare.compare(runs, order)
    comparison["profilerExtraMs"] = -comparison["savedMs"]
    return comparison


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--tp", default=os.getenv("TRACE_PROCESSOR", shutil.which("trace_processor_shell")))
    parser.add_argument("--trace", type=Path)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--pacing", type=Path)
    parser.add_argument(
        "--diagnostic", action="store_true", help="allow archived mixed refresh for diagnostics only"
    )
    parser.add_argument("--workload", type=Path, help="export GPU timing model to new JSON.gz")
    parser.add_argument("--turnip", type=Path, help="single-context CSV.gz")
    parser.add_argument("--pre", type=Path)
    parser.add_argument("--post", type=Path)
    parser.add_argument("--queue", type=Path, help="VKD3D absolute JSONL.gz")
    parser.add_argument("--queue-to-boot-ns", type=int, help="independently calibrated BOOTTIME minus QPC, ns")
    parser.add_argument(
        "--overhead", nargs=4, type=Path, help="chronological control/profile folders, ABBA or BAAB"
    )
    args = parser.parse_args()
    if args.workload and not args.turnip:
        parser.error("--workload requires --turnip")
    if args.overhead:
        if any(
            [
                args.folder,
                args.trace,
                args.pid,
                args.pacing,
                args.turnip,
                args.queue,
                args.pre,
                args.post,
                args.diagnostic,
            ]
        ):
            parser.error("overhead requires only the four folders")
        print(json.dumps(overhead(args.overhead), indent=2))
        return
    external = [args.trace, args.pid, args.pacing]
    if (args.folder and (any(external) or args.diagnostic)) or (not args.folder and not all(external)):
        parser.error("provide a capture folder or --trace --pid --pacing")
    if bool(args.pre) != bool(args.post) or (args.pre and not args.turnip):
        parser.error("provide --turnip --pre --post together")
    if bool(args.queue) != (args.queue_to_boot_ns is not None):
        parser.error("provide --queue --queue-to-boot-ns together")
    print(json.dumps(analyze(args), indent=2))


if __name__ == "__main__":
    main()
