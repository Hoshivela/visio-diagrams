"""Explicit parent-child graphs. No workflow traversal, joins or Sequence ownership."""
from collections import deque
from copy import deepcopy
from dataclasses import asdict

from .._flow_sequence import FlowError
from .._flow_topology import FlowTopologyInput
from ..errors import GenerationError

VERSION = "visio.private.hierarchy/1"
_FIELDS = {"kind", "root", "roots", "domain_axis", "order_by", "balance", "sibling_order",
           "level_gap", "sibling_gap", "subtree_gap", "uniform_levels", "max_depth", "arrows",
           "leaf_orientation", "fit_level_widths"}


def _require(ok, code, message, path="$.intent.hierarchy", **details):
    if not ok:
        raise GenerationError(code, message, path, **details)


def _permutation(order, actual):
    return (isinstance(order, list) and len(order) == len(actual)
            and all(isinstance(k, str) for k in order) and set(order) == set(actual))


def _model(data, spec, spend):
    _require(isinstance(spec, dict), "INVALID_HIERARCHY", "层级意图必须为对象")
    _require(not spec.keys() - _FIELDS, "UNSUPPORTED_HIERARCHY_FIELD", "存在未支持的树形参数",
             fields=sorted(spec.keys() - _FIELDS, key=str))
    kind = spec.get("kind", "tree")
    _require(type(spec.get("arrows", False)) is bool, "INVALID_TREE_ARROW", "箭头意图必须为布尔值")
    _require(kind in ("tree", "forest"), "INVALID_TREE_KIND", "须指定 tree 或 forest")
    _require(not (data.hints or data.cross_connection_ids), "MIXED_HIERARCHY",
             "不能将普通流程分叉或跨序列跳线解释为父子边")
    children = {n.node_id: [] for n in data.nodes}
    _require(children, "EMPTY_HIERARCHY", "层级图需要至少一个节点", "$.nodes")
    for n in data.nodes:
        spend()
        _require(n.kind == "BUSINESS", "INVALID_TREE_NODE", "树中不能混入流程起止节点", "$.nodes",
                 node_id=n.node_id)

    parents, incoming = {}, {}
    for i, e in enumerate(data.connections):
        spend()
        a, b = e.source, e.target
        path = f"$.connections[{i}]"
        _require(a != b, "TREE_CYCLE", "节点不能是自身的父节点", path, node_id=b)
        if b in parents:
            duplicate = parents[b] == a
            raise GenerationError("DUPLICATE_PARENT_EDGE" if duplicate else "MULTIPLE_PARENTS",
                                  "父子边重复" if duplicate else "一个节点只能有一个直接父节点",
                                  path, node_id=b, connections=[incoming[b], e.connection_id])
        parents[b], incoming[b] = a, e.connection_id
        children[a].append(b)

    # Walk towards the roots, including disconnected components. Never rely on
    # Python recursion depth or mistake a disconnected cycle for another root.
    done = set()
    for n in children:
        trail = {}
        while n in parents and n not in done:
            spend()
            if n in trail:
                raise GenerationError("TREE_CYCLE", "父子关系中存在环", "$.connections",
                                      nodes=list(trail)[trail[n]:] + [n])
            trail[n] = len(trail)
            n = parents[n]
        done.update(trail)

    roots = [n for n in children if n not in parents]
    if kind == "tree":
        isolated = [n for n in roots if not children[n] and len(children) > 1]
        _require(not isolated, "ISOLATED_NODE", "单根树中有孤立节点", "$.nodes", nodes=isolated)
        _require(len(roots) == 1, "MULTIPLE_ROOTS", "单根树必须只有一个根", roots=roots)
        _require("roots" not in spec and spec.get("root", roots[0]) == roots[0],
                 "ROOT_MISMATCH", "指定根与父子关系不一致", roots=roots)
    else:
        _require("root" not in spec and _permutation(spec.get("roots"), roots),
                 "ROOT_MISMATCH", "森林须显式列出所有根且不得重复", roots=roots)
        roots = list(spec["roots"])
    _require(not data.entries or set(data.entries) == set(roots), "ROOT_MISMATCH",
             "入口集合与树根不一致", "$.entries")
    _require(spec.get("order_by", "input") in ("input", "explicit_parent"),
             "INVALID_SIBLING_ORDER", "不支持按编号或业务顺序排列兄弟节点")
    orders = spec.get("sibling_order", {})
    _require(isinstance(orders, dict), "INVALID_SIBLING_ORDER", "请按父节点提供子节点顺序")
    order_source = {n:"connection_input" for n in children if children[n]}
    for parent, order in orders.items():
        _require(parent in order_source and _permutation(order, children[parent]),
                 "INVALID_SIBLING_ORDER", "兄弟顺序必须覆盖该父节点的所有直接子节点且无重复",
                 parent=parent)
        children[parent] = list(order)
        order_source[parent] = "sibling_order"

    levels, depth = [], {n: 1 for n in roots}
    max_depth = spec.get("max_depth", 81)
    _require(type(max_depth) is int and 1 <= max_depth <= 81, "INVALID_DEPTH_LIMIT",
             "最大深度须在 1～81 之间，单树每增加一层至少需要一条连接")
    pending = deque(roots)
    while pending:
        spend()
        n = pending.popleft()
        if depth[n] > max_depth:
            raise GenerationError("TREE_DEPTH_EXHAUSTED", "层级超过深度预算", "$.intent.hierarchy",
                                  node_id=n, limit=max_depth)
        if depth[n] > len(levels):
            levels.append([])
        levels[-1].append(n)
        for child in children[n]:
            depth[child] = depth[n] + 1
            pending.append(child)
    for n in data.nodes:
        level = n.attributes.get("level", depth[n.node_id])
        _require(type(level) is int and level == depth[n.node_id], "LEVEL_MISMATCH",
                 "声明层级与父子关系不符", "$.nodes", node_id=n.node_id, actual=depth[n.node_id])
    return dict(kind=kind, roots=roots, children=children, parent=parents, incoming=incoming,
                **({"arrows":True} if spec.get("arrows") else {}),
                levels=levels, depth=depth, max_depth=max_depth, order_source=order_source,
                leaves=[n for n in depth if not children[n]])


def analyze(raw, spec, limit):
    result = dict(analysis_version=VERSION, status="INVALID", model=None, diagnostics=[],
                  flow_id=None, source=None, nodes=[], connections=[], budget_used=0, budget_limit=limit)

    def spend():
        if result["budget_used"] >= limit:
            raise TimeoutError("topology_steps")
        result["budget_used"] += 1

    try:
        data = raw if isinstance(raw, FlowTopologyInput) else FlowTopologyInput(raw)
        result.update(data.to_dict())
        result["model"] = _model(data, spec, spend)
        result["status"] = "COMPLETE"
    except FlowError as exc:
        issue = asdict(exc.diagnostic)
        if issue["code"] == "UNKNOWN_ENDPOINT":
            issue["code"] = "UNKNOWN_PARENT" if issue["path"].endswith(".source") else "UNKNOWN_CHILD"
        result["diagnostics"].append(dict(issue, severity="ERROR"))
    except GenerationError as exc:
        exhausted = exc.diagnostic["code"] == "TREE_DEPTH_EXHAUSTED"
        if exhausted:
            result["status"] = "PARTIAL"
        result["diagnostics"].append(dict(exc.diagnostic, severity="WARNING" if exhausted else "ERROR"))
    except TimeoutError:
        result.update(status="PARTIAL", diagnostics=[dict(code="BUDGET_EXHAUSTED", stage="topology",
                                                        reason="topology_steps", severity="WARNING")])
    return result


def layout_plan(analysis, intent, budget, issues):
    a = deepcopy(analysis)
    diagnostics = a["diagnostics"] + list(issues)
    spec = intent["hierarchy"]
    direction = intent["direction"]
    placement = {}
    if a["model"]:
        orientation = spec.get("leaf_orientation", "horizontal")
        if orientation not in ("horizontal", "vertical") or (orientation == "vertical" and direction != "down"):
            diagnostics.append(dict(code="INVALID_LEAF_ORIENTATION", severity="ERROR",
                                    path="$.intent.hierarchy.leaf_orientation"))
        elif orientation == "vertical" and len(a["model"]["levels"]) > 1:
            # Only the bottom tier. A shorter branch can end one tier earlier.
            placement["vertical_leaves"] = list(a["model"]["levels"][-1])
        if (spec.get("domain_axis", "horizontal" if direction == "down" else "vertical")
                != ("horizontal" if direction == "down" else "vertical")
                or spec.get("balance", "subtree_width") != "subtree_width"
                or type(spec.get("uniform_levels", True)) is not bool):
            diagnostics.append(dict(code="INVALID_TREE_POLICY", severity="ERROR", path="$.intent.hierarchy"))
        fit = spec.get("fit_level_widths", False)
        if type(fit) is not bool or (fit and (direction != "down" or not spec.get("uniform_levels"))):
            diagnostics.append(dict(code="INVALID_LEVEL_WIDTH_POLICY", severity="ERROR",
                                    path="$.intent.hierarchy.fit_level_widths",
                                    reason="按层适配宽度需要向下布局和同层统一尺寸"))
        for key in ("sequence_directions", "fold_after", "branch_order"):
            if key in intent:
                diagnostics.append(dict(code="UNSUPPORTED_TREE_OPTION", path="$.intent."+key, severity="ERROR"))
        if intent.get("page_policy", "natural_single") != "natural_single":
            diagnostics.append(dict(code="UNSUPPORTED_PAGE_POLICY", severity="ERROR"))
    status = a["status"]
    if any(d.get("severity") == "ERROR" for d in diagnostics):
        status = "INVALID"
    elif diagnostics and status == "COMPLETE":
        status = "PARTIAL"
    edges = [dict(e, roles=["PARENT_CHILD"], relation_ids=[e["connection_id"]],
                  topology_roles=["PARENT_CHILD"]) for e in a["connections"]]
    return dict(plan_version="visio.private.flow-layout/1", flow_id=a["flow_id"], status=status,
                topology_version=VERSION, source=a["source"], nodes=a["nodes"], hierarchy_plan=a["model"],
                sequence_regions=[], ownership={}, branch_regions=[], merge_regions=[], cycle_regions=[],
                unresolved_cycles=[], flow_relations=[], empty_branch_routes=[], start_end_placements={},
                edge_intents=edges, layout_direction=direction, intent=intent, budget=budget,
                diagnostics=diagnostics, components=[], **placement)
