"""Full-edge SCC inventory and bounded directed cycle witnesses."""
from collections import Counter, defaultdict, deque

from .._flow_relations.contracts import Problem
from .._flow_sequence.model import _array, _identifier, _sequence_id
from .._flow_topology.graph import components


def inventory(data, result, outgoing, incoming):
    cyclic = sorted(components(outgoing, incoming))
    groups = {n: i for i, nodes in enumerate(cyclic) for n in nodes}
    result.sccs = sorted(cyclic + [[n] for n in outgoing if n not in groups])
    result.cycles = cyclic
    for i, nodes in enumerate(cyclic, 1):
        result.cycle_candidates.append(dict(candidate_id=f"SCC{i}", node_ids=nodes,
            connection_ids=[], incoming_connection_ids=[], outgoing_connection_ids=[]))
    for e in data.connections:
        a, b = groups.get(e.source), groups.get(e.target)
        if a is not None:
            key = "connection_ids" if a == b else "outgoing_connection_ids"
            result.cycle_candidates[a][key].append(e.connection_id)
        if b is not None and b != a:
            result.cycle_candidates[b]["incoming_connection_ids"].append(e.connection_id)
    for c in result.cycle_candidates:
        for key in ("connection_ids", "incoming_connection_ids", "outgoing_connection_ids"):
            c[key].sort()
        # Every vertex of a nontrivial SCC already has at least one internal in/out edge.
        simple = (len(c["node_ids"]) == len(c["connection_ids"])
                  and max(len(c["incoming_connection_ids"]), len(c["outgoing_connection_ids"])) <= 1)
        c["kind"] = "SIMPLE" if simple else "COMPLEX"
        result.issue("CYCLE_CANDIDATE", "原图中存在有向闭合路径", candidates=c["node_ids"],
                     cycle=c["candidate_id"], path="$.connections", severity="INFO")
    result.unresolved_cycles = list(result.cycle_candidates)
    return groups


def _error(code, reason, path, row, *, cid=None, node=None, candidates=()):
    exc = Problem(code, path, reason, row=row, node=node, candidates=candidates)
    exc.details.update(cycle_id=row.get("cycle_id"), connection_id=cid, source="explicit")
    raise exc


def _validate(row, path, kinds, edges, pairs):
    nodes = _array(row.get("members"), path+".members")
    if not nodes or any(not isinstance(n, str) or kinds.get(n) != "BUSINESS" for n in nodes):
        _error("CYCLE_SEQUENCE_ORDER_MISMATCH", "闭环成员须为已登记的普通节点", path+".members", row)
    if len(set(nodes)) != len(nodes) or row.get("closed", True) is not True:
        _error("CYCLE_SEQUENCE_ORDER_MISMATCH", "闭环成员不得重复，声明必须闭合", path, row)
    if row.get("anchor_node_id", nodes[0]) != nodes[0]:
        _error("CYCLE_SEQUENCE_ORDER_MISMATCH", "声明的首成员与锚点不符", path+".anchor_node_id", row)
    if "sequence_id" in row:
        _sequence_id(row["sequence_id"], path+".sequence_id", row["sequence_id"])
    links = row.get("connection_ids")
    if "connection_ids" in row and len(_array(links, path+".connection_ids")) != len(nodes)-1:
        _error("CYCLE_SEQUENCE_ORDER_MISMATCH", "连续边数必须等于成员数减一", path+".connection_ids", row)
    ids = []
    for i, (a,b) in enumerate(zip(nodes, nodes[1:]+nodes[:1])):
        last = i == len(nodes)-1
        key = path + (".closing_connection_id" if last else f".connection_ids[{i}]")
        cid = row.get("closing_connection_id") if last else (links[i] if links else None)
        choices = pairs.get((a,b), [])
        if cid is None and (("closing_connection_id" not in row) if last else links is None):
            if len(choices) != 1:
                code = "CYCLE_EDGE_MISSING" if last else "CYCLE_SEQUENCE_ORDER_MISMATCH"
                _error(code, "缺少唯一有向连接，需明确原始连接 ID", key, row, node=a, candidates=choices)
            cid = choices[0]
        if not isinstance(cid, str) or cid not in edges:
            _error("CYCLE_EDGE_MISSING", "未找到声明的有向连接", key, row, node=a, cid=cid)
        edge = edges[cid]
        if (edge.source,edge.target)!=(a,b):
            _error("CYCLE_EDGE_DIRECTION_MISMATCH", "连接方向或端点与声明不一致", key, row,
                   cid=cid, node=a, candidates=choices)
        ids.append(cid)
    return nodes, ids


def _relation(name, nodes, ids, source, sid=None, status="CONFIRMED"):
    return dict(relation_id="CYCLE/"+name, cycle_id=name, relation_kind="CYCLE", status=status,
                node_ids=nodes, connection_ids=ids[:-1], closing_connection_id=ids[-1],
                anchor_node_id=nodes[0], algorithmic_anchor=source=="algorithmic_anchor",
                source=source, sequence_id=sid)


def declarations(data, result, prior, edges, groups, budget):
    pairs = defaultdict(list)
    for cid in sorted(edges):
        e = edges[cid]
        pairs[e.source,e.target].append(cid)
    kinds = {n.node_id:n.kind for n in data.nodes}
    owners = {m.node_id:s for s in prior.sequences for m in s.members} if prior else {}
    rows, names, closing, assigned = defaultdict(list), set(), set(), set()
    fields = {"cycle_id","members","connection_ids","closing_connection_id","anchor_node_id",
              "sequence_id","closed"}
    for i, row in enumerate(result.cycle_declarations):
        path = f"$.cycle_declarations[{i}]"
        if not isinstance(row,dict) or set(row)-fields:
            raise Problem("INVALID_CYCLE_DECLARATION", path, "声明必须为闭合序列对象且不能包含未知字段")
        name = _identifier(row.get("cycle_id"), path+".cycle_id")
        if name in names:
            _error("DUPLICATE_CYCLE_ID","循环编号重复",path+".cycle_id",row)
        nodes, ids = _validate(row,path,kinds,edges,pairs)
        budget.spend(len(ids))
        if ids[-1] in closing:
            _error("DUPLICATE_CLOSING_CONNECTION_ID","同一连接被重复声明为闭合边",path,row,cid=ids[-1])
        sid = row.get("sequence_id")
        if sid is not None and sid in assigned:
            _error("CYCLE_SEQUENCE_ORDER_MISMATCH","同一序列不能声明两组闭合成员",path,row)
        if prior:
            seq = owners[nodes[0]]
            if ([m.node_id for m in seq.members]!=nodes or sid not in (None,seq.sequence_id)
                    or seq.closed is False):
                _error("CYCLE_SEQUENCE_ORDER_MISMATCH","声明与已有序列或成员顺序冲突",path,row)
            sid = seq.sequence_id
        names.add(name)
        assigned.add(sid)
        closing.add(ids[-1])
        rows[groups[nodes[0]]].append(_relation(name,nodes,ids,"explicit",sid))
    if prior:
        for seq in prior.sequences:
            if seq.closed is not True:
                continue
            nodes = [m.node_id for m in seq.members]
            if nodes and any(r["node_ids"] == nodes for r in rows.get(groups.get(nodes[0]),())):
                continue
            name = "existing/"+seq.sequence_id
            row = dict(cycle_id=name, sequence_id=seq.sequence_id, members=nodes)
            _, ids = _validate(row,"$.existing.sequences",kinds,edges,pairs)
            if name in names or ids[-1] in closing:
                _error("DUPLICATE_CYCLE_ID","闭环与已有声明冲突","$.existing.sequences",row)
            names.add(name)
            rows[groups[nodes[0]]].append(_relation(name,nodes,ids,"existing",seq.sequence_id))
    anchors = defaultdict(list)
    for i, n in enumerate(result.cycle_anchors):
        if not isinstance(n,str) or n not in groups:
            raise Problem("CYCLE_ANCHOR_INVALID", f"$.cycle_anchors[{i}]", "锚点须属于有向环", node=n)
        anchors[groups[n]].append(n)
    return rows, owners, anchors, names


def _witnesses(nodes, internal):
    """Two alternative outgoing edges and one reverse BFS suffice to exhibit overlap."""
    forward, reverse = defaultdict(list),defaultdict(list)
    for e in internal:
        forward[e.source].append(e)
        reverse[e.target].append(e)
    root = next((n for n in nodes if len(forward[n])>1),nodes[0])
    queue, towards = deque([root]),{root:None}
    while queue:
        for e in reverse[queue.popleft()]:
            if e.source not in towards:
                towards[e.source] = e
                queue.append(e.source)
    for edge in forward[root][:2]:
        path, links = [root],[edge.connection_id]
        while edge.target != root:
            path.append(edge.target)
            edge = towards[edge.target]
            links.append(edge.connection_id)
        yield path, links


def _unique(names, base):
    name = base
    while name in names:
        name = "_" + name
    names.add(name)
    return name


def _multi_exit_blocker(c, edges, returns, jumps, anchors, declared):
    """A single ring in an SCC has exactly one internal edge per vertex.

    With the unique return removed, the remaining edges must form a single
    chain starting at the physical entrance. Never choose a cut by node ID.
    """
    nodes, inside = c["node_ids"], c["connection_ids"]
    incoming = c["incoming_connection_ids"]
    if len(nodes) != len(inside) or len(nodes) < 2:
        return "INTERNAL_STRUCTURE", "当前不自动确认共享节点、内部多路径或多出口自环"
    if len(incoming) != 1 or len(c["outgoing_connection_ids"]) < 2:
        return "ENTRY_COUNT", "当前仅支持单入口的多出口回退环"
    if jumps.intersection(inside):
        return "INTERNAL_JUMP", "环内另有跨序列跳转，不能唯一保留回退主链"
    cuts = returns.intersection(inside)
    if len(cuts) != 1:
        return "RETURN_COUNT", "需要且只允许一条明确引用原始连接的内部回退"
    cid = next(iter(cuts))
    target = edges[cid].target
    if target != edges[incoming[0]].target:
        return "RETURN_ENTRY_MISMATCH", "回退目标与唯一入口落点不同，当前不自动确认"
    if anchors and anchors != [target]:
        return "ANCHOR_CONFLICT", "显式锚点与唯一回退入口不一致或存在多个锚点"
    if declared and (len(declared) != 1 or declared[0]["closing_connection_id"] != cid):
        return "CLOSURE_CONFLICT", "闭合声明与唯一回退连接冲突"
    return None


def resolve_cycles(data, result, prior, edges, groups, budget, returns):
    rows, owners, anchors, names = declarations(data,result,prior,edges,groups,budget)
    jumps = set(data.cross_connection_ids)
    omitted = jumps | returns
    processed = set()
    pending = {}
    try:
        for i, c in enumerate(result.cycle_candidates):
            nodes, key = c["node_ids"], c["candidate_id"]
            budget.spend(len(nodes)+len(c["connection_ids"]))
            internal = [edges[k] for k in c["connection_ids"]]
            declared = rows[i]
            multi = c["kind"] == "COMPLEX"
            blocker = _multi_exit_blocker(c,edges,returns,jumps,anchors[i],declared) if multi else None
            if blocker:
                result.issue("COMPLEX_CYCLE_REQUIRES_INTENT",blocker[1],
                             path="$.connections",cycle=key,candidates=nodes)
                result.diagnostics[-1]["constraint"] = blocker[0]
                evidence = [dict(r, status="WITNESS") for r in declared]
                covered = {frozenset(r["connection_ids"]+[r["closing_connection_id"]]) for r in declared}
                for j,(path,ids) in enumerate(_witnesses(nodes,internal),1):
                    if frozenset(ids) not in covered:
                        evidence.append(_relation(_unique(names,f"{key}/w{j}"),path,ids,
                                                  "algorithmic_anchor",status="WITNESS"))
                counts = Counter(n for r in evidence for n in r["node_ids"])
                shared = sorted(n for n in counts if counts[n]>1)
                if shared:
                    result.issue("OVERLAPPING_CYCLES","多个环共享普通节点，保留独立路径引用",
                                 path="$.connections",cycle=key,candidates=shared)
                    result.issue("MULTIPLE_CYCLE_MEMBERSHIP","环引用不能重复登记普通成员",shared[0],
                                 path="$.connections",cycle=key,candidates=[r["cycle_id"] for r in evidence])
                result.cycle_relations.extend(evidence)
                continue
            if len(declared)>1:
                _error("CYCLE_SEQUENCE_ORDER_MISMATCH","同一简单环只允许一个闭合顺序",
                       "$.cycle_declarations",declared[1])
            by_src = {e.source:e for e in internal}
            separated = [e for e in internal if e.connection_id in omitted]
            old = owners.get(nodes[0])
            anchor, source, sid = nodes[0], "algorithmic_anchor", None
            if len(separated)==1:
                anchor, source = separated[0].target, "topology"
            if old and not separated:
                if {m.node_id for m in old.members} != set(nodes):
                    _error("CYCLE_SEQUENCE_ORDER_MISMATCH","原序列与闭环成员范围冲突",
                           "$.existing.sequences",dict(sequence_id=old.sequence_id),node=nodes[0])
                anchor, source, sid = old.members[0].node_id, "existing", old.sequence_id
                if old.closed is False:
                    _error("CYCLE_SEQUENCE_ORDER_MISMATCH","已有序列显式禁止闭合","$.existing",c)
            if declared:
                anchor = declared[0]["anchor_node_id"]
                source, sid = declared[0]["source"], declared[0]["sequence_id"]
            if len(anchors[i])>1:
                result.issue("CYCLE_ANCHOR_AMBIGUOUS","同一环有多个遍历锚点",cycle=key,
                             path="$.cycle_anchors",candidates=anchors[i],source="explicit")
                continue
            if anchors[i]:
                if (declared or (old and not separated)) and anchor!=anchors[i][0]:
                    _error("CYCLE_SEQUENCE_ORDER_MISMATCH","锚点与已声明的成员顺序冲突",
                           "$.cycle_anchors",c,node=anchors[i][0])
                anchor, source = anchors[i][0], "explicit"
            path, ids = [], []
            n = anchor
            for _ in nodes:
                path.append(n)
                e = by_src[n]
                ids.append(e.connection_id)
                n = e.target
            if old and not separated and [m.node_id for m in old.members] != path:
                _error("CYCLE_SEQUENCE_ORDER_MISMATCH","已有成员顺序与有向环不一致",
                       "$.existing.sequences",dict(sequence_id=old.sequence_id),node=anchor)
            name = declared[0]["cycle_id"] if declared else _unique(names,key)
            rel = _relation(name,path,ids,source,sid)
            rel["register_closed"] = not separated or bool(declared)
            rel["candidate_id"] = key
            result.cycle_relations.append(rel)
            if multi:
                # F3 still has to check the actual member order, owner, step
                # count and duplicate declarations before this can be trusted.
                rel["status"] = "WITNESS"
                pending[key] = rel
                continue
            processed.add(key)
            result.issue("SIMPLE_CYCLE_CONFIRMED","逐条核对原始有向连接，确认唯一环路径",anchor,
                         path="$.connections",cycle=name,connection=ids[-1],severity="INFO",source=source)
    finally:
        result.unresolved_cycles = [c for c in result.cycle_candidates if c["candidate_id"] not in processed]
    return pending


def confirm_multi_exit(result, pending):
    """Only a bound physical return can promote a multi-exit witness."""
    resolved = {r["connection_id"] for r in result.flow_relations
                if r["relation_kind"] == "BACKTRACK" and r["status"] == "RESOLVED"}
    confirmed = set()
    for key, rel in pending.items():
        cid = rel["closing_connection_id"]
        if cid in resolved:
            confirmed.add(key)
            rel["status"] = "CONFIRMED"
            result.issue("MULTI_EXIT_BACKTRACK_CONFIRMED", "已核实唯一内部链、入口及回退，保留全部出口",
                         rel["anchor_node_id"], cycle=rel["cycle_id"], connection=cid,
                         path="$.backtracks", severity="INFO", source=rel["source"])
    result.unresolved_cycles = [c for c in result.unresolved_cycles if c["candidate_id"] not in confirmed]
