"""Private relation evidence around a validated F2 analysis. No F1 record changes."""
from dataclasses import dataclass, field, fields
import json

from .._flow_sequence import FlowError
from .._flow_sequence.codec import check_unicode, decode
from .._flow_sequence.model import _array, _identifier
from .._flow_topology import FlowTopologyAnalysis, FlowTopologyInput

VERSION = "visio.private.relations/1"
INPUT_FIELDS = tuple(f.name for f in fields(FlowTopologyInput))


@dataclass
class RelationAnalysis(FlowTopologyAnalysis):
    relation_version: str = VERSION
    empty_branches: list = field(default_factory=list)
    backtracks: list = field(default_factory=list)
    flow_relations: list = field(default_factory=list)


class Problem(Exception):
    def __init__(self, code, path, reason, *, row=None, node=None, candidates=(), partial=False):
        row = row or {}
        self.status = "PARTIAL" if partial else "INVALID"
        self.details = dict(code=code, path=path, reason=reason, candidates=list(candidates),
                            severity="WARNING" if partial else "ERROR", relation_id=row.get("relation_id"),
                            sequence_id=row.get("sequence_id") or row.get("source_sequence_id"),
                            node_id=node or row.get("source_node_id") or row.get("entry_id"),
                            connection_id=row.get("connection_id"))
        super().__init__(reason)


def declarations(raw, key):
    """Check the private fields before any of them can influence structural analysis."""
    allowed = {"relation_id", "connection_id", "source"}
    if key == "backtracks":
        allowed.update(("source_node_id", "target_node_id", "source_sequence_id",
                        "target_sequence_id", "anchor_node_id", "steps_back"))
    else:
        allowed.update(("sequence_id", "parent_sequence_id", "entry_id", "target_id", "members"))
    rows = []
    for i, row in enumerate(_array(raw.get(key, []), "$." + key)):
        path = f"$.{key}[{i}]"
        if not isinstance(row, dict):
            raise Problem("INVALID_RELATION", path, "关系必须是对象")
        for k, v in row.items():
            if k not in allowed:
                raise Problem("UNKNOWN_FIELD", f"{path}.{k}", "未知的关系字段", row=row)
            if k == "members":
                if not isinstance(v, list) or v:
                    raise Problem("EMPTY_SEQUENCE_HAS_BUSINESS_MEMBER", path+".members",
                                  "空分支成员必须为空数组", row=row)
            elif k == "steps_back":
                if type(v) is not int or v <= 0:
                    raise Problem("BACKTRACK_STEPS_INVALID", path+".steps_back",
                                  "回退步数必须是正整数", row=row)
            elif k == "source":
                if not isinstance(v, str) or not v.strip():
                    raise Problem("INVALID_SOURCE", path+".source", "来源必须为非空文本", row=row)
                check_unicode(v, path+".source")
            elif v is not None:
                _identifier(v, f"{path}.{k}")
        rows.append({k: ([] if k == "members" else v) for k, v in row.items()})
    return rows


def restore(text):
    """Rebuild all references, including authored F1 IDs, before accepting a snapshot."""
    from . import analyze

    saved = decode(text)
    if not isinstance(saved, dict) or saved.get("relation_version") != VERSION:
        raise FlowError("UNSUPPORTED_VERSION", "$.relation_version", "不支持的关系快照版本")
    if saved.get("status") != "COMPLETE" or not isinstance(saved.get("model"), dict):
        raise FlowError("INCOMPLETE_SNAPSHOT", "$.model", "只能恢复已提交的完整关系快照")
    raw = {k: saved.get(k) for k in (*INPUT_FIELDS, "backtracks", "empty_branches")}
    result = analyze(raw, budget=saved.get("budget_limit"), existing=saved["model"])
    if result.status != "COMPLETE" or result.to_json() != json.dumps(
            saved, ensure_ascii=False, allow_nan=False, sort_keys=True):
        raise FlowError("RELATION_SNAPSHOT_MISMATCH", "$", "重建的关系、成员、连接或诊断与快照不一致")
    return result
