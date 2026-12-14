import runpy
import unittest
from pathlib import Path


draws = runpy.run_path(str(Path(__file__).resolve().parents[1] / "experiments/turnip_draws.py"))
analyze = draws["analyze"]
shader_invocations = draws["shader_invocations"]
interior_frames = draws["interior_frames"]


def render(marked, count, *, end=200, frame=1, extra=""):
    rows = [(0, "start_render_pass", "width=64, height=32, loadCPP=0, storeCPP=4, ubwc=|y")]
    for i in range(marked):
        args = f"vs_sha1=v, tcs_sha1=, tes_sha1=, gs_sha1=, fs_sha1=f, count={i * 3}" + extra
        rows.extend([(i * 10, "start_draw", args), (i * 10 + 9, "end_draw", "")])
    rows.append((end, "end_render_pass", f"drawCount={count}, tiledRender=false"))
    return [f"{frame},2,{ts},{name},{payload}, ctx=1" for ts, name, payload in rows]


class TurnipDrawsTest(unittest.TestCase):
    def test_single_draw_times_by_order_use_only_unmarked_passes(self):
        rows = []
        for frame in range(1, 5):
            if frame % 2:
                sample = render(1, 1, frame=frame, end=900,
                                extra=", instances=1, indexed=0, vsBegin=0, fsBegin=0")
                sample[1] = sample[1].replace("count=0", "count=3")
                sample[2] = sample[2].replace("end_draw,,", f"end_draw,sampled=1, vsEnd=3, fsEnd={frame},")
                rows += sample * 2
            else:
                rows += render(0, 1, frame=frame, end=100 + frame) + render(0, 1, frame=frame, end=400)
        result = analyze(rows, single_draw=True, contrast_radius=1)
        group, = result["groups"]
        self.assertIsNone(group["contrast"])
        a, b = group.pop("singleDrawOrder")["slots"]
        self.assertEqual((206, 103, 2, 2), (a["controlNs"], a["medianNs"], a["control"], a["sampled"]))
        self.assertEqual((2, 800, 400, 2), (b["ordinal"], b["controlNs"], b["medianNs"], b["measured"]))
        self.assertEqual(([3, 3], [1, 3]), (a["vsInvocations"], b["fsInvocations"]))
        self.assertEqual(result, analyze(rows, contrast_radius=1))

    def test_single_draw_requires_stable_occurrences_and_signatures(self):
        def ordered(rows):
            return analyze(rows, single_draw=True)["groups"][0]["singleDrawOrder"]

        a = render(1, 1, frame=1, extra=", instances=1, indexed=0")
        b = render(1, 1, frame=2, extra=", instances=1, indexed=0")
        c = render(0, 1, frame=3)
        self.assertEqual("variable multiplicity", ordered(a + c)["excluded"])
        self.assertEqual("variable multiplicity", ordered(a + b + b + c)["excluded"])
        for rows in (a + b, b + c):
            self.assertIn("insufficient", ordered(rows)["slots"][0]["excluded"])
        self.assertEqual("unknown draw", ordered(a + b + c)["slots"][0]["excluded"])
        for name, value in (("fs_sha1", "g"), ("instances", "2"), ("count", "4"), ("indexed", "1")):
            rows = [r.replace("count=0", "count=3") for r in a + b + c]
            original = dict(fs_sha1="f", instances="1", count="3", indexed="0")[name]
            rows[1] = rows[1].replace(f"{name}={original}", f"{name}={value}")
            self.assertEqual("varying signature", ordered(rows)["slots"][0]["excluded"])

    def test_interior_frames_drop_truncated_edges(self):
        complete = render(1, 1, frame=4)
        rows = ["cut"] + render(1, 1, frame=3)[1:] + complete + render(2, 2, frame=5)[:2]
        lines = [s + "\n" for s in rows] + ["partial"]
        self.assertEqual(complete, [s.rstrip() for s in interior_frames(lines)])
        with self.assertRaisesRegex(ValueError, "out-of-order"):
            list(interior_frames(["cut\n", "5,next\n", "4,earlier\n"]))
        with self.assertRaisesRegex(ValueError, "no fully sampled"):
            analyze(interior_frames(["cut\n", "5,first\n", "6,last\n"]))

    def test_shader_invocations_weight_by_pass_frequency_and_track_missing(self):
        def sampled(n, frame):
            rows = render(n, n, frame=frame, extra=", vsBegin=2, fsBegin=3")
            return [r.replace("end_draw,,", "end_draw,sampled=1, vsEnd=6, fsEnd=11,") for r in rows]

        rows = sampled(1, 1) + render(0, 1, frame=2) + render(0, 1, frame=3)
        two = [r.replace("fs_sha1=f", "fs_sha1=g") for r in sampled(2, 3)]
        two[2] = two[2].replace("sampled=1", "sampled=0")
        rows += two + render(0, 2, frame=4) + sampled(4, 4) + render(1, 3, frame=4)
        result = shader_invocations(analyze(rows))
        self.assertEqual({"vs": {"v": 5}, "fs": {"f": 6, "g": 4}}, result["perFrame"])
        self.assertEqual((4, 2, 1, 4, 1), tuple(result[k] for k in (
            "frames", "measuredDraws", "missingDraws", "drawsWithoutControl", "partialPasses")))
        for sample in (sampled(1, 1), render(1, 1) + render(0, 1)):
            with self.assertRaisesRegex(ValueError, "no measured"):
                shader_invocations(analyze(sample))

    def test_separate_controls_and_partial_passes(self):
        rows = render(0, 2, end=125) + render(1, 2) + render(2, 2, extra=", dirty=6, instances=4")
        groups = analyze(rows + render(0, 4, frame=2))["groups"]
        self.assertEqual([2, 4], [g["minDraws"] for g in groups])
        self.assertEqual(1.6, groups[0]["durationRatio"])
        self.assertEqual(1, groups[0]["excludedMarks"])
        self.assertEqual(18, groups[0]["drawNs"])
        pair, = groups[0]["programs"]
        self.assertEqual((2, 2, 1, 12), tuple(pair[k] for k in ("calls", "descriptorDirty", "knownCalls", "elements")))
        self.assertNotIn("durationRatio", groups[1])

    def test_unmodified_trace_has_no_instance_information(self):
        group, = analyze(render(2, 2))["groups"]
        self.assertNotIn("elements", group["programs"][0])
        self.assertNotIn("descriptorDirty", group["programs"][0])
        self.assertNotIn("vsInvocations", group)
        self.assertNotIn("contrast", group)

    def test_invocations_use_only_measured_draws_and_separate_unknown_counts(self):
        rows = render(3, 3, extra=", instances=4, vsBegin=4294967295, fsBegin=123")
        rows = [r.replace("end_draw,,", "end_draw,sampled=1, vsEnd=4294967301, fsEnd=243,") for r in rows]
        rows[6] = rows[6].replace("sampled=1", "sampled=0")
        group, = analyze(rows)["groups"]
        pair, = group["programs"]
        for item in (group, pair):
            self.assertEqual(2, item["measuredDraws"])
            self.assertEqual(1, item["unmeasuredDraws"])
            self.assertEqual(18, item["measuredNs"])
            self.assertEqual(12, item["vsInvocations"])
            self.assertEqual(240, item["fsInvocations"])
            self.assertEqual(6, item["measuredKnownVS"])
            self.assertEqual(12, item["measuredElements"])
        self.assertEqual(36, pair["elements"])

    def test_counters_reject_missing_reversed_and_out_of_range_values(self):
        rows = render(1, 1, extra=", vsBegin=5, fsBegin=9")
        for end in ("", "sampled=2, vsEnd=5, fsEnd=9", "sampled=1, vsEnd=5",
                    "sampled=1, vsEnd=4, fsEnd=9", f"sampled=1, vsEnd=5, fsEnd={1<<64}"):
            with self.subTest(end=end), self.assertRaises(ValueError):
                analyze([r.replace("end_draw,,", f"end_draw,{end},") for r in rows])

    def test_contrast_counts_skipped_draws_instead_of_assuming_zero_work(self):
        rows = []
        for frame in (2, 5, 8, 11):
            rows += render(0, 2, frame=frame-1, end=frame * 10)
            sample = render(2, 2, frame=frame, extra=", vsBegin=1, fsBegin=2")
            sample = [r.replace("end_draw,,", f"end_draw,sampled=1, vsEnd=2, fsEnd={frame+2},") for r in sample]
            if frame == 2:
                sample[2] = sample[2].replace("sampled=1", "sampled=0")
            rows += sample + render(0, 2, frame=frame+1, end=frame * 10)
        result = analyze(rows, contrast_radius=1)["groups"][0]["contrast"]
        for row in (result["totals"], result["programs"][0]):
            self.assertEqual((1, 1, 1, 2), tuple(row["low" + k] for k in ("MeasuredDraws", "MissingDraws", "VS", "FS")))
            self.assertEqual((2, 0, 2, 22), tuple(row["high" + k] for k in ("MeasuredDraws", "MissingDraws", "VS", "FS")))

    def test_contrast_partitions_signed_time_by_shape(self):
        rows = []
        for frame, control in ((2, 20), (5, 30), (8, 40), (11, 50)):
            rows += render(0, 3, frame=frame - 1, end=control)
            sample = render(3, 3, frame=frame, end=100 - control, extra=", instances=2, indexed=1")
            if frame == 11:
                sample = [s.replace(",9,end_draw", ",7,end_draw")
                          .replace(",19,end_draw", ",14,end_draw")
                          .replace(",29,end_draw", ",27,end_draw")
                          .replace("count=6,", "count=12,") for s in sample]
            rows += sample + render(0, 3, frame=frame + 1, end=control)
        result = analyze(rows, contrast_radius=1)["groups"][0]["contrast"]
        self.assertEqual([2], result["low"]["frames"])
        self.assertEqual([11], result["high"]["frames"])
        t = result["totals"]
        self.assertEqual((18, 30, 1), (t["lowElements"], t["highElements"], t["matchedCalls"]))
        self.assertEqual((-5, -2, -2, -9, -21),
                         tuple(t[k] for k in ("matchedNs", "mixNs", "unknownNs", "deltaNs", "outsideNs")))

    def test_contrast_requires_unique_pass_and_clean_neighbors_on_both_sides(self):
        rows = []
        for frame in range(1, 20, 3):
            rows += render(1 if frame == 1 else 0, 2, frame=frame, end=frame * 50)
            rows += render(2, 2, frame=frame + 1)
            if frame in (4, 7):
                rows += render(2, 2, frame=frame + 1) if frame == 4 else render(0, 2, frame=frame + 2)
            rows += render(0, 2, frame=frame + 2, end=frame * 50)
        group = analyze(rows, contrast_radius=1)["groups"][0]
        self.assertEqual(4, group["contrast"]["eligible"])
        self.assertEqual([11], group["contrast"]["low"]["frames"])
        self.assertEqual([20], group["contrast"]["high"]["frames"])
        self.assertIsNone(analyze(rows[:-2], contrast_radius=1)["groups"][0]["contrast"])
        with self.assertRaises(ValueError):
            analyze(rows, contrast_radius=0)

    def test_reject_ambiguous_samples(self):
        valid = render(1, 1)
        for rows in (render(0, 1), render(1, 2), render(2, 1), render(1, 1, end=2),
                     valid[:-1], valid[1:], valid[:2] + valid[1:], valid[:2] + valid[3:],
                     [x.replace("false", "true") for x in valid],
                     valid + [x.replace("ctx=1", "ctx=2") for x in valid],
                     valid + render(1, 1, frame=0)):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                analyze(rows)
