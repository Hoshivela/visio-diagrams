"""Evidence binding and semantic changes that route and package checks cannot detect."""
from argparse import Namespace
from contextlib import redirect_stderr
from copy import deepcopy
import hashlib
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from visio_core.business_diff import compare
from visio_core.review import main, summarize


class BusinessDiffTests(unittest.TestCase):
    def setUp(self):
        self.spec = {"page": {}, "nodes": [{"id": "a", "text": "监控资源"}, {"id": "b", "parent": "sys"},
                                            {"id": "sys", "kind": "container"}],
                     "edges": [{"id": "call", "from": "a", "to": "b", "text": "状态"}],
                     "layout": {"groups": [{"id": "visual", "title": "监控", "members": ["a", "b"]}]}}
        self.mapping = {"requirements": [{"id": "R1", "objects": ["a", "call"]}]}

    def test_layout_and_wrapping_are_separate_from_meaning(self):
        updated = deepcopy(self.spec)
        updated["nodes"].reverse()
        updated["nodes"][-1].update(x=1.2, text="监控\n资源")
        updated["layout"]["groups"][0]["members"].reverse()
        diff = compare(self.spec, updated, mapping=self.mapping)
        self.assertEqual(diff["comparison"], "UNCHANGED")
        self.assertTrue(diff["layoutChanges"])
        self.assertEqual(diff["semanticReview"], "NOT_RUN")

    def test_endpoint_group_and_mapping_changes(self):
        updated = deepcopy(self.spec)
        updated["edges"][0].update(to="sys", text="配置")
        updated["layout"]["groups"][0]["members"].remove("b")
        updated["nodes"][1].pop("parent")
        revised = {"requirements": [{"id": "R1", "objects": ["missing"]}]}
        diff = compare(self.spec, updated, mapping=revised, previous_mapping=self.mapping)
        self.assertEqual({i["type"] for i in diff["businessChanges"]}, {"node", "edge", "group"})
        self.assertEqual(diff["missingMappedObjects"], {"R1": ["missing"]})
        self.assertEqual(diff["mappingChanges"][0]["id"], "R1")

    def test_native_does_not_prove_move_and_stale_evidence_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "spec.json"
            source.write_text("{}", encoding="utf-8")
            vsdx = root / "figure.vsdx"
            vsdx.write_bytes(b"fixture")
            digest = hashlib.sha256(vsdx.read_bytes()).hexdigest()
            report = root / "case.validation.json"
            report.write_text(json.dumps({
                "identity": {"runId": "here", "inputEncoding": "file-bytes", "environment": {},
                             "inputSha256": hashlib.sha256(source.read_bytes()).hexdigest()},
                "version": "test", "status": "GENERATED", "checks": {}, "hashes": {"vsdx": digest},
                "artifacts": {"vsdx": str(vsdx)}}), encoding="utf-8")
            native = root / "native.json"
            record = {"sourceSha256": digest, "runId": "here", "status": "PASS", "opened": {"n": 1},
                      "afterSave": {"n": 1}, "savedSha256": digest, "reopened": {"n": 1}}
            native.write_text(json.dumps(record), encoding="utf-8")
            args = Namespace(input=source, report=report, native=native, figure_id="sample",
                             edits=None, visual=None, business=None, mapping=None, before=None)
            result = summarize(args, root)
            self.assertEqual(result["native"]["status"], "PASS")
            self.assertEqual(result["move"]["status"], "NOT_RUN")
            self.assertEqual(result["offline"]["status"], "NOT_RUN")
            record["runId"] = "previous"
            native.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "different drawing or run"):
                summarize(args, root)
            vsdx.write_bytes(b"altered")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                summarize(args, root)

    def test_formal_summary_rejects_missing_or_substituted_edited_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.vsdx"
            source.write_bytes(b"generation input for the evidence binding test")
            spec = root / "input.json"
            spec.write_text("{}", encoding="utf-8")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            report = root / "generation.json"
            report.write_text(json.dumps({
                "identity": {"runId": "one", "environment": {}, "inputEncoding": "file-bytes",
                             "inputSha256": hashlib.sha256(spec.read_bytes()).hexdigest()},
                "version": "test", "status": "GENERATED",
                "hashes": {"vsdx": digest}, "artifacts": {"vsdx": source.name},
            }), encoding="utf-8")
            edited = root / "saved-copy.vsdx"
            edits = root / "edits.json"
            record = {
                "runId": "one", "status": "PASS", "sourceSha256": digest, "reopened": True,
                "savedSha256": hashlib.sha256(b"original edited bytes").hexdigest(),
                "actions": [{"kind": "edit-long-text", "node": "n", "before": "a", "after": "aa"}],
            }
            args = ["summarize", "--figure-id", "figure", "--input", str(spec),
                    "--report", str(report), "--edits", str(edits)]
            edits.write_text(json.dumps(record), encoding="utf-8")
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as failure:
                main(args)
            self.assertEqual(failure.exception.code, 2)
            self.assertIn("saved", error.getvalue())
            record["saved"] = edited.name
            edits.write_text(json.dumps(record), encoding="utf-8")
            for replacement in (None, b"substituted edited bytes"):
                with self.subTest(replacement=replacement):
                    if replacement is not None:
                        edited.write_bytes(replacement)
                    error = StringIO()
                    with redirect_stderr(error), self.assertRaises(SystemExit) as failure:
                        main(args)
                    self.assertEqual(failure.exception.code, 2)
                    self.assertIn(edited.name, error.getvalue())
                    if replacement is not None:
                        self.assertIn("SHA-256 mismatch", error.getvalue())

    def test_display_quality_and_evidence_stages(self):
        source = {"schema": "visio.diagram/1.0", "layout": {"mode": "intent"},
                  "page": {"width": 14, "height": 5}, "edges": [],
                  "nodes": [{"id": "stamp", "text": "A", "fontSize": 12,
                             "size": {"width": 6, "height": 2}, "position": {"x": 1, "y": 1}}]}
        from visio_core import GenerationConfig, generate
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec = root / "input.json"
            spec.write_text(json.dumps(source), encoding="utf-8")
            receipt = generate(spec, root / "base.vsdx", config=GenerationConfig(target_width_mm=160, min_font_pt=9))
            self.assertEqual(receipt["status"], "GENERATED", receipt["diagnostics"])
            output = root / "summary.json"
            self.assertEqual(main(["summarize", "--figure-id", "A3", "--input", str(spec),
                                   "--report", receipt["artifacts"]["report"], "--output", str(output)]), 0)
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(data["quality"]["disposition"], "BLOCKED")
            issues = {i["code"]: i for i in data["quality"]["issues"]}
            self.assertEqual(issues["EFFECTIVE_FONT_BELOW_TARGET"]["severity"], "S1")
            self.assertEqual(issues["SPARSE_HARD_SIZE"]["objectIds"], ["stamp"])
            self.assertEqual(data["offline"]["status"], "PASS")
            self.assertTrue(all(data[k]["status"] == "NOT_RUN" for k in
                                ("native", "move", "visualReview", "businessReview")))
            self.assertEqual(data["artifactChain"]["finalVsdx"]["sha256"], receipt["sha256"])

    def test_failed_input_identifies_edge(self):
        from visio_core import generate
        source = {"schema": "visio.diagram/1.0", "page": {}, "layout": {"mode": "intent"},
                  "nodes": [{"id": "n", "text": "Entry"}],
                  "edges": [{"id": "wire", "from": "n", "to": "missing"}]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec = root / "input.json"
            spec.write_text(json.dumps(source), encoding="utf-8")
            receipt = generate(spec, root / "failed.vsdx")
            report = root / "cli.json"
            report.write_text(json.dumps(receipt), encoding="utf-8")
            output = root / "review.json"
            self.assertEqual(main(["summarize", "--figure-id", "A4", "--input", str(spec),
                                   "--report", str(report), "--output", str(output)]), 0)
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(data["quality"]["disposition"], "BLOCKED")
            issue, = data["quality"]["issues"]
            self.assertEqual((issue["objectIds"], issue["stage"]), (["wire"], "input"))
            self.assertIsNone(data["artifactChain"]["finalVsdx"])
