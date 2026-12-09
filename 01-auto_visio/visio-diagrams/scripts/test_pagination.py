"""Verify automatic 1:1 A4 multi-file splitting, paired P1..Pn pins, architecture module packing and guards."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from visio_core import GenerationConfig, generate
from visio_core.agent_receipt import compact, inspect_objects


def large_flowchart(step_count=26):
    nodes = []
    edges = []
    for i in range(step_count):
        nid = f"step_{i+1:02d}"
        kind = "terminator" if i in (0, step_count - 1) else ("diamond" if i % 7 == 3 else "box")
        node = {
            "id": nid,
            "kind": kind,
            "text": f"阶段{i+1:02d}业务核查与审批处理",
            "fontSize": 10.5,
        }
        if kind == "box":
            node["detail"] = "校验输入凭证、审计日志与上下游状态一致性\n记录处理流水并推进下一环节"
            node["detailFontSize"] = 9.5
        nodes.append(node)
        if i > 0:
            edge = {"id": f"e_{i:02d}", "from": f"step_{i:02d}", "to": nid, "role": "main"}
            if nodes[i - 1]["kind"] == "diamond":
                edge["text"] = "校验通过"
            edges.append(edge)
    # Add a cross-stage feedback edge to verify cycle-free pin cutting!
    edges.append({
        "id": "e_feedback",
        "from": f"step_{step_count - 2:02d}",
        "to": "step_03",
        "text": "异常退回重审",
        "role": "feedback",
        "dashed": True,
    })
    return {
        "schema": "visio.diagram/1.0",
        "page": {"title": "超长端到端审批流"},
        "layout": {"mode": "intent"},
        "nodes": nodes,
        "edges": edges,
    }


def large_architecture():
    groups = []
    nodes = []
    edges = []
    parallel = []
    module_defs = [
        ("mod_gateway", "接入与网关层", 6),
        ("mod_orchestrator", "智能编排与会话中心", 6),
        ("mod_knowledge", "向量检索与知识库引擎", 6),
        ("mod_infra", "底层存储与可观测底座", 6),
    ]
    prev_rep = None
    for m_idx, (gid, gtitle, count) in enumerate(module_defs):
        members = []
        for j in range(count):
            nid = f"{gid}_n{j+1}"
            members.append(nid)
            nodes.append({
                "id": nid,
                "kind": "box",
                "text": f"{gtitle}-组件{j+1}",
                "detail": "负责核心微服务鉴权、协议转换、状态持久化与监控上报",
                "fontSize": 10.5,
                "detailFontSize": 9.5,
            })
        # Two rows of 3 parallel components inside each architectural layer module
        parallel.append(members[:3])
        parallel.append(members[3:])
        for r_i in range(3):
            edges.append({"id": f"in_{gid}_{r_i}", "from": members[r_i], "to": members[r_i + 3], "role": "main"})
        groups.append({"id": gid, "title": gtitle, "members": members, "fontSize": 11.5})
        if prev_rep is not None:
            edges.append({
                "id": f"cross_{m_idx}",
                "from": prev_rep,
                "to": members[1],
                "text": f"跨层RPC调用-{m_idx}",
                "role": "main",
            })
        prev_rep = members[4]
    return {
        "schema": "visio.diagram/1.0",
        "page": {"title": "企业级知识平台分层架构图"},
        "layout": {"mode": "intent", "groups": groups, "parallel": parallel},
        "nodes": nodes,
        "edges": edges,
    }


class PaginationTests(unittest.TestCase):
    def test_oversized_flowchart_splits_into_1_to_1_a4_files_with_paired_native_pins(self):
        spec = large_flowchart(26)
        spec["page"]["splitPolicy"] = "auto"
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "approval.vsdx"
            report = generate(spec, out, config=GenerationConfig(min_font_pt=8.5))
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            self.assertFalse(out.exists(), "Split run should emit -p1..-pN files rather than bare single file")
            pag = report["pagination"]
            self.assertTrue(pag["split"])
            k = pag["splitCount"]
            self.assertGreaterEqual(k, 2)
            self.assertLessEqual(k, 8)
            self.assertEqual(len(report["artifacts"]["parts"]), k)
            self.assertGreaterEqual(len(pag["crossPagePins"]), 2)

            # Verify every split part satisfies the requested A4 font floor (>= 8.5pt) and contains On-page reference master for pins
            seen_business = set()
            for idx, part_path_str in enumerate(report["artifacts"]["parts"], start=1):
                part_path = Path(part_path_str)
                self.assertEqual(part_path.name, f"approval-p{idx}.vsdx")
                self.assertTrue(part_path.is_file())
                scene = json.loads(part_path.with_suffix(".planned.json").read_bytes())
                self.assertEqual(scene["page_fit"]["readability_status"], "MEETS_TARGET")
                self.assertGreaterEqual(scene["page_fit"]["minimum_effective_pt"], 8.5)
                self.assertIn(f"（{idx}/{k}）", scene["page"]["title"])
                for n in scene["nodes"]:
                    if n["kind"] != "pin":
                        seen_business.add(n["id"])
                with ZipFile(part_path) as zf:
                    masters = ET.fromstring(zf.read("visio/masters/masters.xml"))
                    names = {m.get("NameU") for m in masters.findall("{*}Master")}
                    self.assertIn("On-page reference", names)

            self.assertEqual(seen_business, {n["id"] for n in spec["nodes"]})
            self.assertEqual(report["deliveryLayout"]["readabilityStatus"], "MEETS_TARGET")
            self.assertGreaterEqual(report["deliveryLayout"]["minimumEffectivePt"], 8.5)

            # Verify compact receipt and pin inspection via master report
            summary = compact(report, out, 1.2)
            self.assertEqual(summary["split_count"], k)
            self.assertEqual(summary["pin_count"], len(pag["crossPagePins"]))
            first_pin = pag["crossPagePins"][0]["pinId"]
            inspected = inspect_objects(report["artifacts"]["report"], [first_pin])
            self.assertTrue(inspected["objects"][0]["found"])
            self.assertEqual(inspected["objects"][0]["pin"]["pinId"], first_pin)
            self.assertEqual(len(inspected["objects"][0]["nodes"]), 2)  # out-pin + in-pin pair!

    def test_oversized_architecture_splits_cleanly_by_modules_without_slicing_groups(self):
        spec = large_architecture()
        spec["page"]["splitPolicy"] = "auto"
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "arch.vsdx"
            report = generate(spec, out, config=GenerationConfig(min_font_pt=8.5))
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            pag = report["pagination"]
            self.assertTrue(pag["split"])
            self.assertEqual(pag["mode"], "architecture-modules")

            # Verify each original group's members stay together on one page (since each 6-7 node module fits 1 A4)
            part_sets = [set(p) for p in pag["partitions"]]
            for g in spec["layout"]["groups"]:
                members = set(g["members"])
                containing = [i for i, pset in enumerate(part_sets) if members & pset]
                self.assertEqual(len(containing), 1, f"Module {g['id']} should not be sliced across pages")

    def test_readable_scaled_single_a4_diagram_does_not_split_until_floor_exceeded(self):
        spec = large_flowchart(14)
        spec["page"]["splitPolicy"] = "auto"
        with TemporaryDirectory() as tmp:
            # At default 8.0pt floor, 14 steps CAN fit on 1 single A4 page with readable text -> must NOT split!
            out_single = Path(tmp) / "fits_one_a4.vsdx"
            rep_single = generate(spec, out_single, config=GenerationConfig(min_font_pt=8.0))
            self.assertEqual(rep_single["status"], "GENERATED", rep_single.get("diagnostics"))
            self.assertTrue(out_single.is_file(), "Diagram feasible on 1 A4 sheet must remain a single .vsdx file")
            self.assertNotIn("pagination", rep_single)
            self.assertEqual(rep_single["deliveryLayout"]["readabilityStatus"], "MEETS_TARGET")
            self.assertGreaterEqual(rep_single["deliveryLayout"]["minimumEffectivePt"], 8.0)

            # Raise min_font_pt to 10.5pt (> 9.5pt detail font? set detailFontSize=11, fontSize=12 so source >= 11pt)
            strict_spec = json.loads(json.dumps(spec))
            for n in strict_spec["nodes"]:
                n["fontSize"] = 12.0
                if "detailFontSize" in n:
                    n["detailFontSize"] = 11.0
            for e in strict_spec["edges"]:
                if e.get("text"):
                    e["fontSize"] = 11.0
            out_split = Path(tmp) / "must_split.vsdx"
            rep_split = generate(strict_spec, out_split, config=GenerationConfig(min_font_pt=10.5))
            self.assertEqual(rep_split["status"], "GENERATED", rep_split.get("diagnostics"))
            self.assertFalse(out_split.exists())
            self.assertTrue(rep_split["pagination"]["split"])
            self.assertGreaterEqual(rep_split["pagination"]["splitCount"], 2)
            self.assertGreaterEqual(rep_split["deliveryLayout"]["minimumEffectivePt"], 10.5)

    def test_explicit_single_sheet_policy_keeps_oversized_scaled_single_file(self):
        spec = large_architecture()
        spec["page"]["splitPolicy"] = "single_sheet"
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "single.vsdx"
            report = generate(spec, out)
            self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
            self.assertTrue(out.is_file())
            self.assertNotIn("pagination", report)
            self.assertEqual(report["page_fit"]["policy_source"], "natural_canvas")
            self.assertIsNone(report["page_fit"]["a4_scale_ratio"])

    def test_excessive_page_requirement_fails_fast_above_8_page_guard(self):
        spec = large_architecture()
        spec["page"]["splitPolicy"] = "auto"
        # Expand to 20 large modules (130+ detailed cards), provably exceeding 8 A4 sheets in 2D area
        extra_groups = []
        base_nodes = list(spec["nodes"])
        base_edges = list(spec["edges"])
        for g_idx in range(5, 22):
            gid = f"mod_extra_{g_idx}"
            members = []
            for j in range(7):
                nid = f"{gid}_n{j+1}"
                members.append(nid)
                base_nodes.append({
                    "id": nid,
                    "kind": "box",
                    "text": f"扩展子系统{g_idx}-核心服务{j+1}",
                    "detail": "多副本高可用事务一致性核验、异地容灾同步与全链路追踪审计记录",
                    "fontSize": 11.0,
                    "detailFontSize": 10.0,
                })
                if j > 0:
                    base_edges.append({"id": f"e_{gid}_{j}", "from": f"{gid}_n{j}", "to": nid, "role": "main"})
            extra_groups.append({"id": gid, "title": f"扩展业务域模块-{g_idx}", "members": members, "fontSize": 12.0})
        spec["nodes"] = base_nodes
        spec["edges"] = base_edges
        spec["layout"]["groups"] = [*spec["layout"]["groups"], *extra_groups]
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "huge.vsdx"
            report = generate(spec, out, config=GenerationConfig(min_font_pt=10.0))
            self.assertEqual(report["status"], "FAILED")
            self.assertEqual(report["diagnostics"][-1]["code"], "PAGINATION_LIMIT_EXCEEDED")
            self.assertFalse(list(Path(tmp).iterdir()))


if __name__ == "__main__":
    unittest.main()
