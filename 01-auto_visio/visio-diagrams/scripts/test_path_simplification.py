"""Controls for tested orthogonal shortcuts and endpoint-aware grid routes."""
import math
import unittest
from copy import deepcopy

from visio_core.geometry import MIN_SOURCE_LENGTH, MIN_TARGET_LENGTH
from visio_core.line_jumps import dash_visibility_problems
from visio_core.routing import Channels, make_port
from visio_core.scene import improve_dashed_crossings


def box(name, x, y):
    return dict(id=name, kind="box", x=x, y=y, w=1., h=1.)


class PathSimplificationTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b = box("a", 1., 3.), box("b", 7., 3.)
        self.start, self.end = make_port(self.a, "right"), make_port(self.b, "left")

    def channels(self, *, obstacles=(), tracks=()):
        return Channels({"width":10., "height":7.}, [self.a,self.b,*obstacles],
                        {"id":"ab", "from":"a", "to":"b"}, tracks,
                        [p for _, a, b in tracks for p in (a,b)])

    def test_visible_crossing_keeps_direct_path(self):
        channels = self.channels(tracks=[("other",(4.,2.),(4.,5.))])
        direct = (self.start.xy, self.end.xy)
        detour = (self.start.xy,(2.5,3.5),(2.5,1.5),(6.5,1.5),(6.5,3.5),self.end.xy)
        self.assertLess(channels.score(direct,self.start,self.end), channels.score(detour,self.start,self.end))
        points, source, target = channels.grid_route([self.start], [self.end], lambda: True)
        self.assertEqual((points,source,target), (direct,self.start,self.end))

    def test_shortcut_respects_intervening_obstacles_and_port_directions(self):
        detour = (self.start.xy,(2.5,3.5),(2.5,1.5),(6.5,1.5),(6.5,3.5),self.end.xy)
        channels = self.channels()
        self.assertEqual(channels.shorter_elbows(detour,self.start,self.end),(self.start.xy,self.end.xy))
        blocked = self.channels(obstacles=[box("obstacle",4.,3.)])
        self.assertEqual(blocked.shorter_elbows(detour,self.start,self.end),detour)
        self.assertIsNone(blocked.score((self.start.xy,self.end.xy),self.start,self.end))

    def test_grid_keeps_terminal_clearance_with_fixed_ports(self):
        channels = self.channels(obstacles=[box("obstacle",4.,3.)])
        points, source, target = channels.grid_route([self.start],[self.end],lambda: True)
        self.assertEqual(points[0],source.xy)
        self.assertEqual(points[-1],target.xy)
        self.assertGreaterEqual(math.dist(*points[:2])+1e-7,MIN_SOURCE_LENGTH)
        self.assertGreaterEqual(math.dist(*points[-2:])+1e-7,MIN_TARGET_LENGTH)
        self.assertEqual(channels.score(points,source,target)[0],0)

    def test_reserved_lead_uses_same_canvas_tolerance_as_clearance(self):
        self.a = box("a", MIN_SOURCE_LENGTH - 1e-9, 2.)
        self.b = box("b", 5., 5.)
        start, end = make_port(self.a, "left"), make_port(self.b, "left")
        channels = self.channels()
        points, source, target = channels.grid_route([start], [end], lambda: True)
        self.assertEqual((points[0],points[-1]), (start.xy,end.xy))
        self.assertEqual(channels.score(points,source,target)[0],0)


class DashTrackTests(unittest.TestCase):
    def scene(self, track_x):
        nodes = [box("A",1.,2.),box("B",8.,2.),box("C",3.2,5.),box("D",6.,0.)]
        edges = [
            {"id":"through", "from":"A", "to":"B", "fromPort":"right", "toPort":"left", "dashed":True,
             "routePoints":[[2.,2.5],[8.,2.5]]},
            {"id":"turning", "from":"C", "to":"D", "fromPort":"left", "toPort":"left", "dashed":True,
             "routePoints":[[3.2,5.5],[track_x,5.5],[track_x,.5],[6.,.5]]},
        ]
        return dict(page=dict(width=10.,height=7.), page_fit=dict(output_scale_ratio=1.),
                    nodes=nodes, edges=edges, _routingValidation={}, _labelOwnership={})

    def test_safe_shift_corrects_actual_dash_phase_and_preserves_glue_and_bends(self):
        for x in (2.99,3.08):
            with self.subTest(track_x=x):
                scene = self.scene(x)
                original = deepcopy(scene)
                self.assertEqual(len(dash_visibility_problems(scene)),1)
                improve_dashed_crossings(scene,original)
                self.assertFalse(dash_visibility_problems(scene))
                before, after = original["edges"][1]["routePoints"], scene["edges"][1]["routePoints"]
                self.assertEqual((before[0],before[-1]), (after[0],after[-1]))
                self.assertEqual(scene["_routingValidation"]["crossings"],1)
                self.assertEqual(scene["_routingValidation"]["totalBends"],2)
                self.assertEqual(original["edges"][0],scene["edges"][0])

    def test_fixed_routes_and_already_visible_crossings_stay_unchanged(self):
        for x, fixed in ((3.015,False),(2.99,True)):
            with self.subTest(track_x=x,fixed=fixed):
                scene = self.scene(x)
                original = deepcopy(scene)
                if fixed:
                    original["edges"][1]["route"] = original["edges"][1]["routePoints"]
                before = deepcopy(scene)
                improve_dashed_crossings(scene,original)
                self.assertEqual(before,scene)
