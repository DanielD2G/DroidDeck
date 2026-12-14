import importlib.util
import json
from pathlib import Path
import unittest

PATH = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/barriers/resolve_pm4.py"
spec = importlib.util.spec_from_file_location("resolve_pm4", PATH)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def records():
    empty = dict(color=6, depth=1, invalidate=5, idle=7, blit=0, ib=4)
    skip = dict(empty, color=2, invalidate=1, idle=3)
    real = dict(empty, blit=4)
    results = {}
    for name in ("depth0", "color1", "color5", "msaa", "hole", "depth"):
        base, candidate = (real, real) if name in ("msaa", "hole", "depth") else (empty, skip)
        results[name] = dict(base=base, control=base, skip=candidate, switch=candidate)
    return json.loads(json.dumps(results))


class ResolveTest(unittest.TestCase):
    def test_four_idle_waits_saved_only_for_empty_passes(self):
        probe.check(records())

    def test_real_resolves_must_reach_the_blitter(self):
        for name in ("msaa", "hole", "depth"):
            rows = records()
            for row in rows[name].values():
                row["blit"] = 0
            with self.subTest(name=name), self.assertRaises(ValueError):
                probe.check(rows)

    def test_debug_switch_must_match_standalone(self):
        rows = records()
        rows["color1"]["control"]["idle"] -= 1
        with self.assertRaises(ValueError):
            probe.check(rows)

    def test_resolve_after_gap_and_depth_flush_preserved(self):
        for name in ("hole", "depth", "depth0", "color5"):
            rows = records()
            for key in ("switch", "skip"):
                rows[name][key]["depth"] -= 1
            with self.subTest(name=name), self.assertRaises(ValueError):
                probe.check(rows)

    def test_incomplete_or_invalid_capture(self):
        for bad in ({"idle": 3}, {"idle": -1}, {"idle": True}):
            rows = records()
            rows["color5"]["skip"] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                probe.check(rows)
