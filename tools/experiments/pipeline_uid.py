"""Work periods are per GPU and UID, including all processes sharing that UID."""

import re

PERIODS = """
select s.ts, s.dur, s.thread_dur as active_ns,
       extract_arg(t.dimension_arg_set_id, 'uid') as uid,
       extract_arg(t.dimension_arg_set_id, 'gpu') as gpu
from slice s join track t on s.track_id=t.id
where t.type='android_gpu_work_period'
order by s.ts
"""


def composition(dump):
    lines = dump.splitlines()
    result = []
    for i, line in enumerate(lines):
        if "|" not in line:
            continue
        modes = [v.strip() for v in line.split("|") if v.strip() in ("CLIENT", "DEVICE")]
        if len(modes) != 1:
            continue
        previous = lines[i - 1].strip() if i else ""
        label = previous if previous.startswith("+") else ""
        result.append(dict(mode=modes[0], layer=label, row=line.strip()))
    return result


def attribution(db, pid, edges):
    rows = list(db(PERIODS))
    if not rows:
        return dict(status="no-periods", periods=[])
    uids = {
        int(r["uid"])
        for r in db(f"select distinct uid from process where pid={int(pid)}")
        if re.fullmatch(r"[0-9]+", r["uid"])
    }
    uid = next(iter(uids)) if len(uids) == 1 else None
    return summarize(rows, uid, edges)


def summarize(rows, game_uid, edges):
    totals = {}
    for row in rows:
        try:
            gpu, uid, start, dur, active = (int(row[k]) for k in ("gpu", "uid", "ts", "dur", "active_ns"))
        except (TypeError, ValueError):
            return dict(status="invalid-period", periods=[])
        if min(gpu, uid, active) < 0 or dur <= 0 or active > dur:
            return dict(status="invalid-period", periods=[])
        stop = start + dur
        overlap = min(stop, edges[-1]) - max(start, edges[0])
        if overlap <= 0:
            continue
        key = gpu, uid
        if key in totals and totals[key]["endNs"] > start:
            return dict(status="overlapping-periods", periods=[])
        item = totals.setdefault(
            key, dict(gpu=gpu, uid=uid, startNs=start, count=0, lowerNs=0, upperNs=0, observedNs=0)
        )
        item["endNs"] = stop
        item["count"] += 1
        item["observedNs"] += overlap
        # The active portion can fall anywhere within a period that crosses the measurement boundary.
        item["lowerNs"] += max(0, active - (dur - overlap))
        item["upperNs"] += min(active, overlap)
    scale = (len(edges) - 1) * 1e6
    for item in totals.values():
        item["lowerMsPerFrame"] = item["lowerNs"] / scale
        item["upperMsPerFrame"] = item["upperNs"] / scale
    status = "observed" if any(uid == game_uid for _, uid in totals) else "no-game-uid"
    return dict(status=status, gameUid=game_uid, periods=list(totals.values()))
