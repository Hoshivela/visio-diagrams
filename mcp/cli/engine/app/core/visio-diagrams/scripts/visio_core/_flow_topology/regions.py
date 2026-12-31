"""Bounded local shortest-path evidence and laminar early-merge groups."""
from dataclasses import dataclass, field
from .contracts import FlowError


@dataclass
class Region:
    fork: str
    merge: str
    groups: list
    record: dict
    chosen: str | None = None
    nested: dict = field(default_factory=dict)


def _branch(graph, fork, first, interior, distance):
    # A shortest-path DAG encodes all tied routes without expanding their product.
    active = {first}
    links = list(graph.ids[fork, first])
    for n in sorted(interior, key=graph.rank.get):
        if n not in active:
            continue
        for v in graph.after[n]:
            if distance[n] == 1 + distance[v]:
                active.add(v)
                links.extend(graph.ids[n, v])
    return dict(successor=first, length=1 + distance[first],
                node_ids=[fork] + sorted(active, key=graph.rank.get), connection_ids=links,
                member_node_ids=sorted(interior))


def _no_merge(g, fork, starts, stop):
    r = g.result
    reachable = []
    r.paths[fork] = []
    for v in starts:
        nodes = g.walk([v])
        reachable.append(nodes)
        links = list(g.ids[fork, v])
        for n in sorted(nodes, key=g.rank.get):
            for t in g.after[n]:
                links.extend(g.ids[n, t])
        r.paths[fork].append(dict(successor=v, length=None, node_ids=[fork] + sorted(nodes, key=g.rank.get),
                                  connection_ids=links, member_node_ids=sorted(nodes)))
    common = set.intersection(*reachable)
    nearest = sorted(n for n in common if g.kind[n] == "BUSINESS" and not common.intersection(g.before[n]))
    if len(nearest) > 1:
        r.issue("AMBIGUOUS_MERGE", "存在互不支配的公共候选，无法确认最近必经汇合",
                fork, path="$.connections", candidates=nearest)
    else:
        code = "NO_COMMON_MERGE" if stop is None else "MULTI_TERMINAL_BRANCH_DEFERRED"
        r.issue(code, "没有所有分支必经的普通汇合节点，保留各分支可达范围", fork,
                path="$.connections", candidates=nearest or ([stop] if stop else starts))


def _region(g, fork, starts, merge, early=False):
    r = g.result
    hint = g.hints.get(fork)
    groups = g.groups(starts, merge)
    parts = {v: g.walk([v], merge) for v in starts}
    occupied = set()
    for group in groups:
        nodes = set().union(*(parts[v] for v in group))
        overlap = occupied & nodes
        if overlap:
            # A jumping edge or an optional shared vertex is not proof of a merge.
            r.issue("AMBIGUOUS_MERGE", "分支内部重叠但不存在对应必经子汇合，请明确跨序列边",
                    fork, path="$.connections", candidates=sorted(overlap))
        occupied.update(nodes)
    order = sorted(occupied, key=g.rank.get)
    distance = {merge: 0}
    for n in reversed(order):
        distance[n] = 1 + min(distance[v] for v in g.after[n])
    paths = [_branch(g, fork, v, parts[v], distance) for v in starts]
    if not early:
        r.paths[fork] = paths
    shortest = min(p["length"] for p in paths)
    options = [p["successor"] for p in paths if p["length"] == shortest]
    regroup = early or any(len(group) > 1 for group in groups)
    chosen = None
    route = None
    if early:
        # Local ties stay as siblings. The outer fork's hint applies to its own decision.
        if len(options) == 1:
            chosen = route = options[0]
    else:
        # For outer regrouping the shortest route is evidence, not a promotion.
        intent = hint.continuation if hint else None
        if intent is not None and intent not in options:
            raise FlowError("INVALID_BRANCH_HINT", f"$.hints[{g.data.hints.index(hint)}].continuation",
                            "延续与最短路径或提前汇合层级冲突", node_id=fork)
        winners = set(options)
        competing = sum(not winners.isdisjoint(group) for group in groups)
        if len(options) == 1:
            route = options[0]
        elif intent is not None:
            route = intent
        elif competing > 1:
            r.issue("AMBIGUOUS_CONTINUATION", "存在并列最短分支，需明确延续后继", fork,
                    path="$.hints", candidates=options)
        if not regroup or route == merge:
            chosen = route

    links = [cid for v in starts for cid in g.ids[fork, v]]
    for n in order:
        for v in g.after[n]:
            links.extend(g.ids[n, v])
    g.budget.spend(len(links))
    record = dict(relation_id=f"R{len(r.relations)+1}", fork_node_id=fork, merge_node_id=merge,
                  parent_sequence_id=None, child_sequence_ids=[], branch_path_connection_ids=links,
                  branch_member_node_ids=order, selected_continuation_connection_ids=[],
                  insertion_point=None, shortest_length=shortest, continuation=route,
                  relation_kind="EARLY_MERGE" if early else ("PARTIAL_REGROUP" if regroup else "FORK_MERGE"),
                  source=(hint.source if hint else None) or g.data.source,
                  hint=hint.fork_id if hint else None, paths=paths, diagnostics=[])
    plan = Region(fork, merge, groups, record, chosen)
    r.relations.append(record)
    for group in groups:
        if len(group) > 1:
            join = g.common(group)
            plan.nested[tuple(group)] = _region(g, fork, group, join, True)
    return plan


def identify(g):
    r = g.result
    g.build_postdominators()
    for fork in r.forks:
        g.budget.spend()
        starts = g.after[fork]
        merge = g.post[fork]
        hint = g.hints.get(fork)
        if hint and hint.merge_id is not None and (hint.merge_id != merge or g.kind[merge] != "BUSINESS"):
            raise FlowError("INVALID_MERGE_HINT", f"$.hints[{g.data.hints.index(hint)}].merge_id",
                            "显式汇合与最近必经普通节点冲突", node_id=fork)
        if merge is None or g.kind[merge] != "BUSINESS" or g.kind[fork] != "BUSINESS":
            _no_merge(g, fork, starts, merge)
            continue
        first = len(r.relations)
        before = len(r.diagnostics)
        plan = _region(g, fork, starts, merge)
        notes = [d["code"] for d in r.diagnostics[before:]]
        for relation in r.relations[first:]:
            relation["diagnostics"] = list(notes)
            if "AMBIGUOUS_MERGE" not in notes:
                r.merges[relation["merge_node_id"]] = "CONFIRMED"
        if "AMBIGUOUS_MERGE" not in notes:
            r.forks[fork] = "CONFIRMED"
        if not notes:
            g.confirmed[fork] = plan
    return g.confirmed
