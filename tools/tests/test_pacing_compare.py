import runpy
import unittest
from pathlib import Path


compare = runpy.run_path(str(Path(__file__).resolve().parents[1] / "experiments/pacing_compare.py"))["compare"]


def run(index, *durations):
    values = [d * 1_000_000 for d in durations]
    sampled = dict(layer="droiddeck_wayland_game#72", targetFps=20, intervalsNs=values,
                   historyGaps=0, gapOffsets=[], intervals=len(values), refreshPeriodsNs=[10_000_000],
                   lastPresentNs=index * 10**9)
    return dict(ok=True, deviceSerial="example", targetFps=20, sampledPresents=sampled)


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        self.inputs = [run(1, 60, 60, 60), run(2, 49, 51, 50, 50),
                       run(3, 50, 51, 49), run(4, 65, 55, 60, 60)]

    def test_weighted_control_and_no_windows_across_captures(self):
        result = compare(self.inputs, "ABBA", 3)
        self.assertEqual(result["pairSavingsMs"], [10, 10])
        self.assertEqual(result["savedMs"], 10)
        self.assertEqual(result["candidate"]["windows"], 3)
        self.assertEqual(result["candidate"]["perfectWindows"], 3)
        self.assertEqual(result["candidate"]["onTimePct"], 100)
        self.assertEqual(result["control"]["worstDeficitMs"], 10)
        self.assertEqual(result["control"]["p99Ms"], 65)
        self.assertEqual(result["control"]["perfectWindows"], 0)

    def test_reversed_order_and_mixed_cpu_caps(self):
        inputs = [dict(pacing=p, app=1, valid=True, output=[1920, 1080], maxPolicy6kHz=[400, 300])
                  for p in self.inputs]
        inputs[0]["pacing"] = run(1, 61, 61, 61)
        result = compare(inputs, "BAAB", 3)
        self.assertEqual(result["observedCpuCapsKHz"], [300, 400])
        self.assertEqual(result["repeatSpreadMs"], 1)
        self.assertEqual(result["pairSavingsMs"], [-11, -10])
        self.assertEqual(result["candidate"]["fps"], round(7000 / 423, 5))

    def test_each_pair_has_the_same_weight_even_when_longer_runs_reverse_the_pooled_sign(self):
        inputs = [run(i * 30, *([ms] * n)) for i, (n, ms) in enumerate(
            [(600, 33), (60, 32), (600, 43), (60, 44)], 1)]
        result = compare(inputs, "ABBA")
        self.assertEqual(result["pairSavingsMs"], [1, 1])
        self.assertEqual(result["savedMs"], 1)
        self.assertEqual(result["pooledSavedMs"], -8)
        self.assertIn("durationSpreadOverOneFrame", result["flags"])

    def test_middle_samples_detect_cpu_limits_hidden_by_matching_endpoints(self):
        inputs = [dict(pacing=p, maxPolicy6kHz=[400, 400]) for p in self.inputs]
        inputs[1]["systemVmstat"] = [{"cap": 350}, {"cap": 0}, {"cap": None}]
        inputs[2]["pacing"]["refreshRates"] = [60, 100]
        inputs[3]["pacing"] = run(4, 48, 48, 48)
        result = compare(inputs, "ABBA", 3)
        self.assertEqual(result["runs"][1]["observedCpuCapsKHz"], [350, 400])
        self.assertEqual(set(result["flags"]), {"durationSpreadOverOneFrame", "multipleHistogramRates",
                                                "oppositePairDirections", "withinRepeatSpread", "cpuCapChanged"})

    def test_checks_coverage_and_conditions(self):
        for field, value in [("historyGaps", 1), ("gapOffsets", [1]), ("intervals", 4),
                             ("intervalsNs", [1, 2, 0]), ("layer", "other"), ("targetFps", 21),
                             ("refreshPeriodsNs", [50]), ("refreshPeriodsNs", [1, 2]),
                             ("lastPresentNs", 100)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                bad = run(4, 50, 50, 50)
                bad["sampledPresents"][field] = value
                compare(self.inputs[:3] + [bad], "ABBA", 3)
        for patch in [dict(app=2), dict(output=[720, 480]), dict(valid=False), dict(ok=False),
                      dict(deviceSerial="other")]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                compare(self.inputs[:3] + [dict(self.inputs[3], **patch)], "ABBA", 3)

    def test_rejects_partial_duplicate_and_reordered_samples(self):
        with self.assertRaisesRegex(ValueError, "overlapping"):
            compare(self.inputs[:3] + [self.inputs[2]], "ABBA", 3)
        with self.assertRaisesRegex(ValueError, "out-of-order"):
            compare(self.inputs[::-1], "ABBA", 3)
        for captures, order, width in [(self.inputs, "ABAB", 2), (self.inputs[:3], "ABBA", 3),
                                       (self.inputs, "ABBA", None), (self.inputs, "ABBA", 0)]:
            with self.subTest(order=order, width=width), self.assertRaises(ValueError):
                compare(captures, order, width)
