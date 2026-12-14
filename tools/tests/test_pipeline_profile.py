import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
try:
    import pipeline_capture as capture
    import pipeline_profile as profile
finally:
    sys.path.pop(0)


def pacing():
    return dict(
        ok=True,
        deviceSerial="phone",
        sampledPresents=dict(
            targetFps=30,
            intervalsNs=[30, 50, 40],
            intervals=3,
            historyGaps=0,
            gapOffsets=[],
            layer="wayland",
            refreshPeriodsNs=[10],
            lastPresentNs=220,
            readyToPresentNs=[1, 4, 3],
        ),
    )


def buffer(frame, start, stop):
    return [
        f"{frame},1,{start},start_cmd_buffer,ctx=1, simultaneousUse=0",
        f"{frame},1,{start + 1},start_compute,cs_sha1=abc",
        f"{frame},1,{stop - 1},end_compute,",
        f"{frame},1,{stop},end_cmd_buffer,",
    ]


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.window = profile.Windows(pacing(), 0, 0, 1000)

    def test_exact_clip_across_boundaries(self):
        self.assertEqual(80, self.window.add(50, 180, "run"))
        self.assertEqual(50, self.window.add(120, 170, "wait"))
        self.assertEqual([30, 50, 0], [r["ns"]["run"] for r in self.window.frames])
        self.assertEqual([10, 40, 0], [r["ns"]["wait"] for r in self.window.frames])
        self.assertEqual([None, 47, 41], [r["readyIntervalNs"] for r in self.window.frames])
        self.assertEqual(0, self.window.add(220, 300, "run"))
        self.assertEqual(0, self.window.add(30, 100, "run"))
        self.assertEqual(0, self.window.add(130, 130, "run"))
        with self.assertRaises(ValueError):
            self.window.add(131, 130, "run")

    def test_only_complete_windows(self):
        w = profile.Windows(pacing(), 100, 210, 299)
        self.assertEqual(w.edges, [230, 280])
        self.assertEqual(w.frames[0]["index"], 2)
        with self.assertRaises(ValueError):
            profile.Windows(pacing(), 100, 220, 255)

    def test_missing_timestamps_and_diagnostic_refresh(self):
        data = pacing()
        sample = data["sampledPresents"]
        sample["refreshPeriodsNs"].append(11)
        with self.assertRaises(ValueError):
            profile.Windows(data, 0, 0, 1000)
        sample["readyToPresentNs"][1] = None
        w = profile.Windows(data, 0, 0, 1000, diagnostic=True)
        self.assertIsNone(w.report()["all"]["readyIntervalMs"])
        sample["historyGaps"] = 1
        with self.assertRaises(ValueError):
            profile.Windows(data, 0, 0, 1000, diagnostic=True)

    def test_calibration(self):
        self.assertEqual((21, 3), profile.clocks([dict(offset="20"), dict(offset="23")]))
        with self.assertRaises(ValueError):
            profile.clocks([dict(offset=3000), dict(offset=1)])
        a = dict(endNs=1, gpuToBootNs=10, uncertaintyNs=3)
        b = dict(startNs=10, gpuToBootNs=14, uncertaintyNs=3)
        self.assertEqual((12, 1), profile.gpu_clock([a], [b]))
        with self.assertRaises(ValueError):
            profile.gpu_clock([a], [dict(b, gpuToBootNs=22)])

    def test_gpu_conserves_every_nanosecond(self):
        rows = buffer(1, 80, 135) + buffer(2, 145, 230)
        report = profile.gpu(self.window, rows, 5, 1)
        self.assertEqual([(140, 150)], self.window.gaps)
        self.assertEqual(2, report["hotspots"][0]["intersectedCalls"])
        self.assertEqual(sum(r["gpuHotspotNs"].get(1, 0) for r in self.window.frames), 108)
        for f in self.window.frames:
            self.assertEqual(f["intervalNs"], sum(f["ns"].values()))
        self.assertEqual(10, self.window.frames[1]["ns"]["gpu.betweenBuffers"])

    def test_gpu_rejects_uncovered_or_overlapping(self):
        for start in (120, 140):
            with self.assertRaises(ValueError):
                profile.gpu(self.window, buffer(1, 70, 130) + buffer(2, start, start + 95), 0, 1)
        with self.assertRaises(ValueError):
            profile.gpu(self.window, buffer(1, 101, 230), 0, 2)

    def test_queue_unions_overlaps_and_checks_clock(self):
        def event(t, d):
            return json.dumps(
                dict(ts=t / 1000, dur=d / 1000, ph="X", pid="IDXGISwapChain::Present()", tid="cpu", name="p")
            )

        rows = [event(90, 40), event(110, 50), event(210, 20)]
        profile.queue(self.window, rows, 0)
        self.assertEqual([30, 30, 10], [r["ns"]["vkd3dHost.presentBlock"] for r in self.window.frames])
        with self.assertRaises(ValueError):
            profile.queue(self.window, rows, 1000)

    def test_thread_scope(self):
        self.assertEqual("game.main", profile.role(5, 5, "ghost", 5, "game"))
        self.assertEqual("guest.other", profile.role(5, 7, "other", 8, "vkd3d_queue"))
        self.assertEqual("game.vkd3d.vkd3d_queue", profile.role(5, 5, "game", 7, "vkd3d_queue"))
        self.assertEqual("input.pad-motion", profile.role(5, 7, "app", 8, "pad-motion"))

    def test_sample_window(self):
        data = dict(
            samples=[
                dict(ts=t, end=t + 1, start=20, major=t, minor=t * 2, busy=10, total=20)
                for t in (80, 110, 170, 219, 240)
            ]
        )
        result = profile.memory(self.window, data)
        self.assertEqual(109, result["deltas"]["major"])
        self.assertEqual(50, result["deviceGpuBusyPct"])
        data["samples"][2]["start"] = 1
        with self.assertRaises(ValueError):
            profile.memory(self.window, data)

    def test_sealed_capture(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            for name in ("before", "after", "thermal-before", "thermal-after", "pacing"):
                (folder / f"{name}.json").write_text(
                    json.dumps(pacing() if name == "pacing" else dict(device="phone"))
                )
            digest = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
            (folder / "hashes.json").write_text(json.dumps(digest))
            profile.verify(folder)
            (folder / "before.json").write_text("{}")
            with self.assertRaises(ValueError):
                profile.verify(folder)

    def test_focus_and_guest(self):
        state = dict(
            deviceSerial="phone",
            apkCommit="build",
            session=dict(
                focus={"focusedApp": 42},
                id="x",
                phase="READY",
                suspended=False,
                pip=False,
                output=[100, 100],
                refreshHz=120,
            ),
        )
        window = dict(appId=42, pid=32, map="viewable", geometry=[0, 0, 100, 100])
        self.assertEqual(32, capture.focused(state, {"a": [window]})["pid"])
        with self.assertRaises(ValueError):
            capture.focused(state, {"a": [window, dict(window, pid=21)]})
        compile(capture.guest_script(), "guest.py", "exec")

    def test_no_implicit_gpu_counters(self):
        self.assertNotIn("gpu_counter_config", capture.config(10))
        config = capture.config(10, "gpu.counters.adreno", [7, 7, 1])
        self.assertIn("counter_ids: 1 counter_ids: 7", config)
        for name, ids in [
            ("bad", [0]),
            ("gpu.counters", []),
            ("gpu.counters", [-1]),
            ("gpu.counters", [1 << 32]),
        ]:
            with self.assertRaises(ValueError):
                capture.config(12, name, ids)

    def test_scheduler_accounts_for_gaps_and_cores(self):
        def db(sql):
            if "from process" in sql:
                return [dict(uid="77")]
            if "from thread t" in sql:
                return [dict(utid="1", pid="77", tid="77", proc="g", name="g")]
            if "cpufreq" in sql:
                return [dict(cpu="7", ts=ts, khz=k) for ts, k in ((0, 100), (145, 200), (300, 400))]
            return [dict(utid="1", cpu="7", ts=120, dur=50, state="Running")]

        self.window.gaps = [(110, 123), (165, 191)]
        result = profile.scheduler(self.window, db, 77)
        self.assertEqual(result["cpuResidence"]["game.main"]["meanKHz"], 150)
        self.assertEqual(self.window.frames[0]["ns"]["unknown.game.main"], 20)
        self.assertEqual(self.window.frames[1]["ns"]["unknown.game.main"], 10)

    def test_overhead_requires_matched_sessions(self):
        from unittest.mock import patch

        ids = dict(app=1, sessionId="s", device="phone", output=[1, 1])

        def mock_data(folder):
            data = pacing()
            data["sampledPresents"].update(
                lastPresentNs=int(folder.name) * 10**9,
                intervals=7,
                targetFps=2,
                intervalsNs=[100000000] * 7,
                readyToPresentNs=[1] * 7,
            )
            files = {"android.pftrace": "abc", "config.pbtxt": "same"} if folder.name in ("2", "3") else {}
            return ids, data, files

        with (
            patch.object(profile, "verify", side_effect=mock_data),
            patch.object(profile, "read", return_value={"status": 0}),
        ):
            result = profile.overhead([Path(str(i)) for i in range(1, 5)])
            self.assertEqual(result["profilerExtraMs"], 0)
            self.assertEqual(result["order"], "ABBA")
            with self.assertRaises(ValueError):
                profile.overhead([Path(str(i)) for i in (2, 1, 3, 4)])

    def test_fence_handoff_excludes_incomplete_states_and_missing_submit(self):
        states = [(100, 125, "Running"), (125, 140, "S"), (155, 190, "R")]
        result = profile.handoff(self.window, [108, 140, 170, 212], [133, 159], states)
        self.assertEqual(3, result["cycles"])
        self.assertEqual(1, result["matched"])
        self.assertEqual([22, 3, 0], [r["ns"]["handoff.fenceWakeToSubmitWake"] for r in self.window.frames])

    def test_counter_catalog_limits_and_corrupt_protobuf(self):
        counters = capture.pipeline_counters

        def wrap(n, content):
            return bytes([n * 8 + 2, len(content)]) + content

        spec = b"\x08\x07" + wrap(2, b"Stall")
        desc = wrap(1, b"gpu.counters") + wrap(5, wrap(1, spec) + b"\x18\x03")
        raw = wrap(2, wrap(1, desc))
        sources = counters.catalog(raw)
        self.assertEqual("Stall", counters.select(sources, "gpu.counters", [7], 5)["counters"][7]["name"])
        with self.assertRaises(ValueError):
            counters.select(sources, "gpu.counters", [7], 2)
        with self.assertRaises(ValueError):
            counters.select(sources, "gpu.counters", [4], 5)
        for data in (raw[:-1], b"\x80", raw + raw, b"\x00"):
            with self.assertRaises(ValueError):
                counters.catalog(data)

    def test_hardware_samples_use_half_open_intervals(self):
        def db(sql):
            return [
                dict(id="10", name="Stall", unit="%", ts=t, value=v) for t, v in [(102, 5), (114, 7), (130, 8)]
            ]

        result = profile.hardware(self.window, db)
        self.assertEqual(3, result["10"]["summary"]["count"])
        self.assertEqual(6, self.window.frames[0]["deviceGpu"]["Stall"]["mean"])
        self.assertEqual(8, self.window.frames[1]["deviceGpu"]["Stall"]["mean"])
        self.assertNotIn("deviceGpu", self.window.frames[2])

    def test_device_counters_with_unavailable_busy(self):
        data = dict(samples=[dict(ts=t, end=t + 1, pgmajfault=t, busy=0, total=0) for t in (101, 150, 208)])
        report = profile.memory(self.window, data)
        self.assertIsNone(report["deviceGpuBusyPct"])
        self.assertEqual(107, report["deltas"]["pgmajfault"])

    def test_stuck_ready_clock_does_not_produce_latency(self):
        data = pacing()
        data["sampledPresents"]["readyToPresentNs"] = [100, 150, 190]
        report = profile.Windows(data, 0, 0, 1000).report()
        self.assertEqual(report["staleReadyEntries"], 3)
        self.assertIsNone(report["all"]["readyToPresentMs"])
