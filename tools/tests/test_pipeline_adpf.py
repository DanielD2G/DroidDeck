from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
try:
    import adpf_trial as lab
finally:
    sys.path.pop(0)


class AdpfTest(unittest.TestCase):
    def test_rejected_is_not_measured_and_restores(self):
        device = Mock(
            side_effect=[dict(state="off"), dict(state="rejected"), dict(state="off")]
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            self.assertRaisesRegex(ValueError, "rejected"),
        ):
            lab.block(device, Path(tmp) / "B", {"pid": 9}, True, "game")
        self.assertEqual(
            ["status", "on", "off"], [v.args[1] for v in device.call_args_list]
        )

    def test_does_not_take_an_existing_session(self):
        device = Mock(return_value=dict(state="active"))
        with (
            tempfile.TemporaryDirectory() as tmp,
            self.assertRaisesRegex(ValueError, "in use"),
        ):
            lab.block(device, Path(tmp) / "B", {"pid": 9}, True, "game")
        device.assert_called_once_with("lab-adpf", "status")

    def test_checks_game_identity(self):
        device = Mock(return_value=dict(state="active", reports=18, tids=[10, 9]))
        with self.assertRaisesRegex(ValueError, "PID"):
            lab.switch(device, 9)

    def test_interrupted_capture_restores(self):
        active = dict(state="active", reports=18, tids=[9, 11])
        device = Mock(
            side_effect=[dict(state="off"), active, dict(state="off")], serial="test"
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(lab.gpu_policy, "sample", return_value={}),
            patch.object(
                lab.pipeline_capture, "capture", side_effect=ValueError("disconnect")
            ),
            self.assertRaisesRegex(ValueError, "disconnect"),
        ):
            lab.block(device, Path(tmp) / "B", {"pid": 9}, True, "game")
        self.assertEqual(
            ["status", "on", "off"], [v.args[1] for v in device.call_args_list]
        )

    def test_pairs_and_incomplete_frequency(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(lab.pipeline_run, "report"),
            patch.object(lab.pipeline_validate, "scene"),
            patch.object(
                lab.pipeline_validate,
                "compare",
                side_effect=lambda *_: dict(accepted=True, reasons=[]),
            ),
        ):
            folders = [Path(tmp) / str(i) for i in range(4)]
            for folder, mean in zip(folders, (34, 33, 34, 36)):
                folder.mkdir()
                lab.save(folder / "hints-before.json", dict(tids=[]))
                main = dict(frequencyCoveredMs=99, byCoreMs={"2": 100}, meanKHz=2100000)
                data = dict(
                    cpuResidence={"game.main": main},
                    screen={"all": {"intervalMs": {"mean": mean}}},
                )
                lab.save(folder / "profile.json", data)
            self.assertEqual([1, 2], lab.analyze(folders)["savingsMs"])
            main["frequencyCoveredMs"] = 20
            (folder / "profile.json").unlink()
            lab.save(folder / "profile.json", data)
            self.assertIsNone(lab.analyze(folders)["savingsMs"])
