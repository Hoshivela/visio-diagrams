"""Exercise readability and constraint preservation through the public generation API."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

CORE = Path(__file__).resolve().parents[2] / "visio-diagrams" / "scripts"
sys.path.insert(0, str(CORE))
from visio_core import GenerationConfig, generate
from test_execution import assert_page_fit_snapshots


def workflow(fork=False, count=9):
    keys = [f"record-{100 - n * 3}" for n in range(13 if fork else count)]
    nodes = [{"id": k, "text": f"办理第{i+1}项工作", "kind": "box", "fontSize": 12,
              "detail": "核实对应数据并记录结果\n交由下一岗位继续处理", "detailFontSize": 10}
             for i, k in enumerate(keys)]
    nodes[0].update(kind="terminator", text="提出申请")
    nodes[-1].update(kind="terminator", text="记录完毕")
    layout = {"mode": "intent"}
    pairs = list(zip(keys, keys[1:]))
    if fork:
        # Seven shared ranks, then two parallel three-step alternatives.
        nodes[6].update(kind="diamond", text="条件符合？")
        nodes[9].update(kind="terminator", text="复核完毕")
        pairs[9] = (keys[6], keys[10])
        layout.update(direction="right", order=[keys[:10], [keys[6], *keys[10:]]],
                      parallel=[[keys[i], keys[i + 3]] for i in (7, 8, 9)])
    for node in nodes:
        if node["kind"] != "box":
            del node["detail"], node["detailFontSize"]
    edges = [{"id": f"link-{i}", "from": a, "to": b, "role": "main"} for i, (a, b) in enumerate(pairs)]
    if fork:
        edges[6]["text"], edges[9]["text"] = "符合", "退回"
    return {"schema": "visio.diagram/1.0", "layout": layout, "page": {"title": "办理流程"},
            "nodes": nodes, "edges": edges}


class ReadabilityTests(unittest.TestCase):
    def draw(self, spec, config=None):
        with TemporaryDirectory() as temp:
            out = Path(temp) / "drawing.vsdx"
            report = generate(spec, out, config=config or GenerationConfig())
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            self.assertEqual(report["checks"]["vsdx"]["status"], "PASS")
            scene = json.loads(out.with_suffix(".planned.json").read_bytes())
        return scene, report

    def test_unrelated_names_and_original_topologies(self):
        for fork in (False, True):
            with self.subTest(fork=fork):
                spec = workflow(fork)
                spec["page"]["splitPolicy"] = "auto"
                spec["nodes"].reverse()
                scene, report = self.draw(spec)
                self.assertCountEqual([n["id"] for n in spec["nodes"]], [n["id"] for n in scene["nodes"]])
                def edges(diagram):
                    return [(e["id"], e["from"], e["to"], e.get("text")) for e in diagram["edges"]]
                self.assertCountEqual(edges(spec), edges(scene))
                self.assertEqual(report["checks"]["vsdx"]["gluedEndpoints"], 2 * len(spec["edges"]))
                self.assertEqual(report["routing"]["crossings"], 0)
                delivery = report["deliveryLayout"]
                fit = report["page_fit"]
                assert_page_fit_snapshots(self, scene["page_fit"], fit)
                self.assertEqual(fit["policy_source"], "default_a4")
                page = [scene["page"][k] for k in ("width", "height")]
                self.assertEqual(fit["page_size_in"], page)
                if fit["tier"] == "OVERSIZED_SCALED":
                    scale = min(1, *(s / p for s, p in zip(fit["safe_area_in"], page)))
                    self.assertLess(scale, 1)
                else:
                    self.assertIn(fit["tier"], ["A4_PORTRAIT", "A4_LANDSCAPE"])
                    for inches, mm in zip(sorted(page), (210, 297)):
                        self.assertAlmostEqual(inches * 25.4, mm)
                    scale = 1
                self.assertAlmostEqual(fit["a4_scale_ratio"], scale)
                runs = delivery["textRuns"]
                for run in runs:
                    self.assertAlmostEqual(run["effectivePt"], run["originalPt"] * scale)
                self.assertAlmostEqual(delivery["minimumEffectivePt"], min(r["originalPt"] * scale for r in runs))
                below = sum(r["effectivePt"] + 1e-8 < 8 for r in runs)
                self.assertEqual(delivery["belowTargetCount"], below)
                self.assertEqual(delivery["readabilityStatus"], "BELOW_TARGET" if below else "MEETS_TARGET")
                source_nodes = {n["id"]: n for n in spec["nodes"]}
                for node in scene["nodes"]:
                    source = source_nodes[node["id"]]
                    self.assertEqual(node["fontSize"], source["fontSize"])
                    if "detailFontSize" in source:
                        self.assertEqual(node["detailFontSize"], source["detailFontSize"])
                if fork:
                    by_id = {n["id"]: n for n in scene["nodes"]}
                    first = spec["edges"][0]
                    self.assertGreater(by_id[first["to"]]["x"], by_id[first["from"]]["x"])

    def test_short_explicit_directions_and_caller_target(self):
        for direction, axis in (("down", "y"), ("right", "x")):
            with self.subTest(direction=direction):
                spec = workflow(count=3)
                spec["layout"]["direction"] = direction
                scene, report = self.draw(spec, GenerationConfig(target_width_mm=180, target_height_mm=120,
                                                                min_font_pt=7))
                by_id = {n["id"]: n for n in scene["nodes"]}
                for e in spec["edges"]:
                    self.assertGreater(by_id[e["to"]][axis], by_id[e["from"]][axis])
                self.assertFalse(report["placement"].get("readingBands"))
                self.assertEqual(report["deliveryLayout"]["targetSource"], "caller")
                self.assertEqual(report["deliveryLayout"]["target"], {"widthMm": 180, "heightMm": 120,
                                                                    "minimumPt": 7})

    def test_fixed_page_native_size_and_requested_display_remain_independent(self):
        spec = workflow(count=7)
        spec["page"].update(width=70, height=30)
        spec["layout"]["direction"] = "right"
        for i, node in enumerate(spec["nodes"]):
            node["position"] = {"x": 2 + i*6, "y": 8}
            node["size"] = {"width": 3.4, "height": 2}
        scene, report = self.draw(spec)
        self.assertEqual((scene["page"]["width"], scene["page"]["height"]), (70, 30))
        by_id = {n["id"]: n for n in scene["nodes"]}
        for n in spec["nodes"]:
            actual = by_id[n["id"]]
            self.assertEqual((actual["x"], actual["y"], actual["w"], actual["h"]),
                             (n["position"]["x"], n["position"]["y"], n["size"]["width"], n["size"]["height"]))
        fit = report["page_fit"]
        self.assertEqual(fit["policy_source"], "explicit_target")
        self.assertIsNone(fit["tier"])
        self.assertIsNone(fit["a4_scale_ratio"])
        self.assertAlmostEqual(fit["output_scale_ratio"], 1.0)
        for row in report["deliveryLayout"]["textRuns"]:
            self.assertAlmostEqual(row["originalPt"], row["effectivePt"])
        # At an explicitly smaller display size, the same drawing really is below the floor.
        _, reduced = self.draw(spec, GenerationConfig(target_width_mm=180, min_font_pt=8))
        self.assertEqual(reduced["deliveryLayout"]["readabilityStatus"], "BELOW_TARGET")
        self.assertGreater(reduced["deliveryLayout"]["belowTargetCount"], 0)


if __name__ == "__main__":
    unittest.main()
