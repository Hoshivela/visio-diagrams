"""Private P1 coordinate contracts; all new coordinates use X right, Y up.

Rectangles identify their lower-left corner. Coordinate-frame ownership is a
single-parent forest, independent of overlapping computational Group references.
The legacy adapter changes orientation only when a caller supplies the location
of the legacy origin; internal transforms never require a final canvas height.
"""
from dataclasses import dataclass
import math


class CoordinateError(ValueError):
    """A coordinate contract violation with a stable location."""

    def __init__(self, code, object_id, path, message):
        self.code = code
        self.object_id = object_id
        self.path = path
        super().__init__(f"{code}: {object_id} at {path}: {message}")


def _number(value, owner, field, *, positive=False):
    try:
        finite = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise CoordinateError("INVALID_NUMBER", owner, field, "Expected a finite non-boolean number")
    if positive and value <= 0:
        raise CoordinateError("INVALID_SIZE", owner, field, "Expected a positive dimension")


def _type(value, expected, owner, field):
    if type(value) is not expected:
        raise CoordinateError("COORDINATE_TYPE", owner, field, f"Expected {expected.__name__}, got {type(value).__name__}")


def _id(value, owner, field):
    if not isinstance(value, str) or not value or value.strip() != value:
        raise CoordinateError("INVALID_ID", str(owner), field, "Expected a nonempty identifier without surrounding whitespace")


@dataclass(frozen=True)
class LocalPoint:
    x: float
    y: float

    def __post_init__(self):
        _number(self.x, "LocalPoint", "x")
        _number(self.y, "LocalPoint", "y")


@dataclass(frozen=True)
class GlobalPoint:
    x: float
    y: float

    def __post_init__(self):
        _number(self.x, "GlobalPoint", "x")
        _number(self.y, "GlobalPoint", "y")


@dataclass(frozen=True)
class LocalRect:
    x: float
    y: float
    w: float
    h: float

    def __post_init__(self):
        for key in ("x", "y", "w", "h"):
            _number(getattr(self, key), "LocalRect", key, positive=key in ("w", "h"))


@dataclass(frozen=True)
class GlobalRect:
    x: float
    y: float
    w: float
    h: float

    def __post_init__(self):
        for key in ("x", "y", "w", "h"):
            _number(getattr(self, key), "GlobalRect", key, positive=key in ("w", "h"))


@dataclass(frozen=True)
class Offset:
    """Translation from a local frame into its parent, in internal Y-up units."""
    dx: float
    dy: float

    def __post_init__(self):
        _number(self.dx, "Offset", "dx")
        _number(self.dy, "Offset", "dy")


@dataclass(frozen=True)
class CoordinateFrame:
    id: str
    offset: Offset
    parent_id: str | None = None

    def __post_init__(self):
        _id(self.id, self.id, "id")
        _type(self.offset, Offset, self.id, "offset")
        if self.parent_id is not None:
            _id(self.parent_id, self.id, "parent_id")


@dataclass(frozen=True)
class FrameHierarchy:
    """Immutable frame forest. Root offsets are relative to the global origin.

Group references express calculation membership, not transform ownership. A
shared element has one coordinate frame even when several Groups refer to it.
This structure validates and composes translations; it does not place objects.
"""
    frames: tuple[CoordinateFrame, ...] = ()

    def __post_init__(self):
        if not isinstance(self.frames, (tuple, list)):
            raise CoordinateError("COORDINATE_TYPE", "frames", "frames", "Expected a sequence of CoordinateFrame objects")
        object.__setattr__(self, "frames", tuple(self.frames))
        by_id = {}
        for index, frame in enumerate(self.frames):
            _type(frame, CoordinateFrame, "frames", f"frames[{index}]")
            if frame.id in by_id:
                raise CoordinateError("DUPLICATE_FRAME", frame.id, "id",
                                      f"frames[{index}].id: {frame.id} -> {frame.id} is not unique")
            by_id[frame.id] = frame
        for frame in self.frames:
            if frame.parent_id is not None and frame.parent_id not in by_id:
                raise CoordinateError("UNKNOWN_FRAME", frame.id, "parent_id",
                                      f"Unknown parent frame {frame.parent_id!r}: {frame.id} -> {frame.parent_id}")
        complete = set()
        for frame in self.frames:
            current = frame.id
            path = []
            visiting = set()
            while current is not None and current not in complete:
                if current in visiting:
                    raise CoordinateError("FRAME_CYCLE", current, "parent_id", "Cycle: " + " -> ".join([*path, current]))
                visiting.add(current)
                path.append(current)
                current = by_id[current].parent_id
            complete.update(visiting)

    def origin(self, frame_id: str) -> GlobalPoint:
        """Resolve a local origin by accumulating parent offsets, without layout."""
        _id(frame_id, str(frame_id), "frame_id")
        by_id = {frame.id: frame for frame in self.frames}
        if frame_id not in by_id:
            raise CoordinateError("UNKNOWN_FRAME", frame_id, "frame_id", "Frame is not defined")
        x = y = 0.0
        current = frame_id
        while current is not None:
            frame = by_id[current]
            x += frame.offset.dx
            y += frame.offset.dy
            current = frame.parent_id
        return GlobalPoint(x, y)

    def point_to_global(self, frame_id: str, point: LocalPoint) -> GlobalPoint:
        _type(point, LocalPoint, frame_id, "point")
        origin = self.origin(frame_id)
        return GlobalPoint(point.x + origin.x, point.y + origin.y)

    def point_to_local(self, frame_id: str, point: GlobalPoint) -> LocalPoint:
        _type(point, GlobalPoint, frame_id, "point")
        origin = self.origin(frame_id)
        return LocalPoint(point.x - origin.x, point.y - origin.y)

    def rect_to_global(self, frame_id: str, rect: LocalRect) -> GlobalRect:
        _type(rect, LocalRect, frame_id, "rect")
        origin = self.origin(frame_id)
        return GlobalRect(rect.x + origin.x, rect.y + origin.y, rect.w, rect.h)

    def rect_to_local(self, frame_id: str, rect: GlobalRect) -> LocalRect:
        _type(rect, GlobalRect, frame_id, "rect")
        origin = self.origin(frame_id)
        return LocalRect(rect.x - origin.x, rect.y - origin.y, rect.w, rect.h)


@dataclass(frozen=True)
class LegacyPoint:
    """Explicit legacy page coordinate: X right, Y down, in existing units."""
    x: float
    y: float

    def __post_init__(self):
        _number(self.x, "LegacyPoint", "x")
        _number(self.y, "LegacyPoint", "y")


@dataclass(frozen=True)
class LegacyRect:
    """Legacy top-left rectangle, intentionally distinct from internal types."""
    x: float
    y: float
    w: float
    h: float

    def __post_init__(self):
        for key in ("x", "y", "w", "h"):
            _number(getattr(self, key), "LegacyRect", key, positive=key in ("w", "h"))


@dataclass(frozen=True)
class LegacyCoordinateAdapter:
    """Caller-specified legacy origin expressed in the internal global frame.

Units are preserved. For a known final page H, origin GlobalPoint(0, H)
maps the old page top-left to the new page bottom-left convention. For a
not-yet-sized canvas, the caller must supply another known reference or defer
conversion. This adapter never infers a page height or a Block/Group meaning.
"""
    origin: GlobalPoint

    def __post_init__(self):
        _type(self.origin, GlobalPoint, "legacy_adapter", "origin")

    def point_to_global(self, point: LegacyPoint) -> GlobalPoint:
        _type(point, LegacyPoint, "legacy_adapter", "point")
        return GlobalPoint(self.origin.x + point.x, self.origin.y - point.y)

    def point_to_legacy(self, point: GlobalPoint) -> LegacyPoint:
        _type(point, GlobalPoint, "legacy_adapter", "point")
        return LegacyPoint(point.x - self.origin.x, self.origin.y - point.y)

    def rect_to_global(self, rect: LegacyRect) -> GlobalRect:
        _type(rect, LegacyRect, "legacy_adapter", "rect")
        return GlobalRect(self.origin.x + rect.x, self.origin.y - rect.y - rect.h, rect.w, rect.h)

    def rect_to_legacy(self, rect: GlobalRect) -> LegacyRect:
        _type(rect, GlobalRect, "legacy_adapter", "rect")
        return LegacyRect(rect.x - self.origin.x, self.origin.y - rect.y - rect.h, rect.w, rect.h)
