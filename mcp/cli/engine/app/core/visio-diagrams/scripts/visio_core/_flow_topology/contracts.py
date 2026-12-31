"""Private raw graph and review evidence. Sequence registration is a separate final step."""
from dataclasses import dataclass, field
import json

from .._flow_sequence import FlowError, FlowModel
from .._flow_sequence.codec import check_unicode, decode
from .._flow_sequence.model import _array, _check_fields, _connections, _identifier, _nodes
from .._flow_sequence.records import as_json

VERSION = "visio.private.topology/1"


@dataclass(frozen=True)
class Hint:
    fork_id: str
    merge_id: str | None = None
    continuation: str | None = None
    source: str | None = None


def _source(value, path):
    if value is not None:
        if not isinstance(value, str) or not value.strip():
            raise FlowError("INVALID_SOURCE", path, "来源必须为非空文本")
        check_unicode(value, path)
    return value


def _refs(data, name, known, code):
    result = []
    seen = set()
    for i, item in enumerate(_array(data.get(name, []), "$." + name)):
        if not isinstance(item, str) or item not in known or item in seen:
            raise FlowError(code, f"$.{name}[{i}]", "引用必须存在且不能重复", node_id=item if name == "entries" else None)
        result.append(item)
        seen.add(item)
    return tuple(result)


@dataclass(frozen=True, init=False)
class FlowTopologyInput:
    input_version: str
    flow_id: str
    nodes: tuple
    connections: tuple
    entries: tuple
    hints: tuple
    cross_connection_ids: tuple
    source: str | None

    def __init__(self, data):
        _check_fields(data, "$", FlowTopologyInput)
        if data.get("input_version") != VERSION:
            raise FlowError("UNSUPPORTED_VERSION", "$.input_version", f"应为 {VERSION}")
        fid = _identifier(data.get("flow_id"), "$.flow_id")
        nodes = _nodes(data)
        connections = tuple(_connections(data, nodes))
        entries = _refs(data, "entries", nodes, "INVALID_ENTRY")
        cross = _refs(data, "cross_connection_ids", {e.connection_id for e in connections}, "INVALID_CROSS_EDGE")
        hints = []
        seen = set()
        for i, row in enumerate(_array(data.get("hints", []), "$.hints")):
            path = f"$.hints[{i}]"
            _check_fields(row, path, Hint)
            for key in ("fork_id", "merge_id", "continuation"):
                ref = row.get(key)
                if ref is None and key != "fork_id":
                    continue
                if not isinstance(ref, str) or ref not in nodes or (key == "fork_id" and ref in seen):
                    code = "INVALID_MERGE_HINT" if key == "merge_id" else "INVALID_BRANCH_HINT"
                    raise FlowError(code, path + "." + key, "意图引用未知节点或重复声明分叉", node_id=ref)
            _source(row.get("source"), path + ".source")
            seen.add(row["fork_id"])
            hints.append(Hint(**row))
        object.__setattr__(self, "input_version", VERSION)
        object.__setattr__(self, "flow_id", fid)
        object.__setattr__(self, "nodes", tuple(nodes.values()))
        object.__setattr__(self, "connections", connections)
        object.__setattr__(self, "entries", entries)
        object.__setattr__(self, "cross_connection_ids", cross)
        object.__setattr__(self, "hints", tuple(hints))
        object.__setattr__(self, "source", _source(data.get("source"), "$.source"))

    @classmethod
    def from_dict(cls, data):
        return cls(data)

    @classmethod
    def from_json(cls, text):
        return cls(decode(text))

    def to_dict(self):
        return as_json(self)

    def to_json(self):
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, allow_nan=False)


@dataclass
class FlowTopologyAnalysis:
    flow_id: str | None = None
    status: str = "PARTIAL"
    model: FlowModel | None = None
    nodes: list = field(default_factory=list)
    connections: list = field(default_factory=list)
    source: str | None = None
    input_version: str = VERSION
    entries: list = field(default_factory=list)
    hints: list = field(default_factory=list)
    cross_connection_ids: list = field(default_factory=list)
    linear_segments: list = field(default_factory=list)
    forks: dict = field(default_factory=dict)
    merges: dict = field(default_factory=dict)
    paths: dict = field(default_factory=dict)
    relations: list = field(default_factory=list)
    roles: dict = field(default_factory=dict)
    cycles: list = field(default_factory=list)
    diagnostics: list = field(default_factory=list)
    ownership: dict = field(default_factory=dict)
    pending: list = field(default_factory=list)
    pending_forks: list = field(default_factory=list)
    budget_limit: int = 0
    budget_used: int = 0

    def issue(self, code, reason, node=None, *, path="$", connection=None, sequence=None,
              candidates=(), severity="WARNING"):
        self.diagnostics.append(dict(code=code, reason=reason, node_id=node, path=path,
                                     connection_id=connection, sequence_id=sequence,
                                     candidates=list(candidates), severity=severity))

    def to_dict(self):
        result = dict(vars(self))
        result["model"] = self.model.to_dict() if self.model is not None else None
        return json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))

    def to_json(self):
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, allow_nan=False)


class Exhausted(Exception):
    pass


class Budget:
    def __init__(self, result, limit):
        if type(limit) is not int or limit < 0:
            raise FlowError("INVALID_BUDGET", "$.budget", "预算必须是非负整数")
        self.result = result
        result.budget_limit = limit

    def spend(self, units=1):
        if self.result.budget_used + units > self.result.budget_limit:
            raise Exhausted
        self.result.budget_used += units
