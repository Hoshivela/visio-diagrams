"""F4 endpoint facts on the full business graph. No Sequence ownership decisions."""
from .._flow_relations.contracts import Problem


def _special_ids(kinds, raw, kind):
    ids = sorted(n for n, value in kinds.items() if value == kind)
    key = kind.lower() + "_ids"
    if key not in raw:
        return ids
    code = kind + "_ENDPOINT_INVALID"
    path = "$." + key
    refs = raw[key]
    if not isinstance(refs, list):
        raise Problem(code, path, "特殊节点引用必须是数组", candidates=ids)
    seen = set()
    for i, node in enumerate(refs):
        if not isinstance(node, str) or kinds.get(node) != kind or node in seen:
            raise Problem(code, f"{path}[{i}]", f"应引用已登记且不重复的 {kind} 节点",
                          node=node if isinstance(node, str) else None, candidates=ids)
        seen.add(node)
    if len(seen) != len(ids):
        raise Problem(code, path, f"显式引用遗漏已登记的 {kind} 节点", candidates=sorted(set(ids) - seen))
    return ids


def _reachable(seeds, adjacency):
    seen = set(seeds)
    stack = list(seeds)
    while stack:
        for other in adjacency[stack.pop()]:
            if other not in seen:
                seen.add(other)
                stack.append(other)
    return seen


def _components(kinds, outgoing, incoming):
    # Sorted component keys are report identifiers only. The traversal has no semantic order.
    seen = set()
    for node in sorted(kinds):
        if node in seen:
            continue
        group = {"node_ids": [], "connection_ids": []}
        seen.add(node)
        stack = [node]
        while stack:
            current = stack.pop()
            group["node_ids"].append(current)
            for neighbors in (outgoing[current], incoming[current]):
                for other in neighbors:
                    if other not in seen:
                        seen.add(other)
                        stack.append(other)
        group["node_ids"].sort()
        yield group


def inspect_endpoints(data, result, raw, outgoing, incoming):
    """Inspect explicit terminals and structural degree/coverage without synthesizing nodes."""
    kinds = {n.node_id: n.kind for n in data.nodes}
    result.start_ids = _special_ids(kinds, raw, "START")
    result.end_ids = _special_ids(kinds, raw, "END")
    for i, edge in enumerate(data.connections):
        if kinds[edge.target] == "START":
            raise Problem("START_ENDPOINT_INVALID", f"$.connections[{i}].target", "START 不允许有入边",
                          node=edge.target, row=dict(connection_id=edge.connection_id))
        if kinds[edge.source] == "END":
            raise Problem("END_ENDPOINT_INVALID", f"$.connections[{i}].source", "END 不允许有出边",
                          node=edge.source, row=dict(connection_id=edge.connection_id))

    for ids, code, text in ((result.start_ids, "MULTIPLE_STARTS", "保留多个显式起点"),
                            (result.end_ids, "MULTIPLE_ENDS", "保留多个显式终点")):
        if len(ids) > 1:
            result.issue(code, text, path="$.nodes", candidates=ids, severity="INFO")

    business = sorted(n for n in kinds if kinds[n] == "BUSINESS")
    result.structural_entries = [n for n in business if not incoming[n]]
    result.structural_terminals = [n for n in business if not outgoing[n]]
    for candidates, code, text in (
            (result.structural_entries, "STRUCTURAL_ENTRY_CANDIDATE", "零入度业务节点"),
            (result.structural_terminals, "STRUCTURAL_TERMINAL_CANDIDATE", "零出度业务节点")):
        for node in candidates:
            result.issue(code, text, node, path="$.nodes", candidates=[node], severity="INFO")

    reached = _reachable(result.start_ids, outgoing)
    terminating = _reachable(result.end_ids, incoming)
    result.components = list(_components(kinds, outgoing, incoming))
    by_node = {n: group for group in result.components for n in group["node_ids"]}
    for edge in data.connections:
        by_node[edge.source]["connection_ids"].append(edge.connection_id)
    for number, group in enumerate(result.components, 1):
        nodes = group["node_ids"]
        ordinary = [n for n in nodes if kinds[n] == "BUSINESS"]
        group["connection_ids"].sort()
        group.update(component_id=f"W{number}",
                     start_ids=[n for n in nodes if kinds[n] == "START"],
                     end_ids=[n for n in nodes if kinds[n] == "END"],
                     entry_ids=[n for n in ordinary if not incoming[n]],
                     terminal_ids=[n for n in ordinary if not outgoing[n]],
                     unreached_node_ids=[n for n in ordinary if result.start_ids and n not in reached],
                     unterminated_node_ids=[n for n in ordinary if result.end_ids and n not in terminating])
        if not group["connection_ids"]:
            result.issue("ISOLATED_COMPONENT", "保留无连接的独立节点", nodes[0],
                         path="$.nodes", candidates=nodes, severity="INFO")
        if group["unreached_node_ids"]:
            result.issue("UNREACHED_COMPONENT", "存在从任一显式起点都无法到达的业务节点",
                         path="$.connections", candidates=group["unreached_node_ids"])
        if group["unterminated_node_ids"]:
            # Only sinks are possible open handoffs. Upstream nodes and trapped
            # cycles also fail reachability but are not missing business exits.
            pending = group["unterminated_node_ids"]
            sinks = [n for n in pending if not outgoing[n]]
            reason = ("零出边业务节点的后续或终止方式待确认，未补充连接" if sinks
                      else "存在无法到达任一显式终点的业务路径，请检查循环及出口")
            result.issue("UNTERMINATED_COMPONENT", reason,
                         path="$.connections", candidates=group["unterminated_node_ids"])
            result.diagnostics[-1].update(open_terminal_ids=sinks,
                                          other_unterminated_ids=[n for n in pending if outgoing[n]])
