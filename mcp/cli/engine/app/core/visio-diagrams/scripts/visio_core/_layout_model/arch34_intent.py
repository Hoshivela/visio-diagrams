"""Frozen TASK-19 only. This is not a public diagram dialect or a legacy projection."""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from ..contracts import normalize
from ..errors import GenerationError
from ..semantic_layout import from_public
from .coordinates import CoordinateFrame, Offset
from .model import BasicElement, LayoutModel, Source, SourceKind


TASK19_SHA256 = "c29b2b2cc5ce9264724a0abaaefcfb77fcc9065d23ebd2dc3b412e0534f8a10c"
ORIGINAL_SHA256 = "37dd0278659ec9603352c00e4226a037cc4a60c94b901685336b915ecc75dc10"
_READING = ("channel", "data", "access", "business", "ops")
_FOLD = ("right", "down", "left", "down", "right", "down")


@dataclass(frozen=True)
class VisualGroup:
    id: str
    title: str
    members: tuple[str, ...]
    path: str
    style_source: str = "derived: default visual group style (no explicit style)"


@dataclass(frozen=True)
class SourceField:
    path: str
    value: str
    origin: str
    target: str


@dataclass(frozen=True)
class Arch34Intent:
    original_bytes: bytes
    source_sha256: str
    normalized_json: str
    fields: tuple[SourceField, ...]
    model: LayoutModel
    groups: tuple[VisualGroup, ...]
    page_title: str
    page_title_path: str = "$.page.title"
    page_style_source: str = "derived: page title defaults"

    @property
    def original(self):
        return json.loads(self.original_bytes)

    @property
    def normalized(self):
        return json.loads(self.normalized_json)

    @property
    def semantic(self):
        # The legacy parser's nested dictionaries are mutable. Return a new
        # view every time, with the same per-operation hard bindings.
        data = self.normalized
        layout = data["layout"]
        return from_public(layout["semantic"], layout, {n["id"] for n in data["nodes"]})[0]

    @property
    def alignments(self):
        return self.normalized["layout"]["semantic"]["alignments"]


def _fields(v, path="$"):
    if isinstance(v, dict):
        for key, child in v.items():
            yield from _fields(child, f"{path}.{key}")
    elif isinstance(v, list):
        for index, child in enumerate(v):
            yield from _fields(child, f"{path}[{index}]")
    else:
        destinations = (("$.nodes[", "model.elements"), ("$.edges[", "topology"),
                        ("$.layout.groups[", "groups"), ("$.page.title", "page_title"),
                        ("$.layout.semantic.", "spatial_intent"))
        target = next((name for prefix, name in destinations if path.startswith(prefix)), "normalized")
        yield SourceField(path, v, "task19" if target == "spatial_intent" else "both", target)


def _require(condition, path, message):
    if not condition:
        raise GenerationError("ARCH34_INTENT_MISMATCH", message, path)


def read_arch34(path_or_bytes):
    """Validate copies with the old contract and bind only to the frozen bytes."""
    raw = path_or_bytes if isinstance(path_or_bytes, bytes) else Path(path_or_bytes).read_bytes()
    digest = sha256(raw).hexdigest()
    original = json.loads(raw)
    doc, layout, _ = normalize(deepcopy(original))
    _require(doc.get("page", {}).get("title") == "企业工单平台组件架构", "$.page.title",
             "Missing or altered page title")
    _require(layout.get("mode") == "intent" and "semantic" in layout, "$.layout", "Missing intent")
    leaves = tuple(BasicElement(n["id"], n["text"], Source(SourceKind.AGENT, f"$.nodes[{i}]"),
                                frame_id="root") for i, n in enumerate(doc["nodes"]))
    model = LayoutModel(elements=leaves, frames=(CoordinateFrame("root", Offset(0, 0)),))
    groups = tuple(VisualGroup(g["id"], g["title"], tuple(g["members"]), f"$.layout.groups[{i}]")
                   for i, g in enumerate(layout["groups"]))
    owners = {m: g.id for g in groups for m in g.members}
    ids = {n.id for n in leaves}
    _require(len(ids) == len(owners) == sum(len(g.members) for g in groups) == 34
             and set(owners) == ids and len(groups) == 5, "$.layout.groups", "Invalid visual partition")
    semantic, _ = from_public(layout["semantic"], layout, ids)
    _require(semantic.reading_order == _READING, "$.layout.semantic.readingOrder", "Reading order changed")
    members = {g.id: g.members for g in groups}
    for i, plan in enumerate(semantic.group_intents):
        path = f"$.layout.semantic.groupLayouts[{i}]"
        group = plan["groupId"]
        _require(tuple(plan["mainSequence"]) == members[group], path + ".sequence", "Member order changed")
        if group in ("access", "business"):
            _require(tuple(plan.get("foldPolicy", {}).get("steps", ())) == _FOLD,
                     path + ".foldSteps", "Expected six directed steps")
    edges = doc["edges"]
    _require(len({e["id"] for e in edges}) == len(edges) == 51 and
             Counter(e.get("role") for e in edges) == {"main": 19, "auxiliary": 32} and
             sum(owners[e["from"]] != owners[e["to"]] for e in edges) == 33,
             "$.edges", "Unexpected topology or role inventory")
    # This binding also rejects edits which preserve every count and relation
    # type, such as an endpoint swap or a label moved to another edge.
    if digest != TASK19_SHA256:
        raise GenerationError("ARCH34_SOURCE_HASH_MISMATCH", "Only frozen TASK-19 bytes are supported",
                              "$", expected=TASK19_SHA256, actual=digest)
    fields = tuple(_fields(original))
    _require(len(fields) == 527 and fields == tuple(_fields(doc)), "$", "Source projection changed")
    return Arch34Intent(raw, digest, json.dumps(doc, ensure_ascii=False, allow_nan=False), fields,
                        model, groups, doc["page"]["title"])
