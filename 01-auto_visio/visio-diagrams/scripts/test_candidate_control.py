"""Check that per-geometry failures cannot replace a validated candidate."""
from copy import deepcopy
import hashlib
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from visio_core.errors import GenerationError
from visio_core.execution import Execution, SearchStop, native_scene_key
from visio_core.search import scene_key
from visio_core.scene import route_trial
from visio_core.service import GenerationConfig, generate

SPEC = {"schema": "visio.diagram/1.0", "page": {}, "layout": {"mode": "auto"},
        "nodes": [{"id": "a", "text": "Input"}, {"id": "b", "text": "Output"}],
        "edges": [{"id": "next", "from": "a", "to": "b"}]}


class CandidateControl(unittest.TestCase):
    def test_final_scene_failure_is_recorded_separately_from_native_checks(self):
        execution = Execution("static-failure", clock=lambda: 0.)
        execution.initialize(90, None, ())
        execution.selected_search_key = "prepared-scene"
        execution.incumbent = "c01"
        error = GenerationError("ROUTE_VERTEX_CONTACT", "Final-page route contact", "edge next.route",
                                other="neighbor", point=[1., 2.])
        record = execution.record_scene_failure(deepcopy(SPEC), error)
        self.assertEqual(record["state"], "STATIC_FAILED")
        self.assertEqual(record["searchSceneKey"], "prepared-scene")
        self.assertEqual(record["defects"][0]["location"], "next")
        self.assertEqual(record["defects"][0]["other"], "neighbor")
        self.assertEqual(record["defects"][0]["details"]["point"], [1., 2.])
        self.assertIsNone(record["fileSha256"])
        self.assertEqual(record["gateStatus"], "NOT_RUN")
        repackaged = deepcopy(SPEC)
        repackaged.update(runId="other", candidateId="c99")
        retry = execution.record_scene_failure(repackaged, error)
        self.assertEqual(record["sceneKey"], retry["sceneKey"])
        changed = deepcopy(SPEC)
        changed["edges"][0]["fromPort"] = "right"
        fixed = execution.record_scene_failure(changed, error)
        self.assertNotEqual(record["sceneKey"], fixed["sceneKey"])
        summary = execution.summary()
        self.assertEqual(len(summary["staticCandidates"]), 3)
        self.assertEqual(summary["nativeCandidates"], [])
        self.assertEqual(execution.counts["nativeChecks"], 0)
        self.assertEqual(execution.deadline, 90.)

    def test_production_probe_final_scene_failure_does_not_repeat_or_publish(self):
        # Fault only the final service check, after page finalization. Search,
        # scheduling and candidate geometry stay real; no desktop run is needed.
        checked = []
        def final_check(scene, *args, **kwargs):
            checked.append(native_scene_key(scene))
            raise GenerationError("ROUTE_VERTEX_CONTACT", "Final-page route contact", "edge next.route")
        with TemporaryDirectory() as folder:
            output = Path(folder) / "output.vsdx"
            config = GenerationConfig(verify_delivery=True, target_width_mm=148, min_font_pt=10,
                                      time_budget_seconds=10)
            with patch("visio_core.service.scene_checks", side_effect=final_check), \
                 patch("visio_core.delivery_review.review_files") as review:
                result = generate(deepcopy(SPEC), output, config=config)
            self.assertEqual(result["status"], "FAILED", result)
            self.assertEqual(result["artifacts"], {})
            self.assertFalse(output.exists())
            review.assert_not_called()
            self.assertGreater(len(checked), 1)
            self.assertEqual(len(set(checked)), len(checked), "Unchanged final scene was retried")
            execution = result["page_fit"]["search"]["execution"]
            self.assertGreater(execution["counts"]["staticFailedScenesExcluded"], 0)
            self.assertEqual(execution["nativeCandidates"], [])
            self.assertTrue(execution["staticCandidates"])
            self.assertTrue(all(row["state"] == "STATIC_FAILED" for row in execution["staticCandidates"]))
            self.assertLess(execution["elapsedSeconds"], execution["timeBudgetSeconds"])

    def test_early_accept_resumes_checked_queue_on_rejected_first_file(self):
        # The stub controls the native outcome for branch coverage only. The search,
        # writer, package verification and commit execute against real VSDX bytes.
        for first_status in ("PASS", "FAIL", "UNKNOWN", "WRONG_NATIVE_HASH"):
            with self.subTest(first_status=first_status), TemporaryDirectory() as folder:
                gated = []
                def review(vsdx, *args, **kwargs):
                    digest = hashlib.sha256(vsdx.read_bytes()).hexdigest()
                    status = first_status if not gated else "PASS"
                    native_sha = "" if status == "WRONG_NATIVE_HASH" else digest
                    if status == "WRONG_NATIVE_HASH":
                        status = "PASS"
                    gated.append(digest)
                    return {"status": status, "deliverable": status == "PASS", "sha256": digest,
                            "groups": {f"G{i}": {"status": status} for i in range(1, 6)},
                            "nativeEvidence": {"status": status, "sourceSha256": native_sha}}
                output = Path(folder) / "output.vsdx"
                config = GenerationConfig(verify_delivery=True, target_width_mm=148, min_font_pt=10)
                with patch("visio_core.delivery_review.review_files", side_effect=review):
                    result = generate(deepcopy(SPEC), output, config=config)
                self.assertEqual(result["status"], "GENERATED", result["diagnostics"])
                self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(), gated[-1])
                early = result["earlyAcceptance"]
                counts = result["page_fit"]["search"]["execution"]["counts"]
                if first_status == "PASS":
                    self.assertEqual((early["decision"], len(gated)), ("ACCEPT", 1))
                    self.assertEqual(early["completedAttemptsAtGate"], counts["attemptsStarted"])
                else:
                    self.assertEqual((early["decision"], len(gated)), ("CONTINUE", 2))
                    self.assertGreater(counts["attemptsStarted"], early["completedAttemptsAtGate"])

    def run_with_fault(self, fault, at):
        calls = 0

        def route(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == at:
                raise fault
            return route_trial(*args, **kwargs)

        with TemporaryDirectory() as folder, patch("visio_core.search.route_trial", side_effect=route):
            source = deepcopy(SPEC)
            source["page"]["splitPolicy"] = "auto"
            result = generate(source, Path(folder)/"output.vsdx")
            return result, calls

    def test_another_geometry_after_local_timeout(self):
        result, count = self.run_with_fault(SearchStop("ATTEMPT_LIMIT"), 1)
        self.assertGreater(count, 1)
        info = result["page_fit"]["search"]["execution"]
        self.assertEqual(info["counts"]["attemptsStopped"], 1)
        self.assertEqual(info["coverage"]["layout"][0]["status"], "ATTEMPT_LIMIT")
        self.assertEqual(result["status"], "GENERATED")

    def test_immediate_deadline_without_ready_candidate(self):
        result, count = self.run_with_fault(SearchStop("TIME_LIMIT"), 1)
        self.assertEqual(count, 1)
        self.assertEqual((result["status"],result["artifacts"]), ("FAILED", {}))
        self.assertIsNone(result["page_fit"]["search"]["execution"]["selectedCandidateId"])

    def test_global_stop_keeps_preceding_valid_candidate(self):
        result, count = self.run_with_fault(SearchStop("TIME_LIMIT"), 2)
        self.assertEqual(count, 2)
        self.assertEqual(result["status"], "GENERATED")
        self.assertEqual(result["page_fit"]["search"]["execution"]["selectedCandidateId"], "c01")
        self.assertEqual(result["page_fit"]["search"]["execution"]["stopReason"], "TIME_LIMIT")

    def test_label_failure_cannot_publish_half_routed_scene(self):
        result, _ = self.run_with_fault(GenerationError("LABEL_NO_SPACE", "test label", "edge next"), 2)
        self.assertEqual(result["status"], "GENERATED")
        self.assertEqual(result["routing"]["plannedEdges"], 1)
        self.assertEqual(result["checks"]["scene"]["status"], "PASS")

    def test_decision_key_includes_labels_ports_side_data_and_policy(self):
        font = SimpleNamespace(family="Microsoft YaHei")
        ref = deepcopy(SPEC)
        base = scene_key(ref, {}, {}, None, font)
        for extra in ({"text": "edge label"}, {"fromPort": "top"}, {"role": "feedback"}, {"label": {"x": 2}}):
            demo = deepcopy(ref)
            demo["edges"][0].update(extra)
            self.assertNotEqual(scene_key(demo, {}, {}, None, font), base)
        self.assertNotEqual(scene_key(ref, {"readingBands": [{"ranks": ["a"]}]}, {}, None, font), base)
        self.assertNotEqual(scene_key(ref, {}, {"next": [{"width": 1}]}, None, font), base)
        self.assertNotEqual(scene_key(ref, {}, {}, SimpleNamespace(margin=.55), font), base)

    @unittest.skipUnless(os.name == "nt", "Windows rename commit")
    def test_cancel_after_receipt_rename_keeps_committed_result(self):
        original = Path.rename
        def interrupt_at_commit(path, target):
            resulting = original(path, target)
            if target.name == "output.validation.json":
                raise KeyboardInterrupt
            return resulting

        with TemporaryDirectory() as folder, patch.object(Path, "rename", interrupt_at_commit):
            output = Path(folder)/"output.vsdx"
            result = generate(deepcopy(SPEC), output)
            self.assertEqual(result["status"], "GENERATED")
            for artifact in result["artifacts"].values():
                self.assertTrue(Path(artifact).is_file(), artifact)
