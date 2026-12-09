"""Page contract for standalone native swimlane generation and its final PDF export."""
from argparse import Namespace
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

TRIAL = Path(__file__).resolve().parents[1]
CORE = TRIAL.parent / "visio-diagrams/scripts"
sys.path[:0] = [str(CORE), str(TRIAL / "scripts")]
from visio_core.page_fit import paper_size
from visio_core.service import sha

module = importlib.util.spec_from_file_location("render_swimlane", TRIAL / "scripts/render-swimlane.py")
renderer = importlib.util.module_from_spec(module)
module.loader.exec_module(renderer)


class TestLanePageInput(unittest.TestCase):
    def test_missing_dimension_is_inherited_and_conflict_is_named(self):
        flow = {"page": {"height": 8.}}
        lanes = {"page": {"width": 10., "height": 8.}}
        renderer.use_lane_page(flow, lanes)
        self.assertEqual(flow["page"], lanes["page"])
        flow["page"]["width"] = 11.
        with self.assertRaisesRegex(ValueError, "Conflicting page.width"):
            renderer.use_lane_page(flow, lanes)


@unittest.skipUnless(os.environ.get("VISIO_TEST_DESKTOP") == "1",
                     "Set VISIO_TEST_DESKTOP=1 in an interactive Windows session with Visio")
class TestLanePageDesktop(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(os.environ.get("VISIO_SWIMLANE_PAGE_TEST_OUTPUT", temp.name))
        self.out.mkdir(parents=True, exist_ok=True)

    def draw(self, name, size, left=.8):
        flow = {"schema": "visio.diagram/1.0", "layout": {"mode": "positioned"},
                "nodes": [{"id": "a", "text": "Receive", "position": {"x": 2.6, "y": 1.45},
                           "size": {"width": 1.4, "height": .7}},
                          {"id": "b", "text": "Accept", "position": {"x": 4.8, "y": 3.65},
                           "size": {"width": 1.4, "height": .7}}],
                "edges": [{"from": "a", "to": "b", "fromPort": "right", "toPort": "top"}]}
        lanes = {"page": dict(zip(("width", "height"), size)), "left": left, "right": 7.3, "headerRight": 2.3,
                 "lanes": [{"id": "start", "members": ["a"], "title": "Owner", "top": 1., "bottom": 3.},
                           {"id": "finish", "members": ["b"], "title": "Review", "top": 3., "bottom": 5.5}]}
        request = self.out / (name+".json")
        lane_file = self.out / (name+".lanes.json")
        request.write_text(json.dumps(flow), encoding="utf-8")
        lane_file.write_text(json.dumps(lanes), encoding="utf-8")
        output = self.out / (name+".vsdx")
        renderer.render(Namespace(input=request, lanes=lane_file, output=output, font_family=None, stencil=None,
                                  target_width_mm=None, target_height_mm=None, min_font_pt=None, swimlane_stencil=None))
        plan = json.loads(output.with_suffix(".planned.json").read_bytes())
        result = json.loads(output.with_suffix(".validation.json").read_bytes())
        old = json.loads(output.with_suffix(".swimlane.json").read_bytes())
        self.assertEqual(plan["page_fit"], result["page_fit"])
        self.assertEqual(result["page_fit"], old["page_fit"])
        self.assertEqual(result["inputSha256"], sha(request))
        self.assertEqual(result["hashes"]["vsdx"], sha(output))
        self.assertEqual(result["hashes"]["scene"], sha(output.with_suffix(".planned.json")))
        self.assertEqual({r["id"] for r in result["deliveryLayout"]["textRuns"] if r["kind"]=="swimlane"},
                         {"start", "finish"})
        self.assertLessEqual(result["page_fit"]["content_bounds_in"][0], left)
        return output, result

    def test_fixed_a4_inherited_and_final_export(self):
        out, result = self.draw("lane-a4", paper_size("portrait"))
        self.assertEqual(result["page_fit"]["tier"], "A4_PORTRAIT")
        self.assertEqual(result["page_fit"]["reopened_print_cells"]["OnPage"], 0)
        subprocess.run([sys.executable, "-E", "-B", "-X", "utf8",
                        CORE / "export-pdf.py", "-Vsdx", out, "-Output", out.with_suffix(".pdf")],
                       check=True, timeout=120)
        self.assertTrue(out.with_suffix(".pdf").read_bytes().startswith(b"%PDF"))

    def test_fixed_non_a4(self):
        _, result = self.draw("lane-custom", (12, 8))
        self.assertIsNone(result["page_fit"]["tier"])
        self.assertEqual(result["page_fit"]["page_size_in"], [12.,8.])

    def test_anchored_lane_edge_conflict(self):
        with self.assertRaisesRegex(ValueError, "Fixed swimlane start violates the A4 safe area"):
            self.draw("lane-conflict", paper_size("portrait"), left=.1)
        self.assertFalse((self.out / "lane-conflict.vsdx").exists())


if __name__ == "__main__":
    unittest.main()
