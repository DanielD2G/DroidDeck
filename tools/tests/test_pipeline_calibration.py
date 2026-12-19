import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
from gpu_calibration import blocks, capture, decision, report

MS = report.MS


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.timing = dict(
            ok=True,
            sampledPresents=dict(
                intervals=100,
                intervalsNs=[40 * MS] * 100,
                layer="game",
                lastPresentNs=4100 * MS,
                historyGaps=0,
                gapOffsets=[],
                targetFps=30,
                refreshPeriodsNs=[10 * MS],
            ),
        )
        self.rows = [((10100 + 40 * i) * MS, "gpu", i, 42, MS) for i in range(100)]
        self.schedule = dict(
            blocks=[
                dict(
                    start=dict(mono=100 * MS, boot=10100 * MS),
                    end=dict(mono=4100 * MS, boot=14100 * MS),
                    name="B",
                    units=42,
                )
            ]
        )

    def sample(self):
        return report.blocks(self.schedule, self.rows, self.timing, [], [])[1][0]

    def test_clock_domains_and_trim(self):
        block = self.sample()
        self.assertEqual(block["frames"], 49)
        self.assertEqual(block["fps"], 25)
        self.assertEqual(block["pulseMs"], 1)
        self.assertEqual(block["pulses"], 50)

    def test_wrong_mode(self):
        self.schedule["blocks"][0]["units"] = 43
        with self.assertRaisesRegex(ValueError, "invalid pulse"):
            self.sample()

    def test_gap_in_queue(self):
        del self.rows[68]
        with self.assertRaisesRegex(ValueError, "invalid pulse"):
            self.sample()

    def test_lost_history(self):
        self.timing["sampledPresents"]["historyGaps"] = 1
        with self.assertRaisesRegex(ValueError, "history"):
            self.sample()

    def test_suspend(self):
        self.schedule["blocks"][0]["end"]["boot"] += 10 * MS
        with self.assertRaisesRegex(ValueError, "clocks"):
            self.sample()

    def test_uncertain_frequency_excluded(self):
        events = [
            dict(ts="20", stop="40", khz="902000", track_id="1"),
            dict(ts="40", stop="[NULL]", khz="726000", track_id="1"),
        ]
        self.assertEqual(report.clock_mix(events, 10, 90), {902000: 25})

    def test_pairs_cancel_linear_drift(self):
        for order in ("ABBA", "BAAB", "AAAA"):
            result = report.compare(
                [
                    dict(name=name, frameMs=35 + i + (name == "B"), pulseMs=int(name == "B"))
                    for i, name in enumerate(order)
                ]
            )
            self.assertEqual(result["deltaMs"], int("B" in order))
            self.assertEqual(result["repeatSpreadMs"], 3)
            self.assertEqual(result["pulseDeltaMs"], int("B" in order))

    def test_wrong_pid_rejected(self):
        with self.assertRaisesRegex(ValueError, "game process"):
            report.read_queue(iter(["start,9,10,1,2\n"]), 1)

    def test_bypass_is_acknowledged(self):
        self.schedule["blocks"][0].update(name="C", units=2**32 - 2)
        with self.assertRaisesRegex(ValueError, "invalid pulse"):
            self.sample()
        self.rows = [(ts, "bypass", i, 2**32 - 2, 0) for ts, _, i, _, _ in self.rows]
        self.assertEqual(self.sample()["pulseMs"], 0)

    def test_trace_processor_iterator(self):
        events = iter([dict(ts="0", stop=str(20000 * MS), khz="902000", track_id="0")])
        rows = report.blocks(self.schedule, self.rows, self.timing, events, [])[1]
        self.assertEqual(rows[0]["clocksPct"], {902000: 100})

    def test_queue_transfer(self):
        import json
        import tempfile
        import subprocess

        class Local:
            def native(self, script, *args):
                return json.loads(subprocess.check_output([sys.executable, "-c", script, *args]))

        with tempfile.TemporaryDirectory() as d:
            name = "queue-1-3.csv"
            data = b"gpu,12,30,0,1000\n" * 12000
            (Path(d) / name).write_bytes(data + b"gpu,1")
            capture.export_queue(Local(), d, Path(d), dict(file=name, pid=1))
            self.assertEqual((Path(d) / "queue.csv").read_bytes(), data)

    def test_queue_path(self):
        with self.assertRaisesRegex(ValueError, "log name"):
            capture.export_queue(None, "/", "/", dict(file="../queue-1-3.csv", pid=1))


class Decisions(unittest.TestCase):
    def run_data(self, orders):
        data = dict(
            surface=dict(layer="game", periodNs=8333333, device="tablet"),
            pid=10,
            session="a",
            app=1,
            output=[1920, 1080],
            blocks=[],
            comparisons=[],
        )
        for order in orders:
            rows = []
            for name in order:
                start = len(data["blocks"]) * 10**10
                delta = dict(A=0, B=1, C=0, D=2, X=0)[name]
                row = dict(
                    name=name,
                    units=dict(A=0, B=164, C=2**32 - 2, D=328, X=0)[name],
                    frameMs=35 + delta,
                    pulseMs=delta,
                    clocksPct={"902000": 98.0},
                    beginBootNs=start,
                    endBootNs=start + 8 * 10**9,
                )
                data["blocks"].append(row)
                rows.append(row)
            data["comparisons"].append(report.compare(rows))
        return data

    def test_sufficient_balanced_sample(self):
        data = self.run_data(["ACCA", "ABBA", "CAAC", "BAAB"] * 4 + ["ADDA", "DAAD"] * 2)
        checks = decision.summary([data], 902000)["checks"]
        self.assertTrue(checks["doubleWithinTolerance"])
        self.assertEqual(checks["bypassEquivalent"], "pass")
        self.assertEqual(checks["pulseDetected"], "pass")

    def test_all_four_require_coverage(self):
        data = self.run_data(["ABBA", "BAAB"] * 4)
        data["blocks"][1]["clocksPct"] = {"902000": 97.999}
        data["blocks"][-1]["clocksPct"] = {}
        result = decision.summary([data], 902000)
        self.assertEqual(result["contrasts"]["B"]["n"], 6)
        self.assertEqual(result["checks"]["pulseDetected"], "insufficient")
        self.assertEqual(len(result["rejected"]), 2)

    def test_independent_quartets(self):
        data = self.run_data(["ACCA"] * 8)
        self.assertEqual(decision.summary([data], 902000)["checks"]["bypassEquivalent"], "insufficient")
        with self.assertRaisesRegex(ValueError, "overlapping"):
            decision.summary([data, data], 902000)
        with self.assertRaisesRegex(ValueError, "pool"):
            decision.summary([data, dict(data, session="b")], 902000)

    def test_dose_inconsistent(self):
        data = self.run_data(["ABBA", "ADDA"])
        data["blocks"][5]["units"] = 300
        with self.assertRaisesRegex(ValueError, "pulse sizes"):
            decision.summary([data], 902000)

    def test_short_screen(self):
        data = self.run_data(["AXXA", "ABBA", "XAAX"])
        data["thermal"] = [dict(batteryC=t, status=0) for t in [39, 40, 41, 42]]
        self.assertEqual(decision.screen(data, 902000), "missing-pass")
        first, control, last = data["comparisons"]
        first.update(passDeltaMs=-0.9, deltaMs=-0.85)
        last.update(passDeltaMs=-0.85, deltaMs=-1.1)
        self.assertEqual(decision.screen(data, 902000), "retest")
        last.update(deltaMs=-1.45)
        self.assertEqual(decision.screen(data, 902000), "inconclusive")
        for part in (first, last):
            part.update(deltaMs=-0.15, passDeltaMs=0.1)
        self.assertEqual(decision.screen(data, 902000), "below-resolution")
        control.update(deltaMs=0.8)
        self.assertEqual(decision.screen(data, 902000), "pulse")
        last.update(repeatSpreadMs=1.01)
        self.assertEqual(decision.screen(data, 902000), "drift")
        data["thermal"][-1]["batteryC"] = 45
        self.assertEqual(decision.screen(data, 902000), "thermal")

    def test_pass_evidence(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "pass-3.csv"
            p.write_text("".join(f"{i},1,5000000\n" for i in range(20)))
            self.assertEqual(blocks.measured_pass(p, 2, 17, 1)["passSamples"], 16)
            with self.assertRaisesRegex(ValueError, "unacknowledged"):
                blocks.measured_pass(p, 2, 17, 0)
            with self.assertRaisesRegex(ValueError, "missing"):
                blocks.measured_pass(p, 2, 16, 1)

    def test_thermal_windows(self):
        for temp, start in ((41.6, True), (45, False), (None, False)):
            with self.assertRaisesRegex(ValueError, "outside"):
                capture.check_thermal(dict(batteryC=temp, status=0), start)
        capture.check_thermal(dict(batteryC=41.5, status=0), True)
