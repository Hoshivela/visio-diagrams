"""Private F5 plan. Roles refer to the original edge; no synthetic graph."""
from copy import deepcopy
import json
from math import isfinite

from .._flow_cycles import CycleAnalysis, analyze, restore
from . import hierarchy, lanes

STAGES = dict(topology=8, plan=3, measure=8, layout=8, router=35, labels=12,
              jumps=3, writer=12, inspector=10, version=10, desktop=90)
LIMITS = dict(topology_steps=1000000, max_layout_steps=100000, candidates=3,
              router_edges=80, edge_seconds=6, edge_states=60000, batch_states=240000)

_INTENT_KEYS = {"direction", "sequence_directions", "fold_after", "branch_order", "fixed_positions",
                "gap", "branch_gap", "region_gap", "margin", "fontFamily", "fontSize", "node_styles",
                "role_styles", "edge_styles", "label_font_size", "page_policy"}
_EDGE_STYLE = {"perimeter", "fromPort", "toPort", "dashed", "lineColor", "fontSize", "label"}
_STYLES = {"node_styles": {"size", "fill", "bold", "dashed", "pinId", "fontSize"},
           "edge_styles": _EDGE_STYLE, "role_styles": _EDGE_STYLE}


def _intent_issues(intent, *, tree=False):
    """Check requested layout features, never business attributes or topology metadata."""
    def invalid(path, reason):
        return dict(code="INVALID_LAYOUT_INTENT", path=path, reason=reason, severity="ERROR")

    def unsupported(path, key):
        feature = {"lanes": "角色泳道布局", "hierarchy": "层级树布局"}.get(key, str(key))
        return dict(code="UNSUPPORTED_LAYOUT_INTENT", path=path, field=key, severity="WARNING",
                    reason=f"当前流程布局不支持{feature}，已保留意图并停止完整出图")

    if not isinstance(intent, dict):
        yield invalid("$.intent", "布局意图必须为对象")
        return
    specific = {"hierarchy"} if tree else lanes.KEYS
    for key in sorted(intent.keys() - _INTENT_KEYS - specific, key=str):
        yield unsupported(f"$.intent.{key}", key)
    if intent.get("direction", "down") not in ("down", "right"):
        yield invalid("$.intent.direction", "方向只支持 down 和 right")
    for name, fields in _STYLES.items():
        styles = intent.get(name, {})
        if not isinstance(styles, dict):
            yield invalid(f"$.intent.{name}", "样式集合必须为对象")
            continue
        for target, style in styles.items():
            path = f"$.intent.{name}.{target}"
            if not isinstance(style, dict):
                yield invalid(path, "样式必须为对象")
                continue
            if "perimeter" in style and "perimeter" in fields and type(style["perimeter"]) is not bool:
                yield invalid(f"{path}.perimeter", "外围回线样式须为布尔值")
            for key in sorted(style.keys() - fields, key=str):
                yield unsupported(f"{path}.{key}", key)


def limits(overrides=None):
    options = {**LIMITS, **STAGES, **(overrides or {})}
    for key, value in options.items():
        if (key not in LIMITS and key not in STAGES or type(value) not in (int, float)
                or not isfinite(value) or value < 0 or
                (key in LIMITS and key != 'edge_seconds' and not isinstance(value, int))):
            raise ValueError(f"Invalid F5 budget {key}")
    options["candidates"] = min(3, options["candidates"])
    options["router_edges"] = min(80, options["router_edges"])
    options["batch_states"] = min(240000, options["batch_states"])
    return options


def topology(raw, budget):
    # Revalidate externally supplied COMPLETE snapshots, including their model.
    if isinstance(raw, CycleAnalysis):
        raw = json.loads(raw.to_json())
    if isinstance(raw, dict) and "analysis_version" in raw:
        if raw.get("status") in ("INVALID", "PARTIAL"):
            return deepcopy(raw)
        if raw.get("budget_used", 0) > budget["topology_steps"]:
            raise TimeoutError("topology_steps")
        result = restore(json.dumps(raw, ensure_ascii=False))
    else:
        result = analyze(raw, budget=budget["topology_steps"])
    return json.loads(result.to_json())


def make_plan(analysis, intent=None, budget=None):
    a = deepcopy(analysis)
    intent = {} if intent is None else deepcopy(intent)
    if a.get("analysis_version") == hierarchy.VERSION:
        intent.setdefault("direction", "down")
        intent.setdefault("fontFamily", "Microsoft YaHei")
        intent.setdefault("fontSize", 11)
        return hierarchy.layout_plan(a, intent, limits(budget), _intent_issues(intent, tree=True))
    diagnostics = a["diagnostics"]
    status = a["status"]
    for issue in _intent_issues(intent):
        diagnostics.append(issue)
        if issue["severity"] == "ERROR":
            status = "INVALID"
        elif status == "COMPLETE":
            status = "PARTIAL"
    if not isinstance(intent, dict):
        intent = {}
    default_direction = "right" if "lanes" in intent and intent.get("orientation","horizontal")=="horizontal" else "down"
    direction = intent.setdefault("direction", default_direction)
    intent.setdefault("fontFamily", "Microsoft YaHei")
    intent.setdefault("fontSize", 11)
    model = a["model"] or {}
    relations = a["flow_relations"]
    branches = a["relations"]
    cycles = a["cycle_relations"]
    edges = []
    for row in a["connections"]:
        key, start, end = row["connection_id"], row["source"], row["target"]
        roles = []
        refs = []
        if start in a["start_ids"]:
            roles.append("START_OUT")
        if end in a["end_ids"]:
            roles.append("END_IN")
        if "START_MERGE" in a["roles"].get(key, ()):
            roles.append("MERGE_IN")
        if "END_FORK" in a["roles"].get(key, ()):
            roles.append("FORK_OUT")
        if "SEQUENCE_CONTINUATION" in a["roles"].get(key, ()):
            roles.append("CONTINUATION")
        for branch in branches:
            if key in branch["branch_path_connection_ids"]:
                refs.append(branch["relation_id"])
                if start == branch["fork_node_id"]:
                    roles.append("FORK_OUT")
                if end == branch["merge_node_id"]:
                    roles.append("MERGE_IN")
        for rel in relations:
            if rel.get("connection_id") == key:
                kind = rel["relation_kind"]
                roles.append("EMPTY_BRANCH" if kind == "EMPTY_SEQUENCE" else kind)
                refs.append(rel["relation_id"])
        for cycle in cycles:
            closing = key == cycle.get("closing_connection_id")
            if closing or key in cycle["connection_ids"]:
                refs.append(cycle["relation_id"])
                if closing and cycle.get("register_closed"):
                    roles.append("CYCLE_CLOSING")
        # Implicit parent/child boundary crossings are NOT explicit jumps.
        edges.append(dict(row, roles=list(dict.fromkeys(roles or ["CONTINUATION"])),
                          relation_ids=refs, topology_roles=a["roles"].get(key, [])))
    # F3 may explicitly resolve a target without authoring a physical edge.
    # Preserve the relation, never invent a connector or claim full rendering.
    for rel in relations:
        if rel["relation_kind"] == "BACKTRACK" and not rel.get("connection_id"):
            diagnostics.append(dict(code="BACKTRACK_WITHOUT_CONNECTION",
                                    relation_id=rel["relation_id"], source_node_id=rel["source_node_id"],
                                    target_node_id=rel["target_node_id"],reason="回退意图缺少可渲染的原始连接"))
            if status == "COMPLETE":
                status = "PARTIAL"
    if intent.get("page_policy", "natural_single") != "natural_single":
        diagnostics.append(dict(code="UNSUPPORTED_PAGE_POLICY", reason="F5 requires one natural page"))
        status = "INVALID"
    plan = dict(plan_version="visio.private.flow-layout/1", flow_id=a["flow_id"], status=status,
                topology_version=a["analysis_version"], source=a["source"], nodes=a["nodes"],
                sequence_regions=model.get("sequences", []), ownership=a["ownership"],
                branch_regions=branches, merge_regions=a["merges"], cycle_regions=cycles,
                unresolved_cycles=a["unresolved_cycles"], flow_relations=relations,
                empty_branch_routes=[r for r in relations if r["relation_kind"] == "EMPTY_SEQUENCE"],
                start_end_placements={name:a[name] for name in ("start_ids", "end_ids",
                    "structural_entries", "structural_terminals", "boundary_links")},
                edge_intents=edges, layout_direction=direction, intent=intent, budget=limits(budget),
                diagnostics=diagnostics, components=a["components"])
    lanes.attach(plan)
    return plan
