"""Exact diamond-clearance regressions through the real geometry pipeline.

Empty text and explicit dimensions need no font API or mocks. These checks do
not claim native Visio validation or font measurement.
"""
from copy import deepcopy
import math
import unittest

from visio_core.contracts import normalize
from visio_core.edge_labels import place_labels
from visio_core.geometry import (EPS, MIN_PARALLEL_GAP, MM_PER_INCH, STROKE_WIDTH,
                                 parallel_clearance)
from visio_core.layout import place, select_strategy
from visio_core.routing import Channels, make_port, route_auto
from visio_core.scene import scene_checks


def fixed_spec(height=2.02):
    return {
        "schema": "visio.diagram/1.0", "layout": {"mode": "positioned"},
        "page": {"width": 6., "height": 5.},
        "nodes": [
            {"id": "a", "kind": "diamond", "text": "", "position": {"x": 1., "y": 1.},
             "size": {"width": 2., "height": 1.}},
            {"id": "b", "kind": "box", "text": "", "position": {"x": 4., "y": 2.5},
             "size": {"width": 1., "height": 1.}},
        ],
        "edges": [{"id": "ab", "from": "a", "to": "b", "fromPort": "left", "toPort": "left",
                   "route": [[1., 1.5], [.7, 1.5], [.7, height],
                             [1.89, height], [1.89, 3.], [4., 3.]]}],
    }


def checked_scene(spec, scale=1.):
    original, layout, compatible = normalize(deepcopy(spec))
    strategy, _ = select_strategy(original, layout)
    scene, _ = place(original, layout, strategy, None, {}, {}, {})
    scene = route_auto(scene, scene["nodes"], {}, 0)
    scene["_labelOwnership"] = place_labels(scene, None, scene["nodes"], {}, compatible=compatible,
                                           authored_edges=original["edges"])
    scene["page_fit"] = {"output_scale_ratio": scale}
    return scene, scene_checks(scene, original, compatible=compatible)


def orientations(node, a, b):
    """Reflect about the center, exchange axes, and reverse the finite segment."""
    cx, cy = node["x"] + node["w"] / 2, node["y"] + node["h"] / 2
    for flip_x in (False, True):
        for flip_y in (False, True):
            points = tuple((2 * cx - x if flip_x else x, 2 * cy - y if flip_y else y) for x, y in (a, b))
            for transpose in (False, True):
                shape = (dict(node, x=node["y"], y=node["x"], w=node["h"], h=node["w"])
                         if transpose else node)
                route = tuple((y, x) for x, y in points) if transpose else points
                for reverse in (False, True):
                    yield (flip_x, flip_y, transpose, reverse), shape, route[::-1] if reverse else route


class DiamondClearanceTests(unittest.TestCase):
    def test_diagonal_projection_can_lie_beyond_the_segment_span(self):
        node = dict(kind="diamond", x=1., y=1., w=2., h=1.)
        # The closest point is (1.92, 1.96), outside the route's x span.
        expected = math.hypot(.03, .06)
        for case, shape, (a, b) in orientations(node, (.7, 2.02), (1.89, 2.02)):
            with self.subTest(case=case):
                self.assertAlmostEqual(parallel_clearance(a, b, shape), expected, places=12)

    def test_diagonal_projection_clamps_to_a_vertex(self):
        node = dict(kind="diamond", x=2., y=2., w=2., h=2.)
        # Extending the sloping side past the top vertex would underestimate.
        expected = math.hypot(.04, .05)
        for case, shape, (a, b) in orientations(node, (2.3, 1.95), (2.96, 1.95)):
            with self.subTest(case=case):
                self.assertAlmostEqual(parallel_clearance(a, b, shape), expected, places=12)

    def test_nearest_vertex_can_project_inside_the_route(self):
        node = dict(kind="diamond", x=1., y=1., w=2., h=1.)
        for case, shape, (a, b) in orientations(node, (1.8, 2.1), (2.2, 2.1)):
            with self.subTest(case=case):
                self.assertAlmostEqual(parallel_clearance(a, b, shape), .1, places=12)

    def test_contact_crossing_and_internal_segments_have_zero_clearance(self):
        node = dict(kind="diamond", x=1., y=1., w=2., h=1.)
        examples = {
            "vertex_tangent": ((.7, 2.), (3.3, 2.)),
            "side_contact": ((.7, 1.75), (1.5, 1.75)),
            "crossing": ((.7, 1.75), (3.3, 1.75)),
            "partly_inside": ((.7, 1.5), (1.5, 1.5)),
            "wholly_inside": ((1.8, 1.5), (2.2, 1.5)),
        }
        for name, points in examples.items():
            for case, shape, (a, b) in orientations(node, *points):
                with self.subTest(kind=name, case=case):
                    self.assertEqual(parallel_clearance(a, b, shape), 0.)

    def test_candidate_selection_is_unchanged(self):
        node = dict(kind="diamond", x=1., y=1., w=2., h=1.)
        excluded = [((.7, 2.02), (1., 2.02)),  # Only a bounding-span endpoint overlaps.
                    ((3.1, 1.5), (4., 1.5)), ((1., 3.), (2., 4.)),
                    ((2., 1.5), (2., 1.5)),
                    ((1. - EPS, 2.1), (1. + EPS / 2, 2.1))]
        for points in excluded:
            with self.subTest(points=points):
                self.assertIsNone(parallel_clearance(*points, node))

    def test_other_shapes_keep_their_existing_measurement(self):
        expected = {"box": .02, "ellipse": .52 - math.sqrt(.19) / 2, "terminator": .22}
        for kind, distance in expected.items():
            node = dict(kind=kind, x=1., y=1., w=2., h=1.)
            for case, shape, (a, b) in orientations(node, (.7, 2.02), (1.1, 2.02)):
                with self.subTest(kind=kind, case=case):
                    self.assertAlmostEqual(parallel_clearance(a, b, shape), distance, places=12)

    def test_reported_false_pass_becomes_warn_and_preserves_fixed_geometry(self):
        spec = fixed_spec()
        scene, receipt = checked_scene(spec)
        self.assertEqual(receipt["status"], "PASS")
        spacing = receipt["visualSpacing"]
        self.assertEqual(spacing["status"], "WARN")
        self.assertEqual(scene["edges"][0]["routePoints"], spec["edges"][0]["route"])
        for authored, node in zip(spec["nodes"], scene["nodes"]):
            self.assertEqual((node["x"], node["y"]), tuple(authored["position"][key] for key in ("x", "y")))
            self.assertEqual((node["w"], node["h"]), tuple(authored["size"][key] for key in ("width", "height")))
        [issue] = spacing["issues"]
        self.assertEqual((issue["type"], issue["edgeId"], issue["nodeId"], issue["segmentIndex"]),
                         ("NEAR_PARALLEL_OUTLINE", "ab", "a", 2))
        self.assertAlmostEqual(issue["measured"], 1.4393004655215078, places=10)
        self.assertEqual((issue["required"], issue["unit"]), (1.5, "mm"))
        self.assertFalse(issue["automaticRoute"])
        self.assertEqual((issue["result"], issue["reason"]), ("CONSTRAINED", "EXPLICIT_ROUTE_LOCK"))
        self.assertEqual(issue["lockedGeometry"]["allowedRouteIn"], spec["edges"][0]["route"])

    def test_threshold_both_sides_at_actual_output_scale(self):
        for scale in (.75, 1., 1.2):
            for visible_mm in (1.49, 1.5, 1.51):
                with self.subTest(scale=scale, visible_mm=visible_mm):
                    distance = STROKE_WIDTH + visible_mm / (MM_PER_INCH * scale)
                    # Side y=.5*x+1, evaluated at the fixed endpoint x=1.89.
                    height = 1.945 + distance * math.sqrt(1.25)
                    spec = fixed_spec(height)
                    scene, receipt = checked_scene(spec, scale)
                    self.assertEqual(receipt["status"], "PASS")
                    self.assertEqual(scene["edges"][0]["routePoints"], spec["edges"][0]["route"])
                    spacing = receipt["visualSpacing"]
                    self.assertEqual(spacing["outputScaleRatio"], scale)
                    self.assertEqual(spacing["status"], "WARN" if visible_mm < 1.5 else "PASS")
                    if visible_mm < 1.5:
                        [issue] = spacing["issues"]
                        self.assertEqual(issue["type"], "NEAR_PARALLEL_OUTLINE")
                        self.assertAlmostEqual(issue["measured"], visible_mm, places=10)
                        self.assertEqual(issue["required"], 1.5)
                    else:
                        self.assertEqual(spacing["issues"], [])

    def test_automatic_candidate_score_uses_the_same_exact_clearance(self):
        scene, receipt = checked_scene(fixed_spec())
        edge = scene["edges"][0]
        source, target = scene["nodes"]
        channels = Channels(scene["page"], scene["nodes"], edge, [], [])
        points = tuple(map(tuple, edge["routePoints"]))
        gap = dict(channels.endpoint_gaps(*points[2:4]))["a"]
        self.assertAlmostEqual(gap, math.hypot(.03, .06), places=12)
        segments = tuple(zip(points, points[1:]))
        count, shortfall = channels.spacing([math.dist(a, b) for a, b in segments], segments)
        self.assertEqual(count, 1)
        self.assertAlmostEqual(shortfall, MIN_PARALLEL_GAP - gap, places=12)
        [issue] = receipt["visualSpacing"]["issues"]
        self.assertAlmostEqual(shortfall * MM_PER_INCH, issue["required"] - issue["measured"], places=12)
        source_port, target_port = make_port(source, "left"), make_port(target, "left")
        near_score = channels.score(points, source_port, target_port)
        safe_points = tuple(map(tuple, fixed_spec(2.1)["edges"][0]["route"]))
        safe_score = channels.score(safe_points, source_port, target_port)
        self.assertIsNotNone(near_score)
        self.assertIsNotNone(safe_score)
        self.assertEqual((near_score[0], safe_score[0]), (1, 0))
        self.assertLess(safe_score, near_score)

    def test_automatic_route_and_legitimate_endpoint_contacts_remain_clear(self):
        spec = fixed_spec()
        del spec["edges"][0]["route"]
        scene, receipt = checked_scene(spec)
        self.assertEqual(receipt["status"], "PASS")
        self.assertEqual(receipt["visualSpacing"]["status"], "PASS")
        self.assertEqual((scene["edges"][0]["fromPort"], scene["edges"][0]["toPort"]), ("left", "left"))

    def test_direct_diamond_source_and_target_contacts_remain_exempt(self):
        for transpose in (False, True):
            for reverse in (False, True):
                with self.subTest(transpose=transpose, reverse=reverse):
                    spec = fixed_spec()
                    spec["page"] = {"width": 7., "height": 7.}
                    spec["nodes"][1].update(kind="diamond", position={"x": 4., "y": 1.},
                                             size={"width": 2., "height": 1.})
                    points = [[3., 1.5], [4., 1.5]]
                    ports = ("right", "left")
                    if transpose:
                        for node in spec["nodes"]:
                            x, y = node["position"].values()
                            w, h = node["size"].values()
                            node["position"], node["size"] = {"x": y, "y": x}, {"width": h, "height": w}
                        points, ports = [[y, x] for x, y in points], ("bottom", "top")
                    if reverse:
                        spec["nodes"].reverse()
                        points, ports = points[::-1], ports[::-1]
                    spec["edges"][0].update({"from": spec["nodes"][0]["id"], "to": spec["nodes"][1]["id"],
                                              "fromPort": ports[0], "toPort": ports[1], "route": points})
                    scene, receipt = checked_scene(spec)
                    self.assertEqual(receipt["status"], "PASS")
                    self.assertEqual(receipt["visualSpacing"]["status"], "PASS")
                    self.assertEqual(scene["edges"][0]["routePoints"], points)


if __name__ == "__main__":
    unittest.main()
