"""Build one candidate registry; publish it only after all checks succeed."""
from copy import copy

from .._flow_sequence import FlowModel, VERSION
from .._flow_topology import FlowTopologyInput
from .._flow_sequence.records import as_json
from .._flow_relations.contracts import Problem
from .._flow_relations.resolve import Resolver
from .projection import attach_specials


def _draft(result, base, prior, closed):
    rows, renamed = [], {None:None}
    used = set()
    reserved = {r["sequence_id"] for r in closed if r["sequence_id"]}
    if prior:
        reserved.update(s.sequence_id for s in prior.sequences)
    counter = 0

    def next_root():
        nonlocal counter
        while True:
            counter += 1
            sid = f"L{counter}"
            if sid not in reserved and sid not in used:
                used.add(sid)
                return sid

    for seq in base.sequences:
        old = prior.memberships(seq.members[0].node_id)[0] if prior else None
        parent = renamed[seq.parent_sequence_id]
        if old:
            if (old.members != seq.members or old.parent_sequence_id != parent
                    or old.insertion_point not in (None,seq.insertion_point)):
                raise Problem("EXISTING_SEQUENCE_CONFLICT","$.existing.sequences",
                              "普通成员顺序、父级或插入点与原序列冲突",row=dict(sequence_id=old.sequence_id))
            sid = old.sequence_id
            row = as_json(old)
            row.update(start_ids=[],end_ids=[])
        else:
            sid = next_root() if parent is None else parent+"-"+seq.sequence_id.rpartition("-")[2]
            row = as_json(seq)
        renamed[seq.sequence_id] = sid
        row.update(sequence_id=sid,parent_sequence_id=parent)
        rows.append(row)
        used.add(sid)
    for rel in result.relations:
        rel["parent_sequence_id"]=renamed[rel["parent_sequence_id"]]
        rel["child_sequence_ids"]=[renamed[s] for s in rel["child_sequence_ids"]]
    for rel in closed:
        sid = rel["sequence_id"]
        if sid is not None and sid in used:
            raise Problem("CYCLE_SEQUENCE_ORDER_MISMATCH","$.cycle_declarations",
                          "闭合序列编号已被占用",row=rel)
        if sid is None:
            sid = next_root()
        used.add(sid)
        rel["sequence_id"] = sid
        if prior:
            old = prior.memberships(rel["node_ids"][0])[0]
            if old.sequence_id!=sid or [m.node_id for m in old.members]!=rel["node_ids"]:
                raise Problem("CYCLE_SEQUENCE_ORDER_MISMATCH","$.existing.sequences","已有成员与环不相符",row=rel)
            row = as_json(old)
            row.update(closed=True,start_ids=[],end_ids=[])
        else:
            row = dict(sequence_id=sid, flow_id=result.flow_id, closed=True,source=result.source,
                       members=[dict(node_id=n,member_order=i) for i,n in enumerate(rel["node_ids"],1)])
        rows.append(row)
    owner = {m["node_id"]:s["sequence_id"] for s in rows for m in s["members"]}
    attach_specials(result,rows,owner,next_root,prior)
    result.ownership = owner
    return dict(model_version=VERSION,flow_id=result.flow_id,nodes=result.nodes,
                connections=result.connections,sequences=rows)


def mark_roles(result):
    for c in result.cycle_candidates:
        for cid in c["connection_ids"]:
            result.roles[cid] = sorted((set(result.roles[cid])-{"UNCLASSIFIED"}) | {"CYCLE"})
    for r in result.cycle_relations:
        # A provisional closed draft may be needed for ownership checks, but
        # a failed bind must never publish a closing role or a registered loop.
        if r["status"] != "CONFIRMED":
            r.pop("register_closed", None)
            continue
        if not r.get("register_closed"):
            continue
        for cid in r["connection_ids"]:
            result.roles[cid] = sorted(set(result.roles[cid]) | {"SEQUENCE_CONTINUATION"})
        cid = r["closing_connection_id"]
        result.roles[cid] = sorted((set(result.roles[cid])-{"SEQUENCE_CONTINUATION"}) | {"CLOSING_EDGE"})


def bind(data, result, base, prior, blocked, budget):
    if base is None:
        return None
    closed = [r for r in result.cycle_relations if r.get("register_closed")]
    draft = _draft(result,base,prior,closed)
    budget.spend(len(result.nodes)+len(result.connections))
    # Unaffected declarations still have to be resolved when a different SCC is pending.
    view = result
    if blocked:
        hidden = {e.connection_id for e in data.connections if e.source in blocked or e.target in blocked}
        visible = [cid for cid in data.cross_connection_ids if cid not in hidden]
        data = FlowTopologyInput.from_dict(dict(data.to_dict(),cross_connection_ids=visible))
        view = copy(result)
        view.empty_branches = [r for r in result.empty_branches if r.get("connection_id") not in hidden]
    resolver = Resolver(data,view,draft)
    resolver.used.update(r["relation_id"] for r in result.cycle_relations)
    try:
        resolver.empty()
        resolver.cross()
        for i, row in enumerate(result.backtracks):
            if blocked and (row.get("source_node_id") in blocked or row.get("target_node_id") in blocked
                            or row.get("connection_id") in hidden or row.get("anchor_node_id") in blocked):
                continue
            resolver.backtrack(row, f"$.backtracks[{i}]")
    finally:
        result.budget_used = view.budget_used
    result.flow_relations.sort(key=lambda x:x["relation_id"])
    result.confirmed_ownership.update(result.ownership)
    if blocked:
        return None
    model = FlowModel.from_dict(draft)
    if prior:
        current = {s.sequence_id:s for s in model.sequences}
        for old in prior.sequences:
            seq = current.get(old.sequence_id)
            if (not seq or seq.members != old.members or seq.parent_sequence_id!=old.parent_sequence_id
                    or seq.entry_id!=old.entry_id or seq.target_id!=old.target_id
                    or set(seq.start_ids)!=set(old.start_ids) or set(seq.end_ids)!=set(old.end_ids)):
                raise Problem("EXISTING_SEQUENCE_CONFLICT","$.existing.sequences",
                              "不能无损保留原序列",row=dict(sequence_id=old.sequence_id))
    return model
