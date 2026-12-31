"""F4 private flow analysis. All cycle checks operate on original directed edges."""
from copy import deepcopy
from dataclasses import dataclass, field
import json

from .._flow_sequence import FlowError, FlowModel
from .._flow_sequence.codec import decode
from .._flow_sequence.model import _array
from .._flow_topology import FlowTopologyInput
from .._flow_topology.contracts import Budget, Exhausted
from .._flow_relations import _identity, _input, _projection, analyze as relations
from .._flow_relations.contracts import INPUT_FIELDS, Problem, RelationAnalysis
from .endpoints import inspect_endpoints
from .projection import project
from .registration import bind, mark_roles
from .rings import confirm_multi_exit, inventory, resolve_cycles

VERSION = "visio.private.cycles/1"
__all__ = ["VERSION", "CycleAnalysis", "analyze", "restore"]
_EXTRA = ("start_ids","end_ids","cycle_anchors","cycle_declarations")


@dataclass
class CycleAnalysis(RelationAnalysis):
    analysis_version: str = VERSION
    cycle_declarations: list = field(default_factory=list)
    cycle_anchors: list = field(default_factory=list)
    sccs: list = field(default_factory=list)
    components: list = field(default_factory=list)
    cycle_candidates: list = field(default_factory=list)
    cycle_relations: list = field(default_factory=list)
    unresolved_cycles: list = field(default_factory=list)
    start_ids: list = field(default_factory=list)
    end_ids: list = field(default_factory=list)
    structural_entries: list = field(default_factory=list)
    structural_terminals: list = field(default_factory=list)
    boundary_links: list = field(default_factory=list)
    confirmed_ownership: dict = field(default_factory=dict)
    prior_model: dict | None = None

    def issue(self,code,reason,node=None,*,cycle=None,source="topology",**kw):
        super().issue(code,reason,node,**kw)
        self.diagnostics[-1].update(cycle_id=cycle,source=source)


def _parse(raw, result):
    if isinstance(raw,FlowTopologyInput):
        raw = raw.to_dict()
    if not isinstance(raw,dict):
        raise Problem("INVALID_INPUT","$","流程输入必须是对象")
    plain = {k:v for k,v in raw.items() if k not in _EXTRA}
    try:
        data = _input(plain,result)
    except FlowError as exc:
        d = exc.diagnostic
        if d.code=="UNKNOWN_ENDPOINT":
            e = raw["connections"][int(d.path.split("[")[1].split("]")[0])]
            known = {n["node_id"]:n["kind"] for n in raw["nodes"]}
            for n, kind in ((e.get("source"),"START"),(e.get("target"),"END")):
                if (isinstance(n,str) and (known.get(n)==kind or
                        isinstance(raw.get(kind.lower()+"_ids"),list) and n in raw[kind.lower()+"_ids"])):
                    raise Problem(kind+"_ENDPOINT_INVALID",d.path,d.reason,node=d.node_id,row=e)
        raise
    for k,v in data.to_dict().items():
        setattr(result,k,v)
    result.roles = {e.connection_id:["UNCLASSIFIED"] for e in data.connections}
    for key in ("cycle_declarations","cycle_anchors"):
        setattr(result,key,deepcopy(_array(raw.get(key,[]),"$."+key)))
    return raw,plain,data


def _previous(data,existing,result,edges):
    if existing is None:
        return None
    model = existing if isinstance(existing,FlowModel) else FlowModel.from_dict(existing)
    if (data.flow_id != model.flow_id or
            {n.node_id:_identity(n) for n in model.nodes} != {n.node_id:_identity(n) for n in data.nodes}
            or any(_identity(edges.get(e.connection_id))!=_identity(e) for e in model.connections)):
        raise Problem("EXISTING_GRAPH_MISMATCH","$.existing","原节点或连接已发生变化")
    result.prior_model = model.to_dict()
    result.confirmed_ownership = {m.node_id:s.sequence_id for s in model.sequences for m in s.members}
    return model


def _prior_edges(data, model, result, edges, returns):
    if model is None:
        return
    allowed = returns | set(data.cross_connection_ids)
    allowed.update(r["closing_connection_id"] for r in result.cycle_relations if r.get("register_closed"))
    roots = {n:sid.partition("-")[0] for n,sid in result.confirmed_ownership.items()}
    ring_nodes = {n for c in result.cycle_candidates for n in c["node_ids"]}
    boundaries = {e["connection_id"] for e in result.boundary_links}
    known = {e.connection_id for e in model.connections}
    for cid in sorted(edges.keys()-allowed):
        e=edges[cid]
        if cid not in known:
            raise Problem("CROSS_SEQUENCE_NOT_DECLARED","$.connections","新增连接缺少明确意图",
                          row=dict(connection_id=cid),node=e.source,partial=True)
        if (cid not in boundaries and e.source in roots and e.target in roots and e.source not in ring_nodes
                and e.target not in ring_nodes and roots[e.source] != roots[e.target]):
            raise Problem("CROSS_SEQUENCE_NOT_DECLARED","$.cross_connection_ids",
                          "原有独立根之间的连接未声明意图",row=dict(connection_id=cid),
                          node=e.source,candidates=[e.target],partial=True)


def _ordinary(plain, prior, result, budget):
    """Use the exact F3 entry for ordinary DAGs, including its ambiguity policy."""
    base = relations(plain,existing=prior,budget=result.budget_limit-result.budget_used)
    budget.spend(base.budget_used)
    if any(d["code"]=="TOPOLOGY_BUDGET_EXHAUSTED" for d in base.diagnostics):
        raise Exhausted
    for key in ("relations","flow_relations","roles","linear_segments","paths","forks","merges",
                "pending_forks","ownership"):
        setattr(result,key,getattr(base,key))
    result.diagnostics.extend(base.diagnostics)
    result.confirmed_ownership.update(base.ownership)
    return base.model


def _run(raw,existing,result,limit):
    raw, plain, data = _parse(raw,result)
    budget = Budget(result,limit)
    _,returns = _projection(data,result)
    edges = {e.connection_id:e for e in data.connections}
    outgoing = {n.node_id:set() for n in data.nodes}
    incoming = {n:set() for n in outgoing}
    for e in data.connections:
        outgoing[e.source].add(e.target)
        incoming[e.target].add(e.source)
    outgoing = {k:sorted(v) for k,v in sorted(outgoing.items())}
    incoming = {k:sorted(v) for k,v in sorted(incoming.items())}
    budget.spend(len(outgoing)+len(edges))
    inspect_endpoints(data,result,raw,outgoing,incoming)
    groups = inventory(data,result,outgoing,incoming)
    prior = _previous(data,existing,result,edges)
    pending = resolve_cycles(data,result,prior,edges,groups,budget,returns)
    special = (len(result.start_ids)>1 or len(result.end_ids)>1
               or any(len(outgoing[n])>1 for n in result.start_ids)
               or any(len(incoming[n])>1 for n in result.end_ids))
    if not groups and not special:
        return _ordinary(plain,prior,result,budget)
    base,blocked,data = project(data,result,edges,returns,budget)
    _prior_edges(data,prior,result,edges,returns)
    model = bind(data,result,base,prior,blocked,budget)
    if model is not None and pending:
        confirm_multi_exit(result, pending)
    return model


def analyze(raw, *, existing=None, budget=1_000_000):
    """A partial analysis exposes evidence, never a partial FlowModel."""
    result = CycleAnalysis()
    model = None
    try:
        model = _run(raw,existing,result,budget)
    except Problem as exc:
        result.diagnostics.append(exc.details)
    except FlowError as exc:
        d = exc.diagnostic
        result.issue(d.code,d.reason,d.node_id,path=d.path,sequence=d.sequence_id,
                     severity="ERROR",source="explicit")
    except (Exhausted,RecursionError):
        result.issue("CYCLE_BUDGET_EXHAUSTED","工作量或安全深度达到上限，已保留候选和确认记录",
                     path="$.budget",candidates=[c["candidate_id"] for c in result.unresolved_cycles])
    mark_roles(result)
    for d in result.diagnostics:
        d.setdefault("cycle_id",None)
        d.setdefault("relation_id",None)
        d.setdefault("source","explicit" if d["severity"]=="ERROR" else "topology")
    levels = {d["severity"] for d in result.diagnostics}
    if "ERROR" in levels:
        result.status = "INVALID"
    elif model is not None and not result.unresolved_cycles and levels.issubset({"INFO"}):
        result.model, result.status = model,"COMPLETE"
    if result.model is None:
        result.ownership = {}
        result.pending = [n["node_id"] for n in result.nodes if n["kind"]=="BUSINESS"
                          and n["node_id"] not in result.confirmed_ownership]
    return result


def restore(text):
    """Recompute the graph, roles and relationships before accepting any saved state."""
    saved=decode(text)
    if not isinstance(saved,dict) or saved.get("analysis_version")!=VERSION:
        raise FlowError("UNSUPPORTED_VERSION","$.analysis_version","不支持的 F4 快照版本")
    if saved.get("status")!="COMPLETE" or not isinstance(saved.get("model"),dict):
        raise FlowError("INCOMPLETE_SNAPSHOT","$.model","只能恢复完整 F4 快照")
    raw={k:saved.get(k) for k in (*INPUT_FIELDS,"backtracks","empty_branches",*_EXTRA)}
    result=analyze(raw,existing=saved.get("prior_model"),budget=saved.get("budget_limit"))
    if result.status!="COMPLETE" or result.to_json()!=json.dumps(saved,ensure_ascii=False,sort_keys=True,allow_nan=False):
        raise FlowError("CYCLE_SNAPSHOT_MISMATCH","$","保存的序列、循环或关系与重建结果不一致")
    return result
