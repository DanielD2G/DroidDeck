"""Group fully sampled Turnip sysmem passes by shader pair and compare unmarked passes."""

import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
from statistics import median


FIELDS = ("width", "height", "loadCPP", "storeCPP", "ubwc")
STAGES = ("vs", "tcs", "tes", "gs", "fs")
EVENTS = ("start_render_pass", "end_render_pass", "start_draw", "end_draw")


def interior_frames(lines):
    """Discard both boundary frames when the trace was sliced by byte offset."""
    lines = iter(lines)
    next(lines, None)
    first = previous = None
    rows = []
    for line in lines:
        if not line.endswith("\n"):
            break
        frame = int(line.partition(",")[0])
        if first is None:
            first = previous = frame
        if frame < previous:
            raise ValueError("out-of-order frames")
        if frame != previous:
            if previous != first:
                yield from rows
            rows = []
            previous = frame
        rows.append(line)


def shader_invocations(report):
    """Estimate work per trace frame from complete passes with reference samples."""
    frames = report["last"] - report["first"] + 1
    totals = {stage: Counter() for stage in ("vs", "fs")}
    covered = missing = partial = excluded = 0
    for group in report["groups"]:
        partial += group.get("partial", 0)
        count = group.get("sampled", 0)
        if not count or not group.get("control"):
            excluded += group.get("sampledDraws", 0)
            continue
        weight = (count + group["control"]) / (count * frames)
        for program in group["programs"]:
            measured = program.get("measuredDraws", 0)
            missing += program["calls"] - measured
            if not measured:
                continue
            covered += measured
            for stage, invocations in totals.items():
                invocations[program[stage]] += weight * program[stage + "Invocations"]
    if not covered:
        raise ValueError("no measured draws with unmarked reference passes")
    return dict(frames=frames, measuredDraws=covered, missingDraws=missing,
                partialPasses=partial, drawsWithoutControl=excluded,
                perFrame={key: {h: round(v, 5) for h, v in values.most_common()}
                          for key, values in totals.items()})


def invocation_counts(start, end):
    fields = ("vsBegin", "fsBegin", "vsEnd", "fsEnd", "sampled")
    if not any(k in start or k in end for k in fields):
        return {}
    if end.get("sampled") not in ("0", "1"):
        raise ValueError("missing or invalid pipeline statistics marker")
    counters = {}
    for stage in ("vs", "fs"):
        first = int(start.get(stage + "Begin", -1))
        last = int(end.get(stage + "End", -1))
        if not 0 <= first <= last < 1 << 64:
            raise ValueError(f"missing or invalid {stage} counter interval")
        counters[stage + "Invocations"] = last - first
    if end["sampled"] == "0":
        return {"unmeasuredDraws": 1}
    return {"measuredDraws": 1, **counters}


def passes(lines):
    active = draw = context = None
    for row in lines:
        frame, batch, stamp, event, payload = row.rstrip().split(",", 4)
        if event not in EVENTS:
            continue
        args = dict(x.split("=", 1) for x in payload.split(", ") if "=" in x)
        if context is None:
            context = args["ctx"]
        if args["ctx"] != context:
            raise ValueError("multiple contexts")
        key = int(frame), batch
        t = int(stamp)
        if event == "start_render_pass":
            if active is not None:
                raise ValueError("nested passes")
            active = key
            tag = tuple(args[k] for k in FIELDS)
            draws = []
            start = last = t
            continue
        if active != key or t < last:
            raise ValueError("invalid pass or timestamp")
        last = t
        if event == "start_draw":
            if draw is not None:
                raise ValueError("overlapping draws")
            draw = args, t
        elif event == "end_draw":
            if draw is None:
                raise ValueError("missing start_draw")
            draw[0].update(invocation_counts(draw[0], args))
            draws.append((draw[0], t - draw[1]))
            draw = None
        else:
            if draw is not None or args["tiledRender"] != "false":
                raise ValueError("incomplete draw or tiled pass")
            yield key[0], tag, t - start, int(args["drawCount"]), draws
            active = None
    if active is not None:
        raise ValueError("incomplete render pass")


def contrast(frames, radius):
    """Rank complete samples by unmarked neighbors on both sides of the frame."""
    controls = {f: row[0] for f, row in frames.items() if row and not row[1]}
    ranked = []
    for f, row in frames.items():
        if not row or not row[1]:
            continue
        before = [controls[i] for i in range(f - radius, f) if i in controls]
        after = [controls[i] for i in range(f + 1, f + radius + 1) if i in controls]
        if before and after:
            ranked.append((median(before + after), f))
    ranked.sort()
    n = len(ranked) // 4
    if not n or ranked[n - 1][0] == ranked[-n][0]:
        return None

    def summarize(section):
        bins = defaultdict(Counter)
        total = 0
        for _, frame in section:
            duration, draws = frames[frame]
            total += duration
            for shape, ns, vs, fs in draws:
                bins[shape].update(calls=1, ns=ns)
                if vs is not None:
                    bins[shape].update(measured=1, vs=vs, fs=fs)
        return dict(frames=[f for _, f in section], passNs=total,
                    neighborNs=sum(t for t, _ in section)), bins

    low, left = summarize(ranked[:n])
    high, right = summarize(ranked[-n:])
    have_counts = any(row["measured"] for side in (left, right) for row in side.values())
    programs = defaultdict(Counter)
    for shape in sorted(left.keys() | right.keys()):
        pair, count, instances, indexed = shape
        a, b = left[shape], right[shape]
        stats = programs[pair]
        delta = b["ns"] - a["ns"]
        stats.update(lowNs=a["ns"], highNs=b["ns"], deltaNs=delta)
        if have_counts:
            for label, row in (("low", a), ("high", b)):
                stats.update({label + "MeasuredDraws": row["measured"],
                              label + "MissingDraws": row["calls"] - row["measured"],
                              label + "VS": row["vs"], label + "FS": row["fs"]})
        if not count or not instances or indexed < 0:
            stats.update(unknownNs=delta)
            continue
        common = min(a["calls"], b["calls"])
        matched = 0
        if common:
            matched = common * (b["ns"] / b["calls"] - a["ns"] / a["calls"])
        stats.update(matchedNs=matched, mixNs=delta - matched, matchedCalls=common,
                     lowElements=a["calls"] * count * instances,
                     highElements=b["calls"] * count * instances)
    totals = Counter()
    for stats in programs.values():
        totals.update(stats)
    totals["outsideNs"] = high["passNs"] - low["passNs"] - totals["deltaNs"]
    return dict(radius=radius, eligible=len(ranked), passesPerSide=n, low=low, high=high,
                totals=totals, programs=[dict(zip(STAGES, pair, strict=True), **stats)
                                         for pair, stats in sorted(programs.items(), key=lambda p: -p[1]["deltaNs"])])


def single_draw_order(frames, frame_count):
    """Estimate pass time by occurrence within one attachment group."""
    if len(frames) != frame_count or len({len(v) for v in frames.values()}) != 1:
        return {"excluded": "variable multiplicity"}
    slots = []
    for ordinal, column in enumerate(zip(*frames.values(), strict=True), 1):
        controls = [ns for ns, mark in column if mark is None]
        samples = [mark for _, mark in column if mark is not None]
        slot = dict(ordinal=ordinal, sampled=len(samples), control=len(controls))
        slots.append(slot)
        signatures = {
            (tuple(a[s + "_sha1"] for s in STAGES), int(a["count"]),
             int(a.get("instances", 0)), int(a.get("indexed", -1)))
            for a in samples
        }
        if len(signatures) > 1:
            slot["excluded"] = "varying signature"
        elif len(samples) < 2 or not controls:
            slot["excluded"] = "insufficient samples or controls"
        else:
            (stages, count, instances, indexed), = signatures
            if not stages[0] or not count or not instances or indexed not in (0, 1):
                slot["excluded"] = "unknown draw"
                continue
            slot.update(zip(STAGES, stages, strict=True))
            slot.update(count=count, instances=instances, indexed=indexed,
                        controlNs=sum(controls), medianNs=median(controls))
            measured = [a for a in samples if a.get("measuredDraws")]
            slot["measured"] = len(measured)
            if measured:
                for field in ("vsInvocations", "fsInvocations"):
                    values = [a[field] for a in measured]
                    slot[field] = [min(values), max(values)]
    return {"slots": slots}


def analyze(lines, *, contrast_radius=None, single_draw=False):
    if contrast_radius is not None and contrast_radius < 1:
        raise ValueError("contrast radius must be positive")
    groups = defaultdict(Counter)
    pairs = defaultdict(Counter)
    samples = defaultdict(dict)
    ordered = defaultdict(lambda: defaultdict(list))
    first = last = None
    for frame, tag, duration, count, draws in passes(lines):
        if count < len(draws):
            raise ValueError("more samples than draws")
        if last is not None and frame < last:
            raise ValueError("out-of-order frames")
        if first is None:
            first = frame
        last = frame
        if not count:
            continue
        # Separate small effects from geometry passes sharing attachment formats.
        key = (*tag, 1 << (count.bit_length() - 1))
        group = groups[key]
        if single_draw and count == 1:
            ordered[key][frame].append((duration, draws[0][0] if draws else None))
        if contrast_radius:
            # A shared tag and count range cannot distinguish two passes in one frame.
            ambiguous = frame in samples[key] or 0 < len(draws) < count
            marks = []
            samples[key][frame] = None if ambiguous else (duration, marks)
        if not draws:
            group.update(control=1, controlNs=duration, controlDraws=count)
        elif count != len(draws):
            group.update(partial=1, excludedMarks=len(draws))
        else:
            group.update(sampled=1, sampledNs=duration, sampledDraws=count)
            for a, ns in draws:
                pair = tuple(a[stage + "_sha1"] for stage in STAGES)
                if contrast_radius and not ambiguous:
                    shape = pair, int(a["count"]), int(a.get("instances", 0)), int(a.get("indexed", -1))
                    marks.append((shape, ns, a.get("vsInvocations"), a.get("fsInvocations")))
                p = pairs[key, pair]
                p.update(calls=1, ns=ns)
                if "dirty" in a:
                    p.update(descriptorDirty=int(bool(int(a["dirty"]) & 2)))
                if int(a["count"]) and int(a.get("instances", 0)):
                    p.update(knownCalls=1, elements=int(a["count"]) * int(a["instances"]))
                if "measuredDraws" in a:
                    stats = dict(measuredDraws=1, vsInvocations=a["vsInvocations"],
                                 fsInvocations=a["fsInvocations"], measuredNs=ns)
                    if int(a["count"]) and int(a.get("instances", 0)):
                        stats.update(measuredKnownCalls=1, measuredKnownVS=a["vsInvocations"],
                                     measuredElements=int(a["count"]) * int(a["instances"]))
                    group.update(stats)
                    p.update(stats)
                elif "unmeasuredDraws" in a:
                    group.update(unmeasuredDraws=1)
                    p.update(unmeasuredDraws=1)
                group.update(drawNs=ns)
    if not pairs:
        raise ValueError("no fully sampled draws")
    rows = []
    for key, values in sorted(groups.items()):
        row = dict(zip((*FIELDS, "minDraws"), key, strict=True), **values)
        if values["sampled"] and values["controlNs"]:
            row["durationRatio"] = round(values["sampledNs"] * values["control"] /
                                         (values["controlNs"] * values["sampled"]), 5)
        row["programs"] = []
        if key in ordered:
            row["singleDrawOrder"] = single_draw_order(ordered[key], last - first + 1)
        if contrast_radius:
            row["contrast"] = contrast(samples[key], contrast_radius)
        groups[key] = row
        rows.append(row)
    for (key, pair), stats in sorted(pairs.items(), key=lambda item: -item[1]["ns"]):
        groups[key]["programs"].append(dict(zip(STAGES, pair, strict=True), **stats))
    return dict(first=first, last=last, groups=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--contrast-radius", type=int, metavar="FRAMES",
                        help="compare outer quartiles by nearby unmarked pass duration")
    parser.add_argument("--interior-frames", action="store_true",
                        help="drop the boundary frames of a byte range captured from a live CSV")
    parser.add_argument("--shader-invocations", action="store_true",
                        help="estimate invocations per trace frame for each vertex and fragment shader")
    parser.add_argument("--single-draw-order", action="store_true",
                        help="separate recurring single-draw passes by their order within each frame")
    args = parser.parse_args()
    reader = gzip.open if args.trace.suffix == ".gz" else open
    with reader(args.trace, "rt") as source:
        report = analyze(interior_frames(source) if args.interior_frames else source,
                         contrast_radius=args.contrast_radius, single_draw=args.single_draw_order)
    if args.shader_invocations:
        report["invocations"] = shader_invocations(report)
    print(json.dumps(report, indent=2))
