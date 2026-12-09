"""Regression controls for page-aware channels, budget polls, and label feedback."""

from collections import Counter
from dataclasses import replace
import heapq
import unittest
from unittest.mock import patch

from visio_core.edge_labels import Placement, place_labels
from visio_core.errors import GenerationError
from visio_core.geometry import (ARROW_LENGTH, MIN_PARALLEL_GAP, MIN_TARGET_LENGTH, MM_PER_INCH, STROKE_WIDTH,
                                 TARGET_PADDING, effective_route, parallel_clearance, proper_crossing)
from visio_core.page_fit import a4_options, content_bounds, make_policy
from visio_core.plan_routes import on_track, overlap
from visio_core import routing
from visio_core.routing import (ChannelTracks, Channels, _SeparatedChannels, _replan_track, make_port, minimum_turns, resolve_track_conflicts, route_auto,
                                separate_touching_tracks, track_pitch)
from visio_core.scene import check_track_contacts, scene_checks, visual_spacing
from visio_core.service import GenerationConfig


def shape(key, x, y, w, h, kind="box"):
    return dict(id=key, x=x, y=y, w=w, h=h, kind=kind, fixed=True)


def diagram():
    return {
        "page": {"width": 5., "height": 7.},
        "nodes": [shape("a", .75, 2., 1.2, .6), shape("b", .75, 4., 1.2, .6)],
        "edges": [dict(id="ab", **{"from": "a", "to": "b"}, fromPort="left", toPort="left")],
    }


class RouteSpaceTests(unittest.TestCase):
    def parallel_scene(self, *, horizontal=False, locked=False, width=5.):
        nodes, edges = [], []
        # Nested U-shaped routes. Moving the middle run to the right also
        # requires moving the outer run to maintain its visible clearance.
        for i, (x, top, bottom) in enumerate(((3.,2.,5.),(3.004,1.5,5.5),(3.09,1.,6.))):
            points = [[1.,top],[x,top],[x,bottom],[1.,bottom]]
            for name,y in (("s",top),("t",bottom)):
                n = shape(name+str(i),.2,y-.1,.8,.2)
                if horizontal:
                    n.update(x=n["y"], y=n["x"], w=n["h"], h=n["w"])
                nodes.append(n)
            side = "bottom" if horizontal else "right"
            edge = {"id":str(i),"from":"s"+str(i),"to":"t"+str(i),"fromPort":side,"toPort":side,
                    "routePoints":[p[::-1] if horizontal else p for p in points]}
            if locked or i == 0:
                edge["fixedRoute"] = edge["routePoints"]
            edges.append(edge)
        return {"nodes":nodes,"edges":edges,"page":{"width":7. if horizontal else width,
                                                   "height":width if horizontal else 7.}}

    def test_parallel_bundle_keeps_glue_and_clearance_on_both_axes(self):
        for horizontal in (False,True):
            with self.subTest(horizontal=horizontal):
                scene = self.parallel_scene(horizontal=horizontal)
                edges = scene["edges"]
                nodes = {n["id"]: n for n in scene["nodes"]}
                ends = [(e["routePoints"][0][:],e["routePoints"][-1][:]) for e in edges]
                repair, = separate_touching_tracks(scene,scene["nodes"],nodes,lambda:None)
                self.assertEqual(repair["status"],"MOVED")
                self.assertEqual([m["edge"] for m in repair["shifts"]],["1","2"])
                centres = [e["routePoints"][1][int(horizontal)] for e in edges]
                for a,b in zip(centres,centres[1:]):
                    self.assertAlmostEqual(b-a,MIN_PARALLEL_GAP)
                self.assertEqual(ends,[(e["routePoints"][0],e["routePoints"][-1]) for e in edges])

    def test_occupied_or_locked_corridor_reports_conflict_without_partial_shift(self):
        for scene in (self.parallel_scene(locked=True), self.parallel_scene(width=3.10)):
            paths = [[p[:] for p in e["routePoints"]] for e in scene["edges"]]
            repair, = separate_touching_tracks(scene,scene["nodes"],{n["id"]:n for n in scene["nodes"]},lambda:None)
            self.assertEqual(repair["status"],"NO_SAFE_LOCAL_SHIFT")
            self.assertEqual(paths,[e["routePoints"] for e in scene["edges"]])

    def test_actual_width_and_explicit_group_spacing(self):
        self.assertAlmostEqual(track_pitch({"lineWidthIn":.02},{"lineWidthIn":.03}), .025 + 1.5/25.4)
        self.assertEqual(track_pitch({"routeGroup":"bus"},{"routeGroup":"bus"}, .16), .16)

    def test_incremental_track_reservation_keeps_clearance_but_allows_crossing(self):
        neighbor = {"id":"existing", "from":"a", "to":"b", "routePoints":[[3.,1.],[3.,5.]]}
        candidate = {"id":"new", "from":"c", "to":"d"}
        scene = {"page":{"width":8.,"height":7.},"edges":[neighbor,candidate]}
        channels = _SeparatedChannels(scene, [], candidate, lambda:None)
        self.assertFalse(channels.clear((3.04,2.),(3.04,4.)))
        self.assertTrue(channels.clear((3.08,2.),(3.08,4.)))
        self.assertTrue(channels.clear((2.,3.),(4.,3.)))

    def test_positive_overlaps_and_opposed_trunks_receive_separate_tracks(self):
        for opposed in (False, True):
            for horizontal in (False, True):
                with self.subTest(opposed=opposed, horizontal=horizontal):
                    scene = self.parallel_scene(horizontal=horizontal)
                    for edge in scene["edges"]:
                        for point in edge["routePoints"][1:-1]:
                            point[int(horizontal)] = 3.
                    moving = scene["edges"][1]
                    if opposed:
                        moving["from"],moving["to"] = moving["to"],moving["from"]
                        moving["routePoints"].reverse()
                    ends = [(e["from"],e["to"],list(e["routePoints"][0]),list(e["routePoints"][-1]))
                            for e in scene["edges"]]
                    repairs = separate_touching_tracks(scene,scene["nodes"],{n["id"]:n for n in scene["nodes"]},lambda:None)
                    self.assertEqual([r["status"] for r in repairs], ["MOVED"])
                    actual = [e["routePoints"][1][int(horizontal)] for e in scene["edges"]]
                    self.assertTrue(all(b-a+1e-8>=MIN_PARALLEL_GAP for a,b in zip(actual,actual[1:])))
                    self.assertEqual(ends, [(e["from"],e["to"],e["routePoints"][0],e["routePoints"][-1])
                                            for e in scene["edges"]])

    def test_measured_capacity_and_alternative_local_route(self):
        scene = self.parallel_scene()
        # Rectangular faces bound .17 in in the middle of all three runs.
        blockers = scene["nodes"] + [shape("left",2.8,3.,.15,.5),shape("right",3.12,3.,.3,.5)]
        nodes = {n["id"]:n for n in scene["nodes"]}
        repairs,candidates = resolve_track_conflicts(scene,blockers,nodes,{},lambda:True,lambda:None)
        [record] = repairs
        corridor = record["corridor"]
        self.assertEqual(corridor["tracks"],3)
        self.assertAlmostEqual(corridor["availableWidthIn"],.17)
        self.assertAlmostEqual(corridor["requiredWidthIn"],3*STROKE_WIDTH+4*1.5/25.4)
        self.assertEqual(record["status"],"REROUTED")
        self.assertGreater(candidates,0)
        self.assertLess(scene["edges"][1]["routePoints"][1][0], 2.8)

    def test_no_safe_track_with_locked_ports_reports_remaining_occupancy(self):
        scene = self.parallel_scene(locked=True)
        with self.assertRaises(GenerationError) as raised:
            resolve_track_conflicts(scene,scene["nodes"],{n["id"]:n for n in scene["nodes"]},{},lambda:True,lambda:None)
        self.assertEqual(raised.exception.diagnostic["code"],"PARALLEL_TRACK_NO_SPACE")
        info = raised.exception.diagnostic["details"]["trackConflict"]
        self.assertEqual(info["edges"],["0","1"])
        self.assertEqual(info["status"],"NO_SAFE_LOCAL_SHIFT")
        self.assertEqual(info["axis"],"x")

    def test_replan_can_change_only_unlocked_automatic_ports(self):
        scene = self.parallel_scene()
        nodes = {n["id"]:n for n in scene["nodes"]}
        edge = scene["edges"][1]
        original = routing.route_edge
        calls = []
        def reject_first(candidate, channels, sources, targets, variants, consume, observe=None):
            calls.append((sources, targets))
            if len(calls) == 1:
                raise GenerationError("ROUTE_UNAVAILABLE", "current automatic ports are blocked")
            return original(candidate, channels, sources, targets, variants, consume, observe)
        with patch.object(routing, "route_edge", side_effect=reject_first):
            count = _replan_track(scene, edge, scene["nodes"], nodes, {}, lambda:True, lambda:None, None,
                                  {"from":"right", "to":None})
        self.assertIsNotNone(count)
        self.assertEqual(len(calls), 2)
        self.assertGreater(len(calls[1][1]), 1)
        self.assertEqual(edge["fromPort"], "right")
        self.assertEqual(edge["routePoints"][0], list(routing.connector_port(edge, "from", nodes).xy))
        self.assertEqual(edge["routePoints"][-1], list(routing.connector_port(edge, "to", nodes).xy))
        check_track_contacts(scene["edges"])
        self.assertFalse(separate_touching_tracks(scene,scene["nodes"],nodes,lambda:None))

    def test_shared_business_endpoint_distinguished_from_trunk_or_t_contact(self):
        first = {"id":"a","from":"common","to":"x","routePoints":[[1.,2.],[4.,2.]]}
        other = {"id":"b","from":"y","to":"common","routePoints":[[1.,4.],[1.,2.]]}
        check_track_contacts([first,other])
        with self.assertRaises(GenerationError) as wrong_target:
            check_track_contacts([first,dict(other,to="another")])
        self.assertEqual(wrong_target.exception.diagnostic["code"],"ROUTE_VERTEX_CONTACT")
        for second in (dict(other,routePoints=[[2.,2.],[1.,2.]]),
                       dict(other,routePoints=[[3.,4.],[3.,2.],[1.,2.]])):
            with self.assertRaises(GenerationError) as trunk:
                check_track_contacts([first,second])
            self.assertEqual(trunk.exception.diagnostic["code"],"COLLINEAR_OVERLAP")

    def test_joint_turn_replanned_with_unchanged_source_and_target(self):
        scene = self.parallel_scene()
        scene["edges"] = scene["edges"][:2]
        other = scene["edges"][1]
        other["routePoints"] = [[1.,1.5],[3.,1.5],[3.,5.],[1.5,5.],[1.5,5.5],[1.,5.5]]
        nodes = {n["id"]:n for n in scene["nodes"]}
        repairs,_ = resolve_track_conflicts(scene,scene["nodes"],nodes,{},lambda:True,lambda:None)
        self.assertTrue(repairs)
        self.assertEqual((other["routePoints"][0],other["routePoints"][-1]),([1.,1.5],[1.,5.5]))
        check_track_contacts(scene["edges"])
        self.assertFalse(separate_touching_tracks(scene,scene["nodes"],nodes,lambda:None))

    def test_connector_keeps_room_at_an_offset_target(self):
        source = shape("a", 1., 1., 2., .8, "diamond")
        target = shape("b", 2., 3., 1.035, .46)
        edge = {"id": "ab", "from": "a", "to": "b", "fromPort": "right", "toPort": "right"}
        scene = {"page": {"width": 6., "height": 6.}, "edges": [edge], "nodes": [source, target]}
        route, = route_auto(scene, scene["nodes"], {}, 0)["edges"]
        a, b = route["routePoints"][-2:]
        self.assertGreaterEqual(a[0] - b[0] + 1e-7, MIN_TARGET_LENGTH)
        self.assertEqual((route["fromPort"], route["toPort"]), ("right", "right"))

    def test_connector_uses_the_gap_below_its_source(self):
        source = shape("a", 3.1, 3., 1.1, .46)
        target = shape("b", 2.2, 3.78, 1.5, .9, "diamond")
        edge = {"id": "ab", "from": "a", "to": "b", "fromPort": "bottom", "toPort": "top"}
        scene = {"page": {"width": 6., "height": 6.}, "edges": [edge], "nodes": [source, target]}
        route, = route_auto(scene, scene["nodes"], {}, 0)["edges"]
        _, bend, approach, tip = route["routePoints"]
        self.assertGreaterEqual(parallel_clearance(bend, approach, source) + 1e-7, MIN_PARALLEL_GAP)
        self.assertGreaterEqual(tip[1] - approach[1] + 1e-7, MIN_TARGET_LENGTH)
        self.assertEqual((route["fromPort"], route["toPort"]), ("bottom", "top"))

    def test_visible_clearance_uses_curved_and_angled_outlines(self):
        # Near the corner the projected box is close, but the visible
        # diamond, oval and terminator outlines are farther away.
        a, b = (.02, 1.02), (.1, 1.02)
        box = shape("box", 0., 0., 2., 1.)
        self.assertAlmostEqual(parallel_clearance(a, b, box), .02)
        for kind in ("diamond", "ellipse", "terminator"):
            with self.subTest(kind=kind):
                outline = dict(box, kind=kind)
                self.assertGreater(parallel_clearance(a, b, outline), .09)
                self.assertAlmostEqual(parallel_clearance((.75, 1.02), (1.25, 1.02), outline), .02)
        self.assertIsNone(parallel_clearance((2.1, 1.02), (2.3, 1.02), box))

    def test_fixed_short_route_remains_legal_and_reports_locked_geometry(self):
        points = [[2., 1.5], [2.01, 1.5], [2.04, 1.5], [2.04, 3.5], [2.09, 3.5]]
        edge = {"id": "ab", "from": "a", "to": "b", "fromPort": "right", "toPort": "left"}
        nodes = [shape("a", 1., 1., 1., 1.), shape("b", 2.09, 3., 1., 1.)]
        page = {"width": 5., "height": 6.}
        authored = {"page": page, "nodes": nodes, "edges": [dict(edge, route=points)]}
        scene = dict(authored, edges=[dict(edge, routePoints=points)], _labelOwnership={},
                     page_fit={"output_scale_ratio": 1.})
        receipt = scene_checks(scene, authored, compatible=False)
        self.assertEqual(receipt["status"], "PASS")
        spacing = receipt["visualSpacing"]
        self.assertEqual(spacing["status"], "WARN")
        self.assertEqual(scene["edges"][0]["routePoints"], points)
        self.assertEqual(effective_route(points)[1], points[2])
        issues = spacing["issues"]
        self.assertEqual({item["result"] for item in issues}, {"CONSTRAINED"})
        self.assertTrue(all(not item["automaticRoute"] and item["lockedGeometry"]["allowedRouteIn"] == points
                            for item in issues))
        departure = next(item for item in issues if item["type"] == "SHORT_DEPARTURE")
        self.assertAlmostEqual(departure["measured"], .04 * MM_PER_INCH)
        close = next(item for item in issues if item["type"] == "NEAR_PARALLEL_OUTLINE")
        self.assertEqual(close["nodeId"], "a")
        self.assertAlmostEqual(close["measured"], (.04 - STROKE_WIDTH) * MM_PER_INCH)
        self.assertAlmostEqual(close["required"], 1.5)

    def test_direct_route_consumes_one_end_allowance_at_actual_output_scale(self):
        edge = {"id": "ab", "from": "a", "to": "b", "routePoints": [[2., 1.5], [2.05, 1.5], [2.18, 1.5]]}
        scene = {"nodes": [shape("a", 1., 1., 1., 1.), shape("b", 2.18, 1., 1., 1.)],
                 "edges": [edge], "page_fit": {"output_scale_ratio": .75}}
        rows = visual_spacing(scene, {"ab": edge})["issues"]
        [issue] = rows
        self.assertEqual(issue["type"], "SHORT_ARROW_APPROACH")
        self.assertAlmostEqual(issue["measured"], .18 * .75 * MM_PER_INCH)
        self.assertAlmostEqual(issue["required"], (ARROW_LENGTH * .75 + TARGET_PADDING) * MM_PER_INCH)

    def test_available_a4_domain_changes_actual_automatic_route(self):
        scene = diagram()
        authored_paper = dict(scene, page={"paperOrientation": "portrait"})
        policy = make_policy(authored_paper, GenerationConfig())
        config = replace(GenerationConfig(), page_policy=policy)
        legacy = route_auto(scene, scene["nodes"], {}, 0)
        guided = route_auto(scene, scene["nodes"], {}, 0, page_policy=policy)
        self.assertLess(content_bounds(legacy)[0], policy.margin)
        self.assertGreaterEqual(content_bounds(guided)[0], policy.margin-1e-6)
        self.assertEqual(a4_options(legacy, authored_paper, config), [])
        self.assertEqual(a4_options(guided, authored_paper, config)[0]["tier"], "A4_PORTRAIT")
        self.assertEqual(guided["edges"][0]["fromPort"], "left")
        self.assertNotIn("fixedRoute", guided["edges"][0])

    def test_axis_index_preserves_track_tests_with_tolerance(self):
        tracks = [("h", (1., 2.), (4., 2.)), ("v", (3., 1.), (3., 4.)),
                  ("almost_h", (1., 3.000000001), (3., 3.))]
        vertices = [point for _, a, b in tracks for point in (a, b)]
        index = ChannelTracks(tracks, vertices, lambda: None)
        coordinates = (0., 1., 2., 2.000000001, 2.000000011, 3., 4., 5.)
        for x in coordinates:
            for y in coordinates:
                a = (x, y)
                self.assertEqual(index.on_line(a), any(on_track(a, c, d) for _, c, d in tracks))
                for b in ((x, 5.), (5., y)):
                    if a == b:
                        continue
                    axis = 0 if a[0] == b[0] else 1
                    lo, hi = sorted((a[1-axis], b[1-axis]))
                    self.assertEqual(index.crossings(a, b),
                                     sum(proper_crossing(a, b, c, d) for _, c, d in tracks))
                    self.assertEqual(index.obstructs(a, b, axis, lo, hi),
                                     any(on_track(p, a, b) for p in vertices)
                                     or any(overlap(a, b, c, d) for _, c, d in tracks))

    def test_effective_order_callback_precedes_path_search(self):
        scene = diagram()
        counts = Counter()
        observed = []

        class SkipOrder(Exception):
            pass

        def reject_order(order):
            observed.append(order)
            raise SkipOrder

        with self.assertRaises(SkipOrder):
            route_auto(scene, scene["nodes"], {}, 1, order_key=reject_order,
                       observe=lambda label, value=1: counts.update({label: value}))
        self.assertEqual(observed, [("ab",)])
        self.assertEqual(counts["cheapPaths"], 0)

    def test_dense_alternative_orders_high_degree_ports_early(self):
        nodes = [shape("hub", 8., 8., 1., 1.)]
        nodes += [shape(f"n{i}", 1.+i%5*2, 1.+i//5*2, 1., .6) for i in range(21)]
        edges = [{"id":f"fan{i}","from":f"n{i}","to":"hub"} for i in range(6)]
        edges += [{"id":f"other{i}","from":f"n{i}","to":f"n{i+1}"} for i in range(14)]
        scene = {"page":{"width":14.,"height":14.}, "nodes":nodes, "edges":edges}
        observed = []
        class StopBeforeRouting(Exception):
            pass
        def capture(order):
            observed.append(order)
            raise StopBeforeRouting
        with self.assertRaises(StopBeforeRouting):
            route_auto(scene, nodes, {}, 1, order_key=capture)
        self.assertEqual(set(observed[0][:6]), {f"fan{i}" for i in range(6)})
        self.assertNotIn("fromPort", edges[0])

    def test_grid_checkpoint_propagates_stop(self):
        scene = diagram()
        left, right = scene["nodes"]
        obstacles = [shape("block", 0., 2.8, 5., 1.)]
        calls = 0

        class StopGrid(Exception):
            pass

        def checkpoint():
            nonlocal calls
            calls += 1
            if calls == 3:
                raise StopGrid

        channels = Channels(scene["page"], obstacles, scene["edges"][0], [], [], checkpoint=checkpoint)
        with self.assertRaises(StopGrid):
            channels.grid_route([make_port(left, "bottom")], [make_port(right, "top")], lambda: True)
        self.assertEqual(calls, 3)

    def test_grid_turn_bound_never_exceeds_small_grid_optimum(self):
        directions=((1,0),(-1,0),(0,1),(0,-1))
        for initial in directions:
            for x in range(-2,3):
                for y in range(-2,3):
                    queue=[(0,0,0,0,initial)]
                    seen=set()
                    optimum=None
                    while queue:
                        turns, steps, px, py, heading=heapq.heappop(queue)
                        state=(px,py,heading)
                        if state in seen:
                            continue
                        seen.add(state)
                        if (px,py)==(x,y):
                            optimum=turns
                            break
                        for dx,dy in directions:
                            if (dx,dy)==(-heading[0],-heading[1]):
                                continue
                            nx,ny=px+dx,py+dy
                            if -5<=nx<=5 and -5<=ny<=5:
                                heapq.heappush(queue,(turns+int((dx,dy)!=heading),steps+1,nx,ny,(dx,dy)))
                    self.assertIsNotNone(optimum)
                    self.assertLessEqual(minimum_turns(initial,(0,0),(x,y)),optimum)

    def test_label_failure_describes_geometry_and_locks(self):
        scene = diagram()
        scene["nodes"][1]["y"] = 2.78
        edge = scene["edges"][0]
        edge.update(text="Condition", fromPort="bottom", toPort="top")
        variants = {"ab": (dict(text="Condition", width=1.4, height=.23, lineHeight=.18),)}
        scene["nodes"][0].update(w=2., kind="diamond")
        scene["nodes"][1].update(w=2.)
        counts = Counter()
        routed = route_auto(scene, scene["nodes"], variants, 0)
        with self.assertRaises(GenerationError) as raised:
            place_labels(routed, None, scene["nodes"], variants, compatible=False,
                         authored_edges=scene["edges"], observe=lambda key, value=1: counts.update({key: value}))
        diagnostic = raised.exception.diagnostic
        self.assertEqual(diagnostic["code"], "LABEL_NO_SPACE")
        space = diagnostic["details"]["labelSpace"]
        self.assertEqual(space["lockedPorts"], {"from": "bottom", "to": "top"})
        self.assertEqual(space["fixedEndpoints"], ["a", "b"])
        self.assertAlmostEqual(space["supportSegments"][0]["lengthIn"], .18)
        self.assertTrue(space["blockedSamples"])
        self.assertGreater(counts["labelFrames"], 0)

    def test_label_assignment_prefers_clear_ownership_and_reports_unavoidable_ambiguity(self):
        def scene():
            return {"page":{"width":6.,"height":5.}, "nodes":[], "edges":[
                {"id":"one","from":"a","to":"b","text":"A","routePoints":[[1.,2.],[5.,2.]]},
                {"id":"two","from":"c","to":"d","text":"B","routePoints":[[1.,2.3],[5.,2.3]]}]}
        text_a, text_b = {"text":"A","lineHeight":.15}, {"text":"B","lineHeight":.15}
        ambiguous = Placement({"x":2.,"y":2.22,"w":.3,"h":.04},text_a,0.,0,True)
        clear = Placement({"x":2.,"y":1.90,"w":.3,"h":.04},text_a,.1,0,False)
        other = Placement({"x":3.,"y":2.36,"w":.3,"h":.04},text_b,0.,0,False)
        for choices, expected in (([ambiguous,clear],False),([ambiguous],True)):
            current=scene()
            with self.subTest(expected_ambiguous=expected), patch("visio_core.edge_labels.placements",
                    side_effect=lambda edge,*args,**kwargs: choices if edge["id"]=="one" else [other]):
                result=place_labels(current,None,[],{"one":(),"two":()},compatible=False)
            self.assertEqual(result["one"]["otherCloser"],expected)
            self.assertFalse(result["two"]["otherCloser"])


if __name__ == "__main__":
    unittest.main()
