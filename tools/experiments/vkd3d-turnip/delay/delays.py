"""Make and verify data-only dependency tests for a known IR3 build."""

import argparse
import hashlib
import json
from pathlib import Path
import re

GROUPS = (1, 2, 7, 31, 127, 256, 512, 1024)
TESTS = {
    "raw": (
        "a8e8cf999e8133076e1dfbd9721d56d013a5e4d266ddd4cdad969ad913dd6df3",
        "94ff6670572d8cf224337b48f531999e7ddb4ee761f500960ac5b75d1bb2cd8e",
    ),
    "fp": (
        "69da814ef67db36852266f0643c601c226ee64f68658c6f736c459cc16d4dcaf",
        "7acb66406ed9989367620324f2c14bce4345fd9db458efa38c41edbd987f373b",
    ),
    "reciprocal": (
        "b87819081a096a500078a9a2db8a456227715e3b62214e9be7070036faba5e40",
        "a5ba17d53ca80dd0e2c27631cbbb53ac9c43733951c26e39737966f953d16888",
    ),
}


def assembly(lines):
    return "\n".join(lines) + "\n"


def extract(text, name, override):
    rows = [s.removeprefix("MESA: info: ") for s in text.splitlines()]
    headers = [i for i, row in enumerate(rows) if row.startswith("Native code")]
    marker = "Native code (overridden)" if override else "Native code"
    expected = f"{marker} for unnamed CL shader  with blake3 {TESTS[name][0]}:"
    if len(headers) != 1 or rows[headers[0]] != expected:
        raise ValueError(f"{name} has an unexpected shader or override")
    first = headers[0] + 1
    end = rows.index("end", first)
    return [s for s in rows[first:end + 1] if not s.startswith((";", "@"))]


def variants(name, lines):
    if hashlib.sha256(assembly(lines).encode()).hexdigest() != TESTS[name][1]:
        raise ValueError(f"{name} instruction stream has changed")
    modes = {"original": lines, "control": lines}
    reciprocal = name == "reciprocal"
    last = len(lines) - (6 if reciprocal else 4)
    if not reciprocal:
        first = last - (7 if name == "raw" else 8)
        alu = lines[:]
        for i in range(first, last):
            alu[i] = alu[i].replace("(nop3)", "(nop2)")
        modes["alu"] = alu
    for slots in range(5, 1 if reciprocal else -1, -1):
        prefix = f"(nop{min(slots, 3)}) " if slots else ""
        extra = {5: ["(rpt1)nop"], 4: ["nop"]}.get(slots, [])
        # Keep the original repeat in the five-slot STIB test.
        if slots == 5 and not reciprocal:
            prefix, extra = "(nop2) ", ["(rpt2)nop"]
        op = prefix + lines[last].removeprefix("(nop3) ")
        label = f"gap{slots}" if reciprocal else ("store" if slots == 5 else f"wait{slots}")
        modes[label] = lines[:last] + [op] + extra + lines[last + 2:]
    return modes


def totals(out, exit_code, reference):
    counts = [(int(n), int(e)) for n, e in re.findall(r"^groups=(\d+) errors=(\d+)$", out, re.M)]
    if tuple(n for n, _ in counts) != GROUPS or any(e > 65536 for _, e in counts):
        raise ValueError("Missing or invalid group counts")
    errors = sum(e for _, e in counts)
    if out.splitlines()[-1] != f"checked={sum(GROUPS) * 64} errors={errors}":
        raise ValueError("Inconsistent device summary")
    if exit_code != int(bool(errors)) or (reference and errors):
        raise ValueError("Execution failed or control has mismatches")
    return dict(counts)


def capture(folder, name, mode, stage):
    path = folder / f"{name}-{mode}-{stage}.json"
    data = json.loads(path.read_text())
    if not data["ok"] or data["timedOut"] or data["command"] != "native":
        raise ValueError(f"Incomplete command in {path}")
    out = data["stdout"]["text"]
    if not out.startswith("device=Turnip Adreno (TM) 840 vendor=5143 id=44050a31\n"):
        raise ValueError(f"Unexpected device in {path}")
    if data["argv"][-2:] != [stage, name]:
        raise ValueError(f"Incorrect test in {path}")
    if stage == "compile" and (data["exitCode"] or not out.endswith("checked=0 errors=0\n")):
        raise ValueError(f"Compilation failed in {path}")
    return data, extract(data["stderr"]["text"], name, mode != "original")


def process(folder, output=None, check=None):
    report = {}
    serials = set()
    for name, (digest, _) in TESTS.items():
        if check and name != check[0]:
            continue
        original, lines = capture(folder, name, "original", "compile")
        serials.add(original["deviceSerial"])
        report[name] = {}
        targets = variants(name, lines)
        if check and check[1] not in targets:
            raise ValueError("Unknown variant")
        for mode, target in targets.items():
            if check and mode not in ("original", "control", check[1]):
                continue
            if check and check[1] == "original" and mode != "original":
                continue
            if output is not None:
                if mode != "original":
                    (output / mode).mkdir(parents=True, exist_ok=True)
                    with (output / mode / f"{digest}.asm").open("x") as f:
                        f.write(assembly(target))
                continue
            for stage in ("compile", "verify"):
                if (check and check[1] == mode and stage == "verify"
                        and not (folder / f"{name}-{mode}-verify.json").exists()):
                    return {"matchedCompile": mode}
                data, actual = capture(folder, name, mode, stage)
                serials.add(data["deviceSerial"])
                if len(serials) != 1:
                    raise ValueError("Mixed devices")
                if actual != target:
                    raise ValueError(f"Unexpected instructions in {name}-{mode}-{stage}")
            counts = totals(data["stdout"]["text"], data["exitCode"], mode in ("original", "control"))
            report[name][mode] = {"errors": sum(counts.values()), "groups": counts}
    if output is None:
        return {"checkedPerRun": sum(GROUPS) * 64, "tests": report}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--prepare", type=Path)
    action.add_argument("--check", nargs=2, metavar=("NAME", "MODE"))
    args = parser.parse_args()
    if args.check and args.check[0] not in TESTS:
        parser.error("Unknown probe")
    result = process(args.captures, args.prepare, args.check)
    if result is not None:
        print(json.dumps(result, indent=2))
