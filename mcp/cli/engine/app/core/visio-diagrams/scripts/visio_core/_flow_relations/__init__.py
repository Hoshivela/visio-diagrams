"""Private F3 entry. F2 owns all structural choices, F3 binds explicit relations."""
import json

from .._flow_sequence import FlowError, FlowModel
from .._flow_sequence.records import as_json
from .._flow_topology import FlowTopologyInput, analyze as structural_analysis
from .._flow_topology.contracts import Exhausted
from .contracts import VERSION, Problem, RelationAnalysis, declarations, restore
from .resolve import Resolver

__all__ = ["VERSION", "analyze", "restore", "RelationAnalysis"]


def _input(raw, result):
    if isinstance(raw, FlowTopologyInput):
        return raw
    if not isinstance(raw, dict):
        raise Problem("INVALID_INPUT", "$", "需要拓扑输入对象")
    result.backtracks = declarations(raw, "backtracks")
    result.empty_branches = declarations(raw, "empty_branches")
    graph = {k: v for k, v in raw.items() if k not in ("backtracks", "empty_branches")}
    try:
        return FlowTopologyInput.from_dict(graph)
    except FlowError as exc:
        d = exc.diagnostic
        cross = graph.get("cross_connection_ids", [])
        if d.code == "UNKNOWN_ENDPOINT" and isinstance(cross, list):
            i = int(d.path.split("[")[1].split("]")[0])
            edge = graph["connections"][i]
            if edge["connection_id"] in cross:
                raise Problem("CROSS_SEQUENCE_ENDPOINT_UNKNOWN", d.path, d.reason, row=edge, node=d.node_id)
        if d.code == "INVALID_CROSS_EDGE":
            cid = cross[int(d.path.split("[")[1].split("]")[0])]
            raise Problem("RELATION_CONNECTION_MISMATCH", d.path, d.reason, row=dict(connection_id=cid))
        raise


def _projection(data, result):
    graph = data.to_dict()
    connections = {e.connection_id: e for e in data.connections}
    returns = set()
    for i, row in enumerate(result.backtracks):
        cid = row.get("connection_id")
        if cid is None:
            continue
        edge = connections.get(cid)
        if (edge is None or edge.source != row.get("source_node_id")
                or row.get("target_node_id") not in (None, edge.target)):
            raise Problem("RELATION_CONNECTION_MISMATCH", f"$.backtracks[{i}].connection_id",
                          "回退声明须与被引用的原始连接一致", row=row)
        returns.add(cid)
    # An explicitly declared jump still participates in F2's full cycle check.
    excluded = returns.difference(data.cross_connection_ids)
    graph["connections"] = [e for e in graph["connections"] if e["connection_id"] not in excluded]
    return graph, returns


def _identity(record):
    # Type-sensitive comparison: Python equality treats True and 1 as equal.
    return json.dumps(as_json(record), ensure_ascii=False, sort_keys=True, allow_nan=False)


def _prior(existing, data, graph, returns):
    if existing is None:
        return None, []
    prior = existing if isinstance(existing, FlowModel) else FlowModel.from_dict(existing)
    if (prior.flow_id != data.flow_id or
            {n.node_id: _identity(n) for n in prior.nodes} != {n.node_id: _identity(n) for n in data.nodes}):
        raise Problem("EXISTING_GRAPH_MISMATCH", "$.existing.nodes", "节点或属性与已有模型不一致")
    raw = prior.to_dict()
    edges = {e.connection_id: e for e in data.connections}
    known = {e.connection_id for e in prior.connections}
    if any(_identity(edges.get(e.connection_id)) != _identity(e) for e in prior.connections):
        raise Problem("EXISTING_GRAPH_MISMATCH", "$.existing.connections", "已有连接不能丢失或改写")
    structural = edges.keys() - returns - set(data.cross_connection_ids)
    # A declared root boundary in an existing model is evidence, not a hint to merge it.
    roots = {m.node_id: s.sequence_id.partition("-")[0] for s in prior.sequences for m in s.members}
    for cid in sorted(structural & known):
        e = edges[cid]
        if e.source in roots and e.target in roots and roots[e.source] != roots[e.target]:
            raise Problem("CROSS_SEQUENCE_NOT_DECLARED", "$.cross_connection_ids",
                          "已有两个根序列间的连接未明确用途", row=dict(connection_id=cid),
                          node=e.source, candidates=[e.target], partial=True)
    for cid in sorted(structural - known):
        e = edges[cid]
        raise Problem("CROSS_SEQUENCE_NOT_DECLARED", "$.cross_connection_ids",
                      "原图外的新连接须明确声明其关系", row=dict(connection_id=cid),
                      node=e.source, candidates=[e.target], partial=True)
    raw["connections"] = graph["connections"]
    raw["sequences"] = [s for s in raw["sequences"] if s["members"]]
    empty = [s for s in prior.sequences if not s.members]
    if any(not s.members and (s.start_ids or s.end_ids) for s in prior.sequences):
        return None, list(prior.sequences)
    return raw, empty


def _noncomplete(result, data, graph):
    # Keep F2 evidence, including deferred cycles. Add F3 context only where it is known.
    roots = {n.node_id for n in data.nodes}
    jumps = set(data.cross_connection_ids)
    roots.difference_update(e["target"] for e in graph["connections"] if e["connection_id"] not in jumps)
    for d in list(result.diagnostics):
        if d["code"] == "INVALID_CROSS_EDGE":
            edge = next((e for e in data.connections if e.connection_id == d["connection_id"]), None)
            if edge:
                business = {n.node_id for n in data.nodes if n.kind == "BUSINESS"}
                d.update(topology_code=d["code"], candidates=[edge.target],
                         code="CROSS_SEQUENCE_SAME_OWNER" if {edge.source, edge.target} <= business
                         else "CROSS_SEQUENCE_ENDPOINT_UNKNOWN")
        if d["code"] == "INVALID_ENTRY" and len(data.entries) > 1 and d["node_id"] in data.entries:
            incoming = [e for e in data.connections if e.target == d["node_id"]
                        and e.connection_id not in data.cross_connection_ids]
            if incoming:
                result.status = "PARTIAL"
                d.update(code="CROSS_SEQUENCE_NOT_DECLARED", topology_code="INVALID_ENTRY",
                         severity="WARNING", candidates=[e.connection_id for e in incoming],
                         reason="声明入口仍有结构前驱，需要澄清跨根连接用途")
        if (d["code"] == "AMBIGUOUS_MERGE" and len(d["candidates"]) > 1
                and roots.issuperset(d["candidates"])):
            result.issue("CROSS_SEQUENCE_NOT_DECLARED", "多个独立入口共享节点，需明确是否为跳转",
                         d["node_id"], path="$.cross_connection_ids", candidates=d["candidates"])


def _resolve(data, result, budget, existing):
    graph, returns = _projection(data, result)
    prior, expected = _prior(existing, data, graph, returns)
    base = structural_analysis(graph, budget=budget, existing=prior)
    # Never publish the intermediate model. Re-register against the unmodified business graph.
    for key, value in vars(base).items():
        if key not in ("model", "connections", "nodes", "status"):
            setattr(result, key, value)
    for cid in returns:
        result.roles.setdefault(cid, ["UNCLASSIFIED"])
    if base.status != "COMPLETE":
        result.status = base.status
        _noncomplete(result, data, graph)
        return
    draft = base.model.to_dict()
    draft["connections"] = result.connections
    resolver = Resolver(data, result, draft)
    resolver.empty()
    resolver.cross()
    for i, row in enumerate(result.backtracks):
        resolver.backtrack(row, f"$.backtracks[{i}]")
    result.flow_relations.sort(key=lambda r: r["relation_id"])
    model = FlowModel.from_dict(draft)
    actual = {s.sequence_id: s for s in model.sequences}
    for seq in expected:
        if actual.get(seq.sequence_id) != seq:
            raise Problem("RELATION_OWNERSHIP_MISMATCH", "$.existing.sequences",
                          "已有序列与空分支声明不一致", row=dict(sequence_id=seq.sequence_id))
    result.model, result.status = model, "COMPLETE"


def analyze(raw, *, existing=None, budget=1_000_000):
    """Return a detached F3 analysis. Unresolved or invalid input never publishes a model."""
    result = RelationAnalysis()
    try:
        data = _input(raw, result)
        for key, value in data.to_dict().items():
            setattr(result, key, value)
        _resolve(data, result, budget, existing)
    except Problem as exc:
        result.status = exc.status
        result.diagnostics.append(exc.details)
    except FlowError as exc:
        d = exc.diagnostic
        result.status = "INVALID"
        result.issue(d.code, d.reason, d.node_id, sequence=d.sequence_id, path=d.path, severity="ERROR")
    except (Exhausted, RecursionError):
        result.issue("TOPOLOGY_BUDGET_EXHAUSTED", "已达分析预算或安全深度，保留已解析关系", path="$.budget")
    if result.status != "COMPLETE":
        result.model = None
        result.ownership = {}
        result.pending = [n["node_id"] for n in result.nodes if n["kind"] == "BUSINESS"]
    for d in result.diagnostics:
        d.setdefault("relation_id", None)
    return result
