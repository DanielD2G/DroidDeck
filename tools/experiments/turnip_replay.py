"""Check a DD-Turnip compiler replay against measured compute dispatches."""

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import json
from pathlib import Path
import re


FIELDS = (
    "x y z instructions preamble nops mov cov loops privateStores privateLoads "
    "fullRegisters halfRegisters maxWaves subgroupSize ss sy estimatedSsStalls "
    "estimatedSyStalls cat0 cat1 cat2 cat3 cat4 cat5 cat6"
).split()


def digest(value):
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError(f"invalid BLAKE3 digest {value}")
    return value


def records(lines):
    for line in lines:
        if not line.startswith("DDIR,"):
            continue
        _, source, code, *raw = line.rstrip().split(",")
        values = tuple(map(int, raw))
        if len(values) != len(FIELDS) or min(values) < 0:
            raise ValueError("invalid IR3 counters")
        yield digest(source), digest(code), values


def compare_compilations(control, candidate, regions, frames, baseline=None):
    def group(rows):
        groups = defaultdict(Counter)
        for source, code, stats in rows:
            groups[source, stats[:3]][code, stats] += 1
        return groups

    measured = group(control)
    old = measured if baseline is None else group(baseline)
    new = group(candidate)
    if old.keys() != new.keys():
        raise ValueError("different source or workgroup sets")
    if not old or not old.keys() <= measured.keys():
        raise ValueError("comparison outside measured archive")
    if baseline is not None and any(sum(rows.values()) > sum(measured[key].values()) for key, rows in old.items()):
        raise ValueError("comparison outside measured archive")
    counts = Counter(code for _, code, _ in control)
    times = Counter()
    for row in regions:
        times[row["id"]] += row["ns"]

    changes = []
    affected_ns = 0
    for key in sorted(old):
        if old[key] == new[key]:
            continue
        removed, added = old[key] - new[key], new[key] - old[key]
        if sum(removed.values()) != 1 or sum(added.values()) != 1:
            raise ValueError(f"ambiguous or incomplete compilation set for {key[0]}")
        (before, a), = removed
        (after, b), = added
        if baseline is None:
            original = before
        elif sum(measured[key].values()) == 1:
            (original, _), = measured[key]
        else:
            original = None
        ns = times[original] if original is not None and counts[original] == 1 else None
        if ns is not None and before != after:
            affected_ns += ns
        change = dict(
            source=key[0], before=before, after=after, controlNs=ns,
            control=dict(zip(FIELDS, a)), candidate=dict(zip(FIELDS, b)),
        )
        if baseline is not None:
            change["measuredCode"] = original
        changes.append(change)
    return dict(changes=changes, changedControlMsPerFrame=affected_ns / frames / 1e6)


def coverage(profile, lines, candidate=None, baseline=None):
    if baseline is not None and candidate is None:
        raise ValueError("baseline requires a candidate")
    sources = defaultdict(set)
    variants = defaultdict(set)
    control = list(records(lines))
    for source, code, values in control:
        sources[code].add(source)
        variants[code].add(values)

    frames = profile["frames"]
    if frames <= 0 or not control:
        raise ValueError("empty capture or compiler log")
    seen = set()
    matched = 0
    total = 0
    rows = []
    for entry in profile["workloads"]["computeShaders"]:
        code = digest(entry["id"])
        event = entry["event"]
        ns = entry["ns"]
        if event not in ("compute", "compute_indirect") or (event, code) in seen:
            raise ValueError("unknown or duplicate compute region")
        if entry["calls"] <= 0 or ns < 0:
            raise ValueError("invalid call count or duration")
        seen.add((event, code))
        total += ns
        if code in sources:
            matched += ns
        rows.append(
            dict(
                event=event, id=code, calls=entry["calls"], ns=ns,
                sources=sorted(sources.get(code, ())),
                variants=[dict(zip(FIELDS, v)) for v in sorted(variants.get(code, ()))],
            )
        )
    if not rows:
        raise ValueError("no measured compute regions")
    report = dict(
        frames=frames, compiled=len(control), binaries=len(sources),
        matchedRegions=sum(bool(row["sources"]) for row in rows),
        matchedMsPerFrame=matched / frames / 1e6,
        missingMsPerFrame=(total - matched) / frames / 1e6,
        missing=sorted({row["id"] for row in rows if not row["sources"]}),
        regions=sorted(rows, key=lambda r: -r["ns"]),
    )
    if candidate is not None:
        parent = records(baseline) if baseline is not None else None
        report.update(compare_compilations(control, records(candidate), rows, frames, parent))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path)
    parser.add_argument("log", type=Path)
    parser.add_argument("--candidate", type=Path, help="DDIR log for the same pipeline archive")
    parser.add_argument("--baseline", type=Path, help="intermediate DDIR log to compare with the candidate")
    args = parser.parse_args()
    if args.baseline and not args.candidate:
        parser.error("--baseline requires --candidate")
    with ExitStack() as files:
        log = files.enter_context(args.log.open())
        trial = files.enter_context(args.candidate.open()) if args.candidate else None
        parent = files.enter_context(args.baseline.open()) if args.baseline else None
        report = coverage(json.loads(args.profile.read_text()), log, trial, parent)
    print(json.dumps(report, indent=2))
    raise SystemExit(int(bool(report["missing"])))
