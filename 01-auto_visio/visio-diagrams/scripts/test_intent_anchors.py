"""Regression coverage for hard and adjustable positions using production metrics."""
from itertools import combinations
import unittest

from visio_core.contracts import normalize
from visio_core.errors import GenerationError
from visio_core.geometry import in_page, intersects
from visio_core.intent_layout import resolve_intent
from visio_core.service import GenerationConfig
from visio_core.text_layout import WindowsFont


def request(ids, order, second_x=3.5):
    nodes = [dict(id=k, text="", size=dict(width=1., height=.6)) for k in ids]
    nodes[0]["position"] = dict(x=1., y=1.)
    nodes[1]["position"] = dict(x=second_x, y=1.)
    nodes[2]["draft"] = dict(position=dict(x=30., y=30.))
    return {"schema": "visio.diagram/1.0", "page": dict(width=8., height=5.),
            "layout": dict(mode="intent", direction="down"), "nodes": [nodes[i] for i in order],
            "edges": []}


def solve(spec):
    source, layout, _ = normalize(spec)
    with WindowsFont("Microsoft YaHei") as font:
        return resolve_intent(source, layout, font, GenerationConfig(), {})


class TestIntentAnchors(unittest.TestCase):
    def test_fit_with_all_anchors(self):
        for ids, order in [(("a", "b", "c"), (0, 1, 2)), (("a", "b", "c"), (1, 0, 2)),
                           (("west", "east", "adjustable"), (2, 0, 1))]:
            with self.subTest(ids=ids, order=order):
                spec = request(ids, order)
                work, placement, _ = solve(spec)
                actual = {n["id"]: n for n in work["nodes"]}
                self.assertCountEqual([n["id"] for n in work["nodes"]], ids)
                self.assertEqual(work["edges"], [])
                for dim in ("width", "height"):
                    self.assertEqual(work["page"][dim], spec["page"][dim])
                for n in spec["nodes"]:
                    box = actual[n["id"]]
                    self.assertEqual((box["w"], box["h"]), (n["size"]["width"], n["size"]["height"]))
                    self.assertTrue(in_page(box, spec["page"]))
                    if "position" in n:
                        self.assertEqual((box["x"], box["y"]), (n["position"]["x"], n["position"]["y"]))
                self.assertFalse(any(intersects(a, b) for a, b in combinations(actual.values(), 2)))
                draft, = [c for c in placement["constraints"] if "requested" in c]
                self.assertEqual((draft["node"], draft["field"], draft["status"]), (ids[2], "position", "adjusted"))
                self.assertEqual(draft["selected"], {k: actual[ids[2]][k] for k in ("x", "y")})
                self.assertIn("INTENT_PAGE_CAPACITY", draft["reason"])

    def test_locked_overlap(self):
        with self.assertRaises(GenerationError) as caught:
            solve(request(("alpha", "beta", "gamma"), (2, 1, 0), second_x=1.4))
        diagnostic = caught.exception.diagnostic
        self.assertEqual(diagnostic["code"], "INTENT_OVERLAP")
        self.assertEqual({diagnostic["path"].removeprefix("object "), diagnostic["details"]["other"]},
                         {"alpha", "beta"})
        self.assertIn("locked positions", diagnostic["message"])
        self.assertEqual({t["tryDraft"] for t in diagnostic["layoutAttempts"]}, {False, True})

    def test_summary_from_relaxed_candidate(self):
        spec = request(("start", "end", "soft"), (0, 1, 2))
        spec["layout"]["order"] = [["start", "end"]]
        with self.assertRaises(GenerationError) as caught:
            solve(spec)
        diagnostic = caught.exception.diagnostic
        self.assertEqual(diagnostic["code"], "INTENT_ORDER_CONFLICT")
        self.assertEqual((diagnostic["details"]["first"], diagnostic["details"]["second"]), ("start", "end"))
        draft_attempt = diagnostic["layoutAttempts"][0]
        self.assertTrue(draft_attempt["tryDraft"])
        self.assertEqual(draft_attempt["failure"]["path"], "object soft")
        self.assertEqual(draft_attempt["failure"]["code"], "INTENT_PAGE_CAPACITY")


if __name__ == "__main__":
    unittest.main()
