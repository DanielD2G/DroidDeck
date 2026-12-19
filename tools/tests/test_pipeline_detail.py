import gzip
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
try:
    import pipeline_capture as capture
    import pipeline_links as links
    import pipeline_detail as detail
    import pipeline_replay as replay
    import pipeline_html
    import pipeline_run
    import pipeline_sources
    import pipeline_symbols
    import pipeline_validate
    import turnip_pacing
finally:
    sys.path.pop(0)


class DetailTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.window = SimpleNamespace(
            edges=[0, 10000, 20000], frames=[dict(endBootNs=10000), dict(endBootNs=20000)]
        )

    def test_unique_display_tokens(self):
        record = dict(
            label="latchBuffer droiddeck_wayland_game#3 - 45",
            token="10",
            present_ns="10021",
            composite_ns="5000",
            commit_ns="1",
            latch_ns="3000",
            present_type="On-time",
        )
        records = [record, dict(record, token="11", present_ns="20000")]

        def run(r):
            return detail.display(self.window, r, "droiddeck_wayland_game#3", "session", 0)

        self.assertEqual(0, run(records)["matched"])
        self.assertEqual(0, run([record, record])["matched"])
        self.assertEqual(0, run([dict(record, present_ns="12000")])["matched"])
        self.assertEqual(1, run([record])["matched"])
        self.assertEqual(1, run([record])["displayGpuComposition"]["unknown"])
        self.assertEqual(1, run([dict(record, gpu_composition="1")])["displayGpuComposition"]["yes"])
        self.assertEqual(1, run([dict(record, gpu_composition="0")])["displayGpuComposition"]["no"])
        self.assertEqual("session/droiddeck_wayland_game#3/45", self.window.frames[0]["displayId"])

    def test_counter_guard(self):
        track = dict(name="GPU", unit="%", samples=[[10, 0], [20, 1], [30, 2], [60, 4], [70, 3]])
        r = replay.counters([(10, 40, "A"), (50, 80, "B")], {"x": track}, 1, 10)["tracks"]["x"]
        self.assertEqual((2, 3), (r["accepted"], r["unassigned"]))
        self.assertEqual(2, r["regions"]["A"]["mean"])
        self.assertEqual(3, r["regions"]["B"]["mean"])

    def test_render_region_draw_buckets_preserve_totals(self):
        lines = ["1,0,0,start_cmd_buffer,ctx=1, simultaneousUse=0"]
        for i, draws in enumerate(["0", "1", "4", "153", "155", "256", ""]):
            lines.extend(
                [
                    f"1,0,{2 * i},start_render_pass,width=1920",
                    f"1,0,{2 * i + 1},end_render_pass,drawCount={draws}",
                ]
            )
        lines.append("1,0,15,end_cmd_buffer,")
        groups = []
        frames = turnip_pacing.buffers(lines, on_region=lambda a, b, k, v: groups.append(v[-1]))
        self.assertEqual(
            groups, ["draws=" + v for v in ("0", "1", "4-7", "128-255", "128-255", "256-511", "unknown")]
        )
        self.assertEqual(frames[1][0].dispatches, turnip_pacing.buffers(lines)[1][0].dispatches)

    def test_reordered_commands_keep_their_regions(self):
        def lines(n, t, k):
            return [
                f"{n},0,{t},start_cmd_buffer,ctx=1, simultaneousUse=0",
                f"{n},0,{t},start_{k},cs_sha1=a",
                f"{n},0,{t + 10},end_{k},",
                f"{n},0,{t + 10},end_cmd_buffer,",
            ]

        data = (
            lines(1, 10, "blit_image")
            + lines(1, 0, "compute")
            + lines(2, 40, "blit_image")
            + lines(2, 30, "compute")
        )
        regions = []
        frames = turnip_pacing.buffers(
            data, on_region=lambda a, b, k, v: regions.append((a, b, k + ":" + str(v)))
        )
        workload = replay.workload(frames, regions, 0, 0, 50)
        baseline = replay.replay(workload, 30)
        self.assertEqual(baseline["observed"], baseline["fixedCommandStarts"])
        self.assertEqual(baseline["observed"], baseline["preserveGaps"])
        r = replay.replay(workload, 30, "compute:a", 50)
        self.assertEqual(25, r["preserveGaps"]["meanNs"])
        self.assertEqual(30, r["fixedCommandStarts"]["meanNs"])
        workload["commands"][1][2] += 1
        with self.assertRaises(ValueError):
            replay.replay(workload, 30)

    def test_cpu_build_id_and_loss(self):
        data = "sample:\n  event_type: cpu-clock:u\n  thread_id: 1\n  time: 900\n  file: /f\n  vaddr_in_file: 11\n  symbol: *f\nlost_situation:\n  sample_count: 1\n  lost_count: 0"
        (self.folder / "12345678.json").write_text('[[16,18,"func"]]')
        table = pipeline_symbols.Resolver(self.folder, {"/f": "12345678"})
        self.assertEqual("func", table.lookup("/f", 17))
        self.assertIsNone(table.lookup("/f", 18))
        self.assertIsNone(table.lookup("/g", 17))
        r = detail.cpu(self.window, data.splitlines(), {1}, resolver=table)
        self.assertEqual(1, r["indexed"])
        self.assertEqual(1, detail.cpu(self.window, data.splitlines(), {2})["unknownThread"])
        r = detail.cpu(self.window, data.replace("/f", "unknown").splitlines(), {1}, ["10-12"])
        self.assertEqual({"FEXMemJIT": 1}, r["modules"])
        for invalid in (data.replace("lost_count: 0", "lost_count: 1"), data.split("lost_")[0]):
            with self.assertRaises(ValueError):
                detail.parse_cpu(invalid.splitlines())

    def test_links_decline_inconsistent_phase(self):
        self.window.outputs = [(100, 1), (5000100, 2), (10000100, 3)]
        self.window.edges = [0, 20000000]
        events = self.window.presents = defaultdict(lambda: defaultdict(list))
        for ts, k in self.window.outputs:
            for suffix in ("", " (blit)"):
                links.record(
                    events,
                    dict(name=f"PRESENT (id = {k + 1})" + suffix, pid="IDXGISwapChain::Present()"),
                    ts - 50,
                    ts if suffix else ts - 20,
                )
        self.assertEqual(3, links.paths(self.window, "s", 1, 1)["gpuMatches"])
        events[8] = events.pop(4)
        self.assertEqual(0, links.paths(self.window, "s", 1, 1)["gpuMatches"])

    def test_wake_paths_stop_at_missing_dependency(self):
        states = [
            (1, 0, 5, "Running", None),
            (2, 4, 6, "R", 1),
            (2, 6, 10, "Running", None),
            (3, 8, 12, "R", 2),
        ]
        labels = {1: "game.other", 2: "game.main", 3: "game.submit.SubmitThread"}
        best = links.scheduler_graph(states, labels)["longest"][0]
        self.assertEqual(12, best["ns"])
        self.assertEqual(12, sum(r["endNs"] - r["startNs"] for r in best["nodes"]))
        self.assertEqual(0, links.scheduler_graph(states[3:], labels)["matched"])

    def test_recipes_and_html(self):
        path = self.folder / "steps.json"
        path.write_text('[["state"],["wait","frames","--count","1"]]')
        self.assertEqual(2, len(pipeline_run.recipe(path)))
        path.write_text('[["state"],["native","--","bad"]]')
        with self.assertRaises(ValueError):
            pipeline_run.recipe(path)
        html = pipeline_html.render({"frames": [], "identity": {"sessionId": "</script><i>oops"}})
        self.assertNotIn("</script><i>", html)
        self.assertNotIn("__TRACE__", html)

    def test_validation(self):
        r = dict(
            identity=dict(app=1, device="abc", output=[10, 20], refreshHz=90),
            mode="profile",
            screen=dict(targetFps=30, refreshPeriodsNs=[10]),
            thermal=[dict(batteryC=38, status=0, cpu=dict(big=dict(maxKHz=10)))] * 2,
        )

        def check(second, images):
            return pipeline_validate.compare([r, second], images)

        images = [[[0], [1]], [[2], [3]]]
        self.assertTrue(check(r, images)["accepted"])
        self.assertIn("scene", check(r, [images[0], [[1], [180]]])["reasons"])
        self.assertIn("missingScene", check(r, [images[0], []])["reasons"])
        hot = dict(r, thermal=[dict(t, batteryC=41) for t in r["thermal"]])
        self.assertIn("temperature", check(hot, images)["reasons"])

    def test_trim(self):
        src = self.folder / "raw.gz"
        dst = self.folder / "trace.gz"
        with gzip.open(src, "wb") as stream:
            stream.write(b"part\na,start_cmd_buffer,\nb,end_cmd_buffer,\nc,start_cmd_buffer,\ncut")
        pipeline_sources.trim(src, dst, "turnip")
        with gzip.open(dst, "rb") as stream:
            self.assertEqual(b"a,start_cmd_buffer,\nb,end_cmd_buffer,\n", stream.read())
        self.assertIn("counter_period_ns: 123", capture.config(5, "gpu.counters", [1], 123))

    def test_launch_failure_does_not_clear_unrelated_overrides(self):
        args = SimpleNamespace(app=3, close=True, deep=True)
        for changed in (True, False):

            def respond(*cmd):
                if cmd[0] == "state":
                    return {"session": {"phase": "IDLE"}}
                if cmd[0] == "start":
                    raise RuntimeError("failed")
                if cmd[:2] == ("env", "set"):
                    return {"pending": ["mine"]}
                if cmd[:2] == ("env", "list"):
                    return {
                        "pending": (["other"] if changed else ["mine"]) if started[0] else [],
                        "pendingOverrides": [],
                    }

            started = [False]

            def device_call(*cmd):
                if cmd[0] == "start":
                    started[0] = True
                return respond(*cmd)

            device = Mock(side_effect=device_call)
            with self.assertRaisesRegex(RuntimeError, "failed"):
                pipeline_sources.run(device, args, [], self.folder, None)
            self.assertEqual(
                not changed, any(c.args == ("env", "clear", "next") for c in device.call_args_list)
            )

    def test_session_driver(self):
        path = "/root/.cache/bench/icd.json"
        args = SimpleNamespace(app=3, close=True, deep=False, driver=path, real_frames=False)
        session = {"id": 7, "focus": {"focusedApp": 3}}
        idle = {"session": {"phase": "IDLE"}}
        state = iter([idle, {"session": session}, {"session": session}, {"session": session}])

        def respond(*cmd):
            if cmd[0] == "state":
                return next(state)
            if cmd == ("env", "list"):
                return {"pending": [], "pendingOverrides": []}
            if cmd[0] == "focus":
                return {"displays": {}}
            if cmd[0] == "quit":
                return {"remaining": []}

        device = Mock(side_effect=respond)
        device.native.side_effect = [{"sha256": "a"}, {"sha256": "b"}]
        with (
            patch.object(capture, "focused", return_value={"sessionId": 7, "app": 3, "pid": 42}),
            patch.object(capture, "capture") as measure,
            self.assertRaisesRegex(ValueError, "driver changed"),
        ):
            pipeline_sources.run(device, args, [], self.folder, None)
        device.assert_any_call(
            "env", "set", f"DD_VK_DRIVER={path}", f"VK_DRIVER_FILES={path}", f"VK_ICD_FILENAMES={path}"
        )
        device.native.assert_called_with(pipeline_sources.DRIVER, path, "42")
        measure.assert_not_called()
        device.assert_any_call("stop")

    def test_crash_dialog_restores_only_our_game(self):
        args = SimpleNamespace(app=3, close=True, deep=True, real_frames=True)
        for sid, app, owned in [(7, 3, True), (8, 3, False), (7, 4, False)]:
            output = self.folder / f"{sid}-{app}"
            output.mkdir()
            session = {"id": 7, "phase": "IDLE", "focus": {"focusedApp": 3}}

            def respond(*cmd):
                if cmd[0] == "state":
                    return {"session": session}
                if cmd[:2] == ("env", "list"):
                    return {"pending": [], "pendingOverrides": []}
                if cmd[0] == "focus":
                    return {"displays": {}}
                if cmd[0] == "settings":
                    return {"setting": {"value": cmd[-1]}, "previous": "Adreno"}
                if cmd[0] == "input":
                    session.update(id=sid, focus={"focusedApp": app})
                    raise RuntimeError("crash dialog")
                if cmd[0] == "quit":
                    return {"remaining": []}

            device = Mock(side_effect=respond)
            with (
                patch.object(capture, "focused", return_value={"sessionId": 7, "app": 3}) as focused,
                self.assertRaisesRegex(RuntimeError, "crash dialog"),
            ):
                pipeline_sources.run(device, args, [["input", "gamepad", "a"]], output, None)
            focused.assert_called_once()
            self.assertEqual(owned, (output / "restored.json").is_file())
            self.assertEqual(owned, any(c.args == ("quit", "3") for c in device.call_args_list))
            self.assertEqual(owned, device.native.call_args.args[0] == pipeline_sources.CLEAN)

    def test_driver_requires_bounded_session(self):
        for path, close in [("bad.json", True), ("/a.json:/b.json", True), ("/a.json", False)]:
            args = SimpleNamespace(app=3, close=close, deep=False, driver=path)
            device = Mock(
                side_effect=[{"session": {"phase": "IDLE"}}, {"pending": [], "pendingOverrides": []}]
            )
            with self.assertRaisesRegex(ValueError, "absolute guest"):
                pipeline_sources.run(device, args, [], self.folder, None)
            device.native.assert_not_called()

    def test_existing_producer_left_running(self):
        with (
            patch.object(pipeline_run.pipeline_counters, "discover", return_value={"gpu.counters": {}}),
            patch.object(pipeline_run.subprocess, "Popen") as proc,
        ):
            with pipeline_run.gpu_source("test", self.folder, True):
                pass
            proc.assert_not_called()

    def test_model_only_counts_matching_frame(self):
        model = dict(
            names=["other", "blit_image:None"],
            commands=[[3, 0, 40000, [[0, 30000], [1, 10000]]]],
            calibrationNs=10,
        )
        events = [dict(turnipFrame=3, host={"present": [8000, 11000]}, id="p")]
        paths = links.critical_paths(model, events)
        self.assertEqual({"priorGpuWork": 1}, paths["gates"])
        self.assertEqual(0, paths["paths"][0]["unassignedNs"])
        events[0]["turnipFrame"] = 4
        self.assertEqual([], links.critical_paths(model, events)["paths"])

    def test_reject_mixed_cpu_and_gpu_sampling(self):
        a = dict(
            identity=dict(app=1, device="a", output=[1, 1], refreshHz=120),
            mode="profile",
            screen=dict(targetFps=30, refreshPeriodsNs=[10]),
            thermal=[dict(status=0, batteryC=34, cpu=dict(x=dict(maxKHz=5)))] * 2,
        )
        images = [[[0], [0]], [[0], [0]]]
        for b in [dict(a, cpuSampling={"hz": 10}), dict(a, counterRequest={"counters": {"3": "total"}})]:
            self.assertIn("instrumentation", pipeline_validate.compare([a, b], images)["reasons"])

    def test_trim_rejects_no_complete_events(self):
        src = self.folder / "source.gz"
        with gzip.open(src, "wb") as stream:
            stream.write(b"first\npartial\n")
        with self.assertRaises(ValueError):
            pipeline_sources.trim(src, self.folder / "out.gz", "queue")


if __name__ == "__main__":
    unittest.main()
