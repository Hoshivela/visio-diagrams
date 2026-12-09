"""Task 3 controls for the fold contract and movable label feedback."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from visio_core import GenerationConfig, generate
from visio_core.contracts import normalize
from visio_core.delivery_layout import check_workflow_alignment
from visio_core.errors import GenerationError
from visio_core.intent_layout import arrange, ranked
from visio_core.reading_bands import (arrange_bands, band_eligible, check_band_order, compact_envelope,
                                     compact_gaps, cut_options)
from visio_core.workflow_alignment import workflow_rules


def edge(key, source, target, **fields):
    return {"id": key, "from": source, "to": target, **fields}


def linear(count):
    return {"schema": "visio.diagram/1.0", "layout": {"mode": "intent", "direction": "down"}, "page": {},
            "nodes": [{"id": f"n{i}", "text": f"步骤{i}", "size": {"width": 1.45, "height": .86}}
                      for i in range(count)],
            "edges": [edge(f"e{i}", f"n{i}", f"n{i+1}") for i in range(count-1)]}


def parallel_tracks():
    spec = linear(10)
    spec["layout"]["parallel"] = [["a", "b"], ["c", "d"]]
    spec["nodes"][2:4] = [{"id": key, "text": key, "size": {"width": 1.45, "height": .86}}
                           for key in ("a", "b", "c", "d")]
    spec["edges"][1:4] = [edge("fork-a", "n1", "a"), edge("fork-b", "n1", "b"),
                           edge("track-a", "a", "c"), edge("track-b", "b", "d"),
                           edge("join-a", "c", "n4"), edge("join-b", "d", "n4")]
    return spec


class FoldControls(unittest.TestCase):
    def test_ordinary_role_port_and_null_inputs_keep_allowed_folding(self):
        base = linear(8)
        for fields in ({}, {"text": "交接"}, {"role": "auxiliary"}, {"fromPort": "bottom"}, {"route": None},
                       {"label": None}):
            spec = deepcopy(base)
            spec["edges"][0].update(fields)
            original, layout, _ = normalize(spec)
            with self.subTest(fields=fields):
                self.assertTrue(band_eligible(original, layout))
        base["edges"].append(edge("back", "n7", "n1", role="feedback"))
        original, layout, _ = normalize(base)
        self.assertTrue(band_eligible(original, layout))
        for constraint in ({"position": {"x": 1, "y": 1}}, {"draft": {"position": {"x": 1, "y": 1}}}):
            spec = deepcopy(base)
            spec["nodes"][0].update(constraint)
            original, layout, _ = normalize(spec)
            self.assertFalse(band_eligible(original, layout))

    def test_general_multi_node_boundary_records_actual_transfers_and_strips(self):
        ranks = [["start"], ["fork"], ["a", "b"], ["c", "d"], ["join"], ["end"]]
        edges = [edge("first", "start", "fork"), edge("fa", "fork", "a"), edge("fb", "fork", "b"),
                 edge("ac", "a", "c"), edge("ad", "a", "d"), edge("bc", "b", "c"),
                 edge("cj", "c", "join"), edge("dj", "d", "join"), edge("last", "join", "end"),
                 edge("long", "start", "end"), edge("return", "d", "fork", role="feedback")]
        items = {n: {"w": 1.2, "h": .55} for rank in ranks for n in rank}
        _, _, bands = arrange_bands(items, ranks, edges, False, .32, .27, {}, 2, arrange)
        cut = bands[1]["cut"]
        self.assertEqual(cut["type"], "general")
        self.assertEqual(cut["outgoing"], ["a", "b"])
        self.assertEqual(cut["incoming"], ["c", "d"])
        self.assertEqual([row["id"] for row in cut["transferEdges"]], ["ac", "ad", "bc"])
        self.assertCountEqual(cut["crossingEdges"], ["ac", "ad", "bc", "long", "return"])
        check_band_order(items, [(e["from"], e["to"]) for e in edges if e.get("role") != "feedback"], bands, False)
        strip_edges = [e for e in edges if e["id"] not in {"ad", "bc"}]
        strip_edges.append(edge("bd", "b", "d"))
        rules = workflow_rules({"layout": {"mode": "intent", "parallel": [["a", "b"], ["c", "d"]]},
                                "nodes": [{"id": n} for n in items], "edges": strip_edges}, ranks)
        self.assertTrue(rules["columns"])
        self.assertNotIn(3, cut_options(ranks, strip_edges, rules["strips"], {}, False))

    def test_single_bridge_with_later_reverse_extending_before_first_axis(self):
        ranks = [[f"n{i}"] for i in range(6)]
        items = {rank[0]: {"w": 1.2, "h": h} for rank, h in zip(ranks, (1.75, 1.75, .75, .75, .75, .75))}
        edges = linear(6)["edges"]
        _, _, bands = arrange_bands(items, ranks, edges, False, .32, .27, {}, 2, arrange)
        self.assertEqual(bands[1]["ranks"], ranks[2:])
        self.assertEqual(bands[1]["cut"]["type"], "singleBridge")
        self.assertEqual(bands[1]["direction"], "up")
        self.assertGreater(items["n0"]["y"], items["n5"]["y"])
        center = lambda n: items[n]["y"] + items[n]["h"] / 2
        self.assertAlmostEqual(center("n1"), center("n2"))
        check_band_order(items, [(e["from"], e["to"]) for e in edges], bands, False)

    def test_parallel_spine_uses_only_the_relationships_at_each_cut(self):
        for role, locked in ((None, False), ("feedback", False), (None, True), ("auxiliary", True)):
            with self.subTest(role=role, locked=locked):
                spec = parallel_tracks()
                if role == "feedback":
                    spec["edges"].append(edge("extra", "n9", "n8", role=role))
                if role == "auxiliary":
                    spec["edges"].append(edge("extra", "n6", "n8", role=role))
                if locked:
                    spec["edges"][0].update(fromPort="bottom", toPort="top")
                    next(e for e in spec["edges"] if e["id"] == "e4").update(fromPort="right", toPort="left")
                original, layout, _ = normalize(spec)
                pairs = [(e["from"], e["to"]) for e in original["edges"] if e["role"] == "main"]
                ranks = ranked([n["id"] for n in original["nodes"]], pairs, layout["parallel"])
                rules = workflow_rules(original, ranks)
                self.assertEqual(rules["columns"], [["a", "c"], ["b", "d"]])
                cuts = cut_options(ranks, original["edges"], rules["strips"], {}, False)
                self.assertEqual(cuts[5]["type"], "singleBridge")
                self.assertEqual(cuts[5]["crossingEdges"], ["e4"])
                self.assertNotIn(3, cuts)  # A turn would split both required columns.
                if role == "auxiliary":
                    self.assertEqual(cuts[7]["type"], "general")
                    self.assertCountEqual(cuts[7]["crossingEdges"], ["e6", "extra"])

    def test_parallel_columns_with_a_long_main_edge_admit_a_real_general_cut(self):
        spec = parallel_tracks()
        spec["edges"].extend([edge("back", "n9", "n8", role="feedback"),
                              edge("shortcut", "n0", "n9", role="main")])
        original, layout, _ = normalize(spec)
        pairs = [(e["from"], e["to"]) for e in original["edges"] if e["role"] == "main"]
        ranks = ranked([n["id"] for n in original["nodes"]], pairs, layout["parallel"])
        rules = workflow_rules(original, ranks)
        cuts = cut_options(ranks, original["edges"], rules["strips"], {}, False)
        self.assertNotIn(3, cuts)
        self.assertEqual(cuts[5]["type"], "general")
        self.assertCountEqual(cuts[5]["crossingEdges"], ["e4", "shortcut"])
        self.assertEqual(cuts[5]["transferEdges"], [edge("e4", "n4", "n5")])
        items = {n["id"]: {"id": n["id"], "w": n["size"]["width"], "h": n["size"]["height"]}
                 for n in original["nodes"]}
        _, _, bands = arrange_bands(items, ranks, original["edges"], False, .32, .27, {}, 2, arrange,
                                    strips=rules["strips"], protected_spine=rules["spine"])
        self.assertEqual(bands[1]["cut"], cuts[5])
        self.assertTrue(all(band["protectedSpine"] for band in bands))
        placement = {"direction": "down", "blockRanks": ranks, "readingBands": bands}
        scene = {"nodes": list(items.values())}
        alignment = check_workflow_alignment(scene, original, placement)
        self.assertEqual(alignment["status"], "PASS")
        self.assertLessEqual({"spine", "column", "bandParallel", "bandCut"},
                             {c["kind"] for c in alignment["checks"]})

        shifted = deepcopy(scene)
        next(n for n in shifted["nodes"] if n["id"] == "c")["x"] += .05
        with self.assertRaises(GenerationError) as bad_column:
            check_workflow_alignment(shifted, original, placement)
        self.assertTrue(any(c["kind"] == "column" for c in bad_column.exception.diagnostic["details"]["violations"]))

        incomplete = deepcopy(placement)
        incomplete["readingBands"][1]["cut"]["crossingEdges"].remove("shortcut")
        with self.assertRaises(GenerationError) as omitted_edge:
            check_workflow_alignment(scene, original, incomplete)
        self.assertTrue(any(c.get("reason") == "BAND_CROSSING_RELATION_MISMATCH"
                            for c in omitted_edge.exception.diagnostic["details"]["violations"]))

    def test_compact_envelope_shifts_general_cuts_and_keeps_bridge_group(self):
        items = {"a": {"x": 0., "w": 2.}, "b": {"x": 5., "w": 3.}, "c": {"x": 6., "w": 1.},
                 "d": {"x": 7., "w": 2.}}
        bands = [{"ranks": [["a"]], "cut": None}, {"ranks": [["b"]], "cut": {"type": "general"}},
                 {"ranks": [["c"]], "cut": {"type": "singleBridge"}},
                 {"ranks": [["d"]], "cut": {"type": "general"}}]
        compact_envelope(items, bands, "x", "w")
        self.assertEqual(min(n["x"] for n in items.values()), 5.)
        self.assertEqual(max(n["x"] + n["w"] for n in items.values()), 8.)
        self.assertEqual(items["b"]["x"] + items["b"]["w"] / 2, items["c"]["x"] + items["c"]["w"] / 2)

    def test_compact_label_gaps_are_local_to_actual_edges(self):
        ranks = [["a"], ["b", "c"], ["d"], ["e"]]
        edges = [edge("approach", "a", "b"), edge("siblings", "b", "c"), edge("far", "a", "e")]
        measured = {"approach": [{"width": .86, "height": .19, "text": "进一步检查"}],
                    "siblings": [{"width": .58, "height": .34, "text": "移交\n复核"}],
                    "far": [{"width": 2., "height": .19, "text": "说明"}]}
        along, across = compact_gaps(ranks, edges, measured, True, .32, .27)
        self.assertEqual(set(along), {0})
        self.assertAlmostEqual(along[0], .965)
        self.assertEqual(set(across), {1})
        self.assertAlmostEqual(across[1], .48)

    def generate(self, spec, **options):
        with TemporaryDirectory(prefix="visio-task3-band-") as temp:
            path = Path(temp) / "test.vsdx"
            report = generate(spec, path, config=GenerationConfig(time_budget_seconds=22., **options))
            self.assertEqual(report["status"], "GENERATED", report["diagnostics"])
            self.assertEqual(report["checks"]["vsdx"]["status"], "PASS")
            scene = json.loads(path.with_suffix(".planned.json").read_bytes())
        return report, scene

    def test_formal_generation_routes_roles_text_ports_and_long_edge_in_general_fold(self):
        spec = linear(12)
        spec["page"]["splitPolicy"] = "auto"
        spec["edges"][0].update(text="登记", fromPort="bottom", toPort="top", route=None, label=None,
                                lineColor="#2e8b57")
        spec["edges"].extend([edge("fb", "n8", "n5", role="feedback", dashed=True, lineColor="#E8821C"),
                              edge("aux", "n3", "n9", role="auxiliary"), edge("long", "n0", "n11")])
        report, scene = self.generate(spec)
        self.assertEqual(report["page_fit"]["tier"], "A4_PORTRAIT")
        self.assertEqual(report["checks"]["workflowAlignment"]["status"], "PASS")
        cut = report["placement"]["readingBands"][1]["cut"]
        self.assertEqual(cut["type"], "general")
        self.assertCountEqual(cut["crossingEdges"], ["fb", "aux", "e5", "long"])
        self.assertEqual(report["checks"]["vsdx"]["gluedEndpoints"], 2 * len(spec["edges"]))
        routed = {e["id"]: e for e in scene["edges"]}
        self.assertEqual(routed["fb"]["role"], "feedback")
        self.assertEqual(routed["fb"]["lineColor"], "#E8821C")
        self.assertTrue(routed["fb"]["dashed"])
        self.assertEqual(routed["aux"]["role"], "auxiliary")
        self.assertEqual([routed["e0"][k] for k in ("fromPort", "toPort", "text")], ["bottom", "top", "登记"])
        self.assertEqual(routed["e0"]["lineColor"], "#2E8B57")

    def test_formal_parallel_and_columns_fold_with_feedback_and_locked_ports(self):
        spec = parallel_tracks()
        spec["edges"][0].update(text="登记", fromPort="bottom", toPort="top")
        next(e for e in spec["edges"] if e["id"] == "e6").update(fromPort="bottom", toPort="top")
        spec["edges"].append(edge("back", "n9", "n8", role="feedback"))
        report, scene = self.generate(spec, paper_orientation="portrait")
        self.assertEqual(report["checks"]["scene"]["textFit"], "WINDOWS_FONT_METRICS")
        self.assertEqual(report["checks"]["scene"]["labels"], 1)
        self.assertEqual(report["checks"]["vsdx"]["gluedEndpoints"], 2 * len(spec["edges"]))
        self.assertEqual(report["page_fit"]["tier"], "A4_PORTRAIT")
        alignment = report["checks"]["workflowAlignment"]
        self.assertEqual(alignment["status"], "PASS")
        self.assertTrue({"spine", "column", "bandTurn", "bandParallel"} <= {c["kind"] for c in alignment["checks"]})
        first, second = report["placement"]["readingBands"]
        self.assertEqual(first["protectedStrips"], [[["a", "b"], ["c", "d"]]])
        self.assertEqual(second["direction"], "up")
        self.assertEqual(second["cut"]["crossingEdges"], ["e4"])
        self.assertEqual(second["cut"]["transferEdges"], [edge("e4", "n4", "n5")])
        self.assertCountEqual([(e["id"], e["from"], e["to"], e.get("role", "main")) for e in spec["edges"]],
                              [(e["id"], e["from"], e["to"], e["role"]) for e in scene["edges"]])
        nodes = {node["id"]: node for node in scene["nodes"]}
        registered = next(e for e in scene["edges"] if e["id"] == "e0")
        self.assertEqual([registered[k] for k in ("fromPort", "toPort", "text")], ["bottom", "top", "登记"])
        self.assertAlmostEqual(registered["routePoints"][0][1], nodes["n0"]["y"] + nodes["n0"]["h"])
        self.assertAlmostEqual(registered["routePoints"][-1][1], nodes["n1"]["y"])
        reverse = next(e for e in scene["edges"] if e["id"] == "e6")
        self.assertGreater(nodes["n6"]["y"], nodes["n7"]["y"])
        self.assertEqual([reverse[k] for k in ("fromPort", "toPort")], ["bottom", "top"])
        self.assertAlmostEqual(reverse["routePoints"][0][1], nodes["n6"]["y"] + nodes["n6"]["h"])
        self.assertAlmostEqual(reverse["routePoints"][-1][1], nodes["n7"]["y"])

    def test_formal_label_failure_feedback_repairs_movable_inputs(self):
        label = "条件满足\n再次核实\n完成附件\n转到下一步"
        spec = {"schema": "visio.diagram/1.0", "layout": {"mode": "intent", "direction": "down"}, "page": {},
                "nodes": [{"id": "decision", "kind": "diamond", "text": "继续？",
                           "size": {"width": 3., "height": .86}},
                          {"id": "action", "size": {"width": 5., "height": .7}}],
                "edges": [edge("branch", "decision", "action", fromPort="bottom", toPort="top", text=label)]}
        report, scene = self.generate(spec)
        placement = report["placement"]
        self.assertTrue(any(trial.get("failure", {}).get("code") == "LABEL_NO_SPACE"
                            for trial in placement["attempts"]))
        repair = placement["labelSpacingRepair"]
        self.assertEqual(repair["edgeId"], "branch")
        self.assertEqual(repair["action"], "rankApproach")
        self.assertGreater(repair["extraGapIn"], 0)
        routed = scene["edges"][0]
        self.assertEqual(routed["text"], label)
        self.assertEqual(routed["fromPort"], "bottom")
        self.assertEqual(routed["toPort"], "top")
        self.assertGreater(routed["routePoints"][-1][1] - routed["routePoints"][0][1], .63)


if __name__ == "__main__":
    unittest.main()
