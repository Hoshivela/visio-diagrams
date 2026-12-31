"""F1 registry. Validate declarations without discovering paths or changing topology."""
from collections import defaultdict
from dataclasses import dataclass, fields
from functools import cache
import json
import re
from types import MappingProxyType

from .codec import attributes, check_unicode, decode
from .records import Connection, Diagnostic, FlowError, Member, Node, Sequence, as_json

VERSION = "visio.private.flow/1"
_NODE_KINDS = ("BUSINESS", "START", "END")
_SEQUENCE_ID = re.compile(r"L[1-9][0-9]*(?:-[1-9][0-9]*)*")


def _identifier(value, path, sid=None, nid=None):
    if not isinstance(value, str) or not value or any(c.isspace() for c in value):
        raise FlowError("INVALID_ID", path, "Provide a non-empty ID without whitespace", sid, nid)
    check_unicode(value, path, sid)
    return value


def _sequence_id(value, path, sid):
    value = _identifier(value, path, sid)
    if not _SEQUENCE_ID.fullmatch(value):
        raise FlowError("INVALID_SEQUENCE_ID", path,
                        "Use L followed by positive decimal segments without leading zeros, e.g. L1-2", sid)
    return value


def _array(value, path, sid=None):
    if not isinstance(value, list):
        raise FlowError("INVALID_ARRAY", path, "Expected an array", sid)
    return value


@cache
def _field_names(record):
    return frozenset(f.name for f in fields(record))


def _check_fields(row, path, record, sid=None):
    if not isinstance(row, dict):
        raise FlowError("INVALID_" + record.__name__.upper(), path, "Expected an object", sid)
    for key in row:
        if key not in _field_names(record):
            raise FlowError("UNKNOWN_FIELD", f"{path}.{key}", "Field not in this model version", sid)


def _registry(data, name, record, key):
    """Index explicitly named declarations. Never absorb duplicate IDs."""
    result = {}
    for i, row in enumerate(_array(data.get(name), f"$.{name}")):
        path = f"$.{name}[{i}]"
        sid = row.get("sequence_id") if record is Sequence and isinstance(row, dict) else None
        _check_fields(row, path, record, sid)
        validate = _sequence_id if record is Sequence else _identifier
        identity = validate(row.get(key), f"{path}.{key}", sid)
        if identity in result:
            raise FlowError("DUPLICATE_" + record.__name__.upper() + "_ID", f"{path}.{key}",
                            f"ID {identity!r} was already registered", sid, identity if record is Node else None)
        result[identity] = (row, path)
    return result


def _nodes(data):
    nodes = {}
    for nid, (row, path) in _registry(data, "nodes", Node, "node_id").items():
        kind = row.get("kind")
        if kind not in _NODE_KINDS:
            raise FlowError("INVALID_NODE_KIND", path + ".kind", f"Expected one of {_NODE_KINDS}", node_id=nid)
        nodes[nid] = Node(nid, kind, attributes(row, path))
    return nodes


def _connections(data, nodes):
    for cid, (row, path) in _registry(data, "connections", Connection, "connection_id").items():
        for field in ("source", "target"):
            nid = row.get(field)
            if not isinstance(nid, str) or nid not in nodes:
                raise FlowError("UNKNOWN_ENDPOINT", f"{path}.{field}",
                                f"Connection {cid!r} references unknown node {nid!r}", node_id=nid)
        direction = row.get("direction", "SOURCE_TO_TARGET")
        if direction != "SOURCE_TO_TARGET":
            raise FlowError("INVALID_DIRECTION", path + ".direction", "Use source and target for a directed edge")
        yield Connection(cid, row["source"], row["target"], direction, attributes(row, path))


def _members(row, path, sid, nodes):
    raw = _array(row.get("members"), path, sid)
    by_order = {}
    seen = set()
    for index, value in enumerate(raw):
        item = f"{path}[{index}]"
        _check_fields(value, item, Member, sid)
        nid = value.get("node_id")
        if not isinstance(nid, str) or nid not in nodes:
            raise FlowError("UNKNOWN_MEMBER", item + ".node_id", f"Unknown member {nid!r}", sid, nid)
        if nodes[nid].kind != "BUSINESS":
            raise FlowError("SPECIAL_MEMBER", item + ".node_id", "Use start_ids or end_ids for special nodes", sid, nid)
        if nid in seen:
            raise FlowError("DUPLICATE_MEMBER", item + ".node_id", "Repeated node within one sequence", sid, nid)
        order = value.get("member_order")
        if type(order) is not int or not 1 <= order <= len(raw) or order in by_order:
            raise FlowError("ORDER_CONFLICT", item + ".member_order",
                            f"Each position 1 through {len(raw)} must occur exactly once", sid, nid)
        seen.add(nid)
        by_order[order] = Member(nid, order)
    return tuple(by_order[i] for i in range(1, len(raw) + 1))


def _specials(row, path, sid, nodes, kind):
    key = kind.lower() + "_ids"
    refs = _array(row.get(key, []), f"{path}.{key}", sid)
    seen = set()
    for i, nid in enumerate(refs):
        if not isinstance(nid, str) or nid not in nodes or nodes[nid].kind != kind or nid in seen:
            raise FlowError(f"INVALID_{kind}_REF", f"{path}.{key}[{i}]",
                            f"Expected a distinct registered {kind} node", sid, nid)
        seen.add(nid)
    return tuple(refs)


def _sequence(row, path, sid, flow_id, nodes):
    if row.get("flow_id") != flow_id:
        raise FlowError("FLOW_MISMATCH", path + ".flow_id", f"Expected owner {flow_id!r}", sid)
    members = _members(row, path + ".members", sid, nodes)
    parent = row.get("parent_sequence_id")
    if parent is not None:
        _sequence_id(parent, path + ".parent_sequence_id", sid)
    for key in ("display_number", "source"):
        value = row.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise FlowError("INVALID_SEQUENCE", f"{path}.{key}", "Expected nonblank text or null", sid)
        if value is not None:
            check_unicode(value, f"{path}.{key}", sid)
    for key in ("branch_source_id", "merge_target_id", "entry_id", "target_id"):
        nid = row.get(key)
        if nid is not None and (not isinstance(nid, str) or nid not in nodes):
            raise FlowError("UNKNOWN_NODE_REF", f"{path}.{key}", f"Unknown node {nid!r}", sid, nid)
    if row.get("closed") is not None and type(row["closed"]) is not bool:
        raise FlowError("INVALID_SEQUENCE", path + ".closed", "Expected a boolean or null", sid)
    return Sequence(**{**row, "members": members,
                       "start_ids": _specials(row, path, sid, nodes, "START"),
                       "end_ids": _specials(row, path, sid, nodes, "END")})


def _hierarchy(sequences, declarations):
    """Resolve forward references and detect parent cycles iteratively, including deep chains."""
    children = defaultdict(list)
    parents = {}
    for sid, seq in sequences.items():
        path = declarations[sid][1]
        parent, gap = seq.parent_sequence_id, seq.insertion_point
        if parent == sid:
            raise FlowError("SELF_PARENT", path + ".parent_sequence_id", "A sequence cannot parent itself", sid)
        if parent is not None and parent not in sequences:
            raise FlowError("UNKNOWN_PARENT", path + ".parent_sequence_id", f"Unknown parent {parent!r}", sid)
        if gap is not None and (parent is None or type(gap) is not int or not 0 <= gap <= len(sequences[parent].members)):
            raise FlowError("INVALID_INSERTION_POINT", path + ".insertion_point",
                            "Use an existing parent and a gap between 0 and its member count", sid)
        parents[sid] = parent
        children[parent].append(seq)

    complete = set()
    for start in sequences:
        chain = {}
        sid = start
        while sid is not None and sid not in complete:
            if sid in chain:
                cycle = list(chain)[chain[sid]:] + [sid]
                raise FlowError("HIERARCHY_CYCLE", declarations[sid][1] + ".parent_sequence_id",
                                "Parent cycle: " + " -> ".join(cycle), sid)
            chain[sid] = len(chain)
            sid = parents[sid]
        complete.update(chain)
    # Keep the original missing-parent and cycle diagnostics ahead of prefix checks.
    for sid, parent in parents.items():
        expected = sid.rpartition("-")[0] or None
        if parent != expected:
            raise FlowError("HIERARCHY_MISMATCH", declarations[sid][1] + ".parent_sequence_id",
                            f"{sid} requires parent {expected!r}, got {parent!r}", sid)
    return {k: tuple(v) for k, v in children.items()}


def _ownership(sequences, declarations, nodes):
    """Use original input paths for conflicts. Edges and relation slots never assign members."""
    owners = {}
    for sid, (row, path) in declarations.items():
        for i, member in enumerate(row["members"]):
            nid = member["node_id"]
            if nid in owners:
                raise FlowError("DUPLICATE_OWNERSHIP", f"{path}.members[{i}].node_id",
                                f"Node {nid!r} already belongs to {owners[nid]}, cannot also belong to {sid}", sid, nid)
            owners[nid] = sid

    # All declarations are indexed, including parents declared after their children.
    for sid, seq in sequences.items():
        for field, code in (("branch_source_id", "INVALID_BRANCH_OWNER"),
                            ("merge_target_id", "INVALID_MERGE_OWNER")):
            nid = getattr(seq, field)
            if nid is None:
                continue
            parent = seq.parent_sequence_id
            if parent is None or owners.get(nid) != parent:
                raise FlowError(code, declarations[sid][1] + "." + field,
                                f"{field} must reference a business member of the direct parent. "
                                f"Parent {parent!r}, owner {owners.get(nid)!r}", sid, nid)

    for i, node in enumerate(nodes.values()):
        if node.kind == "BUSINESS" and node.node_id not in owners:
            raise FlowError("UNASSIGNED_MEMBER", f"$.nodes[{i}].node_id",
                            "Every business node needs one explicit sequence membership", node_id=node.node_id)
    return MappingProxyType({nid: (sequences[owners[nid]],) if nid in owners else () for nid in nodes})


def _notices(sequences, declarations, nodes):
    """F2 through F4 remain declarations only, even after a successful load."""
    for sid, seq in sequences.items():
        path = declarations[sid][1]
        if seq.parent_sequence_id is not None or seq.branch_source_id or seq.merge_target_id:
            yield Diagnostic("F2_DEFERRED", path, "No branch or merge inference", sid,
                             status="DEFERRED", recoverable=True)
        if not seq.members or seq.entry_id or seq.target_id:
            yield Diagnostic("F3_DEFERRED", path, "No empty path expansion or cross-sequence jump", sid,
                             status="DEFERRED", recoverable=True)
        if seq.closed is not None or seq.start_ids or seq.end_ids:
            yield Diagnostic("F4_DEFERRED", path, "No cycle or endpoint inference", sid,
                             status="DEFERRED", recoverable=True)
    if any(n.kind != "BUSINESS" for n in nodes.values()) and not any(
            s.start_ids or s.end_ids for s in sequences.values()):
        yield Diagnostic("F4_DEFERRED", "$.nodes", "Explicit endpoints only. No root selection.",
                         status="DEFERRED", recoverable=True)


@dataclass(frozen=True, init=False)
class FlowModel:
    deferred = MappingProxyType({"F2": "DEFERRED", "F3": "DEFERRED", "F4": "DEFERRED"})
    model_version: str
    flow_id: str
    nodes: tuple[Node, ...]
    connections: tuple[Connection, ...]
    sequences: tuple[Sequence, ...]

    def __init__(self, data):
        _check_fields(data, "$", FlowModel)
        if data.get("model_version") != VERSION:
            raise FlowError("UNSUPPORTED_VERSION", "$.model_version", f"Expected {VERSION!r}")
        owner = _identifier(data.get("flow_id"), "$.flow_id")
        nodes = _nodes(data)
        connections = tuple(_connections(data, nodes))
        raw = _registry(data, "sequences", Sequence, "sequence_id")
        sequences = {sid: _sequence(row, path, sid, owner, nodes) for sid, (row, path) in raw.items()}
        children = _hierarchy(sequences, raw)
        refs = _ownership(sequences, raw, nodes)

        object.__setattr__(self, "model_version", VERSION)
        object.__setattr__(self, "flow_id", owner)
        object.__setattr__(self, "nodes", tuple(nodes.values()))
        object.__setattr__(self, "connections", connections)
        object.__setattr__(self, "sequences", tuple(sequences.values()))
        object.__setattr__(self, "diagnostics", tuple(_notices(sequences, raw, nodes)))
        object.__setattr__(self, "_by_id", MappingProxyType(sequences))
        object.__setattr__(self, "_children", MappingProxyType(children))
        object.__setattr__(self, "_refs", refs)

    @property
    def roots(self):
        return self._children.get(None, ())

    def sequence(self, sequence_id):
        return self._by_id[sequence_id]

    def children_of(self, sequence_id):
        if sequence_id not in self._by_id:
            raise KeyError(sequence_id)
        return self._children.get(sequence_id, ())

    def memberships(self, node_id):
        return self._refs[node_id]

    @classmethod
    def from_dict(cls, data):
        return cls(data)

    @classmethod
    def from_json(cls, text):
        return cls(decode(text))

    def to_dict(self):
        return as_json(self)

    def to_json(self):
        return json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
