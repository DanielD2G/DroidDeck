import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
try:
    import pipeline_capture
    import pipeline_uid as uid
finally:
    sys.path.pop(0)


def period(ts, active, app=1001, gpu=0):
    return dict(ts=ts, dur=10000000, active_ns=active, uid=app, gpu=gpu)


class UidTest(unittest.TestCase):
    def test_partial_periods_are_bounded_and_distinct_gpus_do_not_merge(self):
        rows = [period(0, 9000000), period(0, 1000000, gpu=1), period(10000000, 2000000)]
        report = uid.summarize(rows, 1001, [5000000, 10000000, 15000000])
        self.assertEqual("observed", report["status"])
        a, b = report["periods"]
        self.assertEqual((2, 3.5), (a["lowerMsPerFrame"], a["upperMsPerFrame"]))
        self.assertEqual(0.5, b["upperMsPerFrame"])

    def test_no_false_zero_or_ambiguous_game(self):
        self.assertEqual("no-periods", uid.attribution(lambda sql: [], 1, [0, 1])["status"])
        for processes in ([], [dict(uid="[NULL]")], [dict(uid="1001"), dict(uid="1002")]):

            def db(sql):
                return [period(0, 10)] if sql == uid.PERIODS else processes

            self.assertEqual("no-game-uid", uid.attribution(db, 1, [0, 20])["status"])

    def test_invalid_or_double_counted_data(self):
        for active in (-1, 10000001, "[NULL]"):
            self.assertEqual("invalid-period", uid.summarize([period(0, active)], 1001, [0, 20])["status"])
        rows = [period(0, 1), period(1, 2)]
        self.assertEqual("overlapping-periods", uid.summarize(rows, 1001, [0, 20])["status"])
        rows[1]["uid"] = 1000
        self.assertEqual("observed", uid.summarize(rows, 1001, [0, 20])["status"])

    def test_capture_and_composition(self):
        self.assertIn("power/gpu_work_period", pipeline_capture.config(10))
        dump = "unrelated CLIENT\n + game\n | 1 | DEVICE | 88 |\n | HUD | CLIENT |\n"
        rows = uid.composition(dump)
        self.assertEqual(["DEVICE", "CLIENT"], [r["mode"] for r in rows])
        self.assertEqual("+ game", rows[0]["layer"])
