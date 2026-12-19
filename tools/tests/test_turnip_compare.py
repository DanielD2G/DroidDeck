from pathlib import Path
import runpy
import unittest


compare = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "experiments/turnip_compare.py")
)["compare"]


def profile(frames, *rows):
    return dict(
        frames=frames,
        workloads=dict(
            computeShaders=[
                dict(event=event, id=code, ns=ms * 1_000_000, calls=calls)
                for event, code, ms, calls in rows
            ]
        ),
    )


class TurnipCompareTest(unittest.TestCase):
    def test_measure_time_per_frame_and_per_call_separately(self):
        before = profile(2, ("compute", "a", 12, 6), ("compute_indirect", "b", 4, 2))
        after = profile(4, ("compute", "c", 16, 8), ("compute_indirect", "b", 8, 4))
        r = compare(before, after, dict(changes=[dict(before="a", after="c")]))
        self.assertEqual(
            r["msPerFrame"], dict(changed=[6, 4], unchanged=[2, 2], unpaired=[0, 0])
        )
        self.assertEqual(
            [2000, 2000],
            [r["pairs"][0][k] for k in ("beforeUsPerCall", "afterUsPerCall")],
        )

    def test_keep_unmatched_regions_in_both_totals(self):
        before = profile(2, ("compute", "a", 6, 2), ("compute_indirect", "a", 10, 3))
        after = profile(2, ("compute", "a", 7, 1), ("compute", "b", 8, 2))
        r = compare(before, after, dict(changes=[]))
        self.assertEqual(r["msPerFrame"]["unpaired"], [5, 4])
        self.assertEqual(len(r["pairs"]), 1)

    def test_reject_ambiguous_remapping(self):
        for mapping in [
            [("a", "c"), ("b", "c")],
            [("a", "b"), ("a", "c")],
            [("a", "c")],
        ]:
            before = profile(1, ("compute", "a", 8, 4))
            after = profile(1, ("compute", "a", 2, 2), ("compute", "c", 3, 2))
            r = compare(
                before,
                after,
                dict(changes=[dict(before=x, after=y) for x, y in mapping]),
            )
            self.assertEqual(r["pairs"], [])
            self.assertEqual(r["msPerFrame"]["unpaired"], [8, 5])

    def test_invalid_captures(self):
        row = ("compute", "a", 1, 1)
        for bad in (
            profile(0),
            profile(1, row, row),
            profile(1, ("compute", "a", 2, 0)),
        ):
            with self.assertRaises(ValueError):
                compare(bad, profile(1, row), dict(changes=[]))
