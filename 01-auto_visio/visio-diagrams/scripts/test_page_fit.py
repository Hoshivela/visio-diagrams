"""Physical output contract exercised through the public generation service."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile
from xml.etree import ElementTree as ET

from visio_core import GenerationConfig, generate
from visio_core.page_fit import HALF_STROKE, TOLERANCE_IN, content_bounds, paper_size
from test_execution import assert_page_fit_snapshots


def box(w=2., h=1., **fields):
    return {"schema": "visio.diagram/1.0", "page": {"splitPolicy": "auto"}, "layout": {"mode": "intent", "direction": "right"},
            "nodes": [{"id": "one", "text": "Physical size", "size": {"width": w, "height": h}, **fields}],
            "edges": []}


class PhysicalPage(unittest.TestCase):
    def draw(self, source, **options):
        with TemporaryDirectory() as directory:
            out = Path(directory)/"paper.vsdx"
            report = generate(source, out, config=GenerationConfig(**options))
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            scene = json.loads(out.with_suffix(".planned.json").read_bytes())
            receipt = json.loads(out.with_suffix(".validation.json").read_bytes())
            with ZipFile(out) as z:
                pages = ET.fromstring(z.read("visio/pages/pages.xml"))
                xml = ET.fromstring(z.read("visio/pages/page1.xml"))
                sheet = {c.get("N"): c.get("V") for c in pages.findall(".//{*}PageSheet/{*}Cell")}
                shape = xml.find(".//{*}Shape[@NameU='node_one']")
                cells = {c.get("N"): c.get("V") for c in shape.findall("{*}Cell")} if shape is not None else {}
        self.assertEqual(scene["page_fit"], receipt["page_fit"])
        assert_page_fit_snapshots(self, receipt["page_fit"], report["page_fit"])
        fit = scene["page_fit"]
        for val, cell in zip(fit["page_size_in"], ("PageWidth","PageHeight")):
            self.assertAlmostEqual(val, float(sheet[cell]), places=7)
        if cells:
            n = scene["nodes"][0]
            self.assertAlmostEqual(float(cells["PinX"]), n["x"]+n["w"]/2, places=7)
            self.assertAlmostEqual(float(cells["PinY"]), scene["page"]["height"]-n["y"]-n["h"]/2, places=7)
        return scene, fit, report, sheet

    def test_wide_content_on_portrait_and_centered_source_units(self):
        scene, fit, _, sheet = self.draw(box(6., 1.))
        self.assertEqual(fit["tier"], "A4_PORTRAIT")
        self.assertEqual(fit["a4_scale_ratio"], 1.)
        self.assertEqual(fit["minimum_effective_pt"], 11)
        left, top, right, bottom = fit["content_bounds_in"]
        self.assertAlmostEqual(left, paper_size("portrait")[0]-right)
        self.assertAlmostEqual(top, paper_size("portrait")[1]-bottom)
        self.assertEqual(scene["nodes"][0]["w"], 6.)
        self.assertEqual(int(sheet["OnPage"]), 0)
        self.assertEqual(float(sheet["ScaleX"]), 1.)

    def test_one_to_one_boundary_and_landscape(self):
        safe = paper_size("portrait")[0] - 1.1
        for delta, tier in ((TOLERANCE_IN/2, "A4_PORTRAIT"), (.002, "A4_LANDSCAPE")):
            with self.subTest(delta=delta):
                _, fit, _, sheet = self.draw(box(safe - 2*HALF_STROKE + delta))
                self.assertEqual(fit["tier"], tier)
                self.assertFalse(fit["anti_degradation_triggered"])
                self.assertEqual(int(sheet["PrintPageOrientation"]), 1 if tier.endswith("PORTRAIT") else 2)

    def test_fit_uses_entire_natural_sheet_and_can_fail_reading(self):
        scene, fit, report, sheet = self.draw(box(20., 1.), min_font_pt=8.)
        self.assertEqual(fit["tier"], "OVERSIZED_SCALED")
        self.assertEqual(fit["orientation"], "landscape")
        self.assertEqual(scene["nodes"][0]["w"], 20.)
        self.assertGreater(fit["page_size_in"][0], fit["content_size_in"][0])
        ratio = min(s/p for s,p in zip(fit["safe_area_in"], fit["page_size_in"]))
        self.assertAlmostEqual(fit["a4_scale_ratio"], ratio)
        self.assertAlmostEqual(fit["minimum_effective_pt"], 11*ratio)
        self.assertEqual(fit["readability_status"], "BELOW_TARGET")
        self.assertEqual(fit["below_target"][0]["id"], "one")
        self.assertEqual(report["status"], "GENERATED")
        self.assertEqual(int(sheet["OnPage"]), 1)
        self.assertEqual((int(sheet["PagesX"]), int(sheet["PagesY"])), (1,1))

    def test_paper_orientation_display_override_and_conflict(self):
        source = box()
        source["page"]["paperOrientation"] = "landscape"
        _, fit, _, _ = self.draw(source)
        self.assertEqual((fit["tier"], fit["policy_source"]), ("A4_LANDSCAPE","explicit_a4"))
        _, matching, _, _ = self.draw(source, target_width_mm=297., target_height_mm=210.)
        self.assertEqual(matching["tier"], "A4_LANDSCAPE")
        with TemporaryDirectory() as directory:
            bad = generate(source, Path(directory)/"q.vsdx", config=GenerationConfig(paper_orientation="portrait"))
            self.assertEqual(bad["diagnostics"][0]["code"], "PAGE_TARGET_CONFLICT")
            self.assertFalse(list(Path(directory).iterdir()))
        source["page"] = {"width": 16., "height": 9.}
        _, fit, report, _ = self.draw(source, target_width_mm=100., min_font_pt=12.)
        self.assertEqual((fit["tier"], fit["policy_source"], fit["page_size_in"]), (None,"explicit_target",[16.,9.]))
        self.assertAlmostEqual(fit["output_scale_ratio"], 100/(16*25.4))
        self.assertEqual(report["deliveryLayout"]["target"], {"widthMm":100., "heightMm":None, "minimumPt":12.})

    def test_fixed_position_and_automatic_title_stay_in_safe_area(self):
        source = box(position={"x": 2., "y": 3.})
        source["page"]["title"] = "A title"
        scene, fit, _, _ = self.draw(source, page_margin_in=.6)
        self.assertEqual(fit["tier"], "A4_PORTRAIT")
        self.assertEqual((scene["nodes"][0]["x"], scene["nodes"][0]["y"]), (2.,3.))
        self.assertGreaterEqual(min(fit["content_bounds_in"][:2]), .6-TOLERANCE_IN)

    def test_whole_content_includes_external_title_labels_line_and_arrow(self):
        scene = {"page": {"_title": dict(x=.2,y=.1,w=3,h=.3)}, "groups": [],
                 "nodes": [dict(x=.3,y=1,w=1,h=.5)],
                 "edges": [dict(routePoints=[[1.,1.4],[5.,1.4],[5.,3.]],
                                label=dict(x=3.,y=4.,w=.7,h=.4))]}
        left, top, right, bottom = content_bounds(scene)
        self.assertEqual((left, top, bottom), (.2,.1,4.4))
        self.assertGreater(right, 5.+HALF_STROKE)

    def test_contradictory_fixed_sizes_and_order_fail_without_fallback(self):
        source = box(position={"x":3., "y":2.})
        source["nodes"].append(dict(id="two", text="Earlier", position={"x":.6,"y":2.}, size={"width":1.,"height":1.}))
        source["edges"] = [dict(id="one-two", **{"from":"one", "to":"two"})]
        with TemporaryDirectory() as directory:
            result = generate(source, Path(directory)/"bad.vsdx")
            self.assertEqual(result["status"], "FAILED")
            self.assertFalse(result["artifacts"])
            self.assertFalse(list(Path(directory).iterdir()))


if __name__ == "__main__":
    unittest.main()
