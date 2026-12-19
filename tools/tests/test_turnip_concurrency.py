import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/concurrency"
spec = importlib.util.spec_from_file_location("timings", ROOT / "timings.py")
timings = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timings)


def run_text(mode="dedicated", queues="0:0,1:0"):
    rows = [
        f"gpu=example GPU vendor=f id=a mode={mode} queues={queues} bits=36,48 period=0.5 clocks=both"
    ]
    for i in range(191):
        start = 10_000_000 * i
        duration = 8_000_000 if i < 31 else 5_000_000
        g0 = 2**36 - 2_000_000
        rows.append(
            f"{i} {start} {start + 1} {start + duration} {g0} 4000000 500000000 508000000"
        )
    return "\n".join([*rows, "checked=16588800 errors=0,0"])


class QueueTimingTest(unittest.TestCase):
    def test_uses_wall_time_and_handles_wrap_on_only_one_queue(self):
        sample = timings.summarize(run_text())
        self.assertEqual(sample["n"], 160)
        self.assertEqual(sample["start"], 310_000_000)
        self.assertEqual(sample["wallMs"]["mean"], 5)
        self.assertEqual(sample["graphicsMs"]["median"], 3)
        self.assertEqual(sample["computeMs"]["p95"], 4)

    def test_host_without_queries(self):
        rows = run_text().replace("clocks=both", "clocks=host").splitlines()
        with self.assertRaises(ValueError):
            timings.summarize("\n".join(rows))
        rows[1:-1] = [" ".join(line.split()[:4]) for line in rows[1:-1]]
        sample = timings.summarize("\n".join(rows))
        self.assertIsNone(sample["graphicsMs"])
        self.assertIsNone(sample["computeMs"])
        self.assertEqual(sample["wallMs"]["mean"], 5)

    def test_distinguishes_queue_families_and_indices(self):
        for mode, queues in [
            ("serial", "2:0,2:0"),
            ("free", "0:0,0:0"),
            ("peer", "2:0,2:1"),
        ]:
            self.assertEqual(timings.summarize(run_text(mode, queues))["mode"], mode)
        for mode in ("serial", "free", "peer"):
            with self.assertRaises(ValueError):
                timings.summarize(run_text(mode))

    def test_requires_every_submission_and_correct_output(self):
        text = run_text()
        for invalid in (
            text.replace("errors=0,0", "errors=1,0"),
            text.replace("\n1 ", "\n2 "),
            text.replace("0 0 1 ", "0 0 9900000 "),
            text.replace("508000000", "520000000"),
            text.replace("36,48", "0,48"),
            text.replace("period=0.5", "period=0"),
            "\n".join(text.splitlines()[1:]),
        ):
            with self.assertRaises(ValueError):
                timings.summarize(invalid)

    def test_rejects_truncated_native_output_and_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "sample.json")
            meta = dict(
                ok=True, exitCode=0, timedOut=False, stdout=dict(text=run_text())
            )
            path.write_text(json.dumps(meta))
            self.assertEqual(timings.output(path), run_text())
            for changes in [
                dict(timedOut=True),
                dict(exitCode=3),
                dict(stdout=dict(truncated=True)),
            ]:
                path.write_text(json.dumps({**meta, **changes}))
                with self.assertRaises(ValueError):
                    timings.output(path)
