"""Failed native objects stay diagnostic and bind the actual staged bytes."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from visio_core.execution import Execution
from visio_core.service import retain_failed_candidate


class FailureRetention(unittest.TestCase):
    def test_retains_actual_files_once_without_success_artifacts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            staged = {}
            for kind, suffix in (("vsdx", ".vsdx"), ("scene", ".planned.json"), ("preview", ".svg")):
                staged[kind] = root / ("candidate" + suffix)
                staged[kind].write_bytes(kind.encode())
            native_dir = root / "native"
            native_dir.mkdir()
            (native_dir / "native-preview.png").write_bytes(b"actual preview")
            execution = Execution("run", clock=lambda: 10.)
            execution.initialize(90., None, set())
            execution.selected_search_key = "original-scene"
            execution.incumbent = "c01"
            result = {"identity": {"runId": "run"}, "artifacts": {}, "diagnostics": []}
            gate = {"status": "FAIL", "deliverable": False, "defects": [{"code": "TEST", "location": "edge"}],
                    "nativeEvidence": {"sourceSha256": hashlib.sha256(b"vsdx").hexdigest()}}
            for _ in range(2):
                retain_failed_candidate(staged, native_dir, root/"output.vsdx", {}, gate, "stable", result, execution)
            self.assertEqual(result["artifacts"], {})
            self.assertEqual(len(result["diagnosticCandidates"]), 1)
            folder = Path(result["diagnosticCandidates"][0]["folder"])
            self.assertEqual((folder/"candidate.vsdx").read_bytes(), b"vsdx")
            self.assertEqual(json.loads((folder/"gate.json").read_text()), gate)
            manifest = json.loads((folder/"diagnostic.json").read_text())
            self.assertEqual(manifest["remainingSeconds"], 90.)
            self.assertFalse(manifest["nativePreviewMissing"])
            self.assertEqual(manifest["searchSceneKey"], "original-scene")
            changed = dict(gate, status="UNKNOWN", nativeEvidence={"status":"UNKNOWN", "stage":"open"})
            retain_failed_candidate(staged, native_dir, root/"output.vsdx", {}, changed, "stable", result, execution)
            self.assertEqual(len(result["diagnosticCandidates"]), 2)
            second = Path(result["diagnosticCandidates"][1]["folder"])
            self.assertEqual(json.loads((second/"gate.json").read_text()), changed)
            self.assertEqual(json.loads((folder/"gate.json").read_text()), gate)


if __name__ == "__main__":
    unittest.main()
