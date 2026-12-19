import runpy
import unittest
from pathlib import Path


analyze = runpy.run_path(str(Path(__file__).resolve().parents[1] / "experiments/turnip_pacing.py"))["analyze"]


def buffer(frame, start, end, events=(), simultaneous=0):
    rows = [(start, "start_cmd_buffer", f"simultaneousUse={simultaneous}"), *events,
            (end, "end_cmd_buffer", "")]
    return [f"{frame},{start},{t * 1_000_000},{event},{extra}, ctx=1" for t, event, extra in rows]


def output(frame, t):
    return buffer(frame, t, t + 1, [(t, "start_blit_image", ""), (t + 1, "end_blit_image", "")])


class TurnipPacingTest(unittest.TestCase):
    def setUp(self):
        self.anchor = output(11, 9)
        self.final = buffer(13, 64, 65)
        self.draw = buffer(12, 22, 51, [(23, "start_render_pass", ""), (34, "end_draw_ib_sysmem", ""),
                                        (29, "start_generic_clear", ""), (35, "end_render_pass", ""),
                                        (38, "start_compute_indirect", "cs_sha1=B"),
                                        (48, "end_compute_indirect", "size=0x0x0")])

    def indirect_rows(self, sizes):
        events = [(20, "start_render_pass", "hasDepth=true, width=1920"),
                  (21, "end_render_pass", "lrz=true, lrzStatus=DIR_LESS, lrzWriteDisableReason="),
                  (21, "start_render_pass", "hasDepth=false"),
                  (22, "end_render_pass", "lrz=false, lrzStatus=DISABLED")]
        for index, size in enumerate(sizes):
            start = 23 + 2 * index
            events.extend([(start, "start_compute_indirect", "unaligned=0, cs_sha1=X"),
                           (start + 2, "end_compute_indirect", f"size={size}")])
        return self.anchor + buffer(12, 19, 45, events) + output(12, 53) + self.final

    def test_indirect_data_is_opt_in_and_requires_mesa_capture(self):
        rows = self.indirect_rows(["0x0x0"])
        self.assertNotIn("indirect", analyze(rows))
        for modes in ("", "print_csv", "indirects", "print_csv,noindirects"):
            with self.subTest(modes=modes), self.assertRaisesRegex(ValueError, "MESA_GPU_TRACES"):
                analyze(rows, indirect_env={"MESA_GPU_TRACES": modes})

    def test_indirect_dispatches_split_empty_grids_and_preserve_total_time(self):
        rows = self.indirect_rows(["1x0x5", "2x3x4", "2x3x4", "3x4x5", "0x0x0"])
        report = analyze(rows, workloads=True, indirect_env={"MESA_GPU_TRACES": "indirects,print_csv"})
        indirect = report.pop("indirect")
        self.assertEqual(analyze(rows, workloads=True), report)
        full, empty = indirect["dispatches"]
        self.assertEqual((False, 108, 3, 6.0),
                         (full["empty"], full["gridProduct"], full["calls"], full["msPerFrame"]))
        self.assertEqual((True, 0, 2, 4.0),
                         (empty["empty"], empty["gridProduct"], empty["calls"], empty["msPerFrame"]))
        depth, = indirect["depthPasses"]
        self.assertEqual(("1920", "true", "DIR_LESS", 1.0),
                         (depth["width"], depth["lrz"], depth["lrzStatus"], depth["msPerFrame"]))

    def test_indirect_size_requires_three_unsigned_words(self):
        for size in ("2x1", "1x2x3x4", "-3x2x1", "1x4294967296x1"):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "invalid indirect grid"):
                analyze(self.indirect_rows([size]), indirect_env={"MESA_GPU_TRACES": "print_csv,indirects"})

    def test_invalid_lrz_state_has_no_direction(self):
        rows = [row.replace("lrz=true", "lrz=false") for row in self.indirect_rows(["1x1x1"])]
        result = analyze(rows, indirect_env={"MESA_GPU_TRACES": "print_csv,indirects"})
        depth, = result["indirect"]["depthPasses"]
        self.assertIsNone(depth["lrzStatus"])

    def test_time_order_not_batch_order_and_no_double_counting(self):
        rows = self.anchor + self.draw + buffer(12, 12, 16, simultaneous=4) + output(12, 53) + self.final
        result = analyze(rows)
        self.assertEqual(1, result["frames"])
        self.assertEqual(1, result["buffersOverBudget"])
        self.assertEqual(dict(frame=44, inBuffers=34, simultaneousBuffers=4, gaps=10, preRenderGaps=8,
                              preRenderGapsAfterSimultaneous=6, laterGaps=2), result["slowest5PercentMeanMs"])
        self.assertEqual([dict(event="compute_indirect", id="B", calls=1, msPerFrame=10)],
                         result["expensiveShaders"])
        self.assertEqual(0, analyze(rows, 25)["buffersOverBudget"])

    def test_trailing_commands_belong_to_their_frame(self):
        rows = self.anchor + self.draw + output(12, 52) + buffer(12, 54, 56) + self.final
        self.assertEqual(46, analyze(rows)["ms"]["frame"]["p50"])

    def test_timeline_tracks_previous_buffer_and_actual_blit(self):
        rows = self.anchor + self.draw + buffer(12, 12, 16, simultaneous=4)
        rows += output(12, 53) + buffer(12, 54, 56) + self.final
        report = analyze(rows, timeline=True)
        frame, = report.pop("timeline")
        self.assertEqual(analyze(rows), report)
        self.assertEqual((12, 10_000_000, 54_000_000, 56_000_000),
                         (frame["frame"], frame["startNs"], frame["blitEndNs"], frame["endNs"]))
        self.assertEqual([[10_000_000, 12_000_000, False], [16_000_000, 22_000_000, True],
                          [51_000_000, 53_000_000, False], [54_000_000, 54_000_000, False]],
                         frame["gapsNs"])

    def test_timeline_preserves_anchor_and_zero_gap(self):
        rows = self.anchor + buffer(11, 11, 22, simultaneous=1) + self.draw + output(12, 53) + self.final
        frame, = analyze(rows, timeline=True)["timeline"]
        self.assertEqual([22_000_000, 22_000_000, True], frame["gapsNs"][0])

    def test_budget_window_splits_compute_render_and_gaps(self):
        rows = self.anchor + self.draw + output(12, 53) + self.final
        result = analyze(rows, 25, budget_window=1)
        budget = result.pop("budget")
        self.assertEqual(analyze(rows, 25), result)
        self.assertEqual(44, budget["observed"]["slowestMsPerFrame"])
        self.assertEqual(30, budget["noGaps"]["slowestMsPerFrame"])
        cuts = budget["requiredCutPercent"]
        self.assertEqual(40, cuts["compute"]["worst"])
        self.assertEqual(33.333, cuts["render"]["worst"])
        self.assertEqual(18.182, cuts["computeAndRender"]["worst"])
        self.assertEqual(0, budget["requiredCutPercentNoGaps"]["compute"]["worst"])
        self.assertEqual(1, budget["noGaps"]["withinBudget"])

    def test_impossible_windows_count_toward_percentiles(self):
        rows = self.anchor + self.draw + output(12, 53)
        rows += buffer(13, 54, 63, [(54, "start_render_pass", ""), (63, "end_render_pass", "")])
        rows += output(13, 63) + buffer(14, 65, 66)
        budget = analyze(rows, 30, budget_window=1)["budget"]
        self.assertEqual(dict(impossible=1, p50=0, p95=None, worst=None),
                         budget["requiredCutPercent"]["compute"])
        self.assertEqual(1, budget["observed"]["withinBudget"])

    def test_budget_uses_full_overlapping_windows_including_the_last(self):
        rows = self.anchor
        start = 10
        for frame, duration in enumerate((10, 30, 50), 12):
            rows += buffer(frame, start, start + 9, [(start, "start_render_pass", ""),
                                                      (start + 9, "end_render_pass", "")])
            start += duration
            rows += output(frame, start - 1)
        budget = analyze(rows + buffer(15, start, start + 1), 50, budget_window=2)["budget"]
        self.assertEqual(2, budget["windows"])
        self.assertEqual(1, budget["observed"]["withinBudget"])
        self.assertEqual(13, budget["observed"]["slowestStart"])
        self.assertEqual(2, budget["noGaps"]["withinBudget"])

    def test_invalid_budget_windows(self):
        for size in (-1, 0, 2):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "budget window"):
                analyze(self.anchor + self.draw + output(12, 53) + self.final, budget_window=size)

    def test_cost_window_includes_initial_and_internal_gaps_without_counting_nested_work(self):
        rows = self.anchor + self.draw + output(12, 53)
        rows += buffer(13, 55, 62, [(55, "start_render_pass", "width=640"),
                                    (57, "end_render_pass", "tiledRender=false"),
                                    (57, "start_compute", "cs_sha1=B"), (62, "end_compute", "")])
        rows += output(13, 62) + buffer(14, 63, 64)
        result = analyze(rows, cost_window=1)
        report = result.pop("windowCosts")
        self.assertEqual(result, analyze(rows))
        self.assertEqual((13, 12, 0), (report["fastestStart"], report["slowestStart"], report["sharedFrames"]))
        self.assertEqual(35, report["total"]["deltaMsPerFrame"])
        for side in ("fastNs", "slowNs"):
            self.assertEqual(report["total"][side], sum(s[side] for s in report["stages"].values()))
        self.assertEqual(11, report["stages"]["initialGap"]["deltaMsPerFrame"])
        self.assertEqual(2, report["stages"]["intraFrameGap"]["deltaMsPerFrame"])
        self.assertEqual(7, report["stages"]["otherInBuffers"]["deltaMsPerFrame"])
        self.assertEqual([12, 10, -2, -5], [row["deltaMsPerFrame"] for row in report["regions"]])
        indirect, direct = report["regions"][1], report["regions"][-1]
        self.assertEqual(("compute_indirect", "B", 0, 1),
                         (indirect["event"], indirect["id"], indirect["fastCalls"], indirect["slowCalls"]))
        self.assertEqual(("compute", "B", 1, 0),
                         (direct["event"], direct["id"], direct["fastCalls"], direct["slowCalls"]))

    def test_cost_windows_may_overlap_and_include_last_complete_frame(self):
        rows = list(self.anchor)
        start = 10
        for frame, duration in enumerate((10, 30, 50), 12):
            rows += buffer(frame, start, start + 9, [(start, "start_render_pass", ""),
                                                      (start + 9, "end_render_pass", "")])
            start += duration
            rows += output(frame, start - 1)
        rows += buffer(15, start, start + 1)
        report = analyze(rows, cost_window=2)["windowCosts"]
        self.assertEqual((12, 13, 1), (report["fastestStart"], report["slowestStart"], report["sharedFrames"]))
        self.assertEqual(20, report["stages"]["intraFrameGap"]["deltaMsPerFrame"])
        self.assertEqual(0, report["regions"][0]["deltaMsPerFrame"])
        one = analyze(rows, cost_window=3)["windowCosts"]
        self.assertEqual(3, one["sharedFrames"])
        self.assertEqual(0, one["total"]["deltaMsPerFrame"])
        for size in (-1, 0, 4):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "cost window"):
                analyze(rows, cost_window=size)

    def test_busy_windows_ignore_idle_time_and_count_draws_and_groups(self):
        rows = list(self.anchor)
        for frame, start, groups, draws, duration in [(12, 60, 2, 3, 10), (13, 71, 4, 2, 20)]:
            shape = ("local_size_x=8, local_size_y=8, local_size_z=1, "
                     f"num_groups_x={groups}, num_groups_y=5, num_groups_z=1, unaligned=0, cs_sha1=X")
            rows += buffer(frame, start, start + duration, [
                (start, "start_compute", shape), (start + 1, "end_compute", ""),
                (start + 1, "start_compute_indirect", "unaligned=0, cs_sha1=X"),
                (start + 3, "end_compute_indirect", f"size={groups}x3x1"),
                (start + 3, "start_render_pass", "hasDepth=false"),
                (start + 4, "start_draw_ib_sysmem", ""),
                (start + duration - 1, "end_draw_ib_sysmem", ""),
                (start + duration, "end_render_pass", f"tiledRender=false, drawCount={draws}")])
            rows += output(frame, start + duration)
        rows += buffer(14, 93, 94)
        options = dict(sysmem=True, grids=True, cost_window=1, indirect_env={"MESA_GPU_TRACES": "print_csv,indirects"})
        result = analyze(rows, busy_window=1, **options)
        report = result.pop("busyWindowCosts")
        self.assertEqual(analyze(rows, **options), result)
        self.assertEqual((12, 13), (result["windowCosts"]["slowestStart"], report["slowestStart"]))
        self.assertEqual((11_000_000, 21_000_000), (report["total"]["fastNs"], report["total"]["slowNs"]))
        self.assertEqual(10, sum(row["deltaMsPerFrame"] for row in report["stages"].values()))
        self.assertNotIn("initialGap", report["stages"])
        self.assertNotIn("intraFrameGap", report["stages"])
        regions = {r["event"]: r for r in report["regions"]}
        self.assertEqual({"compute": ("groups", 10, 20), "compute_indirect": ("groups", 6, 12),
                          "render_pass": ("draws", 3, 2)},
                         {k: (r["unit"], r["fastUnits"], r["slowUnits"]) for k, r in regions.items()})
        self.assertEqual(50_000, regions["compute"]["slowNsPerUnit"])

    def test_busy_window_keeps_tiled_draws_separate_and_omits_incomplete_counts(self):
        rows = list(self.anchor)
        for t, fields in [(11, "tiledRender=true, drawCount=3"),
                          (13, "tiledRender=false, drawCount=2"),
                          (15, "tiledRender=false, drawCount=5"),
                          (17, "tiledRender=false")]:
            rows += buffer(12, t, t + 2, [(t, "start_render_pass", ""), (t + 2, "end_render_pass", fields)])
        rows += output(12, 20) + self.final
        data = analyze(rows, busy_window=1)["busyWindowCosts"]
        direct, tiled = sorted(data["regions"], key=lambda r: r["tiledRender"])
        self.assertNotIn("unit", direct)
        self.assertEqual(3, tiled["fastUnits"])
        self.assertEqual("draws", tiled["unit"])

    def test_busy_window_does_not_infer_missing_or_unaligned_workgroups(self):
        rows = self.indirect_rows(["0x1x1", "2x2x1", "2x2x1"])
        opts = dict(busy_window=1, indirect_env={"MESA_GPU_TRACES": "print_csv,indirects"})

        def region(data, **options):
            regions = analyze(data, **options)["busyWindowCosts"]["regions"]
            return next(r for r in regions if r["event"] == "compute_indirect")

        self.assertNotIn("unit", region(rows, busy_window=1))
        self.assertEqual(8, region(rows, **opts)["fastUnits"])
        unaligned = [r.replace("unaligned=0", "unaligned=1") if ",25000000," in r else r for r in rows]
        self.assertNotIn("unit", region(unaligned, **opts))
        empty = region(self.indirect_rows(["0x2x3"]), **opts)
        self.assertEqual(0, empty["slowUnits"])
        self.assertNotIn("slowNsPerUnit", empty)

    def test_exclusive_regions_with_nested_events(self):
        rows = self.anchor + self.draw + output(12, 53) + self.final
        summary = analyze(rows, workloads=True)
        work = summary.pop("workloads")
        self.assertEqual(summary, analyze(rows))
        self.assertEqual(dict(compute=0, compute_indirect=10, render_pass=12, blit_image=1,
                              otherInBuffers=7), work["msPerFrame"])
        self.assertEqual(sum(work["msPerFrame"].values()), summary["ms"]["inBuffers"]["mean"])
        self.assertEqual(["B"], [c["id"] for c in work["computeShaders"]])
        self.assertEqual(10_000_000, work["computeShaders"][0]["ns"])
        self.assertEqual("B", summary["mostFrequent"][0]["id"])

    def test_passes_split_by_rendering_mode_and_account_for_absent_frames(self):
        shape = "width=1920, height=1080, attachment_count=5, loadCPP=14, storeCPP=22, ubwc=yyyy|y"
        rows = self.anchor
        for frame, t, tiled in [(12, 12, "false"), (13, 20, "true"), (14, 28, "false")]:
            rows += buffer(frame, t, t + 4, [(t, "start_render_pass", shape),
                                            (t + 3, "end_render_pass", f"tiledRender={tiled}")])
            rows += output(frame, t + 5)
        result = analyze(rows + buffer(15, 37, 38), workloads=True)
        work = result["workloads"]
        self.assertEqual([("false", 2, 2), ("true", 1, 1)],
                         [(p["tiledRender"], p["calls"], p["msPerFrame"]) for p in work["renderPasses"]])
        self.assertEqual("yyyy|y", work["renderPasses"][0]["ubwc"])
        self.assertEqual([], result["mostFrequent"])
        self.assertEqual([], work["computeShaders"])

    def test_invalid_regions_cannot_contribute_twice(self):
        for message, events in [
            ("overlapping", [(18, "start_render_pass", ""), (19, "start_compute", "cs_sha1=B")]),
            ("overlapping", [(18, "start_render_pass", ""), (20, "end_render_pass", ""),
                             (19, "start_compute", "cs_sha1=B")]),
            ("invalid dispatch", [(18, "start_render_pass", ""), (20, "end_blit_image", "")]),
            ("missing compute", [(18, "start_compute", "")]),
            ("incomplete", [(18, "start_render_pass", "")]),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                analyze(self.anchor + buffer(12, 17, 23, events) + output(12, 25) + self.final, workloads=True)

    def test_draw_ib_excludes_pass_setup_and_counts_nested_work_once(self):
        rows = self.anchor + buffer(12, 12, 58, [
            (13, "start_render_pass", "width=1920"),
            (15, "start_draw_ib_sysmem", ""), (28, "end_draw_ib_sysmem", ""),
            (18, "start_generic_clear", ""), (19, "end_generic_clear", ""),
            (31, "end_render_pass", "tiledRender=false, drawCount=7"),
            (31, "start_compute", "cs_sha1=a"), (44, "end_compute", ""),
            (45, "start_compute_indirect", "cs_sha1=b"), (53, "end_compute_indirect", "size=0x0x0"),
        ]) + output(12, 59) + self.final
        result = analyze(rows, sysmem=True, workloads=True)
        phases = result.pop("sysmem")
        self.assertEqual(analyze(rows, workloads=True), result)
        self.assertEqual(dict(begin=2, drawIB=13, finish=3), phases["msPerFrame"])
        self.assertEqual(34, phases["computeAndDrawMs"]["mean"])
        self.assertEqual(1, phases["computeAndDrawOverBudget"])
        self.assertEqual(0, analyze(rows, 25, sysmem=True)["sysmem"]["computeAndDrawOverBudget"])
        self.assertEqual(7, phases["renderPasses"][0]["draws"])
        self.assertEqual("1920", phases["renderPasses"][0]["width"])

    def test_sysmem_requires_one_enclosed_draw_ib(self):
        start = (17, "start_render_pass", "")
        begin = (18, "start_draw_ib_sysmem", "")
        end = (19, "end_draw_ib_sysmem", "")
        finish = (20, "end_render_pass", "tiledRender=false, drawCount=1")
        for events in [[begin], [start, end], [start, begin, begin], [start, begin, end, end],
                       [start, begin, finish], [start, begin, (21, *end[1:]), finish],
                       [start, begin, end, (20, "end_render_pass", "tiledRender=true")]]:
            with self.subTest(events=events), self.assertRaisesRegex(ValueError, "sysmem"):
                analyze(self.anchor + buffer(12, 16, 23, events) + output(12, 25) + self.final, sysmem=True)

    def test_direct_grids_distinguish_sizes_without_guessing_indirect_arguments(self):
        grid = ("unaligned=0, local_size_x=8, local_size_y=8, local_size_z=1, "
                "num_groups_x=240, num_groups_y=135, num_groups_z=1, cs_sha1=abc")
        rows = self.anchor + buffer(12, 12, 21, [
            (12, "start_compute", grid), (14, "end_compute", ""),
            (14, "start_compute", grid), (15, "end_compute", ""),
            (15, "start_compute", grid.replace("240", "120")), (16, "end_compute", ""),
            (16, "start_compute_indirect", "cs_sha1=abc"), (17, "end_compute_indirect", "size=0x0x0"),
            (18, "start_render_pass", ""), (20, "end_render_pass", ""),
        ]) + output(12, 22) + self.final
        grids = analyze(rows, grids=True)["directDispatches"]
        self.assertEqual([(2, 240, 3000000), (1, 120, 1000000)],
                         [(g["calls"], g["groups"][0], g["ns"]) for g in grids])
        self.assertEqual((8, 8, 1), grids[0]["local"])
        self.assertFalse(grids[0]["unaligned"])

    def test_refuse_unusable_windows(self):
        for message, middle in [
            ("overlapping", self.draw + output(12, 49)),
            ("one blit", self.draw),
            ("one blit", self.draw + output(12, 51) + output(12, 53)),
            ("no render pass", output(12, 51)),
            ("invalid command buffer boundary", buffer(12, 11, 12, [(18, "start_render_pass", "")])),
            ("consecutive", output(14, 80)),
            ("multiple contexts", [row.replace("ctx=1", "ctx=2") for row in self.draw]),
            ("incomplete dispatch", buffer(12, 20, 23, [(21, "start_compute", "cs_sha1=X")]))
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                analyze(self.anchor + middle + self.final)

    def test_truncated_capture(self):
        with self.assertRaisesRegex(ValueError, "truncated"):
            analyze(self.anchor + self.draw + output(12, 51) + self.final[:-1])
