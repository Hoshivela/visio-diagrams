"""Opt-in, conservative projection; never called by the public generator.

Only flat box elements without edges, styles or layout constraints are projected.
Everything else stays on its existing path. The complete input is retained as
immutable JSON; returning it never serializes new model coordinates as old data.
This is a source projection, not a bidirectional diagram editing adapter.
"""
from dataclasses import dataclass
from copy import deepcopy
import json

from ..contracts import load, normalize, SCHEMA
from .coordinates import (CoordinateFrame, FrameHierarchy, GlobalPoint,
                          LegacyCoordinateAdapter, LegacyRect, Offset)
from .model import BasicElement, LayoutModel, Source, Constraint, ConstraintKind, ModelError


@dataclass(frozen=True)
class MappingDiagnostic:
    code: str
    object_id: str
    path: str
    reason: str


@dataclass(frozen=True)
class LegacyProjection:
    original_json: str
    model: LayoutModel | None
    diagnostics: tuple[MappingDiagnostic, ...] = ()

    @property
    def keep_legacy_path(self):
        return self.model is None

    def original_document(self):
        """Fresh copy of original input, with old group/container/coordinate semantics."""
        return json.loads(self.original_json)


def project_legacy(description, *, source: Source, coordinates: LegacyCoordinateAdapter | None = None):
    """Project a precisely bounded subset, otherwise retain the old document.

Valid but unrepresented fields trigger a diagnostic rather than being dropped.
Invalid old inputs still raise their existing GenerationError. The adapter is
explicitly supplied for positioned rectangles, even when page height is known.
Unknown minima and visual roles remain unknown; no measurement is performed.
"""
    if type(source) is not Source:
        raise ModelError("INVALID_SOURCE", "diagram", "source", "Supply the input's explicit provenance")
    raw = load(description)
    # Existing normalization mutates its argument, so validate only a fresh copy.
    normalize(deepcopy(raw))
    original_json = json.dumps(raw, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    diagnostics = []

    def unsupported(object_id, path, reason):
        diagnostics.append(MappingDiagnostic("KEEP_LEGACY_PATH", object_id, path, reason))

    if raw.get("schema") != SCHEMA:
        unsupported("diagram", "$.schema", "Legacy Geometry is preserved without guessed mapping")
    layout = raw.get("layout", {})
    if set(layout) - {"mode"} or layout.get("mode", "auto") not in ("auto", "positioned"):
        unsupported("diagram", "$.layout", "Visual groups and layout constraints keep their existing semantics")
    if raw.get("page", {}):
        unsupported("page", "$.page", "Page dimensions, styling, titles and policies are not P1 element data")
    if raw["edges"]:
        unsupported("diagram", "$.edges", "Connections stay on the old path; P1 does not project routes")
    for index, node in enumerate(raw["nodes"]):
        path = f"$.nodes[{index}]"
        allowed = {"id", "text", "kind", "size", "position"}
        if set(node) - allowed or node.get("kind", "box") != "box":
            unsupported(node["id"], path, "Only plain boxes map; parent/container, style and other fields remain legacy")
        if "position" in node and "size" not in node:
            unsupported(node["id"], path + ".size", "A top-left position needs known height to map the lower-left corner")
        if "position" in node and type(coordinates) is not LegacyCoordinateAdapter:
            unsupported(node["id"], path + ".position", "Supply an explicit LegacyCoordinateAdapter with a known reference origin")
    if diagnostics:
        return LegacyProjection(original_json, None, tuple(diagnostics))

    # A single explicit identity frame carries independent leaf geometry.
    frame = CoordinateFrame("legacy_projection", Offset(0, 0))
    frames = FrameHierarchy((frame,))
    elements = []
    for node in raw["nodes"]:
        width = node.get("size", {}).get("width")
        height = node.get("size", {}).get("height")
        position = None
        constraints = []
        if "size" in node:
            constraints.append(Constraint(ConstraintKind.HARD, "Explicit legacy size", source))
        if "position" in node:
            box = coordinates.rect_to_global(LegacyRect(node["position"]["x"], node["position"]["y"], width, height))
            position = frames.point_to_local(frame.id, GlobalPoint(box.x, box.y))
            constraints.append(Constraint(ConstraintKind.HARD, "Explicit legacy position", source))
        elements.append(BasicElement(id=node["id"], content=node.get("text", ""), source=source,
                                     position=position, width=width, height=height,
                                     frame_id=frame.id, constraints=tuple(constraints)))
    model = LayoutModel(elements=tuple(elements), frames=(frame,))
    return LegacyProjection(original_json, model)
