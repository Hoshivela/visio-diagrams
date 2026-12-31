"""Derive only semantic records. No layout search, drawing or persistence."""
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from .._flow_cycles import analyze
from .._flow_layout import hierarchy
from .._flow_layout.plan import make_plan
from .._layout_model import model as p


def reachable(start, next_nodes):
    found, todo = set(), [start]
    while todo:
        for node in next_nodes.get(todo.pop(), ()):
            if node not in found:
                found.add(node)
                todo.append(node)
    return found


def cycle(graph):
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        return exc.args[1]
    return []


def raw_graph(rows):
    nodes = []
    for row in rows["nodes"]:
        kind = row.get("kind", "process").upper()
        attrs = dict(text=row["text"])
        if kind not in ("START", "END"):
            attrs["node_type"] = kind
            kind = "BUSINESS"
        if "lane" in row:
            attrs["lane"] = row["lane"]
        nodes.append(dict(node_id=row["id"], kind=kind, attributes=attrs))
    edges = [dict(connection_id=e["id"], source=e["from"], target=e["to"],
                  attributes=dict(text=e.get("label", ""), basis=e.get("basis", "explicit")))
             for e in rows["edges"]]
    return dict(input_version="visio.private.topology/1", flow_id="request", nodes=nodes, connections=edges)


def read_plan(a, plan):
    a.sources.append("visio_core._flow_layout.plan.make_plan")
    a.topology = plan["status"]
    a.facts["roles"] = {e["connection_id"]: e["roles"] for e in plan["edge_intents"]}
    for d in plan["diagnostics"]:
        if d.get("severity") == "INFO" or plan["status"] == "COMPLETE":
            continue
        details = d.get("details", {})
        ids = [k for k in (d.get("node_id"), d.get("connection_id"), details.get("node_id"))
               if k is not None]
        for key in ("nodes", "connections", "roots"):
            ids.extend(details.get(key, []))
        if d["code"] == "UNTERMINATED_COMPONENT" and a.facts.get("sinks"):
            continue
        path = (d.get("path") or "$").replace("$.connections", "$.content.edges").replace(
            "$.nodes", "$.content.nodes").replace("$.intent", "$.layout_intent")
        reason = d.get("reason") or d.get("message") or "需要补充拓扑依据"
        if plan["status"] == "PARTIAL":
            if d["code"] == "COMPLEX_CYCLE_REQUIRES_INTENT":
                ids.extend(k for k in d.get("candidates", []) if k not in ids)
                reason = "哪些步骤需要重做？请说明退回条件、退回目标和离开循环的条件"
            elif d["code"] in ("NO_COMMON_MERGE", "AMBIGUOUS_MERGE", "MULTI_TERMINAL_BRANCH_DEFERRED"):
                reason = "各分支在何处汇合，还是分别结束？如有退回，请说明条件和目标步骤"
            elif d["code"] == "AMBIGUOUS_CONTINUATION":
                reason = "请确认判断后通常继续哪一步，哪些是其他处理路径"
        a.issue(d["code"], path, reason, ids, "INVALID" if a.topology == "INVALID" else "PARTIAL")
    if a.topology != "COMPLETE" and not any(i["level"] == a.topology for i in a.reasons):
        a.issue("ANALYSIS_INCOMPLETE", "$.content", "分析器未确认拓扑", level=a.topology)


def analyze_tree(a):
    policy = a.layout.get("width_policy")
    spec = dict(kind="tree", leaf_orientation=a.layout["leaf_orientation"])
    if policy:
        spec.update(uniform_levels=policy == "level_fit", fit_level_widths=policy == "level_fit")
    else:
        a.defaults.append(dict(path="$.layout_intent.width_policy", value="sibling adaptive",
                               source="F.hierarchy (internal)"))
    result = hierarchy.analyze(raw_graph(a.rows), spec, 1_000_000)
    a.sources.append("visio_core._flow_layout.hierarchy.analyze")
    plan = make_plan(result, dict(direction=a.layout["direction"], hierarchy=spec))
    read_plan(a, plan)
    if result["model"]:
        tree = result["model"]
        outlets = {p: [tree["incoming"][n] for n in children]
                   for p, children in tree["children"].items() if len(children) > 1}
        a.facts["tree"] = dict(tree, **spec, vertical_leaves=plan.get("vertical_leaves", []),
                              shared_outlets=outlets)
        a.trace.append(dict(rule="每个多子父节点单出口，各子节点保留独立连接，兄弟按边序", policy=policy))


def infer_cross(a, kinds, incoming, outgoing, forward):
    """Only lane terminals are known here. Inspect return arms after cycle validation."""
    if a.kind != "swimlane":
        return []
    cross = []
    for edge in a.rows["edges"]:
        u, v = edge["from"], edge["to"]
        if (kinds[u] != "decision" or len(outgoing[u]) < 2 or len(incoming[v]) != 1
                or kinds[v] != "process" or edge.get("role") == "return"):
            continue
        rest = [x for x in outgoing[u] if x["id"] != edge["id"] and x.get("role") != "return"]
        if not rest:
            continue
        tail = outgoing[v]
        if ((not tail or (len(tail) == 1 and kinds[tail[0]["to"]] == "end"))
                and any(any(kinds[w] != "end" for w in forward[x["to"]]) for x in rest)):
            rule = "职责流程中独占的终止旁支，未定后继仍须确认" if not tail else "职责流程中独占的终止旁支"
            cross.append(edge["id"])
            a.trace.append(dict(rule=rule, cross=edge["id"], tail=[e["id"] for e in tail],
                                alternatives=[e["id"] for e in rest]))
    return cross


def check_successors(a):
    """All endpoints and ownership must be known. Edge IDs are irrelevant to outdegree."""
    rows, edges = a.rows["nodes"], a.rows["edges"]
    if not all("id" in n for n in rows):
        return False
    if a.kind == "swimlane":
        lanes = a.rows["lanes"]
        if not all("id" in x for x in lanes):
            return False
        ids = {x["id"] for x in lanes}
        if not lanes:
            a.ask("MISSING_LANES", "$.content.lanes", "请提供泳道及职责")
        for i, n in enumerate(rows):
            path = f"$.content.nodes[{i}].lane"
            if "lane" not in n:
                a.ask("MISSING_LANE", path, "请确认活动所属泳道", [n["id"]])
            elif lanes and n["lane"] not in ids:
                a.issue("UNKNOWN_LANE", path, "所属泳道不存在", [n["id"], n["lane"]])
        if not lanes or any(n.get("lane") not in ids for n in rows):
            return False
    if not all("from" in e and "to" in e for e in edges):
        return False
    sources = {e["from"] for e in edges}
    sinks = [n["id"] for n in rows if n["id"] not in sources and n.get("kind") != "end"]
    a.facts["sinks"] = sinks
    if sinks:
        a.ask("MISSING_SUCCESSOR", "$.content.nodes", "请确认后继或明确在此结束", sinks)
    return True


def analyze_flow(a):
    rows, edges = a.rows["nodes"], a.rows["edges"]
    kinds = {n["id"]: n["kind"] for n in rows}
    intent = dict(direction=a.layout["direction"])
    if a.kind == "swimlane":
        intent.update(lanes=a.rows["lanes"], orientation=a.layout["orientation"])

    raw = raw_graph(a.rows)
    incoming, outgoing, forward = defaultdict(list), defaultdict(list), defaultdict(list)
    for e in edges:
        outgoing[e["from"]].append(e)
        incoming[e["to"]].append(e)
        if e.get("role") != "return":
            forward[e["from"]].append(e["to"])
    a.facts["joins"] = [k for k in kinds if len({e["from"] for e in incoming[k]
                                                 if e.get("role") != "return"}) > 1]
    for k in kinds:
        if kinds[k] == "decision":
            labels = [x.get("label", "").strip() for x in outgoing[k]]
            if len(labels) < 2 or not all(labels) or len(set(labels)) < len(labels):
                a.ask("UNCLEAR_CONDITIONS", "$.content.edges", "请区分判断的各分支条件", [k])
    backtracks, anchors = [], []
    for i, e in enumerate(edges):
        if e.get("role") != "return":
            continue
        u, v = e["from"], e["to"]
        if u == v or kinds[v] in ("start", "end") or u not in reachable(v, forward):
            a.issue("INVALID_RETURN_TARGET", f"$.content.edges[{i}].role", "目标并非可达的先前业务步骤",
                    [e["id"], u, v])
            a.topology = "INVALID"
            continue
        anchors.append(v)
        backtracks.append(dict(connection_id=e["id"], source_node_id=u, target_node_id=v,
                               source=f"$.content.edges[{i}].role"))
    if a.topology == "INVALID":
        return
    ring = cycle(forward)
    if ring:
        # A directed ring without an entry, exit, choice or return is a closed sequence.
        if not all(len(incoming[k]) == len(outgoing[k]) == 1 and kinds[k] == "process" for k in kinds):
            a.ask("AMBIGUOUS_CYCLE", "$.content.edges",
                  "这些步骤是按顺序循环，还是在特定条件下退回重做？如需退回，请说明从哪一步退回哪一步", ring[:-1])
            a.topology = "PARTIAL"
            return
        anchors.append(next(iter(kinds)))
        a.trace.append(dict(rule="独立单入单出闭环，按业务顺序选锚点", anchor=anchors[0]))
    raw.update(backtracks=backtracks, cross_connection_ids=infer_cross(a, kinds, incoming, outgoing, forward),
               cycle_anchors=list(dict.fromkeys(anchors)))
    a.trace.append(dict(rule="显式回退的目标须沿正常关系可达回退源", backtracks=backtracks))
    a.facts["topology_input"] = raw
    result = analyze(raw).to_dict()
    for diag in result["diagnostics"]:
        if diag["code"] == "RETURN_ARM":
            a.trace.append(dict(rule=diag["reason"], cross=diag["connection_id"], tail=diag["candidates"]))
    a.sources.append("visio_core._flow_cycles.analyze")
    plan = make_plan(result, intent)
    read_plan(a, plan)
    a.facts.update(sequences=[[m["node_id"] for m in seq["members"]] for seq in plan["sequence_regions"]],
                   ownership=result["confirmed_ownership"], relations=plan["flow_relations"],
                   cycles=plan["cycle_regions"], merges=result["merges"], boundaries=plan["start_end_placements"])
    if "swimlane_plan" in plan:
        a.sources.append("visio_core._flow_layout.lanes.build")
        a.facts["lanes"] = plan["swimlane_plan"]["lanes"]
    if a.topology == "COMPLETE":
        for role, expected in (("BACKTRACK", [b["connection_id"] for b in backtracks]),
                               ("CROSS_SEQUENCE", raw["cross_connection_ids"])):
            for key in expected:
                if role not in a.facts["roles"][key] or "CYCLE_CLOSING" in a.facts["roles"][key]:
                    a.ask("UNCONFIRMED_ROLE", a.mapping["records"][key], "请确认回退分支的业务语义", [key])
    if "return_route" in a.layout:
        a.trace.append(dict(rule="保留外围回退要求，仅核对语义，未验证路径", path="$.layout_intent.return_route"))


def relations(a, group_ids):
    graphs = {"above": defaultdict(list), "left_of": defaultdict(list)}
    for i, row in enumerate(a.layout.get("relative", [])):
        path = f"$.layout_intent.relative[{i}]"
        fields = dict(first="id", second="id", relation=tuple(graphs))
        rel = a.fields(row, path, fields, fields)
        if len(rel) != 3:
            continue
        x, y = rel["first"], rel["second"]
        if x == y or x not in group_ids or y not in group_ids:
            a.issue("UNKNOWN_GROUP", path, "需要两个不同且已定义的组", [x, y])
        else:
            graphs[rel["relation"]][x].append(y)
    for graph in graphs.values():
        loop = cycle(graph)
        if loop:
            a.issue("CONFLICTING_RELATION", "$.layout_intent.relative", "位置约束成环", loop)
    for key in ("align_top", "equal_height"):
        if key not in a.layout:
            continue
        path = "$.layout_intent." + key
        refs = a.layout[key]
        a.references(refs, group_ids, path, "UNKNOWN_GROUP")
        if len(refs) < 2:
            a.issue("INVALID_GROUP_SET", path, "至少需要两个组")
    top = [x for x in a.layout.get("align_top", []) if isinstance(x, str)]
    for x in top:
        different = reachable(x, graphs["above"]).intersection(top)
        if different:
            a.issue("CONFLICTING_RELATION", "$.layout_intent.align_top", "上下分离不能同时顶齐", [x] + sorted(different))


def check_group_cycles(a):
    # A group-only cycle is independent of node text, titles and edge data.
    groups = a.checked["groups"]
    excluded = {k for issue in a.reasons if issue["code"] == "DUPLICATE_ID" for k in issue["ids"]}
    ids = {g["id"] for g in groups if "id" in g} - excluded
    graph = {g["id"]: [m for m in g.get("members", []) if isinstance(m, str) and m in ids]
             for g in groups if g.get("id") in ids}
    loop = cycle(graph)
    if loop:
        a.issue("GROUP_CYCLE", "$.content.groups", "组嵌套成环", loop)
        a.topology = "INVALID"


def _unverified_layout(a):
    """Describe only the concrete constraints present in this request."""
    content = a.q["content"]
    defaulted = {row["path"] for row in a.defaults}
    facts = [f"$.content.nodes 共 {len(content['nodes'])} 个对象", "$.content.edges 明确为零连线"]
    if content.get("title"):
        facts.append(f"$.content.title「{content['title']}」")
    if content.get("groups"):
        groups = []
        for i, g in enumerate(content["groups"]):
            axis = {"horizontal": "横排", "vertical": "竖排"}.get(g.get("axis"))
            mode = "视觉分组" if g["mode"] == "visual" else "原生分组"
            if f"$.content.groups[{i}].mode" in defaulted:
                mode = "默认" + mode
            groups.append(f"{g['title']}（{g['id']}，{len(g['members'])} 个成员，{mode}"
                          + (f"，axis {axis}" if axis else "") + "）")
        facts.append(f"$.content.groups 共 {len(groups)} 组，" + "、".join(groups))
    for field, items in a.layout.items():
        if field not in ("relative", "align_top", "equal_height") or not items:
            continue
        if field == "relative":
            direction = {"above": "在上方", "left_of": "在左侧"}
            desc = "、".join(f"{r['first']} {r['relation']} {r['second']}（前者{direction[r['relation']]}）" for r in items
                            if all(k in r for k in ("first", "relation", "second")))
            if not desc:
                continue
        else:
            desc = ("顶边对齐 " if field == "align_top" else "等高 ") + "、".join(items)
        facts.append(f"$.layout_intent.{field} " + desc)
    if "$.delivery.splitPolicy" not in defaulted and a.delivery.get("splitPolicy") == "single_sheet":
        facts.append("$.delivery.splitPolicy 单画布")
    return "已收到 " + "。".join(facts) + "。当前尚未验证零连线架构与上述布局要求的联合求解，无法保证同时满足。"


def _semantic_architecture(a, parents):
    """Validate the closed visual-region contract before selecting a planner."""
    from ..errors import GenerationError
    from ..semantic_layout import from_public

    groups = a.rows["groups"]
    if not groups:
        a.issue("MISSING_GROUPS", "$.content.groups", "语义布局要求非空视觉分区")
    for i, group in enumerate(groups):
        path = f"$.content.groups[{i}]"
        if group["mode"] != "visual":
            a.gap("UNSUPPORTED_GROUP_MODE", path + ".mode", "仅支持 visual 视觉分区")
        if "axis" in group:
            a.gap("UNSUPPORTED_GROUP_AXIS", path + ".axis", "请在 semantic.groupLayouts 声明排列")
    node_ids = {n["id"] for n in a.rows["nodes"]}
    if set(parents) != node_ids:
        a.issue("INVALID_PARTITION", "$.content.groups", "分区不可嵌套，须完整覆盖每个节点一次",
                sorted(set(parents) ^ node_ids))
    for key in a.layout.keys() - {"semantic"}:
        a.issue("LAYOUT_TYPE_CONFLICT", "$.layout_intent." + key, "不能与 semantic 同时指定")
    if a.q.get("visual_intent"):
        a.gap("UNSUPPORTED_VISUAL_INTENT", "$.visual_intent", "本布局不支持附加样式指令")
    if "lanes" in a.q["content"]:
        a.issue("TYPE_TOPOLOGY_CONFLICT", "$.content.lanes", "架构分区不接收泳道")
    if not a.rows["edges"]:
        a.issue("EMPTY_EDGES", "$.content.edges", "分区架构需要有向连线")
    for i, edge in enumerate(a.rows["edges"]):
        path = f"$.content.edges[{i}]"
        if edge.get("role", "main") not in ("main", "auxiliary"):
            a.issue("INVALID_EDGE_ROLE", path + ".role", "仅支持 main、auxiliary")
        if edge["from"] == edge["to"]:
            a.issue("SELF_LOOP", path + ".to", "不支持自环")
        if "basis" in edge:
            a.gap("UNSUPPORTED_EDGE_BASIS", path + ".basis", "此布局仅接受已确认的连线")
    if a.invalid():
        return
    semantic = a.layout["semantic"]
    try:
        from_public(semantic, {"groups": groups}, node_ids)
    except GenerationError as exc:
        issue = exc.diagnostic
        path = issue["path"].replace("$.layout.semantic", "$.layout_intent.semantic")
        unknown = issue.get("details", {}).get("fields", [])
        a.issue(issue["code"], path, issue["message"] + (": " + ", ".join(unknown) if unknown else ""))
        return
    axes = {"x": defaultdict(list), "y": defaultdict(list)}
    for row in semantic.get("relations", []):
        relation, first, second = row["relation"], row["first"], row["second"]
        if relation in ("right_of", "below"):
            first, second = second, first
        axes["x" if relation in ("left_of", "right_of") else "y"][first].append(second)
    for graph in axes.values():
        loop = cycle(graph)
        if loop:
            a.issue("CONFLICTING_RELATION", "$.layout_intent.semantic.relations", "方位约束成环", loop)
    for i, row in enumerate(semantic.get("alignments", [])):
        graph = axes["x" if row["edge"] in ("left", "right") else "y"]
        first, second = row["first"], row["second"]
        if second in reachable(first, graph) or first in reachable(second, graph):
            a.issue("CONFLICTING_RELATION", f"$.layout_intent.semantic.alignments[{i}]",
                    "同一方向上不能要求分离且边界对齐", [first, second])
    if not a.invalid():
        a.plan = "P.intent"
        a.sources.append("visio_core.semantic_layout.from_public")


def analyze_architecture(a):
    rows, groups = a.rows["nodes"], a.rows["groups"]
    ids = {g["id"] for g in groups}
    all_ids = ids | {n["id"] for n in rows}
    parents = {}
    for i, g in enumerate(groups):
        path = f"$.content.groups[{i}]"
        a.default(g, "mode", "visual", path)
        if not g["members"]:
            a.issue("EMPTY_GROUP", path + ".members", "组须包含成员", [g["id"]])
        a.references(g["members"], all_ids, path + ".members", "INVALID_MEMBER")
        for j, key in enumerate(g["members"]):
            if not isinstance(key, str):
                continue
            if key in parents:
                a.issue("MULTIPLE_GROUPS", f"{path}.members[{j}]", "成员只能有一个直接父组", [key])
            parents[key] = g["id"]
    if "semantic" in a.layout:
        _semantic_architecture(a, parents)
    else:
        if "groups" in a.q["content"] and not groups:
            a.issue("EMPTY_GROUPS", "$.content.groups", "不能把空分区作为缺省请求")
        for i, edge in enumerate(a.rows["edges"]):
            if edge.get("role") in ("main", "auxiliary"):
                a.issue("MISSING_SEMANTIC", f"$.content.edges[{i}].role", "此角色需要分区语义布局")
        relations(a, ids)
    if any(i["level"] == "INVALID" for i in a.reasons):
        a.topology = "INVALID"
        return

    def source(row):
        return p.Source(p.SourceKind.AGENT, a.mapping["records"][row["id"]])

    try:
        elements = tuple(p.BasicElement(n["id"], n["text"], source(n), block_id=parents.get(n["id"]))
                         for n in rows)
        blocks = tuple(p.Block(g["id"], g["title"], tuple(
            p.MemberRef(p.RefKind.BLOCK if k in ids else p.RefKind.ELEMENT, k) for k in g["members"]),
            source(g), parents.get(g["id"])) for g in groups)
        model = p.LayoutModel(elements, blocks)
    except p.ModelError as exc:
        a.issue(exc.code, a.mapping["records"].get(exc.object_id, "$.content"), exc.message, [exc.object_id])
        a.topology = "INVALID"
        return
    a.sources.append("visio_core._layout_model.model.LayoutModel")
    a.facts.update(elements=[n.id for n in model.elements], blocks=[g.id for g in model.blocks], parents=parents)
    a.trace.append(dict(rule="组件映射为 BasicElement，分区与容器映射为 Block，模式及相对关系保留在请求"))
    a.topology = "COMPLETE" if a.have_graph else "PARTIAL"
    if a.have_graph and not a.rows["edges"] and (a.layout or groups):
        a.gap("UNVERIFIED_LAYOUT_CAPABILITY", "$.layout_intent", _unverified_layout(a), "UNVERIFIED")
