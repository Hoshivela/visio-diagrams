"""P4 explicit local layout and proportional whitespace, independent of drawing.

Dimensions are physical inches supplied by P3. Order and slot intent are supplied
by the caller; neither identifiers nor sizes establish business reading order.
"""
from dataclasses import dataclass
import math

from .block_candidates import ElementSlot
from .budget import BudgetExceeded
from .combinations import CandidateOption
from .coordinates import LocalPoint, LocalRect
from .grids import GridCandidate, GridPadding
from .model import CandidatePlacement, GeometryProperty, MemberRef, Source, finite


@dataclass(frozen=True)
class LayoutDiagnostic:
    code: str
    object_id: str
    message: str
    status: str = "FAIL"
    blocking: bool = True


@dataclass(frozen=True)
class SpaceLimit:
    name: str
    minimum: float = 0.0
    maximum: float | None = None


@dataclass(frozen=True)
class SpaceItem:
    axis: str
    name: str
    index: int | None
    original: float
    value: float
    adjustable: bool
    minimum: float
    maximum: float | None


@dataclass(frozen=True)
class LayoutPlan:
    target: MemberRef
    candidate_id: str
    frame_id: str
    members: tuple[MemberRef, ...]
    arrangement: str
    source: Source
    direction_x: str | None = None
    direction_y: str | None = None
    grid: GridCandidate | None = None
    slots: tuple[ElementSlot, ...] = ()
    gap_x: float | None = None
    gap_y: float | None = None
    padding: GridPadding = GridPadding(0, 0, 0, 0)
    align_x: str = "left"
    align_y: str = "bottom"
    anchors: tuple[tuple[MemberRef, LocalPoint], ...] = ()
    adjustable: tuple[str, ...] = ()
    limits: tuple[SpaceLimit, ...] = ()
    u: float | None = None
    fixed_top_height: float = 0.0

    def __post_init__(self):
        for field in ("members", "slots", "adjustable", "limits"):
            object.__setattr__(self, field, tuple(getattr(self, field)))
        object.__setattr__(self, "anchors", tuple(tuple(x) for x in self.anchors))


@dataclass(frozen=True)
class LocalLayout:
    plan: LayoutPlan
    candidate: CandidateOption
    placements: tuple[CandidatePlacement, ...]
    bounds: LocalRect | None
    spacing: tuple[SpaceItem, ...]
    diagnostics: tuple[LayoutDiagnostic, ...]
    complete: bool
    budget: object
    kx: float | None = None
    ky: float | None = None
    input_sizes: tuple = ()
    target_width: float | None = None
    target_height: float | None = None


def materialize_layout(candidate, plan, sizes, *, tracker, target_width=None, target_height=None):
    """Place one candidate in its own frame, retaining computed failure snapshots.

``sizes`` maps explicit MemberRef to (width, height). Targets below natural size
are rejected: P4 expands whitespace, never silently shrinks or rescales content.
An anchor checks the resulting local position; incompatible anchors fail rather
than overriding the chosen order or stretching an element.
    """
    notes, placements, spacing = [], [], []
    bounds = None
    kx = ky = None
    input_sizes = ()
    owner = getattr(getattr(plan, "target", None), "id", "layout")

    def issue(code, message, status="FAIL"):
        notes.append(LayoutDiagnostic(code, owner, message, status))

    def finish():
        return LocalLayout(plan, candidate, tuple(placements), bounds, tuple(spacing),
                           tuple(notes), bounds is not None and not any(n.blocking for n in notes),
                           tracker.snapshot(), kx, ky, input_sizes, target_width, target_height)

    try:
        tracker.consume_evaluation()
        if type(plan) is not LayoutPlan or type(candidate) is not CandidateOption:
            issue("INVALID_LAYOUT_INPUT", "Supply a P3 CandidateOption and explicit P4 LayoutPlan")
            return finish()
        if (type(plan.target) is not MemberRef or type(plan.source) is not Source
                or not isinstance(plan.frame_id, str) or not plan.frame_id
                or candidate.id != plan.candidate_id):
            issue("INVALID_LAYOUT_BINDING", "Target, source, frame and candidate binding must be explicit")
            return finish()
        if not plan.members:
            issue("MISSING_LAYOUT_INTENT", "Supply explicit ordered members; empty content cannot be guessed", "UNKNOWN")
            return finish()
        if any(type(x) is not MemberRef for x in plan.members) or len(set(plan.members)) != len(plan.members):
            issue("DUPLICATE_LAYOUT_MEMBER", "Members must be distinct typed references")
            return finish()
        if len({x.id for x in plan.members}) != len(plan.members):
            issue("AMBIGUOUS_SLOT_ID", "Slot IDs must uniquely identify members")
            return finish()
        if type(plan.padding) is not GridPadding or plan.arrangement not in ("horizontal", "vertical", "grid"):
            issue("INVALID_LAYOUT_STRUCTURE", "Supply horizontal, vertical or grid with explicit GridPadding")
            return finish()
        if (not finite(plan.fixed_top_height) or plan.fixed_top_height < 0
                or plan.fixed_top_height > plan.padding.top):
            issue("INVALID_TITLE_RESERVATION", "Fixed title height must lie within the declared top padding")
            return finish()
        if plan.align_x not in ("left", "center", "right") or plan.align_y not in ("bottom", "center", "top"):
            issue("INVALID_ALIGNMENT", "Declare a supported horizontal and vertical alignment")
            return finish()
        if ((plan.arrangement in ("horizontal", "grid") and plan.direction_x not in ("right", "left"))
                or (plan.arrangement in ("vertical", "grid") and plan.direction_y not in ("up", "down"))):
            issue("MISSING_LAYOUT_DIRECTION", "Declare physical axis directions separately from member order", "UNKNOWN")
            return finish()
        if any(value is not None and (not finite(value) or value <= 0) for value in (target_width, target_height)):
            issue("INVALID_TARGET_SPACE", "Target dimensions must be finite positive inches")
            return finish()
        for member in plan.members:
            tracker.check()
            size = sizes.get(member)
            if (not isinstance(size, (tuple, list)) or len(size) != 2
                    or any(not finite(v) or v <= 0 for v in size)):
                issue("MISSING_MEMBER_SIZE", "No valid completed dimensions for " + member.id, "UNKNOWN")
        if notes:
            return finish()
        input_sizes = tuple((member, tuple(sizes[member])) for member in plan.members)
        by_id = {ref.id: ref for ref in plan.members}
        if plan.arrangement == "grid":
            grid = plan.grid or candidate.grid
            if type(grid) is not GridCandidate:
                issue("MISSING_GRID_CANDIDATE", "Supply the P2 rectangular grid candidate", "UNKNOWN")
                return finish()
            if candidate.grid is not None and grid != candidate.grid:
                issue("GRID_CANDIDATE_MISMATCH", "Layout slots must use the selected P3 grid")
                return finish()
            if not plan.slots:
                issue("MISSING_SLOT_MAPPING", "P2 grid candidates do not determine business slots", "UNKNOWN")
                return finish()
            if any(type(slot) is not ElementSlot for slot in plan.slots):
                issue("INVALID_EXPLICIT_SLOTS", "Supply P3 ElementSlot records")
                return finish()
            slot_ids = [slot.element_id for slot in plan.slots]
            cells = [(slot.row, slot.column) for slot in plan.slots]
            if (len(slot_ids) != len(plan.members) or set(slot_ids) != set(by_id)
                    or len(set(slot_ids)) != len(slot_ids) or len(set(cells)) != len(cells)
                    or grid.slots != len(plan.members)
                    or any(slot.row >= grid.rows or slot.column >= grid.columns for slot in plan.slots)):
                issue("INVALID_EXPLICIT_SLOTS", "Each member must occupy one distinct valid slot with no omissions")
                return finish()
            row_count, column_count = grid.rows, grid.columns
            slots = {by_id[slot.element_id]: (slot.row, slot.column) for slot in plan.slots}
        elif plan.arrangement == "horizontal":
            row_count, column_count = 1, len(plan.members)
            slots = {ref: (0, index) for index, ref in enumerate(plan.members)}
            if plan.slots or plan.grid is not None or candidate.grid is not None:
                issue("UNUSED_GRID_INTENT", "A row layout cannot silently ignore grid input")
                return finish()
        else:
            row_count, column_count = len(plan.members), 1
            slots = {ref: (index, 0) for index, ref in enumerate(plan.members)}
            if plan.slots or plan.grid is not None or candidate.grid is not None:
                issue("UNUSED_GRID_INTENT", "A column layout cannot silently ignore grid input")
                return finish()
        columns, rows = [0.0] * column_count, [0.0] * row_count
        for ref, (row, col) in slots.items():
            width, height = sizes[ref]
            columns[col], rows[row] = max(columns[col], width), max(rows[row], height)
        if plan.u is not None and (not finite(plan.u) or plan.u <= 0):
            issue("INVALID_U", "2U requires a positive measured font-bound U")
            return finish()
        gaps = []
        for axis, count in (("x", column_count), ("y", row_count)):
            gap = getattr(plan, "gap_" + axis)
            if gap is None:
                if count <= 1:
                    gap = 0.0
                elif plan.u is not None:
                    gap = 2 * plan.u
                else:
                    issue("MISSING_SPACING_INTENT", "Supply gap_" + axis + " or explicit measured U", "UNKNOWN")
                    return finish()
            if not finite(gap) or gap < 0:
                issue("INVALID_GAP", "Gaps must be finite and nonnegative")
                return finish()
            gaps.append(gap)
        allowed = {"left", "right", "top", "bottom", "gap_x", "gap_y"}
        if len(set(plan.adjustable)) != len(plan.adjustable) or any(name not in allowed for name in plan.adjustable):
            issue("INVALID_ADJUSTABLE_SPACE", "Adjustable items must name distinct padding or gap classes")
            return finish()
        limits = {}
        for limit in plan.limits:
            if (type(limit) is not SpaceLimit or limit.name not in allowed or limit.name in limits
                    or not finite(limit.minimum) or limit.minimum < 0
                    or (limit.maximum is not None and (not finite(limit.maximum) or limit.maximum < limit.minimum))):
                issue("INVALID_SPACE_LIMIT", "Supply unique finite nonnegative and consistent whitespace limits")
                return finish()
            limits[limit.name] = limit

        def expand_axis(axis, cells, first, last, gap, target):
            specs = [(first, None, getattr(plan.padding, first))]
            specs += [("gap_" + axis, index, gap) for index in range(len(cells) - 1)]
            specs += [(last, None, getattr(plan.padding, last))]
            title = plan.fixed_top_height if axis == "y" else 0.0
            # The top padding includes a fixed measured title row. Only the
            # whitespace below that row participates in proportional growth.
            if title:
                specs[-1] = (last, None, specs[-1][2] - title)
            fixed = sum(cells) + title + sum(value for name, _, value in specs if name not in plan.adjustable)
            adjustable = sum(value for name, _, value in specs if name in plan.adjustable)
            natural = fixed + adjustable
            if not finite(natural) or natural <= 0:
                issue("GEOMETRY_OVERFLOW", "Natural " + axis + " extent is not finite")
                return None
            wanted = natural if target is None else target
            if wanted < natural and not math.isclose(wanted, natural, rel_tol=1e-12, abs_tol=1e-12):
                issue("TARGET_BELOW_NATURAL", "Requested " + axis + " space is below this candidate's natural content and whitespace")
                # Keep the natural geometry as the best completed failure snapshot.
                wanted = natural
            if wanted > natural and adjustable == 0:
                issue("NO_ADJUSTABLE_SPACE", "No nonzero adjustable whitespace on " + axis)
                wanted = natural
            k = 1.0 if adjustable == 0 else max(1.0, (wanted - fixed) / adjustable)
            values = []
            for name, index, original in specs:
                value = original * k if name in plan.adjustable else original
                limit = limits.get(name, SpaceLimit(name))
                if value < limit.minimum or (limit.maximum is not None and value > limit.maximum):
                    issue("SPACE_LIMIT_VIOLATION", f"{name}[{index}]={value} violates its explicit whitespace bounds")
                spacing.append(SpaceItem(axis, name, index, original, value, name in plan.adjustable,
                                         limit.minimum, limit.maximum))
                values.append(value)
            if title:
                spacing.append(SpaceItem("y", "title_height", None, title, title, False, title, title))
                values[-1] += title
            extent = sum(cells) + sum(values)
            if not finite(extent) or any(not finite(v) for v in values):
                issue("GEOMETRY_OVERFLOW", "Expanded " + axis + " extent is not finite")
                return None
            return extent, k, values

        x_axis = expand_axis("x", columns, "left", "right", gaps[0], target_width)
        y_axis = expand_axis("y", rows, "bottom", "top", gaps[1], target_height)
        if x_axis is None or y_axis is None:
            return finish()
        width, kx, xspaces = x_axis
        height, ky, yspaces = y_axis
        bounds = LocalRect(0, 0, width, height)

        def origins(cells, spaces, reverse):
            positions = [0.0] * len(cells)
            cursor = spaces[0]
            ordered = range(len(cells) - 1, -1, -1) if reverse else range(len(cells))
            for physical_index, index in enumerate(ordered):
                positions[index] = cursor
                cursor += cells[index]
                if physical_index < len(cells) - 1:
                    cursor += spaces[physical_index + 1]
            return positions

        xs = origins(columns, xspaces, plan.direction_x == "left")
        ys = origins(rows, yspaces, plan.direction_y == "down")
        ax = {"left": 0, "center": 0.5, "right": 1}[plan.align_x]
        ay = {"bottom": 0, "center": 0.5, "top": 1}[plan.align_y]
        for member in plan.members:
            tracker.check()
            row, col = slots[member]
            w, h = sizes[member]
            rect = LocalRect(xs[col] + ax * (columns[col] - w), ys[row] + ay * (rows[row] - h), w, h)
            placements.append(CandidatePlacement(member, rect, plan.frame_id))
        actual = {p.target: p.rect for p in placements}
        seen = set()
        for anchor in plan.anchors:
            if (len(anchor) != 2 or type(anchor[0]) is not MemberRef or type(anchor[1]) is not LocalPoint
                    or anchor[0] not in actual or anchor[0] in seen):
                issue("INVALID_FIXED_ANCHOR", "Each anchor must identify one present member and typed local point")
                continue
            ref, point = anchor
            seen.add(ref)
            rect = actual[ref]
            if not (math.isclose(rect.x, point.x, abs_tol=1e-12, rel_tol=1e-12)
                    and math.isclose(rect.y, point.y, abs_tol=1e-12, rel_tol=1e-12)):
                issue("FIXED_ANCHOR_CONFLICT", "Chosen layout/space cannot preserve local anchor for " + ref.id)
        for constraint in candidate.hard_constraints or ():
            value = width if constraint.property is GeometryProperty.WIDTH else height
            if not constraint.accepts(value):
                issue("CANDIDATE_HARD_CONSTRAINT", "Actual geometry violates " + constraint.id)
        if candidate.hard_constraints is None or candidate.local_feasible is None:
            issue("CANDIDATE_FEASIBILITY_UNKNOWN", "P3 has unresolved local feasibility or hard constraints", "UNKNOWN")
        elif candidate.local_feasible is False:
            issue("CANDIDATE_LOCALLY_INFEASIBLE", "P3 candidate was explicitly locally infeasible")
        for diagnostic in candidate.diagnostics:
            if diagnostic.blocking or diagnostic.unknown:
                issue(diagnostic.code, diagnostic.reason, "UNKNOWN" if diagnostic.unknown else "FAIL")
        tracker.check()
    except BudgetExceeded as exc:
        issue(exc.code, exc.reason, "UNKNOWN")
    except (OverflowError, ValueError) as exc:
        issue("GEOMETRY_INVALID", str(exc))
    return finish()
