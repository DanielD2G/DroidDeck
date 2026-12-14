"""Check a compiler hypothesis against paired, clock-filtered physical replays."""

import json
from pathlib import Path

from turnip_replay import FIELDS, records

from .extract import BINARY

HOT = "6402638b6e6ef30f907e2fa97e05c913130b87d05fda64620c68efe3913504d7"


def parser(actions):
    cmd = actions.add_parser("transfer", help="compare IR3 compiler logs with actual vertex timings")
    cmd.add_argument("summary", type=Path, help="vertex summary.json with clock groups")
    cmd.add_argument("--khz", type=int, required=True)
    cmd.add_argument(
        "--log", action="append", required=True, help="case=Fossilize-log, including the control"
    )
    cmd.add_argument(
        "--repeat-control", required=True, help="second case with the same shader and render mode"
    )


def stage(log, expected):
    if "Fossilize INFO: Replayed " not in log or "Fossilize ERROR" in log:
        raise ValueError("incomplete compiler log")
    matches = {stats for src, code, stats in records(log.splitlines()) if src == HOT and code == expected}
    if len(matches) != 1:
        raise ValueError("physical shader binary absent or ambiguous in compiler log")
    stats = dict(zip(FIELDS, matches.pop(), strict=True))
    return dict(
        binary=expected,
        instructions=stats["instructions"],
        maxWaves=stats["maxWaves"],
        instructionAndStallScore=stats["instructions"]
        + stats["estimatedSsStalls"]
        + stats["estimatedSyStalls"],
    )


def compare(summary, khz, logs, repeat_control):
    rows = summary["runs"]
    groups = summary["byClock"]["runs"]
    names = [r["case"] for r in rows]
    cases = names[: len(names) // 2]
    if len(groups) != len(rows) or names != cases + cases[::-1] or len(set(cases)) != len(cases):
        raise ValueError("expected paired runs")
    control = cases[0]
    if control not in logs or len(logs) < 2 or repeat_control in logs:
        raise ValueError("require control, candidate and independent control repeat")
    probes = summary["probes"]
    if probes[control]["vs"] != [BINARY] or probes[repeat_control] != probes[control]:
        raise ValueError("control stage or mode differs")

    def samples(case):
        i = cases.index(case)
        if probes[case]["modes"] != probes[control]["modes"] or len(probes[case]["vs"]) != 1:
            raise ValueError("render mode or shader changed within case")
        result = []
        for j in (i, -1 - i):
            group = groups[j].get(str(khz))
            if not group or group["n"] < 20 or group["medianNs"] <= 0:
                raise ValueError("insufficient clock coverage: " + case)
            if rows[j]["streams"] != rows[0]["streams"] or rows[j]["checks"] != rows[0]["checks"]:
                raise ValueError("different geometry counters: " + case)
            result.append(group["medianNs"])
        return result

    baseline = samples(control)

    def delta(case):
        return [round(100 * (v / base - 1), 3) for v, base in zip(samples(case), baseline, strict=True)]

    repeat = delta(repeat_control)
    reference = stage(logs[control], BINARY)
    results = {}
    for case, log in logs.items():
        if case == control:
            continue
        observed = delta(case)
        stat = stage(log, probes[case]["vs"][0])
        score = round(100 * (stat["instructionAndStallScore"] / reference["instructionAndStallScore"] - 1), 3)
        results[case] = dict(
            **stat,
            scoreChangePct=score,
            gpuTimeChangePct=observed,
            beatsRepeatBothWays=all(v < min(0, n) for v, n in zip(observed, repeat, strict=True)),
        )
    return dict(
        clockKHz=khz,
        reference=reference,
        referenceMedianNs=baseline,
        repeatControlDeltaPct=repeat,
        candidates=results,
        scope="Measured replay only. Static scores are not time or FPS predictions.",
    )


def execute(args):
    logs = {}
    for item in args.log:
        case, filename = item.split("=", 1)
        if case in logs:
            raise ValueError("duplicate case")
        logs[case] = Path(filename).read_text()
    print(
        json.dumps(
            compare(json.loads(args.summary.read_text()), args.khz, logs, args.repeat_control), indent=2
        )
    )
