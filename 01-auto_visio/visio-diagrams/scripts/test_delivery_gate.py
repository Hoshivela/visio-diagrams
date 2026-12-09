"""Frozen delivery rules, checked against final VSDX bytes and controlled defects."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from visio_core import generate
from visio_core.delivery_gate import (NS, RULES, _Checks, _attest_native, _geometry,
                                     _matches_text, evaluate_delivery)
from visio_core.vsdx_writer import STENCIL, write_vsdx


def change_page(source, output, edit):
    with ZipFile(source) as original, ZipFile(output, "w", ZIP_DEFLATED) as modified:
        for name in original.namelist():
            data = original.read(name)
            if name == "visio/pages/page1.xml":
                page = ET.fromstring(data)
                edit(page)
                data = ET.tostring(page, encoding="utf-8")
            modified.writestr(name, data)


@unittest.skipUnless(Path(STENCIL).is_file(), "Needs the existing native stencil and production font.")
class FinalFileGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.path = Path(cls.folder.name) / "baseline.vsdx"
        cls.source = {
            "schema": "visio.diagram/1.0", "layout": {"mode": "positioned"},
            "page": {"width": 9, "height": 8},
            "nodes": [{"id": key, "kind":"box", "text": text,
                       "position":{"x": x, "y": y}, "size":{"width": 1.5, "height": .8}}
                      for key, text, x, y in (("a", "Intake", 1., 2.), ("b", "Review", 5., 2.),
                                             ("c", "Record", 3., 5.))],
            "edges": [{"id": "ab", "from": "a", "to": "b", "fromPort": "right", "toPort": "left"}]
        }
        result = generate(cls.source, cls.path)
        if result.get("status") != "GENERATED":
            raise AssertionError(result.get("diagnostics"))
        cls.scene = json.loads(cls.path.with_suffix(".planned.json").read_bytes())

    def gate(self, path=None, source=None, scene=None, **kwargs):
        return evaluate_delivery(path or self.path, source or self.source, scene or self.scene, **kwargs)

    def issue(self, result, code, group):
        self.assertIn(code, [row["code"] for row in result["defects"]])
        self.assertEqual(result["groups"][group]["status"], "FAIL")
        self.assertFalse(result["deliverable"])

    def mutate(self, code, change):
        output = Path(self.folder.name) / (code + ".vsdx")
        change_page(self.path, output, change)
        return output

    def from_scene(self, suffix, scene):
        path = Path(self.folder.name) / (suffix + ".vsdx")
        write_vsdx(scene, path, style_profile="B1_NATIVE_STABLE_V2")
        return path

    def test_no_desktop_is_unknown_and_inputs_cannot_change_baseline(self):
        first = self.gate()
        self.assertEqual([g["status"] for g in first["groups"].values()],
                         ["PASS", "PASS", "PASS", "PASS", "UNKNOWN"])
        self.assertEqual(first["decision"], "VERIFY")
        self.assertEqual(first["metrics"]["textClippingCount"], 0)
        self.assertEqual(first["sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(len(RULES), len(dict(RULES)))
        attack = dict(self.source, deliveryGate={"G5": "PASS"})
        self.assertFalse(self.gate(source=attack)["deliverable"])
        self.assertEqual(self.gate(native=lambda p: {"status": "PASS"})["status"], "UNKNOWN")

    def test_corruption_and_changed_final_bytes_block(self):
        damaged = Path(self.folder.name) / "damaged.vsdx"
        damaged.write_bytes(self.path.read_bytes()[:91])
        self.issue(self.gate(damaged), "VSDX_INVALID", "G5")
        changed = Path(self.folder.name) / "changed-while-checking.vsdx"
        changed.write_bytes(self.path.read_bytes())

        def replace_file(path):
            path.write_bytes(b"changed")
            return {}

        self.issue(self.gate(changed, native=replace_file), "FINAL_BYTES_CHANGED", "G5")

    def test_lost_text_and_same_size_duplicate_fail(self):
        def remove_text(page):
            shape = page.find("v:Shapes/v:Shape[@NameU='node_a']/v:Text", NS)
            shape.clear()
            shape.text = "Intak\n"
        self.issue(self.gate(self.mutate("text", remove_text)), "MISSING_OR_CHANGED_TEXT", "G1")

        def duplicate(page):
            second = page.find("v:Shapes/v:Shape[@NameU='node_b']", NS)
            second.set("NameU", "node_a")
        self.issue(self.gate(self.mutate("duplicate", duplicate)), "DUPLICATE_SHAPE", "G1")

    def test_wrong_endpoint_and_missing_connection_fail(self):
        def rewire(page):
            node = page.find("v:Shapes/v:Shape[@NameU='node_c']", NS)
            link = page.find("v:Connects/v:Connect[@FromCell='EndX']", NS)
            link.set("ToSheet", node.get("ID"))
        result = self.gate(self.mutate("rewired", rewire))
        self.issue(result, "CONNECTION_ENDPOINT", "G1")
        self.issue(result, "GLUE_ENDPOINT", "G4")
        changed = copy.deepcopy(self.source)
        changed["edges"].append({"id":"extra","from":"c","to":"a"})
        self.issue(self.gate(source=changed), "EDGE_SET", "G1")

    def test_authored_newlines_cannot_disappear_and_soft_breaks_preserve_words(self):
        self.assertTrue(_matches_text("review now\nrecord", "review \nnow\nrecord"))
        self.assertFalse(_matches_text("review now\nrecord", "review nowrecord"))
        self.assertFalse(_matches_text("review now", "reviewnow"))
        self.assertFalse(_matches_text("a\n\nb", "a\nb"))

    def test_effective_font_height_floor_and_contrast(self):
        result = self.gate(target_height_mm=8*25.4/2, minimum_pt=2)
        self.issue(result, "BELOW_FONT_FLOOR", "G3")
        self.assertAlmostEqual(result["metrics"]["minimumEffectivePt"], 5.5)
        def hide_text(page):
            color = page.find("v:Shapes/v:Shape[@NameU='node_a']/v:Section[@N='Character']/v:Row/v:Cell[@N='Color']", NS)
            color.set("V", "#FFFFFF")
        self.issue(self.gate(self.mutate("contrast", hide_text)), "LOW_TEXT_CONTRAST", "G3")

    def test_immutable_display_floor_and_hidden_text(self):
        scene=copy.deepcopy(self.scene)
        scene["page_fit"]["target_font_pt"]=12.
        raised=self.gate(scene=scene,minimum_pt=2,target_height_mm=1000,target_width_mm=1000)
        self.assertAlmostEqual(raised["metrics"]["outputScale"],1.)
        self.issue(raised,"BELOW_FONT_FLOOR","G3")
        explicit=copy.deepcopy(scene)
        explicit["page_fit"]["display_target_mm"]=[None,16*25.4]
        self.assertAlmostEqual(self.gate(scene=explicit)["metrics"]["outputScale"],2.)
        strict=self.gate(scene=scene,minimum_pt=2)
        self.issue(strict,"BELOW_FONT_FLOOR","G3")
        scene["page_fit"]["target_font_pt"]=8.
        scene["page_fit"]["display_target_mm"]=[None,8*25.4/2]
        wider=self.gate(scene=scene,target_height_mm=8*25.4)
        self.assertAlmostEqual(wider["metrics"]["minimumEffectivePt"],5.5)
        self.issue(wider,"BELOW_FONT_FLOOR","G3")
        def invisible(page):
            shape=page.find("v:Shapes/v:Shape[@NameU='node_a']",NS)
            ET.SubElement(shape,"{"+NS["v"]+"}Cell",N="HideText",V="1")
        self.issue(self.gate(self.mutate("invisible",invisible)),"HIDDEN_TEXT","G3")
        def black_backdrop(page):
            shape=page.find("v:Shapes/v:Shape[@NameU='node_a']",NS)
            ET.SubElement(shape,"{"+NS["v"]+"}Cell",N="TextBkgnd",V="1")
        self.issue(self.gate(self.mutate("blackbg",black_backdrop)),"LOW_TEXT_CONTRAST","G3")

    def test_color_mode_and_locked_edge_style(self):
        source=copy.deepcopy(self.source)
        source["nodes"][0]["fill"]="#AACCEE"
        self.issue(self.gate(source=source),"REQUIRED_FILL","G5")
        self.assertEqual(self.gate(source=source,color_fill="off")["groups"]["G5"]["checks"][0]["status"],"PASS")
        source=copy.deepcopy(self.source)
        source["edges"][0]["dashed"]=True
        self.issue(self.gate(source=source),"REQUIRED_EDGE_PROPERTY","G5")

    def test_canvas_and_requested_page_set(self):
        source=copy.deepcopy(self.source)
        source["page"]["width"]=200.
        self.issue(self.gate(source=source),"FIXED_CANVAS_DIMENSION","G2")
        source=copy.deepcopy(self.source)
        source["page"]["splitCount"]=2
        self.issue(self.gate(source=source),"REQUIRED_PAGE_SET_INCOMPLETE","G1")

    def test_legacy_writer_profile_requires_matching_source_and_cannot_grant_acceptance(self):
        scene = copy.deepcopy(self.scene)
        legacy = {"page": self.source["page"].copy(),
                  "nodes": [{k: node[k] for k in ("id", "kind", "x", "y", "w", "h", "text")}
                            for node in scene["nodes"]],
                  "edges": copy.deepcopy(self.source["edges"])}
        scene["page_fit"]["reopened_print_cells"] = {"PrintPageOrientation": 1.}
        report = self.gate(source=legacy, scene=scene, legacy_com=True)
        self.assertEqual(report["status"], "UNKNOWN", report["defects"])
        self.assertIn("COM_INHERITED_CELL", [d["code"] for d in report["defects"]])
        self.assertIn("COM_EDIT_REOPEN_UNVERIFIED", [d["code"] for d in report["defects"]])
        wrong = copy.deepcopy(legacy)
        wrong["edges"][0]["to"] = "c"
        self.issue(self.gate(source=wrong, scene=scene, legacy_com=True), "CONNECTION_ENDPOINT", "G1")
        # An authored modern request cannot switch its writer validation profile.
        modern = self.gate(legacy_com=True)
        self.assertNotIn("COM_EDIT_REOPEN_UNVERIFIED", [d["code"] for d in modern["defects"]])

    def test_real_smaller_text_frame_reports_overflow(self):
        scene = copy.deepcopy(self.scene)
        node = scene["nodes"][0]
        node["_textFrame"].update(h=.04, y=node["y"] + (node["h"]-.04)/2)
        result = self.gate(self.from_scene("clip", scene), scene=scene)
        self.issue(result, "TEXT_FRAME_OVERFLOW", "G3")
        self.assertEqual(result["metrics"]["textClippingCount"], 1)

    def test_prescribed_overlap_is_a_fixed_coordinate_conflict(self):
        scene = copy.deepcopy(self.scene)
        source = copy.deepcopy(self.source)
        # Overlap with a third unconnected node, away from the output port.
        scene["nodes"][2].update(x=1., y=2.)
        scene["nodes"][2]["_textFrame"].update(x=1., y=2.)
        source["nodes"][2]["position"].update(x=1., y=2.)
        result = self.gate(self.from_scene("overlap",scene), source=source, scene=scene)
        self.issue(result,"FIXED_POSITIONS_CONFLICT_WITH_NONOVERLAP","G2")
        self.assertEqual(result["metrics"]["nodeOverlapCount"],1)

    def test_route_through_obstacle_and_severe_detour(self):
        scene = copy.deepcopy(self.scene)
        source = copy.deepcopy(self.source)
        scene["nodes"][2].update(x=3.,y=2.)
        scene["nodes"][2]["_textFrame"].update(x=3.,y=2.)
        source["nodes"][2]["position"].update(x=3.,y=2.)
        self.issue(self.gate(self.from_scene("through",scene),source=source,scene=scene),
                   "ROUTE_NODE_CROSSING","G2")
        scene = copy.deepcopy(self.scene)
        a,b = scene["edges"][0]["routePoints"][0],scene["edges"][0]["routePoints"][-1]
        scene["edges"][0]["routePoints"]=[a,[a[0]+.3,a[1]],[a[0]+.3,7.],
                                          [b[0]-.3,7.],[b[0]-.3,b[1]],b]
        source["edges"][0].pop("fromPort")
        source["edges"][0].pop("toPort")
        result=self.gate(self.from_scene("detour",scene),source=source,scene=scene)
        self.assertEqual(result["groups"]["G4"]["status"],"PASS")
        self.assertEqual(result["metrics"]["severeDetourCount"],1)
        self.assertEqual([d["code"] for d in result["advisories"]],["SEVERE_DETOUR"])
        # Restoring both explicitly constrained ports preserves the previous project's exception.
        result=self.gate(self.from_scene("constrained",scene),scene=scene)
        self.assertEqual(result["metrics"]["severeDetourCount"],0)
        self.assertEqual(result["advisories"][0]["severity"],"Minor")

    def test_no_trial_no_gap_requirement_and_legal_container(self):
        original=copy.deepcopy(self.source)
        scene=copy.deepcopy(self.scene)
        original["localLayout"]={"adjust":{"order":["a","b"],"minGap":5.}}
        c=_Checks()
        _geometry(c,original,scene,{"canvasIn":[9,8]},False)
        self.assertNotIn("NODE_SAFETY_GAP",[d["code"] for d in c.defects])
        scene["_localLayout"]={"moves":[{"affected":["b"]}]}
        c=_Checks()
        _geometry(c,original,scene,{"canvasIn":[9,8]},False)
        self.assertIn("NODE_SAFETY_GAP",[d["code"] for d in c.defects])
        original.pop("localLayout")
        scene["nodes"][0]["parent"]="owner"
        parent={"id":"owner","kind":"container","x":.5,"y":1.,"w":2.5,"h":2.2,"headerHeight":.3}
        scene["nodes"].append(parent)
        original["nodes"].append(parent.copy())
        c=_Checks()
        _geometry(c,original,scene,{"canvasIn":[9,8]},False)
        self.assertEqual(c.rows["G2.1"]["status"],"PASS",c.defects)

    def test_crossings_require_matching_single_native_bridge_even_on_fixed_routes(self):
        scene = {"nodes": [], "edges": [], "page": {"width": 10., "height": 10.},
                 "page_fit": {"output_scale_ratio": 1.}, "groups": []}
        for key,x,y in (("left",1.,4.),("right",7.,4.),("top",4.,1.),("bottom",4.,7.)):
            scene["nodes"].append({"id":key,"kind":"box","x":x,"y":y,"w":1.,"h":1.})
        for eid,src,dst,start,end,route in (
                ("h","left","right","right","left",[[2.,4.5],[7.,4.5]]),
                ("v","top","bottom","bottom","top",[[4.5,2.],[4.5,7.]])):
            scene["edges"].append({"id":eid,"from":src,"to":dst,"fromPort":start,"toPort":end,"routePoints":route})
        original = copy.deepcopy(scene)
        for edge in original["edges"]:
            edge["route"] = edge.pop("routePoints")
        metrics = {"canvasIn":[10,10]}
        checks = _Checks()
        _geometry(checks,original,scene,metrics,False)
        self.assertEqual(metrics["crossingCount"],1)
        self.assertEqual(checks.rows["G4.2"]["status"],"UNKNOWN",checks.defects)
        original["edges"][0].pop("route")
        checks = _Checks()
        _geometry(checks,original,scene,metrics,False)
        self.assertEqual(checks.rows["G4.2"]["status"],"UNKNOWN")
        event = dict(edges=["v","h"],pointIn=[4.5,4.5],bridge="h",under="v",status="PASS",
                     straightUnder=True,radiusIn=.035,underInkAtCenter=True,arrowContact=False,maxPaintedBowIn=.032)
        for events, status in (([event],"PASS"), ([dict(event,status="FAIL")],"FAIL"),
                ([dict(event,bridge="v")],"UNKNOWN"), ([dict(event,pointIn=[2.,2.])],"FAIL"),
                ([dict(event,underInkAtCenter=False)],"FAIL"), ([dict(event,arrowContact=True)],"FAIL"),
                ([{k:v for k,v in event.items() if k!="maxPaintedBowIn"}],"UNKNOWN"), ([event,event],"FAIL")):
            with self.subTest(events=events):
                checks = _Checks()
                observation = {"lineJumps":{"method":"VISIO_SVG","svgSha256":"0"*64, "crossings":events}}
                _geometry(checks,original,scene,metrics,False,{"opened":observation,"reopened":observation})
                self.assertEqual(checks.rows["G4.2"]["status"],status,checks.defects)
                self.assertEqual(metrics["lineJumpCount"],int(status=="PASS"))
        def reading(crossings, **kwargs):
            return {"lineJumps":{"method":"VISIO_SVG","svgSha256":"0"*64,"crossings":crossings,**kwargs}}
        for reopened, code in ((reading([dict(event,bridge="v",under="h")]),"JUMP_SIDE_CHANGED_ON_REOPEN"),
                               (reading([event],extras=["orphan"]),"UNMATCHED_NATIVE_JUMP"),
                               (reading([],error="Visio export unavailable"),"NATIVE_JUMP_REVIEW_UNAVAILABLE")):
            checks = _Checks()
            _geometry(checks,original,scene,metrics,False,{"opened":reading([event]),"reopened":reopened})
            self.assertIn(code,[d["code"] for d in checks.defects])

    def test_extra_glue_into_connector_blocks_delivery(self):
        def add_join(page):
            shapes = page.find("v:Shapes",NS)
            line = shapes.find("v:Shape[@NameU='edge_1']",NS)
            node = shapes.find("v:Shape[@NameU='node_c']",NS)
            ET.SubElement(page.find("v:Connects",NS), "{"+NS["v"]+"}Connect", FromSheet=node.get("ID"),
                          FromCell="PinX",ToSheet=line.get("ID"),ToCell="PinX")
        result = self.gate(self.mutate("wrong-junction",add_join))
        self.issue(result,"UNREQUESTED_GLUE","G4")
        self.assertEqual(result["metrics"]["unexpectedGlueCount"],1)

    def test_parallel_overlap_uses_actual_width_and_keeps_explicit_routes_hard(self):
        from visio_core.delivery_gate import _track_quality
        for gap,code in ((0.,"COLLINEAR_OVERLAP"),(.07,"PARALLEL_TRACK_CLEARANCE"),(.09,None)):
            edges = [{"id":key,"from":a,"to":b,"routePoints":[[1.,y],[6.,y]],"route":[[1.,y],[6.,y]]}
                     for key,a,b,y in (("a","n1","n2",2.),("b","n3","n4",2.+gap))]
            checks, metrics = _Checks(), {}
            _track_quality(checks,{},{"edges":edges},metrics,None,{"a":.02,"b":.03})
            self.assertEqual([d["code"] for d in checks.defects], [code] if code else [])
        fold = {"id":"f","from":"a","to":"b","routePoints":[[0.,2.],[3.,2.],[2.,2.]]}
        checks = _Checks()
        _track_quality(checks,{},{"edges":[fold]}, {},None,{})
        self.assertEqual(checks.defects[0]["code"],"SELF_OVERLAP_OR_CROSSING")

    def test_stale_native_and_edited_attestation_are_unknown(self):
        receipt=_attest_native({"status":"PASS","sourceSha256":"0"*64})
        result=self.gate(native=lambda p:receipt)
        self.assertIn("STALE_NATIVE",[d["code"] for d in result["defects"]])
        receipt["sourceSha256"]=hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertIn("UNTRUSTED_NATIVE",[d["code"] for d in self.gate(native=lambda p:receipt)["defects"]])

if __name__=="__main__":
    unittest.main()

