"""Verify CLI receipt modes, no-overwrite failure reports and scoped inspection."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from visio_core.agent_receipt import compact, inspect_objects, layout_fingerprint, short_json


SCRIPTS = Path(__file__).resolve().parent


def stored_report(folder, name="图"):
    drawing = folder / (name + ".vsdx")
    scene = {"nodes": [{"id": "n1", "kind": "box", "text": "接收", "x": 1}],
             "edges": [{"id": "e1", "from": "n1", "to": "n2", "routePoints": [[0, 0], [1, 0]]}]}
    scene_path = drawing.with_suffix(".planned.json")
    scene_path.write_text(json.dumps(scene), encoding="utf-8")
    scene_hash = hashlib.sha256(scene_path.read_bytes()).hexdigest()
    preview = drawing.with_suffix(".svg")
    preview.write_text(f'<svg><desc>Geometry preview. Scene SHA-256 {scene_hash}</desc><g/></svg>', encoding="utf-8")
    validation = drawing.with_suffix(".validation.json")
    report = {"identity": {"runId": "a" * 32}, "status": "GENERATED",
              "checks": {"scene": {"routeQuality": {"status": "PASS", "severeDetours": []},
                                   "visualSpacing": {"status": "PASS", "issues": []}}},
              "deliveryLayout": {"readabilityStatus": "MEETS_TARGET"},
              "artifacts": {k: str(v) for k, v in (("scene", scene_path), ("report", validation),
                                                    ("vsdx", drawing), ("preview", preview))},
              "hashes": {"scene": scene_hash, "preview": hashlib.sha256(preview.read_bytes()).hexdigest()},
              "preview": {"kind": "GEOMETRY_SVG"}, "page_fit": {"a4_scale_ratio": 1}}
    validation.write_text(json.dumps(report), encoding="utf-8")
    return report


class AgentReceiptTests(unittest.TestCase):
    def test_reroute_ceiling_requires_the_selected_a4_geometry_to_provably_miss_the_floor(self):
        with TemporaryDirectory() as temp:
            report = stored_report(Path(temp))
            report["deliveryLayout"].update(readabilityStatus="BELOW_TARGET", targetSource="default-a4",
                                            minimumEffectivePt=7., target={"minimumPt": 8.})
            attempts = [{"a4RouteBounds": {"maxEffectivePt": 7.5}},
                        {"a4RouteBounds": {"maxEffectivePt": 8. - 1e-9}}, {},
                        {"a4RouteBounds": {"maxEffectivePt": 6.}}]
            report["placement"] = {"attempts": attempts}
            fit = report["page_fit"]
            fit["selected_attempt"] = 1
            self.assertEqual(compact(report, "test.vsdx", 1)["reroute_ceiling_pt"], 7.5)
            for index in (2, 3, 4, 0, 5, None):
                fit["selected_attempt"] = index
                self.assertNotIn("reroute_ceiling_pt", compact(report, "test.vsdx", 1))
            fit["selected_attempt"] = 1
            report["deliveryLayout"]["targetSource"] = "caller"
            self.assertNotIn("reroute_ceiling_pt", compact(report, "test.vsdx", 1))

    def test_compact_font_metrics_cover_labels_and_use_the_assessed_display_scale(self):
        with TemporaryDirectory() as temp:
            report = stored_report(Path(temp))
            report["deliveryLayout"].update(
                page={"scale": .5}, targetSource="caller", target={"minimumPt": 8}, minimumEffectivePt=4.5,
                textRuns=[{"kind": "node", "originalPt": 11}, {"kind": "edge-label", "originalPt": 9}])
            summary = compact(report, "test.vsdx", 1)
            self.assertEqual(summary["a4_scale_ratio"], 1)
            self.assertEqual(summary["evaluation_scale"], .5)
            self.assertEqual(summary["target_source"], "caller")
            self.assertEqual(summary["metrics"]["target_pt"], 8)
            self.assertEqual(summary["metrics"]["minimum_effective_pt"], 4.5)
            self.assertEqual(summary["metrics"]["minimum_source_pt"], 9)

    def test_compact_failure_records_a_distinct_terminal_receipt_and_full_mode_remains_compatible(self):
        with TemporaryDirectory() as temp:
            out = Path(temp) / "失败.vsdx"
            command = [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "render_native.py"),
                       str(Path(temp) / "missing.json"), str(out)]
            full = subprocess.run(command, capture_output=True, check=False)
            self.assertEqual(full.returncode, 1)
            self.assertIn("diagnostics", json.loads(full.stdout))
            reports = []
            for _ in range(2):
                result = subprocess.run([*command, "--receipt", "compact"], capture_output=True, check=False)
                self.assertEqual(result.returncode, 1)
                self.assertLessEqual(len(result.stdout), 2048)
                summary = json.loads(result.stdout)
                self.assertEqual(summary["status"], "FAILED")
                self.assertNotIn("vsdx", summary["artifacts"])
                receipt = out.parent / summary["artifacts"]["full_report_path"]
                reports.append(receipt)
                detail = json.loads(receipt.read_bytes())
                self.assertEqual(detail["identity"]["runId"], summary["run_id"])
                self.assertEqual(detail["page_fit"]["search"]["execution"]["timingScope"], "CALL_TERMINAL")
                obj = inspect_objects(receipt, ["INPUT_UNREADABLE"])["objects"][0]
                self.assertTrue(obj["found"])
                self.assertEqual(obj["findings"][0]["code"], "INPUT_UNREADABLE")
            self.assertNotEqual(*reports)
            self.assertFalse(out.exists())

    def test_long_utf8_fields_stay_within_wire_limit_and_retain_actionable_blocker(self):
        with TemporaryDirectory() as temp:
            report = stored_report(Path(temp))
            for key, path in report["artifacts"].items():
                report["artifacts"][key] = str(Path(temp) / ("中" * 400 + Path(path).suffix))
            quality = report["checks"]["scene"]["routeQuality"]
            quality.update(status="NEEDS_FIX", severeDetours=[
                {"id": "边" * 300, "type": "SEVERE_DETOUR", "lengthIn": 8.2, "directIn": 3} for _ in range(9)])
            summary = compact(report, "out.vsdx", 1)
            self.assertLessEqual(len(short_json(summary).encode("utf-8")) + 2, 2048)
            self.assertEqual(summary["automated_quality"], "NEEDS_FIX")
            self.assertEqual(summary["defect_count"], 9)
            self.assertEqual(summary["top_defects"][0]["type"], "SEVERE_DETOUR")
            self.assertEqual(summary["artifact_base"], "requested_output_without_suffix")
            self.assertEqual(summary["artifacts"]["full_report_path"], ".validation.json")
            report["deliveryGate"] = {"status":"PASS","deliverable":True,"advisories":[{"code":"SEVERE_DETOUR"}]}
            accepted = compact(report, "out.vsdx", 1)
            self.assertEqual((accepted["action_directive"],accepted["automated_quality"]),("DELIVER","REVIEW"))

    def test_inspect_returns_only_requested_objects_and_rejects_substituted_scene(self):
        with TemporaryDirectory() as temp:
            report = stored_report(Path(temp))
            receipt = Path(report["artifacts"]["report"])
            result = inspect_objects(receipt, ["e1", "missing"])
            self.assertEqual(result["objects"][0]["edges"]["routePoints"], [[0, 0], [1, 0]])
            self.assertNotIn("nodes", result["objects"][0])
            self.assertFalse(result["objects"][1]["found"])
            Path(report["artifacts"]["scene"]).write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differs"):
                inspect_objects(receipt, ["e1"])

    def test_layout_fingerprint_ignores_provenance_but_detects_paper_or_visible_changes(self):
        with TemporaryDirectory() as temp:
            report = stored_report(Path(temp))
            first = layout_fingerprint(report)
            self.assertTrue(first)
            preview = Path(report["artifacts"]["preview"])
            hashes = report["hashes"]
            original = preview.read_bytes()
            preview.write_bytes(original.replace(hashes["scene"].encode(), b"x" * 64))
            hashes.update(scene="x" * 64, preview=hashlib.sha256(preview.read_bytes()).hexdigest())
            self.assertEqual(first, layout_fingerprint(report))
            report["page_fit"]["a4_scale_ratio"] = 0.9
            self.assertNotEqual(first, layout_fingerprint(report))
            report["page_fit"]["a4_scale_ratio"] = 1
            preview.write_bytes(preview.read_bytes().replace(b'<g/>', b'<rect/>'))
            self.assertIsNone(layout_fingerprint(report))
            hashes["preview"] = hashlib.sha256(preview.read_bytes()).hexdigest()
            self.assertNotEqual(first, layout_fingerprint(report))

    def test_unwritable_diagnostics_location_is_reported_without_fabricating_artifacts(self):
        with TemporaryDirectory() as temp:
            occupied = Path(temp) / "file"
            occupied.touch()
            report = {"identity": {"runId": "a" * 32}, "status": "FAILED", "artifacts": {},
                      "diagnostics": [{"code": "OUTPUT_EXISTS", "message": "output already exists"}]}
            summary = compact(report, occupied / "out.vsdx", 0.1)
            self.assertEqual(summary["artifacts"], {"full_report_path": None})
            self.assertTrue(summary["report_write_error"])


if __name__ == "__main__":
    unittest.main()
