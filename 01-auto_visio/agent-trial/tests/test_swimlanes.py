"""Offline regressions for native lane frames, ownership, and output protection."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

TRIAL = Path(__file__).resolve().parents[1]
CORE = TRIAL.parent / "visio-diagrams" / "scripts"
sys.path[:0] = [str(CORE), str(TRIAL / "scripts")]
from visio_core import generate
from swimlane_shapes import write_swimlanes


def vertical_inputs():
    page = {"width": 10, "height": 6}
    positions = [("submit", "提交归档申请", .675, 2.15),
                 ("review", "核对归档清单", 3.875, 2.15),
                 ("confirm", "确认清单完整", 3.875, 4.35),
                 ("record", "登记归档结果", 7.175, 4.35)]
    flow = {"schema": "visio.diagram/1.0", "page": dict(page, title="归档申请处理流程"),
            "layout": {"mode": "positioned"},
            "nodes": [{"id": key, "text": title, "position": {"x": x, "y": y},
                       "size": {"width": 2.05, "height": .6}} for key, title, x, y in positions],
            "edges": [{"from": "submit", "to": "review", "fromPort": "right", "toPort": "left"},
                      {"from": "review", "to": "confirm", "fromPort": "bottom", "toPort": "top"},
                      {"from": "confirm", "to": "record", "fromPort": "right", "toPort": "left"}]}
    columns = {"orientation": "vertical", "page": page, "top": .9, "headerBottom": 1.75,
               "bottom": 5.65, "lanes": [
                   {"id": "request", "title": "申请人", "left": .35, "right": 3.05, "members": ["submit"]},
                   {"id": "checks", "title": "档案审核组", "left": 3.05, "right": 6.75,
                    "members": ["review", "confirm"]},
                   {"id": "filing", "title": "档案管理岗", "left": 6.75, "right": 9.65, "members": ["record"]}]}
    return flow, columns


def read_page(path):
    with ZipFile(path) as z:
        return ET.fromstring(z.read("visio/pages/page1.xml"))


class SwimlaneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = TemporaryDirectory()
        cls.addClassCleanup(cls.workspace.cleanup)
        cls.base = Path(cls.workspace.name) / "base.vsdx"
        cls.spec = json.loads((TRIAL / "examples/swimlane-bands.json").read_text(encoding="utf-8"))
        report = generate(TRIAL / "examples/swimlane-flow.json", cls.base)
        if report["status"] != "GENERATED":
            raise AssertionError(report["diagnostics"])
        flow, cls.columns = vertical_inputs()
        cls.vertical_base = Path(cls.workspace.name) / "vertical-base.vsdx"
        report = generate(flow, cls.vertical_base)
        if report["status"] != "GENERATED":
            raise AssertionError(report["diagnostics"])

    def test_vertical_columns_with_top_headings_preserve_cross_lane_edges(self):
        spec = self.columns
        out = self.vertical_base.with_name("columns.vsdx")
        write_swimlanes(self.vertical_base, spec, out)
        page = read_page(out)
        with ZipFile(out) as archive:
            masters = ET.fromstring(archive.read("visio/masters/masters.xml"))
        master_names = {master.get("ID"): master.get("NameU") for master in masters.findall("{*}Master")}
        lane_list = page.find("{*}Shapes/{*}Shape[@NameU='native_swimlane_list']")
        direction = lane_list.find("{*}Section[@N='User']/{*}Row[@N='msvSDListDirection']/{*}Cell[@N='Value']")
        self.assertEqual(direction.get("V"), "0")  # Visio list order runs from left to right.
        self.assertEqual([c.attrib for c in read_page(self.vertical_base).find("{*}Connects")],
                         [c.attrib for c in page.find("{*}Connects")])

        self.assertEqual(len(page.find("{*}Connects")), 6)
        for item in spec["lanes"]:
            group = page.find(f"{{*}}Shapes/{{*}}Shape[@NameU='lane_{item['id']}']")
            self.assertIsNotNone(group)
            self.assertEqual(master_names[group.get("Master")], "Swimlane (vertical)")
            width = item["right"] - item["left"]
            height = spec["bottom"] - spec["top"]
            for name, value in (("Width", width), ("Height", height), ("PinX", (item["left"]+item["right"])/2),
                                ("PinY", spec["page"]["height"]-(spec["top"]+spec["bottom"])/2)):
                self.assertAlmostEqual(float(group.find(f"{{*}}Cell[@N='{name}']").get("V")), value)
            header, = [shape for shape in group.findall("{*}Shapes/{*}Shape") if shape.find("{*}Text") is not None]
            self.assertEqual("".join(header.find("{*}Text").itertext()).replace("\n", ""), item["title"])
            self.assertAlmostEqual(float(header.find("{*}Cell[@N='Angle']").get("V")) +
                                   float(header.find("{*}Cell[@N='TxtAngle']").get("V")), 0)
            self.assertAlmostEqual(float(header.find("{*}Cell[@N='PinX']").get("V")), width/2)
            self.assertAlmostEqual(float(header.find("{*}Cell[@N='PinY']").get("V")),
                                   height-(spec["headerBottom"]-spec["top"])/2)

    def test_title_fits_clear_band_without_moving_lane_or_changing_text(self):
        for top, expected_move in ((.4, True), (.9, False), (.2, False)):
            with self.subTest(top=top):
                spec = dict(self.columns, top=top)
                plan = json.loads(self.vertical_base.with_suffix(".planned.json").read_bytes())
                old = plan["page"]["_title"].copy()
                output = self.vertical_base.with_name(f"title-{top}.vsdx")
                write_swimlanes(self.vertical_base, spec, output, plan=plan)
                title = plan["page"]["_title"]
                shape = read_page(output).find("{*}Shapes/{*}Shape[@NameU='diagram_title']")
                values = {c.get("N"): float(c.get("V")) for c in shape.findall("{*}Cell")
                          if c.get("N") in ("Height", "TxtHeight", "PinY")}
                self.assertAlmostEqual(values["Height"], title["h"])
                self.assertAlmostEqual(values["TxtHeight"], title["h"])
                self.assertAlmostEqual(values["PinY"], plan["page"]["height"] - title["y"] - title["h"] / 2)
                self.assertEqual(old["text"], title["text"])
                self.assertEqual(old["fontSize"], title["fontSize"])
                if expected_move:
                    self.assertGreater(title["y"], 0)
                    self.assertLess(title["y"] + title["h"], top - .75 / 144)
                else:
                    self.assertEqual(title, old)

    def test_invalid_vertical_bounds_ownership_and_orientation_do_not_publish(self):
        for mode in ("gap", "overlap", "past-page", "header-over-node", "wrong-member", "unknown-orientation",
                     "header-too-short", "mixed-axes"):
            with self.subTest(mode=mode):
                spec = deepcopy(self.columns)
                first, second, third = spec["lanes"]
                if mode == "gap":
                    second["left"] += .1
                elif mode == "overlap":
                    second["left"] -= .1
                elif mode == "past-page":
                    third["right"] = spec["page"]["width"] + .1
                elif mode == "header-over-node":
                    spec["headerBottom"] = 2.3
                elif mode == "wrong-member":
                    second["members"].append(first["members"].pop())
                elif mode == "unknown-orientation":
                    spec["orientation"] = "vert"
                elif mode == "header-too-short":
                    spec["headerBottom"] = 1.0
                else:
                    spec["headerRight"] = 1.0
                output = self.vertical_base.with_name("invalid-vertical-" + mode + ".vsdx")
                with self.assertRaises(ValueError):
                    write_swimlanes(self.vertical_base, spec, output)
                self.assertFalse(output.exists())

    def test_wrong_membership_and_bounds_do_not_publish(self):
        for mode in ("duplicate", "wrong-lane", "missing", "overlap"):
            with self.subTest(mode=mode):
                spec = deepcopy(self.spec)
                first, second = spec["lanes"][:2]
                if mode == "duplicate":
                    second["members"].append(first["members"][0])
                elif mode == "wrong-lane":
                    second["members"].append(first["members"].pop())
                elif mode == "missing":
                    first["members"].pop()
                else:
                    second["top"] -= .1
                out = self.base.with_name(mode + ".vsdx")
                with self.assertRaises(ValueError):
                    write_swimlanes(self.base, spec, out)
                self.assertFalse(out.exists())

    def test_relabelled_lanes_keep_connections_and_live_frame_geometry(self):
        spec = deepcopy(self.spec)
        for i, lane in enumerate(spec["lanes"]):
            lane.update(id="unit-"+str(i), title="Team "+str(i))
            lane.pop("fill")
            lane.pop("headerFill")
        out = self.base.with_name("relabelled.vsdx")
        write_swimlanes(self.base, spec, out)
        old, new = read_page(self.base), read_page(out)
        self.assertEqual([x.attrib for x in old.find("{*}Connects")],
                         [x.attrib for x in new.find("{*}Connects")])
        for lane in spec["lanes"]:
            shape = new.find(f"{{*}}Shapes/{{*}}Shape[@NameU='lane_{lane['id']}']")
            self.assertIsNotNone(shape)
            loc = shape.find("{*}Cell[@N='LocPinX']")
            self.assertAlmostEqual(float(loc.get("V")), (spec["right"]-spec["left"])/2)
            self.assertIn("Width", loc.get("F"))
        before = out.read_bytes()
        with self.assertRaises(FileExistsError):
            write_swimlanes(self.base, spec, out)
        self.assertEqual(out.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
