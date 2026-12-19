import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import gpu_policy as policy


def clock(start, end, khz, track=1):
    return dict(track_id=str(track), ts=str(start), stop=str(end), khz=str(khz))


class GpuPolicyTests(unittest.TestCase):
    def test_slices_do_not_fill_gaps_or_extrapolate_last_frequency(self):
        events = [clock(10, 20, 1200000), clock(20, 40, 902000), clock(40, "NULL", 826000)]
        self.assertEqual(
            policy.residency(events, [(0, 15), (35, 45)]),
            {"1200000": 20, "902000": 20, "unknown": 60},
        )
        self.assertEqual(policy.residency([], [(1, 2)]), {"unknown": 100})

    def test_invalid_windows_and_multiple_tracks(self):
        for windows in ([], [(1, 1)], [(1, 4), (3, 6)], [(-1, 2)], [(1.5, 2)]):
            with self.assertRaises(ValueError):
                policy.residency([], windows)
        for track in (1, 2):
            with self.assertRaises(ValueError):
                policy.residency([clock(0, 5, 902000), clock(3, 8, 1200000, track)], [(0, 8)])

    def test_sensor_units_focus_and_boundaries(self):
        data = policy.parse("""sensor cooling_device2 kgsl 17
sensor cooling_device3 pause-cpu6 1
sensor cooling_device4 pause-cpu7 1
sensor thermal_zone1 gpuss-0 -
sensor thermal_zone2 gpuss-1 -
begin 1
focus excluded
end 4
begin 5
focus org.example
mode performance
policy0 2496000
game_helper_game_mode 2
cooling_device2 0
cooling_device3 0
cooling_device4 1
core_ctl.cpu6.active_cpus 1
core_ctl.cpu6.max_cpus 2
battery.status 2
battery.powered.USB true
battery.maxChargingUA 3000000
battery.currentNowUA -321000
thermal_zone1 48100
thermal_zone2 49600
skin 32.8
end 6
begin 8
core_ctl.cpu6.active_cpus 2
battery.currentNowUA 0
battery.status 5
cooling_device4 0
end 9
""")
        self.assertEqual(data["sensors"]["cooling_device2"]["max"], 17)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(policy.pipeline_profile, "query", return_value=[]),
        ):
            root = Path(tmp)
            (root / "policy.json").write_text(json.dumps(data))
            result = policy.report(root, "tp", [(20_000_000, 100_000_000)])
        self.assertEqual(result["samples"], 2)
        self.assertEqual(result["focus"], ["org.example"])
        self.assertEqual(result["missingFocus"], 1)
        self.assertEqual(result["gpuss"], [48.1, 49.6])
        self.assertEqual(result["skin"], [32.8, 32.8])
        self.assertEqual(result["mode"], ["performance"])
        self.assertEqual(result["game_helper_game_mode"], [2])
        self.assertEqual(result["kgsl"], [0, 0])
        self.assertEqual(result["pause-cpu6"], [0, 0])
        self.assertEqual(result["pause-cpu7"], [0, 1])
        self.assertEqual(result["core_ctl.cpu6.active_cpus"], [1, 2])
        self.assertEqual(result["core_ctl.cpu6.max_cpus"], [2, 2])
        self.assertNotIn("core_ctl.cpu6.need_cpus", result)
        self.assertEqual(result["battery.currentNowUA"], [-321000, 0])
        self.assertEqual(result["battery.maxChargingUA"], [3000000, 3000000])
        self.assertEqual(result["battery.powered.USB"], ["true"])
        self.assertEqual(result["battery.status"], [2, 5])
        self.assertNotIn("gpu", result)
        self.assertEqual(result["policy6"], [])

    def test_invalid_stream_and_arguments(self):
        for raw in ("", "begin 2", "begin 2\nbegin 3", "begin 2\nend 1", "focus app"):
            with self.assertRaises(ValueError):
                policy.parse(raw)
        for package, duration in (("x; id", 10), ("org.example", 0), ("org.example", 601)):
            with self.assertRaises(ValueError):
                policy.sample([], package, duration)
