"""Paper selection, route quality guard boundaries and failed-candidate propagation."""
import unittest
from unittest.mock import patch

from visio_core.errors import GenerationError
from visio_core.page_candidates import PageCandidates, anti_degradation, metrics
from visio_core.edge_labels import ownership, ownership_class, route_tracks
from visio_core.geometry import EPS
from visio_core.service import ambiguous_labels


def quality(bends, crossings, detours):
    return {"total_bends": bends, "crossings": crossings, "abnormal_detours": detours}


def choice(orientation, scale=1):
    tier = "A4_" + orientation.upper() if scale == 1 else "OVERSIZED_SCALED"
    return {"tier": tier, "orientation": orientation, "a4_scale_ratio": scale}


def trial(options, bends=0, crossings=0, detours=0):
    return {"edges": [], "nodes": [], "page": {}, "options": options, "_routingValidation": {
        "totalBends": bends, "crossings": crossings, "detourEdges": list(range(detours))}}


class TestQualityGuard(unittest.TestCase):
    def test_strict_percent_threshold_and_absolute_threshold(self):
        for landscape, portrait, expected in ((20, 27, False), (20, 28, True), (5, 8, False),
                                              (5, 9, True), (0, 3, False), (0, 4, True)):
            with self.subTest(portrait=portrait, landscape=landscape):
                report = anti_degradation(quality(portrait, 0, 0), quality(landscape, 0, 0))
                self.assertEqual(report["use_landscape"], expected)

    def test_crossing_and_detour_guards(self):
        cases = [
            (quality(4, 2, 0), quality(4, 0, 0), False),
            (quality(4, 1, 0), quality(4, 0, 0), False),
            (quality(4, 3, 0), quality(5, 0, 0), False),
            (quality(9, 3, 0), quality(3, 0, 1), False),
            (quality(4, 0, 1), quality(4, 1, 0), True),
            (quality(4, 0, 4), quality(4, 0, 2), True),
            (quality(4, 0, 4), quality(4, 0, 3), False),
        ]
        for portrait, landscape, expected in cases:
            with self.subTest(portrait=portrait, landscape=landscape):
                self.assertEqual(anti_degradation(portrait, landscape)["use_landscape"], expected)

    def test_final_segment_statistics_are_available_for_legacy_routes(self):
        scene = {"page": {}, "nodes": [
            {"id": k, "x": x, "y": y, "w": 1, "h": 1}
            for k, x, y in (("a", 0, 2), ("b", 4, 2), ("c", 2, 0), ("d", 2, 4))],
                 "edges": [
                     {"id": "ab", "from": "a", "to": "b", "routePoints": [[1, 2.5], [4, 2.5]]},
                     {"id": "cd", "from": "c", "to": "d", "routePoints": [[2.5, 1], [2.5, 4]]}]}
        self.assertEqual(metrics(scene), {"total_bends": 0, "crossings": 1, "abnormal_detours": 0,
                                         "detour_edges": [], "extra_text_wraps": 0})


class TestPageCandidates(unittest.TestCase):
    def setUp(self):
        self.pool = PageCandidates({}, None)
        fake = patch("visio_core.page_fit.a4_options", side_effect=lambda scene, *_, **kw: scene["options"])
        fake.start()
        self.addCleanup(fake.stop)

    def consider(self, scene, attempt=1, placement=None):
        return self.pool.consider(scene, placement or {}, "orthogonal-grid", attempt)

    def test_equal_distance_is_reported_by_service_and_rejected_by_a4_pool(self):
        first = {"id":"wireA", "label":{"x":1.,"y":2.25,"w":1.,"h":.5},
                 "routePoints":[[0.,2.],[5.,2.]]}
        second = {"id":"wireB", "routePoints":[[0.,3.],[5.,3.]]}
        receipt = ownership(first,route_tracks([first,second]),None,lambda:None)
        self.assertEqual(receipt["ownershipClass"],"TIE")
        self.assertTrue(receipt["ambiguous"])
        self.assertFalse(receipt["otherCloser"])
        self.assertEqual(ambiguous_labels({"_labelOwnership":{"wireA":receipt}}),["wireA"])
        with self.assertRaises(GenerationError) as error:
            self.pool.evaluate({"_labelOwnership":{"wireA":receipt}}, {}, "orthogonal-grid", 1)
        self.assertEqual(error.exception.diagnostic["code"],"PAGE_FIT_LABEL_OWNERSHIP")
        self.assertEqual(ownership_class(0,EPS),"TIE")
        self.assertEqual(ownership_class(0,2*EPS),"OWN_CLOSER")
        self.assertEqual(ownership_class(2*EPS,0),"OTHER_CLOSER")

    def test_both_fit_or_only_landscape_fits(self):
        self.consider(trial([choice("portrait", .93), choice("landscape")]))
        _, _, decision = self.pool.choose()
        self.assertEqual(decision["tier"], "A4_LANDSCAPE")
        self.assertFalse(decision["anti_degradation_triggered"])
        self.consider(trial([choice("portrait"), choice("landscape")]), 2)
        _, selected, decision = self.pool.choose()
        self.assertEqual((selected, decision["tier"]), (2, "A4_PORTRAIT"))

    def test_anti_degradation_compares_independently_routed_candidates(self):
        self.consider(trial([choice("portrait"), choice("landscape")], bends=8, crossings=2))
        self.consider(trial([choice("portrait", .90), choice("landscape")], bends=4), 2)
        _, selected, decision = self.pool.choose()
        self.assertEqual((selected, decision["tier"]), (2, "A4_LANDSCAPE"))
        self.assertTrue(decision["anti_degradation_triggered"])
        self.assertEqual(decision["comparison"]["portrait"]["total_bends"], 8)

    def test_oversized_uses_scale_then_bends_and_numerical_tolerance(self):
        self.consider(trial([choice("portrait", .64), choice("landscape", .77)]))
        self.consider(trial([choice("portrait", .78), choice("landscape", .73)], bends=4), 2)
        _, selected, decision = self.pool.choose()
        self.assertEqual((selected, decision["orientation"]), (2, "portrait"))
        self.consider(trial([choice("portrait", .78 - 1e-14)], bends=2), 3)
        self.assertEqual(self.pool.choose()[1], 3)
        self.consider(trial([choice("portrait")], bends=9), 4)
        self.assertEqual(self.pool.choose()[2]["tier"], "A4_PORTRAIT")

    def test_empty_pool_and_ineligible_candidates_do_not_fallback(self):
        scene = trial([choice("portrait", .5)])
        with self.assertRaisesRegex(GenerationError, "relaxed alignment"):
            self.consider(scene, placement={"workflowAlignmentFallback": {"reason": "fixedPage"}})
        scene["_labelOwnership"] = {"ambiguous": {"otherCloser": True}}
        with self.assertRaisesRegex(GenerationError, "closer to the label"):
            self.consider(scene)
        with self.assertRaisesRegex(GenerationError, "explicit geometry"):
            self.consider(trial([]))
        with self.assertRaisesRegex(GenerationError, "No legal routed candidate"):
            self.pool.choose()

    def test_total_route_length_does_not_break_page_ties(self):
        first = trial([choice("portrait")])
        second = trial([choice("portrait")])
        first["_routingValidation"]["routeLengthIn"] = 20
        second["_routingValidation"]["routeLengthIn"] = 5
        self.consider(first, 1)
        self.consider(second, 2)
        self.assertEqual(self.pool.choose()[1], 1)


if __name__ == "__main__":
    unittest.main()
