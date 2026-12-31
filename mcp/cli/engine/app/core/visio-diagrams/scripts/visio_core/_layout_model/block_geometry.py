"""P4 measured Block decoration and bounds; no Writer or drawing side effects.

All lengths are physical inches, except explicitly named point-size metadata.
Block membership remains the caller's original P1 reference. Groups are not
visible members and do not enter the boundary calculation.
"""
from dataclasses import dataclass

from .coordinates import GlobalRect, LocalRect
from .grids import GridPadding
from .measurement import FontContext, MeasurementSession, TextMeasurement
from .model import Block, MemberRef, ModelError, RefKind, finite


@dataclass(frozen=True)
class BlockDiagnostic:
    code: str
    object_id: str
    message: str
    status: str = "FAIL"
    blocking: bool = True


@dataclass(frozen=True)
class BlockStyle:
    base_font: FontContext
    title_alignment: str
    title_font_size_pt: float | None = None
    spacing_font_size_pt: float = 10
    border_color: str = "#000000"
    border_width_pt: float = .25
    corner_radius: float = 0
    fill: str | None = None

    def __post_init__(self):
        if type(self.base_font) is not FontContext:
            raise ModelError("INVALID_BLOCK_STYLE", "style", "base_font", "Provide an explicit P2 FontContext")
        if self.title_alignment not in ("left", "center", "right"):
            raise ModelError("TITLE_ALIGNMENT_REQUIRED", "style", "title_alignment", "Choose left, center or right explicitly")
        size = self.base_font.font_size_pt + 1 if self.title_font_size_pt is None else self.title_font_size_pt
        if not finite(size) or size <= self.base_font.font_size_pt:
            raise ModelError("INVALID_TITLE_SIZE", "style", "title_font_size_pt", "Title must be larger than the base text")
        # Reuse P2 range and minimum-font validation rather than weakening it.
        FontContext(self.base_font.font_family, size, True)
        object.__setattr__(self, "title_font_size_pt", size)
        if self.spacing_font_size_pt not in (8, 10, 12) or isinstance(self.spacing_font_size_pt, bool):
            raise ModelError("INVALID_NESTED_SPACING", "style", "spacing_font_size_pt", "Choose the measured 8, 10 or 12 pt Chinese-character width")
        if not isinstance(self.border_color, str) or not self.border_color:
            raise ModelError("INVALID_BLOCK_STYLE", "style", "border_color", "Expected explicit color metadata")
        for name in ("border_width_pt", "corner_radius"):
            value = getattr(self, name)
            if not finite(value) or value < 0:
                raise ModelError("INVALID_BLOCK_STYLE", "style", name, "Expected a finite nonnegative value")
        if self.fill is not None and not isinstance(self.fill, str):
            raise ModelError("INVALID_BLOCK_STYLE", "style", "fill", "Expected no fill or explicit color metadata")

    @property
    def title_font(self):
        return FontContext(self.base_font.font_family, self.title_font_size_pt, True)

    @property
    def spacing_font(self):
        return FontContext(self.base_font.font_family, self.spacing_font_size_pt, self.base_font.bold)


@dataclass(frozen=True)
class BlockDecoration:
    source_block: Block
    style: BlockStyle
    title_measurement: TextMeasurement | None
    spacing_measurement: TextMeasurement | None
    spacing: float | None
    title_height: float | None
    diagnostics: tuple[BlockDiagnostic, ...]
    complete: bool

    def effective_padding(self, padding):
        """Reserve decoration once, before arranging the Block's own members.

        Existing explicit margins are lower bounds; nesting does not repeatedly
        add the same margin. Each parent reserves only its own decoration.
        """
        if type(padding) is not GridPadding:
            raise ModelError("INVALID_TYPE", self.source_block.id, "padding", "Expected P2 GridPadding")
        if not self.complete:
            raise ModelError("BLOCK_DECORATION_UNKNOWN", self.source_block.id, "padding", "Measurement must succeed before reserving geometry")
        return GridPadding(max(padding.left, self.spacing), max(padding.right, self.spacing),
                           max(padding.top, self.spacing + self.title_height), max(padding.bottom, self.spacing))


def prepare_block(block, style, measurement_session):
    """Measure an unchanged single-line title and font-bound Chinese spacing."""
    if type(block) is not Block or type(style) is not BlockStyle:
        raise ModelError("INVALID_TYPE", "block", "block/style", "Expected P1 Block and explicit P4 BlockStyle")
    if not isinstance(measurement_session, MeasurementSession):
        raise ModelError("INVALID_TYPE", block.id, "measurement_session", "Use the P2 MeasurementSession")
    diagnostics = []
    title = measurement_session.measure(block.title, style.title_font)
    spacing = measurement_session.measure_u(style.spacing_font)
    for label, result in (("title", title), ("nested_spacing", spacing)):
        if not result.measured:
            issue = result.diagnostic
            diagnostics.append(BlockDiagnostic(issue.code if issue else "MEASUREMENT_FAILED", block.id,
                                               f"{label}: {issue.message if issue else result.status.value}", "UNKNOWN"))
    if title.measured and (len(title.lines) != 1 or "\n" in block.title or "\r" in block.title):
        diagnostics.append(BlockDiagnostic("TITLE_SINGLE_LINE_REQUIRED", block.id,
                                           "The explicit title contains multiple lines; a caller-owned title rule is required", "UNKNOWN"))
    complete = not diagnostics
    return BlockDecoration(block, style, title, spacing, spacing.u_width if spacing.measured else None,
                           title.height if title.measured else None, tuple(diagnostics), complete)


@dataclass(frozen=True)
class BlockGeometry:
    source_block: Block
    boundary: LocalRect | None
    title_rect: LocalRect | None
    style: BlockStyle
    decoration: BlockDecoration
    diagnostics: tuple[BlockDiagnostic, ...]
    complete: bool
    title_region: LocalRect | None = None
    members_bounds: LocalRect | None = None
    drawn: bool = False


def _union(rectangles, rect_type):
    if not rectangles:
        return None
    x = min(rect.x for rect in rectangles)
    y = min(rect.y for rect in rectangles)
    right = max(rect.x + rect.w for rect in rectangles)
    top = max(rect.y + rect.h for rect in rectangles)
    return rect_type(x, y, right - x, top - y)


def _contains(outer, inner, *, tolerance=1e-10):
    # Arithmetic round-off only; this is not a unit-dependent layout allowance.
    return (inner.x >= outer.x - tolerance and inner.y >= outer.y - tolerance
            and inner.x + inner.w <= outer.x + outer.w + tolerance
            and inner.y + inner.h <= outer.y + outer.h + tolerance)


def compute_block_geometry(block, direct_rects, decoration, allocated_bounds=None):
    """Calculate a Block in one shared local frame from direct logical members.

    A child Block's entry must be its already-computed final boundary transformed
    into this frame. ``allocated_bounds`` is the caller's earlier space budget;
    insufficient budgets fail instead of silently expanding after composition.
    Extra entries (including overlapping Groups) do not change membership.
    """
    if type(block) is not Block or type(decoration) is not BlockDecoration:
        raise ModelError("INVALID_TYPE", "block", "block/decoration", "Expected original Block and measured decoration")
    if decoration.source_block is not block:
        raise ModelError("BLOCK_DECORATION_MISMATCH", block.id, "decoration", "Decoration must reference the same original Block")
    if allocated_bounds is not None and type(allocated_bounds) is not LocalRect:
        raise ModelError("INVALID_TYPE", block.id, "allocated_bounds", "Expected LocalRect or explicit unknown")
    diagnostics = list(decoration.diagnostics)
    rectangles = []
    if not block.members:
        diagnostics.append(BlockDiagnostic("EMPTY_BLOCK", block.id, "No direct logical members are available for a final content boundary", "UNKNOWN"))
    for member in block.members:
        rect = direct_rects.get(member)
        if rect is None:
            diagnostics.append(BlockDiagnostic("UNPOSITIONED_BLOCK_MEMBER", block.id,
                                               f"Direct {member.kind.value} member {member.id!r} has no final rectangle", "UNKNOWN"))
        elif type(rect) is not LocalRect:
            diagnostics.append(BlockDiagnostic("BLOCK_MEMBER_FRAME_UNKNOWN", block.id,
                                               f"Member {member.id!r} must be transformed to this Block's local frame", "UNKNOWN"))
        else:
            rectangles.append(rect)
    content = _union(rectangles, LocalRect)
    if not decoration.complete or content is None:
        return BlockGeometry(block, None, None, decoration.style, decoration, tuple(diagnostics), False,
                             members_bounds=content)
    s, title_h = decoration.spacing, decoration.title_height
    minimal = LocalRect(content.x - s, content.y - s, content.w + 2 * s, content.h + 2 * s + title_h)
    boundary = minimal if allocated_bounds is None else allocated_bounds
    if not _contains(boundary, minimal):
        diagnostics.append(BlockDiagnostic("BLOCK_ALLOCATION_TOO_SMALL", block.id,
                                           "Allocated bounds do not contain direct members plus measured title and nested spacing"))
    if allocated_bounds is not None:
        for member in block.members:
            rect = direct_rects.get(member)
            if type(rect) is LocalRect and not _contains(boundary, rect):
                diagnostics.append(BlockDiagnostic("BLOCK_MEMBER_OUTSIDE", block.id,
                                                   f"Direct member {member.id!r} lies outside the allocated Block"))
    inner_width = boundary.w - 2 * s
    title = decoration.title_measurement
    title_rect = region = None
    if inner_width <= 0 or boundary.h < title_h:
        diagnostics.append(BlockDiagnostic("BLOCK_TITLE_REGION_TOO_SMALL", block.id,
                                           "The allocation cannot contain a measured single-line title region"))
    else:
        region = LocalRect(boundary.x + s, boundary.y + boundary.h - title_h, inner_width, title_h)
        if title.width > inner_width + 1e-10:
            diagnostics.append(BlockDiagnostic("BLOCK_TITLE_TOO_WIDE", block.id,
                                               "The unchanged single-line title exceeds the available width; request an explicit wider candidate or title rule"))
        if title.width > 0:
            x = region.x
            if decoration.style.title_alignment == "center":
                x += (inner_width - title.width) / 2
            elif decoration.style.title_alignment == "right":
                x += inner_width - title.width
            title_rect = LocalRect(x, region.y, title.width, title_h)
    return BlockGeometry(block, boundary, title_rect, decoration.style, decoration, tuple(diagnostics),
                         not any(d.blocking for d in diagnostics), region, content)


def validate_block_hierarchy(blocks):
    """Diagnose raw Block lists before a P1 LayoutModel can be constructed.

    This validation does not infer or repair membership, nor does it duplicate
    P1 construction. It allows geometry callers to retain useful diagnostics for
    malformed or incomplete boundary requests.
    """
    diagnostics = []
    by_id = {}
    owners = {}
    for block in blocks:
        if type(block) is not Block:
            diagnostics.append(BlockDiagnostic("INVALID_BLOCK", "blocks", "Expected P1 Block records"))
            continue
        if block.id in by_id:
            diagnostics.append(BlockDiagnostic("DUPLICATE_BLOCK", block.id, "Block ID occurs more than once"))
        by_id[block.id] = block
    for block in by_id.values():
        for member in block.members:
            if member in owners:
                diagnostics.append(BlockDiagnostic("MULTIPLE_BLOCK_OWNERS", member.id, "A logical member belongs to multiple Blocks"))
            owners[member] = block.id
            if member.kind is RefKind.BLOCK and member.id not in by_id:
                diagnostics.append(BlockDiagnostic("UNKNOWN_BLOCK_MEMBER", block.id, f"Unknown child Block {member.id!r}", "UNKNOWN"))
        if block.parent_id is not None and block.parent_id not in by_id:
            diagnostics.append(BlockDiagnostic("UNKNOWN_BLOCK_PARENT", block.id, f"Unknown parent Block {block.parent_id!r}", "UNKNOWN"))
    for block in by_id.values():
        expected = owners.get(MemberRef(RefKind.BLOCK, block.id))
        if expected != block.parent_id:
            diagnostics.append(BlockDiagnostic("BLOCK_PARENT_MISMATCH", block.id,
                                               f"Declared parent {block.parent_id!r} differs from logical owner {expected!r}"))
    complete = set()
    for start in by_id:
        if start in complete:
            continue
        stack = [(start, 0)]
        active = {start: 0}
        path = [start]
        while stack:
            node, index = stack[-1]
            children = tuple(member.id for member in by_id[node].members
                             if member.kind is RefKind.BLOCK and member.id in by_id)
            if index == len(children):
                complete.add(node)
                active.pop(node, None)
                path.pop()
                stack.pop()
                continue
            child = children[index]
            stack[-1] = (node, index + 1)
            if child in active:
                cycle = path[active[child]:] + [child]
                diagnostics.append(BlockDiagnostic("BLOCK_CYCLE", child, "Cycle: " + " -> ".join(cycle)))
            elif child not in complete:
                active[child] = len(path)
                path.append(child)
                stack.append((child, 0))
    return tuple(diagnostics)


@dataclass(frozen=True)
class CanvasGeometry:
    bounds: GlobalRect | None
    diagnostics: tuple[BlockDiagnostic, ...]
    complete: bool


def natural_bounds(rectangles, padding=None, fixed_page=None):
    """Union final visible global rectangles, without default padding or page.

    This is a content-range calculation, not a coordinate normalization. Negative
    coordinates remain negative. An explicit fixed page is checked as a hard
    containment constraint; it does not move or shrink the scene.
    """
    if padding is not None and type(padding) is not GridPadding:
        raise ModelError("INVALID_TYPE", "canvas", "padding", "Expected explicit GridPadding")
    if fixed_page is not None and type(fixed_page) is not GlobalRect:
        raise ModelError("INVALID_TYPE", "canvas", "fixed_page", "Expected explicit GlobalRect")
    rectangles = tuple(rectangles)
    diagnostics = []
    known = []
    for index, rect in enumerate(rectangles):
        if type(rect) is GlobalRect:
            known.append(rect)
        else:
            diagnostics.append(BlockDiagnostic("UNPOSITIONED_CANVAS_OBJECT", str(index),
                                               "A visible object has no final global rectangle", "UNKNOWN"))
    if not known:
        diagnostics.append(BlockDiagnostic("EMPTY_CANVAS", "canvas", "No positioned visible objects define a natural canvas", "UNKNOWN"))
        return CanvasGeometry(None, tuple(diagnostics), False)
    bounds = _union(known, GlobalRect)
    if padding is not None:
        bounds = GlobalRect(bounds.x - padding.left, bounds.y - padding.bottom,
                            bounds.w + padding.left + padding.right, bounds.h + padding.bottom + padding.top)
    if fixed_page is not None and not _contains(fixed_page, bounds):
        diagnostics.append(BlockDiagnostic("FIXED_PAGE_OVERFLOW", "canvas", "Natural bounds exceed the explicit fixed page"))
    return CanvasGeometry(bounds, tuple(diagnostics), not any(d.blocking for d in diagnostics))
