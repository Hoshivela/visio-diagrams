"""F2 source-only entry. No import from the drawing, CLI, or Skill paths."""
import re
from .._flow_sequence import FlowError, FlowModel
from .contracts import Budget, Exhausted, FlowTopologyAnalysis, FlowTopologyInput, VERSION
from .graph import Graph
from .regions import identify
from .sequences import Builder, classify

__all__ = ["VERSION", "FlowTopologyInput", "FlowTopologyAnalysis", "analyze"]


def _existing(value, graph):
    if value is None:
        return None
    old = value if isinstance(value, FlowModel) else FlowModel.from_dict(value)
    if (old.flow_id != graph.flow_id or
            {n.node_id: n for n in old.nodes} != {n.node_id: n for n in graph.nodes} or
            {e.connection_id: e for e in old.connections} != {e.connection_id: e for e in graph.connections}):
        raise FlowError("EXISTING_GRAPH_MISMATCH", "$.existing", "已有模型和输入的节点、方向或连接属性不一致")
    return old


def analyze(raw, *, budget=1_000_000, existing=None):
    """Return reviewable evidence. Only COMPLETE has a validated F1.1 model."""
    r = FlowTopologyAnalysis()
    plans = {}
    graph = None
    try:
        data = raw if isinstance(raw, FlowTopologyInput) else FlowTopologyInput.from_dict(raw)
        for key, value in data.to_dict().items():
            setattr(r, key, value)
        r.roles = {e.connection_id: ["UNCLASSIFIED"] for e in data.connections}
        prior = _existing(existing, data)
        graph = Graph(data, r, Budget(r, budget))
        if not r.cycles:
            plans = identify(graph)
            if not any(d["severity"] != "INFO" for d in r.diagnostics):
                Builder(graph, plans).build(prior)
                r.status = "COMPLETE"
    except FlowError as exc:
        d = exc.diagnostic
        code = {"DUPLICATE_OWNERSHIP": "DUPLICATE_SEQUENCE_OWNERSHIP",
                "DUPLICATE_MEMBER": "DUPLICATE_SEQUENCE_OWNERSHIP"}.get(d.code, d.code)
        r.status = "INVALID"
        cid = None
        match = re.match(r"\$\.connections\[(\d+)\]", d.path)
        if match:
            records = raw.get("connections", []) if isinstance(raw, dict) else r.connections
            index = int(match[1])
            if index < len(records) and isinstance(records[index], dict):
                cid = records[index].get("connection_id")
        choices = []
        if graph is not None and isinstance(d.node_id, str) and d.node_id in graph.after:
            if code == "INVALID_BRANCH_HINT":
                choices = graph.after[d.node_id]
            if code == "INVALID_MERGE_HINT" and hasattr(graph, "post"):
                merge = graph.post.get(d.node_id)
                choices = [merge] if merge is not None else []
        if not r.nodes and isinstance(raw, dict) and isinstance(raw.get("flow_id"), str):
            r.flow_id = raw["flow_id"]
        r.issue(code, d.reason, d.node_id, connection=cid, sequence=d.sequence_id,
                path=d.path, candidates=choices, severity="ERROR")
    except (Exhausted, RecursionError):
        incomplete = [n for n in r.forks if graph is None or n not in graph.confirmed]
        r.issue("TOPOLOGY_BUDGET_EXHAUSTED", "分析工作量或安全深度已达上限，保留已确认关系与未完成候选",
                path="$.budget", candidates=incomplete)
    if graph is not None:
        plans = graph.confirmed
        classify(graph, plans)
    r.pending_forks = [n for n in r.forks if n not in plans]
    if r.model is not None and any(d["severity"] != "INFO" for d in r.diagnostics):
        r.model, r.ownership, r.status = None, {}, "PARTIAL"
    if r.model is None:
        r.pending = [n["node_id"] for n in r.nodes if n["kind"] == "BUSINESS"]
    else:
        r.pending = []
    return r
