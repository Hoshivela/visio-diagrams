"""Geometry regressions for ordered leaf peers in single-layer groups."""
import unittest
from itertools import combinations

from visio_core.contracts import normalize
from visio_core.errors import GenerationError
from visio_core.geometry import in_page, intersects
from visio_core.edge_labels import measure_labels
from visio_core.intent_layout import place_intent, resolve_intent, track_spacing_repair
from visio_core.service import GenerationConfig
from visio_core.text_layout import WindowsFont


def grouped_input(groups, parallel, pairs, direction, rename):
    names = [n for group in groups for n in group]
    mapping = {n: f"key-{len(names)-i}" if rename else n for i, n in enumerate(names)}
    nodes = [{"id": mapping[n], "text": "", "size": {"width": 1, "height": .6}} for n in names]
    edges = [{"id": f"{'renamed' if rename else 'edge'}-{i}", "from": mapping[a], "to": mapping[b]}
             for i, (a, b) in enumerate(pairs)]
    frames = [{"id": f"{'frame' if rename else 'group'}-{i}", "title": chr(65+i),
               "members": [mapping[n] for n in group]} for i, group in enumerate(groups)]
    if rename:
        nodes.reverse()
        edges.reverse()
        frames.reverse()
    return {"schema": "visio.diagram/1.0", "layout": {"mode": "intent", "direction": direction,
            "groups": frames, "parallel": [[mapping[n] for n in p] for p in parallel]},
            "page": {"width": 8, "height": 5}, "nodes": nodes, "edges": edges}


class GroupPeerTests(unittest.TestCase):
    def test_auxiliary_relationship_reserves_measured_label_space(self):
        spec = {"schema":"visio.diagram/1.0", "page":{},
                "layout":{"mode":"intent", "direction":"down", "groups":[
                    {"id":"g", "title":"Group", "members":["a","b"]}]},
                "nodes":[{"id":"a","text":"A"},{"id":"b","text":"B"}],
                "edges":[{"id":"ab","from":"a","to":"b","role":"auxiliary","text":"A label"}]}
        original, layout, _ = normalize(spec)
        with WindowsFont("Microsoft YaHei") as font:
            measured = measure_labels(original["edges"],font)
            before, _ = place_intent(original,layout,font,measured,2.5,.48,.4,False)
            trial = {}
            after, _ = place_intent(original,layout,font,measured,2.5,.48,.4,False,
                                    trial=trial,space_feedback={"preallocateLabels":True})
        a,b = ({n["id"]:n for n in scene["nodes"]} for scene in (before,after))
        gap = lambda nodes: abs(nodes["b"]["x"]-nodes["a"]["x"])
        self.assertGreater(gap(b),gap(a))
        self.assertTrue(any(row["edgeId"] == "ab" for row in trial["spacingRepairs"]))

    def resolve(self, spec):
        original, layout, _ = normalize(spec)
        with WindowsFont("Microsoft YaHei") as font:
            scene, _, _ = resolve_intent(original, layout, font, GenerationConfig(), {})
        return scene

    def check_scene(self, spec, scene):
        nodes = {n["id"]: n for n in scene["nodes"]}
        self.assertCountEqual([n["id"] for n in scene["nodes"]], [n["id"] for n in spec["nodes"]])
        def relationships(edges):
            return [(e["id"], e["from"], e["to"]) for e in edges]
        self.assertCountEqual(relationships(scene["edges"]), relationships(spec["edges"]))
        self.assertCountEqual([g["id"] for g in scene["groups"]], [g["id"] for g in spec["layout"]["groups"]])
        for group in scene["groups"]:
            original = next(g for g in spec["layout"]["groups"] if g["id"] == group["id"])
            self.assertCountEqual(group["members"], original["members"])
            for key in group["members"]:
                n = nodes[key]
                self.assertGreaterEqual(n["x"], group["x"])
                self.assertGreaterEqual(n["y"], group["y"] + group["headerHeight"])
                self.assertLessEqual(n["x"] + n["w"], group["x"] + group["w"])
                self.assertLessEqual(n["y"] + n["h"], group["y"] + group["h"])
        for box in [*nodes.values(), *scene["groups"]]:
            self.assertTrue(in_page(box, spec["page"]), box["id"])
        for boxes in (nodes.values(), scene["groups"]):
            for a, b in combinations(boxes, 2):
                self.assertFalse(intersects(a, b), (a["id"], b["id"]))
        for n in nodes.values():
            self.assertEqual((n["w"], n["h"]), (1, .6))
        right = spec["layout"]["direction"] == "right"
        u, m, v, k = ("x", "w", "y", "h") if right else ("y", "h", "x", "w")
        for p in spec["layout"]["parallel"]:
            for first, second in zip(p, p[1:]):
                a, b = nodes[first], nodes[second]
                self.assertAlmostEqual(a[u] + a[m]/2, b[u] + b[m]/2)
                self.assertLessEqual(a[v] + a[k], b[v])
        for edge in spec["edges"]:
            a, b = nodes[edge["from"]], nodes[edge["to"]]
            self.assertLessEqual(a[u] + a[m], b[u])

    def test_leaf_ranks_and_shared_blocks(self):
        cases = [
            ([["a","b"], ["c"]], [["b","c"]], [("a","b")]),
            ([["a1","a2"], ["b"], ["c"]], [["a1","b"], ["a2","c"]], []),
            ([["a1","a2","a3"], ["b"], ["c"]], [["a2","b"], ["a3","c"]], [("a1","a2"), ("a2","a3")]),
        ]
        for groups, peers, pairs in cases:
            for rename in (False, True):
                for direction in ("down", "right"):
                    with self.subTest(peers=peers, direction=direction, rename=rename):
                        spec = grouped_input(groups, peers, pairs, direction, rename)
                        self.check_scene(spec, self.resolve(spec))

    def test_inconsistent_block_order(self):
        spec = grouped_input([["a","b"], ["c","d"]], [["a","c"], ["d","b"]], [], "down", False)
        with self.assertRaises(GenerationError) as caught:
            self.resolve(spec)
        diagnostic = caught.exception.diagnostic
        self.assertEqual(diagnostic["code"], "INTENT_PARALLEL_CONFLICT")
        self.assertEqual(diagnostic["details"]["peers"], spec["layout"]["parallel"])
        self.assertCountEqual(diagnostic["details"]["blocks"], ["group-0","group-1"])

    def test_group_internal_label_feedback_expands_only_the_relevant_rank_gap(self):
        spec = {"schema":"visio.diagram/1.0", "page":{},
                "layout":{"mode":"intent", "direction":"down", "groups":[
                    {"id":"inside", "title":"Group", "members":["a","b","c"]}]},
                "nodes":[{"id":key,"text":key} for key in ("a","b","c")],
                "edges":[{"id":"ab","from":"a","to":"b","text":"Link"},
                         {"id":"bc","from":"b","to":"c","text":"Next"}]}
        original, layout, _ = normalize(spec)
        feedback = {"edgeId":"ab", "labelSpace":{"variants":[{"widthIn":.8,"heightIn":.3}],
                    "supportSegments":[{"from":[0,0],"to":[0,.4],"lengthIn":.4}]}}
        with WindowsFont("Microsoft YaHei") as font:
            measured = measure_labels(original["edges"], font)
            before, _ = place_intent(original, layout, font, measured, 2.5, .48, .4, False)
            details = {}
            after, _ = place_intent(original, layout, font, measured, 2.5, .48, .4, False,
                                    trial=details, space_feedback=feedback)
        nodes0 = {n["id"]:n for n in before["nodes"]}
        nodes1 = {n["id"]:n for n in after["nodes"]}
        def gap(nodes, first, second):
            return nodes[second]["y"] - nodes[first]["y"] - nodes[first]["h"]
        self.assertGreaterEqual(gap(nodes1,"a","b") - gap(nodes0,"a","b"), .26 - 1e-7)
        self.assertAlmostEqual(gap(nodes1,"b","c"), gap(nodes0,"b","c"))
        self.assertEqual(details["labelSpacingRepair"]["edgeId"], "ab")
        group = after["groups"][0]
        self.assertLessEqual(nodes1["c"]["y"] + nodes1["c"]["h"], group["y"] + group["h"])

    def test_track_conflict_expands_only_the_affected_unlocked_group_rank(self):
        spec = {"schema":"visio.diagram/1.0", "page":{},
                "layout":{"mode":"intent", "direction":"down", "groups":[
                    {"id":"group", "title":"Group", "members":["a","b","c"]}]},
                "nodes":[{"id":key,"text":key} for key in ("a","b","c")],
                "edges":[{"id":"ab","from":"a","to":"b"}, {"id":"bc","from":"b","to":"c"}]}
        original, layout, _ = normalize(spec)
        conflict = {"trackConflict":{"axis":"y", "edges":["ab","bc"], "requiredIn":.07,
                    "corridor":{"availableWidthIn":.4,"requiredWidthIn":.6}}}
        with WindowsFont("Microsoft YaHei") as font:
            before, _ = place_intent(original, layout, font, {}, 2.5, .48, .4, False)
            details = {}
            spacing = track_spacing_repair(original, [["a"],["b"],["c"]], False, conflict)
            feedback = {**conflict, "componentKey":"group", "selectedTrackSpacing":spacing}
            after, _ = place_intent(original, layout, font, {}, 2.5, .48, .4, False,
                                    trial=details, space_feedback=feedback)
        n0 = {n["id"]:n for n in before["nodes"]}
        n1 = {n["id"]:n for n in after["nodes"]}
        gap = lambda ns,a,b: ns[b]["y"]-ns[a]["y"]-ns[a]["h"]
        self.assertAlmostEqual(gap(n1,"a","b")-gap(n0,"a","b"), .34)
        self.assertAlmostEqual(gap(n1,"b","c"),gap(n0,"b","c"))
        self.assertEqual(details["trackSpacingRepair"]["edgeId"], "ab")
        ranks = [["a"],["b"],["c"]]
        locked = {**original, "nodes":[dict(n, position={"x":1,"y":1}) if n["id"]=="a" else n for n in original["nodes"]]}
        self.assertIsNone(track_spacing_repair(locked, ranks, False, conflict))
        self.assertIsNone(track_spacing_repair(original, ranks, True, conflict))

    def test_track_conflict_uses_the_reported_corridor_for_a_long_edge(self):
        original = {"nodes":[{"id":key} for key in ("a","b","c")],
                    "edges":[{"id":"ac","from":"a","to":"c"}]}
        positions = {key:{"y":i*2.,"h":1.} for i,key in enumerate(("a","b","c"))}
        conflict = {"trackConflict":{"axis":"y", "edges":["ac"], "requiredIn":.07,
                    "corridor":{"wallsIn":[1.,2.],"availableWidthIn":1.,"requiredWidthIn":1.1}}}
        spacing = track_spacing_repair(original, [["a"],["b"],["c"]], False, conflict, positions)
        self.assertEqual(spacing["gapAfterRank"], 0)
        self.assertAlmostEqual(spacing["extraGapIn"], .24)

    def test_external_edge_repair_requires_a_matching_local_corridor(self):
        original = {"nodes":[{"id":key} for key in ("a","b","c","external")],
                    "edges":[{"id":"ea","from":"external","to":"a"}]}
        positions = {key:{"y":i*2.,"h":1.} for i,key in enumerate(("a","b","c"))}
        conflict = {"trackConflict":{"axis":"y", "edges":["ea"], "requiredIn":.07,
                    "corridor":{"wallsIn":[1.,2.],"availableWidthIn":1.,"requiredWidthIn":1.1}}}
        spacing = track_spacing_repair(original, [["a"],["b"],["c"]], False, conflict, positions)
        self.assertEqual(spacing["gapAfterRank"], 0)
        conflict["trackConflict"]["corridor"]["wallsIn"] = [10.,11.]
        self.assertIsNone(track_spacing_repair(original, [["a"],["b"],["c"]], False, conflict, positions))

    def test_cross_group_label_repair_keeps_existing_track_spacing(self):
        spec = {"schema":"visio.diagram/1.0", "page":{},
                "layout":{"mode":"intent", "direction":"down", "groups":[
                    {"id":"first", "title":"First", "members":["a","b"]},
                    {"id":"second", "title":"Second", "members":["c","d"]}]},
                "nodes":[{"id":key,"text":key} for key in ("a","b","c","d")],
                "edges":[{"id":"ab","from":"a","to":"b"},
                         {"id":"bc","from":"b","to":"c","text":"Link"},
                         {"id":"cd","from":"c","to":"d"}]}
        original, layout, _ = normalize(spec)
        carried = {"componentKey":"first", "edgeId":"ab", "action":"rankApproach",
                   "gapAfterRank":0, "extraGapIn":.35, "amountKind":"TRACK_CLEARANCE"}
        feedback = {"edgeId":"bc", "carriedSpacing":[carried],
                    "labelSpace":{"variants":[{"widthIn":.8,"heightIn":.3}],
                                  "supportSegments":[{"from":[0,0],"to":[0,.4],"lengthIn":.4}]}}
        with WindowsFont("Microsoft YaHei") as font:
            measured = measure_labels(original["edges"], font)
            before, _ = place_intent(original, layout, font, measured, 2.5, .48, .4, False)
            trial = {}
            after, _ = place_intent(original, layout, font, measured, 2.5, .48, .4, False,
                                    trial=trial, space_feedback=feedback)
        first = {n["id"]:n for n in before["nodes"]}
        second = {n["id"]:n for n in after["nodes"]}
        gap = lambda ns,a,b: ns[b]["y"]-ns[a]["y"]-ns[a]["h"]
        self.assertAlmostEqual(gap(second,"a","b")-gap(first,"a","b"), .35)
        self.assertGreaterEqual(gap(second,"b","c")-gap(first,"b","c"), .26-1e-7)
        self.assertEqual({s["componentKey"] for s in trial["spacingRepairs"]}, {"first","__outer__"})

    def test_dense_label_feedback_reserves_other_measured_main_labels(self):
        spec = {"schema":"visio.diagram/1.0", "page":{},
                "layout":{"mode":"intent", "direction":"down", "groups":[
                    {"id":"first", "title":"First", "members":["a","b"]},
                    {"id":"second", "title":"Second", "members":["c","d"]}]},
                "nodes":[{"id":key,"text":key} for key in ("a","b","c","d")],
                "edges":[{"id":"ab","from":"a","to":"b","text":"First link"},
                         {"id":"bc","from":"b","to":"c","text":"Second link"},
                         {"id":"cd","from":"c","to":"d","text":"Third link"}]}
        original, layout, _ = normalize(spec)
        feedback = {"edgeId":"bc", "preallocateLabels":True,
                    "labelSpace":{"variants":[{"widthIn":.8,"heightIn":.3}],"supportSegments":[]}}
        with WindowsFont("Microsoft YaHei") as font:
            trial = {}
            scene, _ = place_intent(original, layout, font, measure_labels(original["edges"],font),
                                    2.5, .48, .4, False, trial=trial, space_feedback=feedback)
        self.assertEqual({s["componentKey"] for s in trial["spacingRepairs"]}, {"first","second","__outer__"})
        self.assertEqual({n["id"] for n in scene["nodes"]}, {"a","b","c","d"})
        self.assertEqual({e["id"] for e in scene["edges"]}, {"ab","bc","cd"})


if __name__ == "__main__":
    unittest.main()
