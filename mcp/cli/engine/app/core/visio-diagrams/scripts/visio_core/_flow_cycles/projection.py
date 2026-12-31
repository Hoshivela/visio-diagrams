"""Project only the acyclic business structure. Never rewrite an original connection."""
from collections import defaultdict

from .._flow_relations import _noncomplete
from .._flow_relations.contracts import Problem
from .._flow_topology import FlowTopologyAnalysis, FlowTopologyInput, analyze as topology
from .._flow_topology.graph import Graph, components


def _cut_complex(result, edges, excluded):
    """Keep recoverable F2 branch evidence without treating a witness as a declaration."""
    blocked, cuts = set(), set()
    for c in result.unresolved_cycles:
        nodes = c["node_ids"]
        if c["kind"] == "SIMPLE":
            blocked.update(nodes)
            continue
        inside = [edges[k] for k in c["connection_ids"] if k not in excluded]
        out, inc = {n:[] for n in nodes}, {n:[] for n in nodes}
        for e in inside:
            out[e.source].append(e.target)
            inc[e.target].append(e.source)
        if not any(components(out, inc)):
            continue
        # A unique merge-to-fork return isolates a possible DAG for evidence only.
        links = [e for e in inside if len(inc[e.source])>1 and len(out[e.target])>1
                 and len(out[e.source])==len(inc[e.target])==1]
        if len(links)==1:
            link = links[0]
            out[link.source].clear()
            inc[link.target].clear()
            if not any(components(out, inc)):
                cuts.add(link.connection_id)
                continue
        blocked.update(nodes)
    return blocked, cuts


def _terminal_cuts(raw, starts, ends, budget):
    """Separate shared entrance and terminal boundaries only with explicit endpoint evidence."""
    if not starts and not ends:
        return {}
    facts = FlowTopologyAnalysis()
    graph = Graph(FlowTopologyInput.from_dict(dict(raw, hints=[], entries=[])), facts, budget)
    if facts.cycles:
        return {}
    graph.build_postdominators()
    cuts = {}
    # Distinct roots originating at special starts may converge on a common suffix.
    for issue in facts.diagnostics:
        if issue["code"]=="AMBIGUOUS_MERGE" and set(issue["candidates"]).issubset(starts):
            node = issue["node_id"]
            for u in graph.before[node]:
                for cid in graph.ids[u,node]:
                    cuts[cid] = "START_MERGE"
    # A fork whose descendants have explicit ends but no mandatory business merge
    # cannot choose one terminal branch as the preferred continuation.
    finishes = set(ends)
    for n in reversed(graph.order):
        following = graph.after[n]
        if following and all(v in finishes for v in following):
            finishes.add(n)
            if len(following)>1 and graph.post[n] is None:
                for v in following:
                    for cid in graph.ids[n,v]:
                        cuts[cid] = "END_FORK"
    return cuts


def _check_entries(data, result, omitted, budget):
    """Check declared coverage before removing physical terminals or ring boundaries."""
    if not data.entries:
        return
    after = defaultdict(list)
    predecessors = defaultdict(list)
    for e in data.connections:
        if e.connection_id not in omitted:
            after[e.source].append(e.target)
            predecessors[e.target].append(e.source)
    reached, todo = set(data.entries), list(data.entries)
    for i, n in enumerate(data.entries):
        if n in result.end_ids or predecessors[n]:
            raise Problem("INVALID_ENTRY", f"$.entries[{i}]", "显式入口不能为终点或有结构前驱",
                          node=n, candidates=predecessors[n])
    while todo:
        node = todo.pop()
        budget.spend(1+len(after[node]))
        for v in after[node]:
            if v not in reached:
                reached.add(v)
                todo.append(v)
    missing = sorted(n.node_id for n in data.nodes if n.node_id not in reached)
    if missing:
        result.issue("UNREACHABLE","显式入口不能覆盖所有结构节点",missing[0],
                     path="$.entries",candidates=missing)


def _return_arms(data, result, returns, omitted, budget):
    """Detach a private process suffix only after the original ring has passed F4.

    A validated multi-exit witness still needs the physical F3 backtrack bind.
    Keep the inferred crossings out of the authored input and snapshot fields.
    """
    rings = [r for r in result.cycle_relations if r.get("register_closed") is False
             and r["closing_connection_id"] in returns and omitted.isdisjoint(r["connection_ids"])]
    if not rings:
        return data
    types = {n.node_id: n.attributes.get("node_type") for n in data.nodes}
    outgoing, incoming = defaultdict(list), defaultdict(list)
    for edge in data.connections:
        outgoing[edge.source].append(edge.connection_id)
        incoming[edge.target].append(edge.connection_id)
    inferred = []
    for ring in rings:
        nodes, links = ring["node_ids"], ring["connection_ids"]
        # Traverse back from the sole physical return. A shared action, another
        # exit, or a non-decision predecessor leaves the whole arm in the DAG.
        i = len(nodes) - 1
        while (i > 0 and types[nodes[i]] == "PROCESS"
               and len(incoming[nodes[i]]) == len(outgoing[nodes[i]]) == 1):
            i -= 1
        if i == len(nodes) - 1 or types[nodes[i]] != "DECISION":
            continue
        entrance = links[i]
        if not any(cid != entrance and cid not in returns for cid in outgoing[nodes[i]]):
            continue
        inferred.append(entrance)
        result.issue("RETURN_ARM", "判断的独占动作链仅回到该判断或其前驱，另一支继续",
                     nodes[i], connection=entrance, cycle=ring["cycle_id"], path="$.connections",
                     candidates=links[i+1:] + [ring["closing_connection_id"]], severity="INFO")
    if not inferred:
        return data
    budget.spend(len(data.nodes) + len(data.connections))
    return FlowTopologyInput.from_dict(dict(data.to_dict(),
        cross_connection_ids=[*data.cross_connection_ids, *inferred]))


def project(data, result, edges, returns, budget):
    omitted = returns | set(data.cross_connection_ids)
    _check_entries(data, result, omitted, budget)
    data = _return_arms(data, result, returns, omitted, budget)
    omitted.update(data.cross_connection_ids)
    blocked, cuts = _cut_complex(result, edges, omitted)
    rings = {n:r["cycle_id"] for r in result.cycle_relations if r.get("register_closed") for n in r["node_ids"]}
    ordinary = {n.node_id for n in data.nodes if n.kind=="BUSINESS"} - rings.keys() - blocked
    if any(h.fork_id in rings for h in data.hints):
        raise Problem("INVALID_BRANCH_HINT","$.hints","简单环内部没有独立的普通分叉")
    dag = data.to_dict()
    dag["nodes"] = [n for n in dag["nodes"] if n["node_id"] in ordinary]
    dag["entries"] = []
    dag["hints"] = [h for h in dag["hints"] if h["fork_id"] in ordinary]
    dag["cross_connection_ids"] = []
    dag["connections"] = []
    starts, ends = set(result.start_ids), set(result.end_ids)
    first, last = set(), set()
    boundaries = {}
    for e in result.connections:
        a, b, cid = e["source"],e["target"],e["connection_id"]
        if cid in omitted or cid in cuts:
            continue
        if a in starts:
            first.add(b)
            boundaries[cid] = "START_LINK"
        if b in ends:
            last.add(a)
            boundaries[cid] = "END_LINK"
        if a in ordinary and b in ordinary:
            dag["connections"].append(e)
        elif a in ordinary and b in rings:
            boundaries[cid] = "CYCLE_ENTRY"
        elif a in rings and b in ordinary:
            boundaries[cid] = "CYCLE_EXIT"
        elif a in rings and b in rings and rings[a]!=rings[b]:
            boundaries[cid] = "CYCLE_LINK"
    boundaries.update(_terminal_cuts(dag, first & ordinary, last & ordinary, budget))
    dag["connections"] = [e for e in dag["connections"] if e["connection_id"] not in boundaries]
    for cid in sorted(boundaries):
        e = edges[cid]
        result.boundary_links.append(dict(connection_id=cid, source_node_id=e.source,
                                          target_node_id=e.target, role=boundaries[cid]))
        result.roles[cid] = [boundaries[cid]]
    # Reuse the accepted implementation for every ordinary branching decision.
    base = topology(dag,budget=result.budget_limit-result.budget_used)
    budget.spend(base.budget_used)
    if any(d["code"]=="TOPOLOGY_BUDGET_EXHAUSTED" for d in base.diagnostics):
        from .._flow_topology.contracts import Exhausted
        raise Exhausted
    if base.status!="COMPLETE":
        _noncomplete(base,data,dag)
    result.diagnostics.extend(base.diagnostics)
    for field in ("linear_segments","forks","merges","paths","relations","pending_forks"):
        setattr(result,field,getattr(base,field))
    result.roles.update(base.roles)
    if base.model is None:
        return None, blocked, data
    return base.model, blocked, data


def attach_specials(result, rows, owner, next_root, prior):
    """Attach all original specials by reference, even if one of them spans several roots."""
    starts, ends = set(result.start_ids), set(result.end_ids)
    by_sid = {row["sequence_id"]:row for row in rows}
    refs = defaultdict(set)
    for link in result.boundary_links:
        a,b = link["source_node_id"],link["target_node_id"]
        if a in starts and b in owner:
            refs[a].add(owner[b])
        if b in ends and a in owner:
            refs[b].add(owner[a])
    for n in sorted(refs):
        key = "start_ids" if n in starts else "end_ids"
        for sid in sorted(refs[n]):
            by_sid[sid].setdefault(key,[]).append(n)
    # A direct START→END edge has no business owner, even in a larger weak component.
    # Use one endpoint root per pair. Parallel branches can reference the same root.
    pairs = {(e["source"],e["target"]) for e in result.connections
             if e["source"] in starts and e["target"] in ends}
    roots = [((a,),(b,)) for a,b in sorted(pairs)]
    roots.extend((tuple(c["start_ids"]),tuple(c["end_ids"])) for c in result.components
                 if not c["connection_ids"] and (c["start_ids"] or c["end_ids"]))
    previous = {(s.start_ids,s.end_ids):s for s in prior.roots if not s.members} if prior else {}
    for start, end in roots:
        old = previous.get((start,end))
        rows.append(dict(sequence_id=old.sequence_id if old else next_root(),flow_id=result.flow_id,
                         members=[],source=old.source if old else result.source,
                         start_ids=list(start),end_ids=list(end)))
