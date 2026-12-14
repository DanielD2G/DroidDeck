from pathlib import Path
import runpy
import unittest


replay = runpy.run_path(str(Path(__file__).resolve().parents[1] / "experiments/turnip_replay.py"))
coverage = replay["coverage"]
CODE = "a" * 64
MISSING = "b" * 64


def record(source="c", x=16):
    return f"DDIR,{source * 64},{CODE},{x},8,1,800,360" + ",0" * 21 + "\n"


def profile(*regions):
    return dict(frames=10, workloads=dict(computeShaders=[
        dict(event=kind, id=code, calls=20, ns=ms * 1_000_000) for kind, code, ms in regions
    ]))


class TurnipReplayTest(unittest.TestCase):
    def test_direct_and_indirect_keep_separate_durations(self):
        result = coverage(profile(("compute", CODE, 7), ("compute_indirect", CODE, 14)),
                          ["Fossilize INFO: progress", record(), record()])
        self.assertEqual((2, 1, 2), (result["compiled"], result["binaries"], result["matchedRegions"]))
        self.assertEqual(2.1, result["matchedMsPerFrame"])
        self.assertEqual([], result["missing"])
        self.assertEqual("compute_indirect", result["regions"][0]["event"])
        variant, = result["regions"][0]["variants"]
        self.assertEqual((800, 360), (variant["instructions"], variant["preamble"]))

    def test_shared_code_counts_once_and_retains_alternatives(self):
        result = coverage(profile(("compute", CODE, 7)), [record(), record("d", 8)])
        row, = result["regions"]
        self.assertEqual(["c" * 64, "d" * 64], row["sources"])
        self.assertEqual([8, 16], [v["x"] for v in row["variants"]])
        self.assertEqual(0.7, result["matchedMsPerFrame"])

    def test_unknown_binaries_retain_cost(self):
        result = coverage(profile(("compute", CODE, 5), ("compute", MISSING, 13)), [record()])
        self.assertEqual([MISSING], result["missing"])
        self.assertEqual(1.3, result["missingMsPerFrame"])
        self.assertEqual([], result["regions"][0]["variants"])

    def test_candidate_matches_unordered_entries_and_combines_events(self):
        data = profile(("compute", CODE, 7), ("compute_indirect", CODE, 14))
        same = record("d").replace(CODE, "e" * 64)
        changed = record().replace(CODE, MISSING).replace("800", "600")
        result = coverage(data, [record(), same], [same, changed])
        row, = result["changes"]
        self.assertEqual((CODE, MISSING, 21_000_000), (row["before"], row["after"], row["controlNs"]))
        self.assertEqual(600, row["candidate"]["instructions"])
        self.assertEqual(2.1, result["changedControlMsPerFrame"])
        self.assertEqual([], coverage(data, [record(), same], [same, record()])["changes"])

    def test_candidate_does_not_claim_time_for_shared_code(self):
        result = coverage(profile(("compute", CODE, 7)), [record(), record("d")],
                          [record().replace(CODE, MISSING), record("d")])
        self.assertEqual(0, result["changedControlMsPerFrame"])
        self.assertIsNone(result["changes"][0]["controlNs"])

    def test_candidate_rejects_partial_or_ambiguous_sets(self):
        data = profile(("compute", CODE, 7))
        for trial in ([], [record()], [record("d"), record()], [record(), record(x=8)],
                      [record().replace(CODE, MISSING)] * 2):
            with self.assertRaises(ValueError):
                coverage(data, [record(), record()], trial)

    def test_baseline_maps_changed_code_to_both_measured_dispatch_types(self):
        data = profile(("compute", CODE, 7), ("compute_indirect", CODE, 14),
                       ("compute", MISSING, 55))
        measured = [record(), record(x=8).replace(CODE, MISSING)]
        parent = record().replace(CODE, MISSING).replace("800", "700")
        trial = record().replace(CODE, "f" * 64).replace("800", "680")
        result = coverage(data, measured, [trial], [parent])
        row, = result["changes"]
        self.assertEqual((CODE, MISSING, "f" * 64), (row["measuredCode"], row["before"], row["after"]))
        self.assertEqual((700, 680), (row["control"]["instructions"], row["candidate"]["instructions"]))
        self.assertEqual(21_000_000, row["controlNs"])
        self.assertEqual(2.1, result["changedControlMsPerFrame"])
        self.assertEqual(7.6, result["matchedMsPerFrame"])
        self.assertEqual([], coverage(data, measured, [parent], [parent])["changes"])

    def test_baseline_never_resolves_ambiguous_specializations_or_shared_binaries(self):
        data = profile(("compute", CODE, 7))
        parent = record().replace(CODE, "e" * 64)
        trial = record().replace(CODE, "f" * 64)
        for other, expected in [(record().replace(CODE, MISSING), None), (record("d"), CODE),
                                (record(), None)]:
            result = coverage(data, [record(), other], [trial], [parent])
            row, = result["changes"]
            self.assertEqual(expected, row["measuredCode"])
            self.assertIsNone(row["controlNs"])
            self.assertEqual(0, result["changedControlMsPerFrame"])

    def test_baseline_validates_archive_and_replay_multiplicity(self):
        data = profile(("compute", CODE, 7))
        for parent, trial in [([record()], None), ([], []), ([record()], []),
                              ([record("d")], [record("d")]), ([record(x=8)], [record(x=8)]),
                              ([record()] * 2, [record()] * 2)]:
            with self.assertRaises(ValueError):
                coverage(data, [record()], trial, parent)

    def test_distinct_measured_modules_can_converge_in_baseline(self):
        data = profile(("compute", CODE, 7), ("compute", MISSING, 14))
        measured = [record(), record("d").replace(CODE, MISSING)]
        parent = [r.replace(CODE, "e" * 64) for r in (record(), record("d"))]
        result = coverage(data, measured, measured[::-1], parent)
        self.assertEqual([7_000_000, 14_000_000], [r["controlNs"] for r in result["changes"]])
        self.assertEqual(2.1, result["changedControlMsPerFrame"])

    def test_reject_ambiguous_input(self):
        region = ("compute", CODE, 5)
        for lines in ([], [record()[:-3]], [record(x=-1)], [record("z")]):
            with self.assertRaises(ValueError):
                coverage(profile(region), lines)
        for data in (profile(), profile(region, region), profile(("render_pass", CODE, 4)),
                     profile(("compute", CODE, -1)), profile(("compute", "short", 0))):
            with self.assertRaises(ValueError):
                coverage(data, [record()])
