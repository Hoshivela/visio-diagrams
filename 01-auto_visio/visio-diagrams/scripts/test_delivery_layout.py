"""Regression coverage for physical display size and constrained candidate selection."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from visio_core.contracts import normalize
from visio_core.delivery_layout import diagnose, page_metrics, validate_target
from visio_core.errors import GenerationError
from visio_core.intent_layout import ranked, resolve_intent, same_size_branch_trial
from visio_core.service import generate, resolve
from visio_core.text_layout import WindowsFont


def target(width=None, height=None, floor=None):
    return SimpleNamespace(target_width_mm=width, target_height_mm=height, min_font_pt=floor, color_fill="spec")


class TestDeliveryLayout(unittest.TestCase):
    def test_display_scale(self):
        page = {"width": 10, "height": 8}
        self.assertAlmostEqual(page_metrics(page, target(127))["scale"], .5)
        self.assertAlmostEqual(page_metrics(page, target(254, 50.8))["scale"], .25)
        self.assertAlmostEqual(page_metrics(page, target(height=406.4))["scale"], 2.)
        self.assertIsNone(page_metrics(page, target())["scale"])
        for bad in (target(floor=9), target(float("nan")), target(-1), target(True)):
            with self.assertRaises(GenerationError):
                validate_target(bad)

    def test_preserved_hard_size_and_display_conflict(self):
        source = {"schema": "visio.diagram/1.0", "layout": {"mode": "intent"},
                  "page": {"width": 14, "height": 5}, "edges": [],
                  "nodes": [{"id": "a", "text": "A", "fontSize": 12,
                             "size": {"width": 6, "height": 2}, "position": {"x": 1, "y": 1}}]}
        original, layout, _ = normalize(source)
        config = target(160, floor=9)
        with WindowsFont("Microsoft YaHei") as font:
            work, placement, _ = resolve_intent(original, layout, font, config, {})
            diag = diagnose(work, original, config, placement, font)
        self.assertEqual([work["nodes"][0][k] for k in ("x", "y", "w", "h")], [1, 1, 6, 2])
        self.assertEqual(diag["space"]["sparseNodes"][0]["hardSize"], {"width": 6, "height": 2})
        self.assertEqual(diag["conflicts"][0]["fixedPageIn"], {"width": 14})
        self.assertAlmostEqual(diag["minimumEffectivePt"], 12*160/(14*25.4))

    def test_page_title_participates_in_candidate_font_floor(self):
        source = {"schema": "visio.diagram/1.0", "layout": {"mode": "intent"},
                  "page": {"width": 8, "height": 4, "title": "Series QA", "titleFontSize": 6},
                  "nodes": [{"id": "check", "text": "Review"}], "edges": []}
        original, layout, _ = normalize(source)
        config = target(203.2, floor=9)
        with WindowsFont("Microsoft YaHei") as font:
            scene, placement, _ = resolve_intent(original, layout, font, config, {})
            report = diagnose(scene, original, config, placement, font)
        self.assertEqual(report["belowTargetCount"], 1)
        self.assertEqual(report["conflicts"][0]["affected"][0]["id"], "diagram_title")
        for attempt in placement["attempts"]:
            if "minimumEffectivePt" in attempt:
                self.assertAlmostEqual(attempt["minimumEffectivePt"], 6)

    def test_target_search_after_clean_routes(self):
        # Independent groups are all in one rank; the default full-width row
        # has zero route defects but fails the physical reading threshold.
        ids = ["one", "two", "three", "four"]
        source = {"schema": "visio.diagram/1.0", "layout": {"mode": "intent", "direction": "down",
                  "groups": [{"id": "g-" + k, "title": k, "members": [k]} for k in ids]},
                  "page": {}, "nodes": [{"id": k, "text": k, "detail": "A measured line of text"} for k in ids],
                  "edges": []}
        original, layout, _ = normalize(source)
        with WindowsFont("Microsoft YaHei") as font:
            _, record, _ = resolve_intent(original, layout, font, target(160, floor=9), {})
        first = record["attempts"][0]
        winner = record["attempts"][record["selection"]["selectedAttempt"] - 1]
        self.assertEqual(first["routeQuality"][:4], (0, 0, 0, 0))
        self.assertGreater(winner["minimumEffectivePt"], first["minimumEffectivePt"])
        self.assertLessEqual(record["selection"]["attemptCount"], 10)

    def test_flat_auto_spacing_competes_at_requested_width(self):
        source = {"schema": "visio.diagram/1.0", "layout": {"mode": "auto", "direction": "right"},
                  "page": {}, "nodes": [{"id": k, "text": k} for k in ("a", "b", "c")],
                  "edges": [{"id": "ab", "from": "a", "to": "b"}, {"id": "bc", "from": "b", "to": "c"}]}
        original, layout, _ = normalize(source)
        with WindowsFont("Microsoft YaHei") as font:
            _, record, _ = resolve(original, layout, "g4-grid", False, font, target(100, floor=9),
                                   {"diagnostics": []})
        first, second = record["attempts"]
        self.assertGreater(second["minimumEffectivePt"], first["minimumEffectivePt"])
        self.assertEqual(record["selection"]["selectedAttempt"], 2)

    def test_successor_alignment_preserves_declared_peers(self):
        # The two peer lists have opposite business priorities. Sort whole
        # lists by predecessor alignment without reordering either list.
        ids = ["a", "b", "c1", "c2", "d1", "d2"]
        self.assertEqual(ranked(ids, [("a", "d1"), ("b", "c1")],
                                [["c2", "c1"], ["d2", "d1"]], True),
                         [["a", "b"], ["d2", "d1", "c2", "c1"]])

    def test_local_recheck_uses_only_winning_size_after_route_defect(self):
        compact = (1.45, .30, .22, False, None)
        wide = (3.15, .34, .18, False, 2)
        candidates = [(compact, True), (wide, False)]
        rows = [{"routeQuality": (0, 0, 0, 0, 0, 0)}, {}]
        for crossings, detours, expected in [(1, 0, [(wide, False)]), (0, 1, [(wide, False)]),
                                               (0, 0, [])]:
            rows[1]["routeQuality"] = (crossings, 0, 0, detours, 0, 0)
            self.assertEqual(list(same_size_branch_trial(candidates, rows, 2)), expected)
        rows[0]["routeQuality"] = (1, 0, 0, 0, 0, 0)
        self.assertEqual(list(same_size_branch_trial(candidates, rows, 1)), [])

    def test_branch_alignment_produces_straight_routes(self):
        source = {"schema": "visio.diagram/1.0", "layout": {"mode": "intent", "direction": "down"},
                  "page": {}, "nodes": [{"id": k, "text": k} for k in "abcd"],
                  "edges": [{"id": a + b, "from": a, "to": b} for a, b in [("a", "d"), ("b", "c")]]}
        original, layout, _ = normalize(source)
        with WindowsFont("Microsoft YaHei") as font:
            work, record, _ = resolve_intent(original, layout, font, target(), {})
        route = work["_routingValidation"]
        self.assertEqual((route["plannedEdges"], route["crossings"], route["totalBends"]), (2, 0, 0))
        self.assertIn("branchOrder", record["attempts"][record["selection"]["selectedAttempt"] - 1])

    def test_fitted_title_candidate_uses_real_wrapping(self):
        nodes = [{"id": "a", "text": "样本 QA-2026\n复核标签与编号"},
                 {"id": "b", "text": "温度记录 QA-2026-11 复核"},
                 {"id": "c", "text": "归档 QA release candidate 2026 mixed approval"},
                 {"id": "d", "kind": "text", "text": ""}]
        source = {"schema": "visio.diagram/1.0", "layout": {"mode": "intent", "direction": "down"},
                  "page": {}, "nodes": nodes, "edges": []}
        original, layout, _ = normalize(source)
        with WindowsFont("Microsoft YaHei") as font:
            work, record, _ = resolve_intent(original, layout, font, target(160, floor=9), {})
        selected = record["attempts"][record["selection"]["selectedAttempt"] - 1]
        self.assertGreater(selected["minimumEffectivePt"], record["attempts"][0]["minimumEffectivePt"])
        self.assertIn("titleWidthLimitIn", selected)
        for before, after in zip(nodes, work["nodes"]):
            self.assertEqual(after.get("sourceText", after["text"]), before["text"])
            self.assertEqual(after.get("fontSize", 11), 11)


def branched_workflow(direction):
    # A three-way fork with unequal labels, then a two-lane correction loop.
    # Reverse the declaration order in the second row to separate identity
    # of the business branches from their order in the JSON.
    labels = {
        "open": "启动", "fetch": "读取申请", "choose": "选择办理项目",
        "audit": "核查历史记录", "assign": "分派", "index": "登记",
        "archive": "归档", "review": "审查提交结果", "decision": "需要返工？",
        "return": "将审查意见逐项发送至申请人", "accept": "批准",
        "record": "记录办理结论", "revise": "修改", "finish": "出具报告",
    }
    details = {"audit": "按编号检索并逐条核对本次申请的历史记录和所需材料", "index": "登记材料"}
    nodes = []
    for key, label in labels.items():
        node = {"id": key, "text": label, "kind": "diamond" if key == "decision" else "box"}
        if key in details:
            node["detail"] = details[key]
        nodes.append(node)
    pairs = [
        ("open", "fetch"), ("fetch", "choose"),
        ("choose", "audit"), ("choose", "assign"), ("choose", "index"),
        ("audit", "archive"), ("archive", "review"), ("assign", "review"), ("index", "review"),
        ("review", "decision"), ("decision", "return"), ("decision", "accept"),
        ("return", "revise"), ("accept", "record"), ("record", "finish"),
    ]
    edges = [{"id": a + "-" + b, "from": a, "to": b, "role": "main"} for a, b in pairs]
    edges.append({"id": "resubmit", "from": "revise", "to": "review", "role": "feedback"})
    return {"schema": "visio.diagram/1.0", "page": {}, "nodes": nodes, "edges": edges,
            "layout": {"mode": "intent", "direction": direction,
                       "parallel": [["audit", "assign", "index"]]}}


class TestWorkflowAlignment(unittest.TestCase):
    def generate_scene(self, spec):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "workflow.vsdx"
            report = generate(spec, output)
            self.assertEqual(report["status"], "GENERATED", report["diagnostics"])
            return json.loads(output.with_suffix(".planned.json").read_text(encoding="utf-8")), report

    def test_fork_spine_and_successive_branch_columns(self):
        for direction in ("down", "right"):
            for fixed_page in (False, True):
                with self.subTest(direction=direction, fixed_page=fixed_page):
                    spec = branched_workflow(direction)
                    if fixed_page:
                        spec["page"].update(width=24, height=14)
                    scene, report = self.generate_scene(spec)
                    nodes = {node["id"]: node for node in scene["nodes"]}
                    axis, extent = ("x", "w") if direction == "down" else ("y", "h")
                    turn_axis, turn_extent = ("y", "h") if direction == "down" else ("x", "w")

                    def center(key):
                        return nodes[key][axis] + nodes[key][extent] / 2

                    spine = ("open", "fetch", "choose", "assign", "archive", "review", "decision", "finish")
                    bands = report["placement"].get("readingBands", [])
                    if fixed_page:
                        self.assertFalse(bands)
                    if bands:
                        # Each band keeps its centerline and each cut must
                        # describe the actual crossing and adjacent transfers.
                        band_of = {key: index for index, band in enumerate(bands)
                                   for row in band["ranks"] for key in row}
                        for index, band in enumerate(bands):
                            members = [key for row in band["ranks"] for key in row if key in spine]
                            for key in members[1:]:
                                self.assertAlmostEqual(center(key), center(members[0]), places=5, msg=key)
                            if not index:
                                self.assertIsNone(band["cut"])
                                continue
                            previous = bands[index-1]["ranks"]
                            before, after = previous[-1], band["ranks"][0]
                            crossing = [e for e in spec["edges"]
                                        if (band_of[e["from"]] < index) != (band_of[e["to"]] < index)]
                            transfers = [{k: e[k] for k in ("id", "from", "to")} for e in crossing
                                         if e["role"] == "main" and e["from"] in before and e["to"] in after]
                            cut = band["cut"]
                            self.assertEqual(cut["outgoing"], before)
                            self.assertEqual(cut["incoming"], after)
                            self.assertCountEqual(cut["crossingEdges"], [e["id"] for e in crossing])
                            self.assertEqual(cut["transferEdges"], transfers)
                            if len(crossing) == len(transfers) == len(before) == len(after) == 1:
                                self.assertEqual(cut["type"], "singleBridge")
                                a, b = (nodes[transfers[0][end]] for end in ("from", "to"))
                                self.assertAlmostEqual(a[turn_axis] + a[turn_extent] / 2,
                                                       b[turn_axis] + b[turn_extent] / 2, places=5)
                            else:
                                self.assertEqual(cut["type"], "general")
                                outgoing_end = max(nodes[k][axis] + nodes[k][extent] for row in previous for k in row)
                                incoming_start = min(nodes[k][axis] for row in band["ranks"] for k in row)
                                self.assertGreater(incoming_start, outgoing_end)
                    else:
                        for key in spine[1:]:
                            self.assertAlmostEqual(center(key), center(spine[0]), places=5, msg=key)
                    self.assertLess(center("audit"), center("assign"))
                    self.assertLess(center("assign"), center("index"))
                    for first, second in (("return", "revise"), ("accept", "record")):
                        self.assertAlmostEqual(center(first), center(second), places=5)
                    self.assertGreater(abs(center("return") - center("accept")), .1)
                    for peers in (("audit", "assign", "index"), ("return", "accept", "record", "revise")):
                        for key in peers[1:]:
                            for dim in ("w", "h"):
                                self.assertAlmostEqual(nodes[key][dim], nodes[peers[0]][dim], places=5, msg=key)
                    self.assertEqual(report["checks"]["workflowAlignment"]["status"], "PASS")

    def test_unequal_authored_peer_sizes_are_preserved(self):
        spec = {
            "schema": "visio.diagram/1.0", "page": {},
            "layout": {"mode": "intent", "parallel": [["large", "small"]]},
            "nodes": [{"id": "start", "text": "开始"},
                      {"id": "large", "text": "甲", "size": {"width": 3, "height": 1.2}},
                      {"id": "small", "text": "乙", "size": {"width": 1.5, "height": .6}}],
            "edges": [{"id": k + "-path", "from": "start", "to": k} for k in ("large", "small")],
        }
        scene, _ = self.generate_scene(spec)
        actual = {n["id"]: (n["w"], n["h"]) for n in scene["nodes"]}
        self.assertEqual(actual["large"], (3., 1.2))
        self.assertEqual(actual["small"], (1.5, .6))

    def test_fixed_page_reports_relaxed_alignment_in_published_shapes(self):
        from visio_core.review import review_workflow_alignment

        spec = {"schema": "visio.diagram/1.0", "page": {"width": 6., "height": 1.7},
                "layout": {"mode": "intent", "direction": "down", "parallel": [["left", "center", "right"]]},
                "nodes": [{"id": "start", "text": "Start"},
                          {"id": "left", "text": "Prepare illustrated deployment checklist"},
                          {"id": "center", "text": "Core"},
                          {"id": "right", "text": "Read"}],
                "edges": [{"id": k + "-path", "from": "start", "to": k} for k in ("left", "center", "right")]}
        with TemporaryDirectory() as folder:
            output = Path(folder) / "narrow.vsdx"
            report = generate(spec, output)
            self.assertEqual(report["status"], "GENERATED", report["diagnostics"])
            scene = json.loads(output.with_suffix(".planned.json").read_text(encoding="utf-8"))
            # Give the reviewer a plan with zero apparent deviation. The raw
            # ShapeSheet cells still expose the actual residual spread.
            for node in scene["nodes"]:
                node.update(x=1., y=1., w=1., h=1.)
            native_frames = review_workflow_alignment(spec, output, scene)
        self.assertEqual([scene["page"][k] for k in ("width", "height")], [6., 1.7])
        check = report["checks"]["workflowAlignment"]
        self.assertEqual(check["status"], "WARNING")
        self.assertTrue(check["fallback"]["failedAlignedAttempts"])
        self.assertEqual(native_frames["geometrySource"], "publishedVsdx")
        self.assertEqual(native_frames["status"], "WARNING")
        for measured in (check, native_frames):
            sizes, = [c for c in measured["checks"] if c["kind"] == "peerSize"]
            self.assertGreater(sizes["spreadIn"]["width"], measured["toleranceIn"])
        self.assertIn("WORKFLOW_ALIGNMENT_FIXED_PAGE_FALLBACK", [d["code"] for d in report["diagnostics"]])

    def test_final_check_detects_moved_and_resized_shapes(self):
        from visio_core.delivery_layout import check_workflow_alignment, measure_workflow_alignment

        spec = branched_workflow("down")
        scene, report = self.generate_scene(spec)
        original, _, _ = normalize(spec)
        for key, kind, metric in (("assign", "spine", "centerX"),
                                  ("record", "column", "centerX"),
                                  ("accept", "peerSize", "width"),
                                  ("revise", "peerSize", "height")):
            with self.subTest(key=key, metric=metric):
                edited = deepcopy(scene)
                node = next(n for n in edited["nodes"] if n["id"] == key)
                if metric == "centerX":
                    node["x"] += .25
                else:
                    dim, origin = ("w", "x") if metric == "width" else ("h", "y")
                    node[dim] += .25
                    node[origin] -= .125  # Resize around its center to isolate the size defect.
                measured = measure_workflow_alignment(edited, original, report["placement"])
                self.assertEqual(measured["status"], "FAIL")
                failures = [c for c in measured["checks"] if c["kind"] == kind and c["status"] == "FAIL"
                            and key in c["objectIds"]]
                self.assertTrue(any(abs(c["spreadIn"][metric] - .25) < .00001 for c in failures), failures)
                with self.assertRaises(GenerationError) as caught:
                    check_workflow_alignment(edited, original, report["placement"])
                self.assertEqual(caught.exception.diagnostic["code"], "WORKFLOW_ALIGNMENT_MISMATCH")

    def test_generation_rejects_size_drift_before_publishing(self):
        spec = {"schema": "visio.diagram/1.0", "page": {},
                "layout": {"mode": "intent", "parallel": [["long", "short"]]},
                "nodes": [{"id": "long", "text": "登记申请记录与材料"}, {"id": "short", "text": "复核"}],
                "edges": []}

        def enlarge_peer(*args, **kwargs):
            scene, placement, router = resolve(*args, **kwargs)
            scene["nodes"][0]["w"] += .05
            return scene, placement, router

        with TemporaryDirectory() as folder, patch("visio_core.service.resolve", side_effect=enlarge_peer):
            output = Path(folder) / "drift.vsdx"
            report = generate(spec, output)
            self.assertEqual(report["status"], "FAILED")
            self.assertEqual(report["diagnostics"][-1]["code"], "WORKFLOW_ALIGNMENT_MISMATCH")
            self.assertEqual(report["artifacts"], {})
            self.assertEqual(list(Path(folder).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
