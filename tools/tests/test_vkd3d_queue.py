import json
from pathlib import Path
import runpy
import unittest


tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / "experiments/vkd3d_queue.py"))


def event(start, duration, tid="regions", pid="0x0284", name="WAIT BEFORE SIGNAL"):
    return dict(ph="X", ts=start, dur=duration, tid=tid, pid=pid, name=name)


class QueueTimelineTest(unittest.TestCase):
    def setUp(self):
        self.presents = [event(start, 500, "0x44", "IDXGISwapChain::Present()", "PRESENT")
                         for start in (0, 50000, 90000, 150000, 200000)]

    def test_overlapping_workers_and_partial_boundaries(self):
        rows = self.presents + [
            event(40000, 30000), event(55000, 20000, pid="0x0288"),
            event(149000, 2000), event(150000, 123), event(49900, 100),
            event(75000, 600, "overhead"), event(80000, 65000, "submit"),
            event(100000, 4000, "wait", "present"), event(105000, 0, name="CPU WAIT"),
        ]
        result = tool["analyze"](reversed(rows))
        self.assertEqual(100, result["windowMs"])
        self.assertEqual(2, result["presentIntervals"]["count"])
        self.assertEqual(60, result["presentIntervals"]["p95Ms"])
        regions = result["regions"]
        self.assertEqual(3, regions["WAIT BEFORE SIGNAL"]["count"])
        self.assertEqual(13, regions["WAIT BEFORE SIGNAL"]["unionMsPerInterval"])
        self.assertEqual(0.3, regions["submitOverhead"]["unionMsPerInterval"])
        self.assertEqual(0.5, regions["presentBlock"]["meanMs"])
        self.assertEqual(2, regions["presentWaitWorker"]["unionMsPerInterval"])
        self.assertEqual(0, regions["CPU WAIT"]["meanMs"])
        self.assertNotIn("submit", regions)

    def test_incomplete_ambiguous_or_duplicate_boundaries(self):
        for rows in (self.presents[:3], self.presents + self.presents,
                     self.presents + [dict(self.presents[0], tid="other", ts=300000)]):
            with self.assertRaises(ValueError):
                tool["analyze"](rows)

    def test_ghost_matches_fence_completion_and_next_direct_cpu_submission(self):
        rows = [dict(p, name=f"PRESENT (id = {i})") for i, p in enumerate(self.presents)]
        rows.append(event(70000, 1000, "family 0, COMPUTE, tid 1", "c", "SIGNAL"))
        for i, start in [(1, 50000), (2, 90000)]:
            rows.extend([
                event(start + 10000, 20000, "event", "c", f"event: a, fence: b, value {i}"),
                event(start + 28000, 1000, "family 0, DIRECT, tid 2", "d", rows[i]["name"] + " (blit)"),
                dict(ph="i", ts=rows[i + 1]["ts"] - 1000, tid="cpu", pid="d", name=f"SUBMIT #{i}"),
            ])
        result = tool["ghost_phases"](list(reversed(rows)))
        self.assertEqual(2, result["intervals"])
        self.assertEqual(30, result["meanMs"]["presentToComputeEvent"])
        self.assertEqual(19, result["meanMs"]["computeEventToDirectSubmit"])
        self.assertEqual(20, result["meanMs"]["blitToDirectSubmit"])
        self.assertEqual(0, result["submittedBeforeBlit"])
        self.assertEqual(29, result["slowestMeanMs"]["computeEventToDirectSubmit"])
        self.assertEqual(1, result["slowestMeanMs"]["directSubmitToNextPresent"])
        for invalid in [rows[:-1], rows + [rows[-3]], rows + [rows[-2]],
                        rows + [dict(rows[-3], name="another fence")],
                        rows + [dict(rows[-1], ts=92000)]]:
            with self.assertRaises(ValueError):
                tool["ghost_phases"](invalid)

    def test_next_submit_can_precede_completion_of_the_previous_blit(self):
        rows = [dict(p, name=f"PRESENT (id = {i})") for i, p in enumerate(self.presents)]
        rows.append(event(70000, 1000, "family 0, COMPUTE, tid 1", "c", "SIGNAL"))
        for i, start in [(1, 50000), (2, 90000)]:
            rows.extend([
                event(start + 10000, 20000, "event", "c", f"event: a, fence: b, value {i}"),
                event(start + 48000, 1000, "family 0, DIRECT, tid 2", "d", rows[i]["name"] + " (blit)"),
                dict(ph="i", ts=rows[i + 1]["ts"] - 1000, tid="cpu", pid="d", name=f"SUBMIT #{i}"),
            ])
        result = tool["ghost_phases"](list(reversed(rows)))
        self.assertEqual(1, result["submittedBeforeBlit"])
        self.assertEqual(49, result["meanMs"]["presentToBlit"])
        self.assertEqual(19, result["meanMs"]["computeEventToBlit"])
        self.assertEqual(0, result["meanMs"]["blitToDirectSubmit"])
        with self.assertRaises(ValueError):
            tool["ghost_phases"](rows + [rows[-2]])

    def test_trailing_commas_and_instant_events(self):
        rows = self.presents + [dict(ph="i", ts=74000, tid="cpu", pid=1, name="SUBMIT #3")]
        lines = ["[", *(json.dumps(item) + ",\n" for item in rows), "]"]
        self.assertEqual(rows, list(tool["events"](lines)))
        self.assertEqual(2, tool["analyze"](tool["events"](lines))["presentIntervals"]["count"])
        for item in (event(10, -1), event(float("inf"), 1), dict(event(0, 1), ph="unknown")):
            with self.assertRaises(ValueError):
                list(tool["events"]([json.dumps(item)]))
