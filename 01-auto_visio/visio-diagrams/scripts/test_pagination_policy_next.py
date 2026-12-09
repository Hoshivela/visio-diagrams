"""Integration checks for explicit pagination and routed natural canvases."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

CORE = Path(__file__).resolve().parent
sys.path.insert(0, str(CORE.parents[1] / "agent-trial" / "scripts"))
from swimlane_shapes import write_swimlanes
from test_pagination import large_architecture, large_flowchart
from test_swimlane_auto import logical_swimlane_spec
from visio_core import GenerationConfig, generate
from visio_core.errors import GenerationError
from visio_core.page_fit import content_bounds
from visio_core.session_guard import locked_receipt, request_pagination_policy
from visio_core.swimlane_layout import plan_logical_swimlanes


class PaginationPolicyIntegrationTests(unittest.TestCase):
    def generate_single(self, spec, *, config=None):
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "drawing.vsdx"
            # This is a guard assertion: no successful or failed result is mocked.
            with patch("visio_core.pagination.assess_single_a4_feasibility", side_effect=AssertionError("unexpected A4 preflight")), \
                 patch("visio_core.pagination.paginate_and_generate", side_effect=AssertionError("unexpected pagination")):
                report = generate(spec, out, config=config)
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            self.assertTrue(out.is_file())
            self.assertEqual(list(Path(tmp).glob("*-p*.vsdx")), [])
            scene = json.loads(out.with_suffix(".planned.json").read_text(encoding="utf-8"))
            self.assertEqual(scene["page_fit"]["policy_source"], "natural_canvas")
            self.assertIsNone(scene["page_fit"]["a4_scale_ratio"])
            self.assertEqual(scene["page_fit"]["output_scale_ratio"], 1.0)
            l, t, r, b = content_bounds(scene)
            self.assertGreaterEqual(l, 0.54999)
            self.assertGreaterEqual(t, 0.54999)
            self.assertAlmostEqual(scene["page"]["width"] - r, .55, places=5)
            self.assertAlmostEqual(scene["page"]["height"] - b, .55, places=5)
            self.assertEqual({n["id"] for n in scene["nodes"]}, {n["id"] for n in spec["nodes"]})
            self.assertEqual({e["id"] for e in scene["edges"]}, {e["id"] for e in spec["edges"]})
            with ZipFile(out) as z:
                self.assertIsNone(z.testzip())
                pages = ET.fromstring(z.read("visio/pages/pages.xml"))
                cells = {c.get("N"): float(c.get("V")) for c in pages.findall(".//{*}Cell")
                         if c.get("N") in ("PageWidth", "PageHeight")}
                self.assertAlmostEqual(cells["PageWidth"], scene["page"]["width"], places=5)
                self.assertAlmostEqual(cells["PageHeight"], scene["page"]["height"], places=5)
            return report, scene

    def test_default_flow_is_one_routed_natural_canvas(self):
        self.generate_single(large_flowchart(5))

    def test_dense_architecture_keeps_groups_and_exceeds_a4(self):
        report, scene = self.generate_single(large_architecture())
        self.assertEqual(len(scene["groups"]), 4)
        self.assertGreater(scene["page"]["width"], 210 / 25.4)
        self.assertGreater(scene["page"]["height"], 297 / 25.4)
        self.assertEqual(report["checks"]["scene"]["status"], "PASS")

    def test_fourteen_nodes_three_lanes_natural_and_native_shapes(self):
        spec = logical_swimlane_spec(14)
        with patch("visio_core.swimlane_layout.paper_size", side_effect=AssertionError("unexpected A4 preflight")):
            bundle = plan_logical_swimlanes(spec, None)
        self.assertEqual(bundle["splitCount"], 1)
        self.assertEqual(len(bundle["parts"][0]["nodes"]), 14)
        part = bundle["parts"][0]
        self.assertGreater(part["flow"]["page"]["width"], 297 / 25.4)
        with TemporaryDirectory() as tmp:
            base, out = Path(tmp) / "base.vsdx", Path(tmp) / "swim.vsdx"
            report = generate(part["flow"], base, config=GenerationConfig(single_sheet=True))
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            write_swimlanes(base, part["lanes"], out)
            scene = json.loads(base.with_suffix(".planned.json").read_text(encoding="utf-8"))
            self.assertEqual(len(scene["nodes"]), 14)
            self.assertEqual(len(scene["edges"]), 13)
            with ZipFile(out) as z:
                page = ET.fromstring(z.read("visio/pages/page1.xml"))
                names = {s.get("NameU") for s in page.findall("{*}Shapes/{*}Shape")}
                self.assertTrue({"lane_applicant", "lane_reviewer", "lane_operator"} <= names)

    def test_explicit_auto_still_splits_large_flow(self):
        spec = large_flowchart(26)
        spec["page"]["splitPolicy"] = "auto"
        with TemporaryDirectory() as tmp:
            report = generate(spec, Path(tmp) / "auto.vsdx", config=GenerationConfig(min_font_pt=8.5))
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            self.assertGreaterEqual(report["pagination"]["splitCount"], 2)
            self.assertEqual(len(report["artifacts"]["parts"]), report["pagination"]["splitCount"])
            for part in report["artifacts"]["parts"]:
                self.assertTrue(Path(part).is_file())

    def test_explicit_exact_count_and_swimlane(self):
        spec = large_flowchart(10)
        spec["page"]["splitCount"] = 2
        with TemporaryDirectory() as tmp:
            report = generate(spec, Path(tmp) / "count.vsdx", config=GenerationConfig(min_font_pt=8.5))
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            self.assertEqual(report["pagination"]["splitCount"], 2)
            self.assertEqual(len(report["artifacts"]["parts"]), 2)
        swim = logical_swimlane_spec(8)
        swim["page"]["splitCount"] = 2
        self.assertEqual(plan_logical_swimlanes(swim, None)["splitCount"], 2)

    def test_single_count_and_single_sheet_do_not_authorize_pagination(self):
        for page in ({"splitCount": 1}, {"splitPolicy": "single_sheet"}):
            with self.subTest(page=page):
                spec = large_flowchart(14)
                spec["page"].update(page)
                self.generate_single(spec, config=GenerationConfig(min_font_pt=8.5))

    def test_layout_or_route_failure_never_falls_back_to_pagination(self):
        spec = large_flowchart(5)
        with TemporaryDirectory() as tmp, \
             patch("visio_core.service.resolve", side_effect=GenerationError("ROUTE_UNAVAILABLE", "Injected route failure")), \
             patch("visio_core.pagination.paginate_and_generate", side_effect=AssertionError("unexpected pagination")):
            report = generate(spec, Path(tmp) / "failure.vsdx")
            self.assertEqual(report["status"], "FAILED")
            self.assertEqual(report["diagnostics"][-1]["code"], "ROUTE_UNAVAILABLE")
            self.assertEqual(list(Path(tmp).glob("*.vsdx")), [])
        # An actual contradictory main-flow order exercises the normal solver failure.
        spec["edges"].append({"id": "cycle", "from": "step_05", "to": "step_01", "role": "main"})
        with TemporaryDirectory() as tmp:
            report = generate(spec, Path(tmp) / "cycle.vsdx")
            self.assertEqual(report["status"], "FAILED")
            self.assertTrue(report["diagnostics"][-1]["code"])
            self.assertEqual(list(Path(tmp).glob("*.vsdx")), [])
        # A locked left-facing port on the canvas edge is genuinely unroutable.
        blocked = {"schema": "visio.diagram/1.0", "page": {}, "layout": {"mode": "positioned"},
                   "nodes": [{"id": "a", "text": "A", "position": {"x": 0, "y": 1},
                              "size": {"width": 1, "height": .7}},
                             {"id": "b", "text": "B", "position": {"x": 4, "y": 1},
                              "size": {"width": 1, "height": .7}}],
                   "edges": [{"id": "e", "from": "a", "to": "b", "fromPort": "left", "toPort": "left"}]}
        with TemporaryDirectory() as tmp:
            report = generate(blocked, Path(tmp) / "blocked.vsdx")
            self.assertEqual(report["status"], "FAILED")
            self.assertEqual(report["diagnostics"][-1]["code"], "ROUTE_UNAVAILABLE")
            self.assertEqual(list(Path(tmp).glob("*.vsdx")), [])

    def test_font_floor_failure_is_reported_without_pagination_or_font_reduction(self):
        spec = large_flowchart(3)
        spec["nodes"][0]["fontSize"] = 6.0
        report, scene = self.generate_single(spec, config=GenerationConfig(min_font_pt=9))
        self.assertEqual(report["deliveryLayout"]["readabilityStatus"], "BELOW_TARGET")
        self.assertEqual(next(n for n in scene["nodes"] if n["id"] == "step_01")["fontSize"], 6.0)
        self.assertTrue(any(c["code"] == "EFFECTIVE_FONT_BELOW_TARGET" for c in report["deliveryLayout"]["conflicts"]))

    def test_invalid_conflicting_and_impossible_counts_are_rejected(self):
        for value in (0, 9, True, 2.5, "2"):
            spec = large_flowchart(3)
            spec["page"]["splitCount"] = value
            with self.subTest(value=value), TemporaryDirectory() as tmp:
                report = generate(spec, Path(tmp) / "bad.vsdx")
                self.assertEqual(report["diagnostics"][-1]["code"], "INVALID_SPLIT_COUNT")
        spec = large_flowchart(3)
        spec["page"].update(splitCount=2, splitPolicy="single_sheet")
        with TemporaryDirectory() as tmp:
            report = generate(spec, Path(tmp) / "conflict.vsdx")
            self.assertEqual(report["diagnostics"][-1]["code"], "PAGINATION_POLICY_CONFLICT")
        spec["page"] = {"splitCount": 8}
        with TemporaryDirectory() as tmp:
            report = generate(spec, Path(tmp) / "impossible.vsdx")
            self.assertEqual(report["status"], "FAILED")
            self.assertIn(report["diagnostics"][-1]["code"], ("PAGINATION_INDIVISIBLE", "PAGINATION_COUNT_UNSATISFIABLE"))
            self.assertEqual(list(Path(tmp).glob("*.vsdx")), [])

    def test_guard_never_returns_previous_split_for_single_canvas_request(self):
        spec = large_flowchart(10)
        spec["page"]["splitCount"] = 2
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = generate(spec, root / "prior.vsdx", config=GenerationConfig(min_font_pt=8.5))
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            parts = report["artifacts"]["parts"]
            ledger = {"best": {"run_id": "prior", "artifacts": {"parts": parts},
                               "split_count": 1, "request_identity": "same-input"}}
            # Even a stale incorrect count cannot override the actual parts list.
            receipt, code = locked_receipt(ledger, root, "CALL_QUOTA_REACHED", ("count", 1), "same-input")
            self.assertEqual(code, 1)
            self.assertEqual(receipt["action_directive"], "BLOCKED")
            self.assertEqual(receipt["best_artifacts"], {})
            allowed, code = locked_receipt(ledger, root, "CALL_QUOTA_REACHED", ("count", 2), "same-input")
            self.assertEqual(code, 0)
            self.assertEqual(len(allowed["best_artifacts"]["parts"]), 2)
            different, code = locked_receipt(ledger, root, "CALL_QUOTA_REACHED", ("count", 2), "different-input")
            self.assertEqual(code, 1)
            self.assertEqual(different["best_artifacts"], {})
            path = root / "single.json"
            path.write_text(json.dumps(large_flowchart(3)), encoding="utf-8")
            self.assertEqual(request_pagination_policy(path), ("count", 1))


if __name__ == "__main__":
    unittest.main()
