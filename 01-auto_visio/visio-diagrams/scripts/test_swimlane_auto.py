"""Verify coordinate-free logical swimlane layout, 1:1 A4 auto-splitting and native XML lane assembly."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

CORE = Path(__file__).resolve().parent
TRIAL_SCRIPTS = CORE.parents[1] / "agent-trial" / "scripts"
sys.path[:0] = [str(CORE), str(TRIAL_SCRIPTS)]

from swimlane_shapes import write_swimlanes
from visio_core import GenerationConfig, generate
from visio_core.swimlane_layout import is_logical_swimlane, plan_logical_swimlanes


def logical_swimlane_spec(step_count=6, orientation="horizontal"):
    lanes = [
        {"id": "applicant", "title": "业务申请岗"},
        {"id": "reviewer", "title": "合规风控审核岗"},
        {"id": "operator", "title": "系统运维执行岗"},
    ]
    nodes = []
    edges = []
    for i in range(step_count):
        lid = lanes[i % len(lanes)]["id"]
        nid = f"task_{i+1}"
        nodes.append({
            "id": nid,
            "lane": lid,
            "kind": "terminator" if i in (0, step_count - 1) else ("diamond" if i == 2 else "box"),
            "text": f"跨部门协同节点{i+1}",
            "detail": "自动计算泳道坐标与连线通道" if i not in (0, 2, step_count - 1) else None,
        })
        if nodes[-1]["detail"] is None:
            del nodes[-1]["detail"]
        if i > 0:
            edges.append({
                "id": f"se_{i}",
                "from": f"task_{i}",
                "to": nid,
                "text": "通过" if i == 3 else "",
            })
            if not edges[-1]["text"]:
                del edges[-1]["text"]
    return {
        "schema": "visio.diagram/1.0",
        "page": {"title": "跨部门业务办理泳道图"},
        "laneOrientation": orientation,
        "lanes": lanes,
        "nodes": nodes,
        "edges": edges,
    }


class SwimlaneAutoLayoutTests(unittest.TestCase):
    def test_single_page_logical_swimlanes_auto_place_and_assemble_both_orientations(self):
        for orient in ("horizontal", "vertical"):
            with self.subTest(orientation=orient), TemporaryDirectory() as tmp:
                spec = logical_swimlane_spec(5, orientation=orient)
                spec["page"]["splitPolicy"] = "auto"
                self.assertTrue(is_logical_swimlane(spec, None))
                bundle = plan_logical_swimlanes(spec, None)
                self.assertFalse(bundle["split"])
                self.assertEqual(bundle["splitCount"], 1)
                part = bundle["parts"][0]

                base_vsdx = Path(tmp) / f"base-{orient}.vsdx"
                core = generate(part["flow"], base_vsdx, config=GenerationConfig(single_sheet=True))
                self.assertEqual(core["status"], "GENERATED", core.get("diagnostics"))
                self.assertIn(core["page_fit"]["tier"], ("A4_PORTRAIT", "A4_LANDSCAPE"))

                lane_vsdx = Path(tmp) / f"lanes-{orient}.vsdx"
                write_swimlanes(base_vsdx, part["lanes"], lane_vsdx)
                with ZipFile(lane_vsdx) as zf:
                    page = ET.fromstring(zf.read("visio/pages/page1.xml"))
                    names = {s.get("NameU") for s in page.findall("{*}Shapes/{*}Shape")}
                    self.assertIn("native_swimlane_list", names)
                    for lid in ("applicant", "reviewer", "operator"):
                        self.assertIn("lane_" + lid, names)

        # Verify a denser 7-step swimlane still stays on 1 A4 page via compact feasibility ladder
        dense_single = logical_swimlane_spec(7, orientation="horizontal")
        dense_single["page"]["splitPolicy"] = "auto"
        dense_bundle = plan_logical_swimlanes(dense_single, None, min_font_pt=8.0)
        self.assertFalse(dense_bundle["split"])
        self.assertEqual(dense_bundle["splitCount"], 1)
        self.assertEqual(dense_bundle["singleA4Feasibility"]["verdict"], "SINGLE_A4_CONFIRMED")

    def test_oversized_logical_swimlane_splits_into_1_to_1_a4_parts_with_lane_headers_and_pins(self):
        spec = logical_swimlane_spec(16, orientation="horizontal")
        spec["page"]["splitPolicy"] = "auto"
        bundle = plan_logical_swimlanes(spec, None, min_font_pt=8.5)
        self.assertTrue(bundle["split"])
        self.assertGreaterEqual(bundle["splitCount"], 2)
        self.assertLessEqual(bundle["splitCount"], 4)
        self.assertGreaterEqual(len(bundle["crossPagePins"]), 1)

        with TemporaryDirectory() as tmp:
            for part in bundle["parts"]:
                idx = part["partIndex"]
                base = Path(tmp) / f"base-{idx}.vsdx"
                core = generate(part["flow"], base, config=GenerationConfig(single_sheet=True, min_font_pt=8.5))
                self.assertEqual(core["status"], "GENERATED", core.get("diagnostics"))
                self.assertEqual(core["page_fit"]["a4_scale_ratio"], 1.0)
                out = Path(tmp) / f"swim-p{idx}.vsdx"
                write_swimlanes(base, part["lanes"], out)
                with ZipFile(out) as zf:
                    masters = ET.fromstring(zf.read("visio/masters/masters.xml"))
                    mnames = {m.get("NameU") for m in masters.findall("{*}Master")}
                    self.assertIn("Swimlane", mnames)
                    self.assertIn("On-page reference", mnames)


if __name__ == "__main__":
    unittest.main()
