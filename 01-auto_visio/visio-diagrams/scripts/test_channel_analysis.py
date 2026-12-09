"""Read-only routing-space diagnostics. Distances are actual page inches."""
import copy
import hashlib
import json
import math
import tempfile
import unittest
from pathlib import Path

from visio_core.channel_analysis import (GAP, MARGIN, STROKE_WIDTH, analyze_channels,
                                         analyze_vsdx, rect_area, straight_capacity)
from visio_core.channel_vsdx import read_channel_scene
from visio_core.vsdx_writer import STENCIL


def node(key, x, y, w, h, kind="box"):
    return dict(id=key, x=x, y=y, w=w, h=h, kind=kind)


def edge(key, points, source="S", target="T"):
    return {"id": key, "from": source, "to": target, "routePoints": points}


def scene(edges, nodes=()):
    return {"page": {"width": 10., "height": 10.}, "nodes": list(nodes), "edges": edges}


def walls(width):
    return [node("north", 1., 1., 3., 1.), node("south", 1., 2.+width, 3., 1.)]


def reservation(name, bounds, refs, *, direction="horizontal", exclusive=False):
    return {"id": name, "bounds":dict(zip(("x","y","w","h"),bounds)), "segments": refs,
            "direction": direction, "exclusive": exclusive}


def manual_case():
    # Wall faces y=2.000 and y=2.180. Centers differ by .070 in.
    return scene([edge("A", [(1.,2.055),(4.,2.055)]),
                  edge("B", [(1.,2.125),(4.,2.125)], "U", "V")], walls(.180))


class TestRoutingSpace(unittest.TestCase):
    def test_manual_parallel_capacity_shortfall(self):
        report = analyze_channels(manual_case())
        c, = report["channels"]
        self.assertEqual(c["topology"], ["parallel"])
        self.assertEqual((c["length"],c["requiredTrackCount"],c["availableTrackCapacity"]), (3.,2,1))
        self.assertAlmostEqual(c["usableWidth"], .06188976377952756)
        self.assertAlmostEqual(c["requiredWidth"], 2*STROKE_WIDTH + 3*GAP)
        self.assertEqual(report["summary"]["capacityShortfalls"],1)
        self.assertEqual({i["type"] for i in report["issues"]},
                         {"BOUNDARY_MISMATCH","INSUFFICIENT_WIDTH","INSUFFICIENT_CAPACITY"})

    def test_capacity_formula_exact_and_invalid(self):
        standard = dict(stroke=.04, gap=.06, clearance=.03)
        self.assertEqual(straight_capacity(.3,3,**standard)["availableTrackCapacity"],3)
        self.assertEqual(straight_capacity(.299,3,**standard)["availableTrackCapacity"],2)
        self.assertAlmostEqual(straight_capacity(.3,3,**standard)["requiredWidth"],.3)
        self.assertEqual(straight_capacity(.01,1,**standard)["availableTrackCapacity"],0)
        for width, tracks in [(math.nan,1),(1.,-1),(1.,.5)]:
            with self.assertRaises(ValueError):
                straight_capacity(width,tracks)

    def test_single_straight_in_bounded_lane(self):
        report = analyze_channels(scene([edge("one", [(1.,2.2),(4.,2.2)])], walls(.5)))
        c, = report["channels"]
        self.assertEqual(c["provenance"],"route-derived")
        self.assertEqual(c["boundsBasis"],"flanking-rectangles")
        self.assertEqual((c["status"],c["requiredTrackCount"]),("OK",1))
        self.assertEqual(c["wallElements"],["north","south"])
        self.assertEqual(report["issues"], [])

    def test_narrow_vertical_slot(self):
        nodes = [node("left",0,1,1,3),node("right",1.05,1,1,3)]
        c, = analyze_channels(scene([edge("v",[(1.025,1),(1.025,4)])],nodes))["channels"]
        self.assertEqual(c["direction"],"vertical")
        self.assertAlmostEqual(c["width"],.05)
        self.assertEqual(c["availableTrackCapacity"],0)

    def test_shared_trunk_branch_and_merge(self):
        for sources, targets, role in [(("S","S"),("T","V"),"branch"), (("S","U"),("T","T"),"merge")]:
            runs = [edge("A",[(1,2.2),(4,2.2)],sources[0],targets[0]),
                    edge("B",[(2,2.2),(3,2.2)],sources[1],targets[1])]
            parts = analyze_channels(scene(runs,walls(.5)))["channels"]
            shared, = [c for c in parts if len(c["connectors"])==2]
            self.assertIn(role,shared["topology"])
            self.assertEqual(shared["requiredTrackCount"],1)
            self.assertEqual(shared["length"],1)

    def test_turn_and_unrelated_coincidence_have_unknown_capacity(self):
        runs = [edge("A",[(1,2.2),(4,2.2),(4,4)]), edge("B",[(1,2.2),(4,2.2)],"X","Y")]
        parts = analyze_channels(scene(runs,walls(.5)))["channels"]
        for tag in ("bend","coincident-trunk"):
            c = next(c for c in parts if tag in c["topology"])
            self.assertEqual(c["status"],"UNKNOWN")
            self.assertIsNone(c["availableTrackCapacity"])

    def test_counterflow_is_not_assumed_to_be_a_single_shared_track(self):
        runs = [edge("A",[(1,2.2),(4,2.2)]), edge("B",[(4,2.2),(1,2.2)],"S","Y")]
        report = analyze_channels(scene(runs,walls(.5)))
        channel, = report["channels"]
        self.assertIn("opposed-overlap", channel["topology"])
        self.assertEqual(channel["status"], "UNKNOWN")
        self.assertIsNone(channel["requiredTrackCount"])

    def test_element_intrusion_into_stroke_and_allocated_area(self):
        data = scene([edge("wire",[(1,2.2),(4,2.2)])],[node("block",2,2.1,.4,.4)])
        rect = reservation("allocated",(1,2,3,.5),[["wire",0]])
        report = analyze_channels(data,allocated_channels=[rect])
        ids = [i["objectIds"] for i in report["issues"] if i["type"]=="ELEMENT_INTRUSION"]
        self.assertIn(["wire:0","block"],ids)
        self.assertIn(["allocated","block"],ids)
        # Same bounding box but a diamond corner is clear.
        data["nodes"][0] = node("diamond",2,2.19,1,1,"diamond")
        data["edges"][0]["routePoints"] = [(1,2.2),(2.2,2.2)]
        self.assertFalse(any(i["type"]=="ELEMENT_INTRUSION" for i in analyze_channels(data)["issues"]))

    def test_exclusive_channel_conflict_requires_exclusivity(self):
        cross = scene([edge("A",[(1,1),(5,1)]),edge("B",[(3,0),(3,3)],"U","V")])
        h = reservation("h",(1,.5,4,1),[["A",0]],exclusive=True)
        v = reservation("v",(2.5,0,1,3),[["B",0]],direction="vertical",exclusive=True)
        report = analyze_channels(cross,allocated_channels=[h,v])
        found, = [i for i in report["issues"] if i["type"]=="EXCLUSIVE_CHANNEL_CONFLICT"]
        self.assertEqual(found["actual"],1)
        self.assertEqual(found["bounds"],{"x":2.5,"y":.5,"w":1.,"h":1.})
        v["exclusive"] = False
        self.assertNotIn("EXCLUSIVE_CHANNEL_CONFLICT",
                         [i["type"] for i in analyze_channels(cross,allocated_channels=[h,v])["issues"]])

    def test_illegal_vertex_contact_is_distinguished_from_a_through_crossing(self):
        case = scene([edge("h",[(1,2),(3,2)]),edge("v",[(3,1),(3,3)],"U","V")])
        report = analyze_channels(case)
        finding, = report["issues"]
        self.assertEqual(finding["type"], "UNRELATED_TRACK_CONTACT")
        self.assertEqual(finding["bounds"], dict(x=3.,y=2.,w=0.,h=0.))
        case["edges"][0]["routePoints"][1] = (4,2)
        self.assertEqual(analyze_channels(case)["issues"], [])

    def test_ambiguous_allocation_ids_are_rejected(self):
        case = manual_case()
        collision = reservation("candidate-1", (1.,2.,3.,.18), [["A",0]])
        with self.assertRaisesRegex(ValueError, "duplicate channel ID"):
            analyze_channels(case, allocated_channels=[collision])

    def test_length_boundary_and_nonconcurrent_assignments(self):
        case = scene([edge("a",[(1.0,1.0),(4.0,1.0)]),edge("b",[(5.,1.15),(6.,1.15)])])
        short = reservation("short",(1.5,.8,2.,.5),[["a",0]])
        full = reservation("both",(1.,.8,5.,.5),[["a",0],["b",0]])
        report = analyze_channels(case,allocated_channels=[short,full])
        self.assertIn("INSUFFICIENT_LENGTH",[i["type"] for i in report["issues"]])
        self.assertIn("BOUNDARY_MISMATCH",[i["type"] for i in report["issues"]])
        self.assertIsNone(next(c for c in report["channels"] if c["id"]=="both")["availableTrackCapacity"])

    def test_actual_terminal_length_not_artificial_slab_length(self):
        data = scene([edge("a",[(1,2.25),(4,2.25)])],walls(.5) + [node("far",1.01,8,.01,1)])
        self.assertNotIn("INSUFFICIENT_LENGTH",[i["type"] for i in analyze_channels(data)["issues"]])
        data["edges"] = [edge("short",[(1,2.25),(1.03,2.25)])]
        report = analyze_channels(data)
        i, = report["issues"]
        self.assertEqual(i["type"],"INSUFFICIENT_LENGTH")
        self.assertAlmostEqual(i["actual"],.03)

    def test_unallocated_open_and_partial_evidence(self):
        case = scene([edge("planned",[])],[node("S",0,1,1,1),node("T",4,1,1,1)])
        c, = analyze_channels(case)["channels"]
        self.assertEqual(c["provenance"],"potential")
        self.assertEqual(c["bounds"],dict(x=1,y=1,w=3,h=1))
        self.assertIsNone(c["availableTrackCapacity"])
        case["edges"] = [edge("known",[(1,1.5),(4,1.5)])]
        c, = analyze_channels(case)["channels"]
        self.assertEqual(c["boundsBasis"],"observed-stroke-envelope")
        self.assertIsNone(c["availableTrackCapacity"])
        case["edges"] = [edge("d",[(1,1),(3,2)])]
        c, = analyze_channels(case)["channels"]
        self.assertEqual(c["topology"],["nonorthogonal"])
        self.assertEqual(c["status"],"UNKNOWN")

    def test_unknown_for_obstructed_band(self):
        case = scene([edge("a",[(1,2.1),(4,2.1)])],walls(.5)+[node("arc",1,2.29,3,.1,"ellipse")])
        c, = analyze_channels(case)["channels"]
        self.assertEqual(c["interiorElements"],["arc"])
        self.assertIsNone(c["availableTrackCapacity"])

    def test_observed_parallel_spacing_without_known_capacity(self):
        runs = [edge("a",[(1.,2.0),(4.,2.0)]),edge("b",[(1.,2.03),(4.,2.03)],"J","K")]
        report = analyze_channels(scene(runs))
        c, = report["channels"]
        self.assertIn("parallel",c["topology"])
        self.assertIsNone(c["availableTrackCapacity"])
        self.assertEqual([i["type"] for i in report["issues"]],["TRACK_SPACING"])

    def test_rect_union_and_no_mutation(self):
        case = manual_case()
        allocations = [reservation("r",(1.,2.,3.,.18),[["A",0],["B",0]])]
        before = copy.deepcopy((case,allocations))
        result = analyze_channels(case,allocated_channels=allocations)
        self.assertEqual((case,allocations),before)
        self.assertEqual(analyze_channels(case,allocated_channels=allocations),result)
        self.assertAlmostEqual(rect_area([node("a",0,0,2,1),node("b",1,0,2,1)]),3)
        self.assertAlmostEqual(result["space"]["unionArea"],6.54)
        self.assertFalse(any("status" in item for item in case["nodes"]))

    def test_missing_final_package_does_not_imply_zero_defects(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"no-file.vsdx"
            for data in (None,b"this is not a VSDX package"):
                if data is not None:
                    path.write_bytes(data)
                report = analyze_vsdx(path)
                self.assertEqual(report["status"],"UNKNOWN")
                self.assertIsNone(report["summary"]["spaceConflicts"])
                self.assertTrue(report["source"]["limitations"])

    @unittest.skipUnless(Path(STENCIL).is_file(), "Requires the installed basic flowchart stencil")
    def test_geometry_read_from_real_writer_without_writing_back(self):
        from render_native import render

        path = Path(__file__).resolve().parents[1] / "assets" / "manual-route-example.json"
        case = json.loads(path.read_text(encoding="utf-8-sig"))
        with tempfile.TemporaryDirectory() as directory:
            final = Path(directory) / "actual.vsdx"
            render(case, final)
            before = final.read_bytes()
            plan = json.loads(final.with_suffix(".planned.json").read_bytes())
            recovered, source = read_channel_scene(final, plan)
            self.assertEqual(source["limitations"], [])
            self.assertEqual(source["sha256"], hashlib.sha256(before).hexdigest())
            self.assertEqual(len(recovered["edges"]), len(plan["edges"]))
            for recovered_edge, planned in zip(recovered["edges"], plan["edges"]):
                self.assertEqual(recovered_edge["id"], planned["id"])
                self.assertEqual(len(recovered_edge["routePoints"]), len(planned["routePoints"]))
                for a, b in zip(recovered_edge["routePoints"], planned["routePoints"]):
                    self.assertLess(math.dist(a, b), 2e-6)
            self.assertTrue(analyze_vsdx(final)["observedSegments"])
            self.assertEqual(final.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
