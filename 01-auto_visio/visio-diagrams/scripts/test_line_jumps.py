"""Classify connector relationships and verify one-sided native bridge geometry."""
import unittest

from visio_core.line_jumps import (arc_touches_arrow, arrow_triangles, bridge_rows,
                                   dash_visibility_problems, intersections, logical_vertices)
from visio_core.native_jumps import svg_reading
from visio_core.geometry import STROKE_WIDTH
from visio_core.line_jumps import JUMP_RADIUS


def edge(key, points):
    return {"id":key,"routePoints":points}


def scene(*edges):
    return {"page":{"width":3,"height":3},"nodes":[],"edges":list(edges)}


class NativeLineJumps(unittest.TestCase):
    def setUp(self):
        self.h = edge("h",[(0,1),(2,1)])
        self.v = edge("v",[(1,0),(1,2)])
        self.scene = scene(self.h,self.v)

    def test_classification(self):
        self.assertEqual(len(intersections(self.scene["edges"])),1)
        for other in ([(2,1),(2,2)],[(1,1),(3,1)],[(1,1),(1,2)],[(0,1),(0,0)]):
            self.assertEqual(intersections([self.h,edge("v",other)]),[])
        self.assertEqual(intersections([edge("self",[(0,0),(2,0),(2,1),(1,1),(1,-1)])]),[])

    def test_orthogonal_bridge_on_one_strand_and_safe_orientation(self):
        rows = bridge_rows(self.scene)
        self.assertEqual(set(rows),{(id(self.h),0)})
        start,end,bow = rows[id(self.h),0][0]
        raw = [("MoveTo",(0,1),None),("LineTo",start,None),("ArcTo",end,bow),("LineTo",(2,1),None)]
        self.assertEqual(logical_vertices(raw),[(0,1),(2,1)])
        self.scene["nodes"] = [{"x":.98,"y":.95,"w":.04,"h":.035}]
        self.assertGreater(bridge_rows(self.scene)[id(self.h),0][0][2],0)
        raw[2] = ("ArcTo",end,0.)
        with self.assertRaises(ValueError): logical_vertices(raw)

    def test_near_horizontal_bend_uses_vertical_bridge(self):
        data=scene(edge("h",[(.99,1),(2,1)]),self.v)
        self.assertEqual(set(bridge_rows(data)),{(id(self.v),0)})

    def test_bridge_avoids_its_own_terminal_arrow_with_a_visible_arc(self):
        horizontal=edge("horizontal",[(.2,1),(2.12,1)])
        vertical=edge("vertical",[(2,.2),(2,2.8)])
        data=scene(horizontal,vertical);before=list(horizontal['routePoints'])
        arrows=arrow_triangles(data['edges'])
        self.assertTrue(arc_touches_arrow((2,1),JUMP_RADIUS,0,-1,arrows))
        rows=bridge_rows(data);start,end,bow=rows[id(horizontal),0][0]
        self.assertGreaterEqual(abs(bow),2*STROKE_WIDTH)
        self.assertLess(abs(bow),JUMP_RADIUS)
        self.assertFalse(arc_touches_arrow((2,1),abs(bow),0,-1 if bow<0 else 1,arrows))
        self.assertEqual(horizontal['routePoints'],before)

    def test_adjacent_crossings_share_available_space_without_losing_a_bridge(self):
        data = scene(edge("h1",[(.2,1),(2.8,1)]), edge("h2",[(.2,1.075),(2.8,1.075)]),
                     edge("v1",[(1,.2),(1,2.8)]), edge("v2",[(1.075,.2),(1.075,2.8)]))
        rows = bridge_rows(data)
        self.assertEqual(len(intersections(data["edges"])), 4)
        self.assertEqual(sum(map(len, rows.values())), 4)
        for connector in data["edges"]:
            points = connector["routePoints"]
            raw = [("MoveTo", points[0], None)]
            for index, (start, end) in enumerate(zip(points, points[1:])):
                for first, last, bow in sorted(rows.get((id(connector), index), ()),
                                               key=lambda row: sum((a-b)**2 for a,b in zip(start,row[0]))):
                    self.assertGreaterEqual(abs(bow), 2 * STROKE_WIDTH)
                    self.assertLessEqual(abs(bow), JUMP_RADIUS)
                    raw.extend((("LineTo",first,None),("ArcTo",last,bow)))
                raw.append(("LineTo",end,None))
            self.assertEqual(logical_vertices(raw), points)

    def test_smaller_bridge_cannot_bypass_an_obstacle_or_visibility_floor(self):
        self.scene["nodes"] = [{"x":.9,"y":.9,"w":.2,"h":.2}]
        self.assertEqual(dict(bridge_rows(self.scene)), {})
        close = scene(edge("h1",[(.2,1),(2.8,1)]), edge("h2",[(.2,1.02),(2.8,1.02)]),
                      edge("v1",[(1,.2),(1,2.8)]), edge("v2",[(1.02,.2),(1.02,2.8)]))
        self.assertEqual(dict(bridge_rows(close)), {})

    def test_mixed_styles_keep_the_solid_strand_under_a_dashed_bridge(self):
        self.v["dashed"]=True
        self.assertEqual(set(bridge_rows(self.scene)),{(id(self.v),0)})

    def test_dash_preflight_checks_the_same_understrand_and_uses_rounding_margin(self):
        self.assertEqual(dash_visibility_problems(self.scene),[])
        self.h["dashed"]=self.v["dashed"]=True
        for start in (.91,.9996):
            self.v["routePoints"][0]=(1,start)
            issue,=dash_visibility_problems(self.scene)
            self.assertEqual((issue["under"],issue["reason"]),("v","UNDER_STRAND_DASH_GAP_AT_CROSSING"))
        self.v["routePoints"][0]=(1,.975)
        self.assertEqual(dash_visibility_problems(self.scene),[])

    def test_dash_preflight_rejects_unpainted_or_missing_arch(self):
        # Keep the dashed bridge close to a bend and far from its terminal
        # arrow, so this still isolates the unpainted-arc condition.
        short = edge("h",[(.953,.08),(.953,1),(2.5,1)])
        short["dashed"] = True
        data = scene(short,self.v)
        issue,=dash_visibility_problems(data)
        self.assertEqual(issue["reason"],"INSUFFICIENT_VISIBLE_ARC")
        data["nodes"]=[{"x":.9,"y":.9,"w":.2,"h":.2}]
        self.assertEqual(dash_visibility_problems(data)[0]["reason"],"MISSING_BRIDGE")

    @staticmethod
    def drawing(h, v="M72 0 L72 144", extra_style=""):
        return (f'<svg xmlns="http://www.w3.org/2000/svg"><style>.s{{stroke:#111;stroke-width:.75;{extra_style}}}</style>'
                f'<g><title>edge_1</title><path class="s" d="{h}"/></g>'
                f'<g><title>edge_2</title><path class="s" d="{v}"/></g></svg>').encode()

    def test_no_missing_or_duplicate_bridges_can_pass(self):
        h="M0 72 L69.5 72 A2.5 2.5 0 0 1 74.5 72 L144 72"
        proof=svg_reading(self.drawing(h),self.scene)
        first,=proof["crossings"]
        self.assertEqual((first["status"],first["bridge"],first["under"],proof["extras"]),("PASS","h","v",[]))
        self.assertEqual(svg_reading(self.drawing("M0 72 L144 72"),self.scene)["crossings"][0]["status"],"FAIL")
        v="M72 0 L72 69.5 A2.5 2.5 0 0 1 72 74.5 L72 144"
        self.assertEqual(svg_reading(self.drawing(h,v),self.scene)["crossings"][0]["status"],"FAIL")
        self.assertEqual(svg_reading(self.drawing(h,"M72 0 L72 65"),self.scene)["crossings"][0]["status"],"FAIL")
        wrong=svg_reading(self.drawing(h.replace("69.5","49.5").replace("74.5","54.5")),self.scene)
        self.assertEqual(wrong["crossings"][0]["status"],"FAIL")
        self.assertEqual(len(wrong["extras"]),1)

    def test_rendered_dash_pattern_must_ink_the_bridge(self):
        h="M0 72 L69.5 72 A2.5 2.5 0 0 1 74.5 72 L144 72"
        event=svg_reading(self.drawing(h,extra_style="stroke-dasharray:5.25,3.75"),self.scene)["crossings"][0]
        self.assertEqual(event["status"],"PASS")
        self.assertLess(event["paintedArcFraction"],1)
        invisible=svg_reading(self.drawing(h,extra_style="stroke-dasharray:1,144"),self.scene)["crossings"][0]
        self.assertEqual(invisible.get("reason"),"INSUFFICIENT_VISIBLE_ARC")

    def test_two_dashed_strands_require_ink_on_bridge_and_under_at_crossing(self):
        h="M0 72 L69.5 72 A2.5 2.5 0 0 1 74.5 72 L144 72"
        def crossing(gap):
            style=f"stroke-dasharray:5.25,{gap}"
            return svg_reading(self.drawing(h,extra_style=style),self.scene)["crossings"][0]
        visible=crossing(3.75)
        self.assertTrue(visible["underInkAtCenter"])
        self.assertEqual(visible["status"],"PASS")
        missing=crossing(4)
        self.assertTrue(missing["straightUnder"])
        self.assertFalse(missing["underInkAtCenter"])
        self.assertGreater(missing["maxPaintedBowIn"],.75/72)
        self.assertEqual((missing["status"],missing["reason"]),("FAIL","UNDER_STRAND_DASH_GAP_AT_CROSSING"))
