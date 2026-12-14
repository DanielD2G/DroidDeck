import io
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
from gpu_replay import batch, clocks, extract, pack


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.dest = self.root / "draws.bin"
        (self.root / "10-6.bin").write_bytes(struct.pack("<3H", 0, 1, 1))
        (self.root / "20-32.bin").write_bytes(bytes(32))
        (self.root / "26-26.bin").write_bytes(bytes(26))
        self.draw = self.root / "00.txt"
        self.lines = [
            "draw 4 3 2 40 0 0 2",
            "span 0 1",
            "pc 1 2 3 4 5 6 7",
            "buffer -1 10-6.bin 2",
            *[f"buffer {j} {'26-26' if j == 1 else '20-32'}.bin 8" for j in range(11)],
            *[f"buffer {j} 20-32.bin 0" for j in range(20, 30)],
            "end",
        ]
        self.draw.write_text("\n".join(self.lines))

    def test_indices_instances_and_interleaved_attributes(self):
        result = pack.pack(self.root, self.dest)
        self.assertEqual((6, 4), (result["elements"], result["uniquePerInstance"]))
        data = self.dest.read_bytes()
        magic, n, _, _ = struct.unpack_from("<4I", data)
        self.assertEqual((magic, n), (0x31564444, 1))
        ids = struct.unpack_from("<22I", data, 16 + 23 * 4)

        def offset(i):
            return struct.unpack_from("<Q", data, 16 + 45 * 4 + 16 * ids[i])[0]

        self.assertEqual(offset(2) - offset(1), 6)
        self.assertEqual(offset(12) % 256, 0)
        with self.assertRaises(FileExistsError):
            pack.pack(self.root, self.dest)

    def test_rejects_missing_mixed_or_unsafe_draws(self):
        for old, new in [
            ("draw 4", "draw 5"),
            ("span 0 1", "span 1 1"),
            ("buffer 0", "buffer -1"),
            ("buffer 1 26-26.bin 8", "buffer 1 26-26.bin 60"),
            ("10-6.bin", "../10-6.bin"),
            ("end", ""),
        ]:
            with self.subTest(new=new), self.assertRaises(ValueError):
                (self.root / "01.txt").write_text(self.draw.read_text().replace(old, new))
                pack.pack(self.root, self.dest)
            self.assertFalse(self.dest.exists())

    def test_extract_checks_shader_digest(self):
        stream = (
            b"\x81FOSSILIZEDB\0\0\0\6" + struct.pack("<40s4I", extract.MODULE, 3, 1, 0, 3) + b"\0\x81\x01"
        )
        with self.assertRaisesRegex(ValueError, "wrong shader"):
            extract.extract(io.BytesIO(stream))
        import hashlib

        word = struct.pack("<I", 129)
        with patch.object(extract, "SOURCE", hashlib.sha256(word).hexdigest()):
            self.assertEqual(extract.extract(io.BytesIO(stream)), word)


class MatrixTest(unittest.TestCase):
    def setUp(self):
        self.control = dict(name="base", mode="sysmem")
        self.cases = [self.control, dict(name="other", mode="gmem")]
        self.spec = dict(cases=self.cases, order=batch.plan(self.cases, 8), repeat=8, warmup=2)
        check = "check 2 15246 8000 5 0123456789abcdef"
        lines = [
            "streams 11",
            check,
            *[f"gpu {i} {i * 10000} {i * 10000 + 4000} {i * 10}" for i in range(1, 9)],
            check,
        ]
        self.runs = [dict(index=i, out="\n".join(lines), err="", code=0) for i in self.spec["order"]]

    def test_forward_reverse_and_warmup(self):
        self.assertEqual([0, 1, 1, 0], self.spec["order"])
        report = batch.analyze(self.spec, self.runs)
        self.assertEqual(55, report["runs"][0]["medianNs"])
        self.assertEqual(6, report["runs"][0]["samples"])

    def test_big_matrices_repeat_the_control(self):
        rows = [dict(name=str(i), mode="") for i in range(300)]
        parts = list(batch.chunks(rows))
        self.assertTrue(all(len(c) <= 32 and c[0] == rows[0] for c in parts))
        self.assertEqual(rows[1:], [row for c in parts for row in c[1:]])

    def test_reject_invalid_plan(self):
        for extra in [
            self.control,
            dict(name="a", mode=";"),
            dict(name="b", mode="", merge="1"),
            dict(name="c", mode="", env={}),
        ]:
            with self.assertRaises(ValueError):
                batch.plan([self.control, extra], 8)

    def test_incomplete_or_corrupt_measurements(self):
        with self.assertRaises(ValueError):
            batch.analyze(self.spec, self.runs[:-1])
        original = self.runs[-1]["out"]
        for a, b in [
            ("gpu 2", "gpu 9"),
            ("10000 14000", "10000 9000"),
            ("abcdef", "000000"),
            ("check 2", "check 0"),
        ]:
            self.runs[-1]["out"] = original.replace(a, b)
            with self.assertRaises(ValueError):
                batch.analyze(self.spec, self.runs)

    def test_reference_stage_and_driver_mode_are_verified(self):
        probes = {"0": dict(vs=[extract.BINARY], modes=["false"]), "1": dict(vs=["a" * 64], modes=["true"])}
        batch.verify_probes(self.cases, probes)
        probes["1"]["modes"] = ["false"]
        with self.assertRaises(ValueError):
            batch.verify_probes(self.cases, probes)
        probes["0"]["vs"] = ["b" * 64]
        with self.assertRaisesRegex(ValueError, "binary"):
            batch.verify_probes(self.cases, probes)

    def test_comparisons_require_sufficient_samples_in_both_directions(self):
        rows = [dict(ts="0", stop="1000000", khz="902000", track_id="1")]
        runs = []
        for ns in [100, 80, 66, 60]:
            lines = [
                "streams 11",
                "check",
                *[f"gpu {i} {i * 10000} {i * 10000 + 4000} {ns}" for i in range(1, 23)],
                "check",
            ]
            runs.append(dict(out="\n".join(lines)))
        key = "medianDeltaPctForwardReverse"
        self.assertEqual([-20, 10], clocks.by_clock(self.spec, runs, rows)[key]["other"]["902000"])
        runs[-1] = self.runs[-1]
        self.assertEqual({}, clocks.by_clock(self.spec, runs, rows)[key]["other"])

    def test_clock_edges_and_unobserved_tail_are_excluded(self):
        rows = [
            dict(ts="30000", stop="53000", khz="902000", track_id="1"),
            dict(ts="53000", stop="[NULL]", khz="902000", track_id="1"),
        ]
        result = clocks.by_clock(self.spec, self.runs, rows)
        self.assertEqual([902000], result["sharedKHz"])
        self.assertEqual({"n": 1, "medianNs": 40}, result["runs"][0]["902000"])
        self.assertEqual([], clocks.by_clock(self.spec, self.runs, [])["sharedKHz"])


class TransferTest(unittest.TestCase):
    def setUp(self):
        from gpu_replay import transfer

        self.transfer = transfer
        names = ["control", "auto", "test"]
        self.summary = dict(
            probes={
                k: dict(vs=[extract.BINARY if k != "test" else "c" * 64], modes=["false"]) for k in names
            },
            runs=[dict(case=k, streams=11, checks=[dict(vs=100, fs=100)]) for k in names + names[::-1]],
            byClock=dict(runs=[{"902000": dict(n=30, medianNs=v)} for v in [100, 99, 98, 101, 99, 100]]),
        )

        def log(code, n):
            stats = [0] * len(transfer.FIELDS)
            stats[3] = n
            return (
                "DDIR,"
                + transfer.HOT
                + ","
                + code
                + ","
                + ",".join(map(str, stats))
                + "\nFossilize INFO: Replayed 3 objects"
            )

        self.logs = {"control": log(extract.BINARY, 110), "test": log("c" * 64, 100)}

    def test_lower_static_score_does_not_imply_lower_time(self):
        result = self.transfer.compare(self.summary, 902000, self.logs, "auto")["candidates"]["test"]
        self.assertLess(result["scoreChangePct"], 0)
        self.assertEqual(result["gpuTimeChangePct"], [-2, 1])
        self.assertFalse(result["beatsRepeatBothWays"])

    def test_reject_different_counters_frequency_and_binary(self):
        with self.assertRaisesRegex(ValueError, "clock"):
            self.transfer.compare(self.summary, 1200000, self.logs, "auto")
        self.summary["runs"][2]["streams"] = 3
        with self.assertRaisesRegex(ValueError, "geometry"):
            self.transfer.compare(self.summary, 902000, self.logs, "auto")
        self.summary["runs"][2]["streams"] = 11
        self.logs["test"] = self.logs["control"]
        with self.assertRaisesRegex(ValueError, "binary"):
            self.transfer.compare(self.summary, 902000, self.logs, "auto")


class SweepTest(unittest.TestCase):
    def test_emit_only_distinct_shader_files(self):
        from gpu_replay import sweep
        from argparse import Namespace
        import hashlib
        import json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "vs.spv"
            source.write_bytes(b"control")
            args = Namespace(out=root / "out", source=source, jobs=4, timeout=1, tools=root, count=30)
            for tool in ("spirv-opt", "spirv-val"):
                (root / tool).touch()

            def compile_case(args, folder, i):
                return dict(id=i, sha256=hashlib.sha256(bytes([i % 5])).hexdigest())

            with (
                patch.object(sweep, "SOURCE", sweep.digest(source)),
                patch.object(sweep, "spirv", compile_case),
                patch("builtins.print"),
            ):
                sweep.execute(args)
            cases = json.loads((args.out / "cases.json").read_text())
            self.assertEqual(len(cases), 5)
            self.assertEqual(cases[0]["name"], "control")
            self.assertEqual(cases[-1]["name"], "case-004")
