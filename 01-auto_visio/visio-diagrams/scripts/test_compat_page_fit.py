"""Exercise the legacy COM page contract in a logged-in Windows desktop session."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from visio_core import GenerationConfig, generate
from visio_core.page_fit import paper_size


@unittest.skipUnless(os.environ.get("VISIO_TEST_DESKTOP") == "1",
                     "Set VISIO_TEST_DESKTOP=1 in an interactive Windows session with Visio")
class TestCompatPageFit(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.out = Path(os.environ.get("VISIO_COM_PAGE_TEST_OUTPUT", self.temp.name))
        self.out.mkdir(parents=True, exist_ok=True)

    def draw(self, key, size, x=1.0):
        spec = {"page": {"width": size[0], "height": size[1]},
                "nodes": [{"id": "a", "kind": "box", "x": x, "y": 2., "w": 1.4, "h": .7, "text": "Receive"},
                          {"id": "b", "kind": "box", "x": 4., "y": 5., "w": 1.4, "h": .7, "text": "Accept"}],
                "edges": [{"id": "ab", "from": "a", "to": "b", "text": "submit", "fontSize": 10}]}
        path = self.out / (key + ".vsdx")
        r = generate(spec, path, config=GenerationConfig(backend="com"))
        if r["status"] != "FAILED":
            planned = json.loads(path.with_suffix(".planned.json").read_bytes())
            saved = json.loads(path.with_suffix(".validation.json").read_bytes())
            self.assertEqual(planned["page_fit"], saved["page_fit"])
            self.assertEqual(planned["page_fit"]["verification"]["native"], "PASS")
            self.assertGreaterEqual(len(planned["edges"][0]["routePoints"]), 2)
            self.assertIn("edge_1", saved["legacyCom"]["reopenedGeometry"]["bounds_by_shape_in"])
        return r

    def test_reopened_a4_print_cells_and_dynamic_connector_bounds(self):
        r = self.draw("legacy-fixed-a4", paper_size("portrait"))
        self.assertEqual(r["status"], "GENERATED", r["diagnostics"])
        fit = r["page_fit"]
        self.assertEqual((fit["tier"], fit["a4_scale_ratio"]), ("A4_PORTRAIT", 1.))
        self.assertEqual(fit["reopened_print_cells"]["PaperKind"], 9)
        self.assertEqual(fit["reopened_print_cells"]["OnPage"], 0)

    def test_custom_sheet_preserved(self):
        r = self.draw("legacy-custom", (10., 8.))
        self.assertEqual(r["status"], "GENERATED", r["diagnostics"])
        self.assertIsNone(r["page_fit"]["tier"])
        self.assertEqual(r["page_fit"]["page_size_in"], [10., 8.])
        self.assertEqual(r["page_fit"]["reopened_print_cells"], {})

    def test_margin_conflict_is_reported_without_publishing(self):
        r = self.draw("legacy-locked-margin", paper_size("portrait"), x=.1)
        self.assertEqual(r["status"], "FAILED")
        self.assertEqual(r["diagnostics"][-1]["code"], "PAGE_FIT_CONSTRAINT", r["diagnostics"])
        self.assertIn("node_a", r["diagnostics"][-1]["details"]["boundsByShapeIn"])
        self.assertEqual(r["artifacts"], {})
        self.assertFalse((self.out / "legacy-locked-margin.vsdx").exists())


if __name__ == "__main__":
    unittest.main()
