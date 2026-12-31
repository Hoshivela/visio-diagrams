"""P4 position Goals over immutable P1 placements and coordinate frames.

Operations are explicit adapters to P1 Goal declarations, not a second Goal
system. Alignment values and spans use global, Y-up physical coordinates.
Owners move through their frame offset; descendants keep their local geometry.
"""
from dataclasses import dataclass, replace

from .budget import BudgetExceeded, BudgetSnapshot, BudgetTracker
from .coordinates import CoordinateError, CoordinateFrame, FrameHierarchy, GlobalRect, LocalRect, Offset
from .goal_schedule import GoalSchedule, ScheduleStatus, schedule_goals
from .model import (CandidatePlacement, ConstraintKind, GeometryProperty, LayoutModel,
                    MemberRef, ModelError, RefKind, finite, identifier)


X, Y = GeometryProperty.X, GeometryProperty.Y
OPERATIONS = {
    "align_left": (X, 0), "align_right": (X, 1), "align_center_x": (X, .5),
    "align_bottom": (Y, 0), "align_top": (Y, 1), "align_center_y": (Y, .5),
    "distribute_x": (X, None), "distribute_y": (Y, None),
}


@dataclass(frozen=True)
class GeometryOperation:
    goal_id: str
    operation: str
    ordered_targets: tuple[MemberRef, ...] = ()
    reference: MemberRef | None = None
    value: float | None = None
    gap: float | None = None
    span: tuple[float, float] | None = None

    def __post_init__(self):
        identifier(self.goal_id, "operation", "goal_id")
        identifier(self.operation, self.goal_id, "operation")
        object.__setattr__(self, "ordered_targets", tuple(self.ordered_targets))
        if any(type(x) is not MemberRef for x in self.ordered_targets):
            raise ModelError("INVALID_OPERATION", self.goal_id, "ordered_targets", "Use P1 MemberRef records")
        if self.reference is not None and type(self.reference) is not MemberRef:
            raise ModelError("INVALID_OPERATION", self.goal_id, "reference", "Use P1 MemberRef")
        for name in ("value", "gap"):
            value = getattr(self, name)
            if value is not None and (not finite(value) or (name == "gap" and value < 0)):
                raise ModelError("INVALID_OPERATION", self.goal_id, name, "Use finite coordinates and a nonnegative minimum gap")
        if self.span is not None:
            if not isinstance(self.span, (tuple, list)) or len(self.span) != 2 or not all(finite(x) for x in self.span):
                raise ModelError("INVALID_OPERATION", self.goal_id, "span", "Supply two finite explicit bounds")
            object.__setattr__(self, "span", tuple(self.span))


@dataclass(frozen=True)
class GeometryGoalDiagnostic:
    code: str
    object_id: str
    message: str
    status: str
    blocking: bool = True


@dataclass(frozen=True)
class GoalGeometryRecord:
    goal_id: str
    status: str
    message: str
    changed_targets: tuple[MemberRef, ...] = ()


@dataclass(frozen=True)
class GeometryGoalResult:
    placements: tuple[CandidatePlacement, ...]
    frames: tuple[CoordinateFrame, ...]
    records: tuple[GoalGeometryRecord, ...]
    diagnostics: tuple[GeometryGoalDiagnostic, ...]
    schedule: GoalSchedule | None
    budget: BudgetSnapshot
    status: str


class _Blocked(Exception):
    def __init__(self, code, owner, message, status="FAILED"):
        self.diagnostic = GeometryGoalDiagnostic(code, owner, message, status)


def _global(placement, hierarchy):
    if placement.frame_id is None:
        raise _Blocked("MISSING_COORDINATE_FRAME", placement.target.id, "No explicit coordinate frame", "DEFERRED")
    return hierarchy.rect_to_global(placement.frame_id, placement.rect)


def _in_frame(frame_id, ancestor_id, frames):
    while frame_id is not None:
        if frame_id == ancestor_id:
            return True
        frame_id = frames[frame_id].parent_id
    return False


def _targets(goal, operation):
    if operation.operation not in OPERATIONS:
        raise _Blocked("UNSUPPORTED_GEOMETRY_OPERATION", goal.id, "No P4 implementation for " + operation.operation, "DEFERRED")
    prop, _ = OPERATIONS[operation.operation]
    targets = operation.ordered_targets
    if not targets:
        raise _Blocked("MISSING_LAYOUT_ORDER", goal.id, "Supply explicit ordered_targets; Goal/ID order is not business order", "DEFERRED")
    if len(set(targets)) != len(targets):
        raise _Blocked("DUPLICATE_OPERATION_TARGET", goal.id, "Ordered targets must be unique")
    accesses = {x.target: x for x in goal.access}
    if any(target not in goal.targets or target not in accesses or prop not in accesses[target].writes for target in targets):
        raise _Blocked("UNDECLARED_GEOMETRY_WRITE", goal.id, "Every moved target must declare the required X/Y write")
    declared = {(a.target, p) for a in goal.access for p in a.writes}
    if declared != {(target, prop) for target in targets}:
        raise _Blocked("UNSUPPORTED_DECLARED_WRITES", goal.id, "One operation must account for every declared Goal write", "DEFERRED")
    if operation.reference is not None:
        access = accesses.get(operation.reference)
        if access is None or prop not in access.reads | access.writes:
            raise _Blocked("UNDECLARED_GEOMETRY_READ", goal.id, "Reference alignment requires declared position read access")
    return prop


def _proposals(goal, operation, placements, hierarchy):
    prop = _targets(goal, operation)
    rects = {}
    for target in operation.ordered_targets:
        if target not in placements:
            raise _Blocked("UNPOSITIONED_TARGET", target.id, "Goal target has no completed placement", "DEFERRED")
        rects[target] = _global(placements[target], hierarchy)
    axis = "x" if prop is X else "y"
    dimension = "w" if prop is X else "h"
    alignment = OPERATIONS[operation.operation][1]
    if alignment is not None:
        if operation.gap is not None or operation.span is not None:
            raise _Blocked("AMBIGUOUS_OPERATION", goal.id, "Alignment does not consume distribution gap/span")
        if (operation.value is None) == (operation.reference is None):
            raise _Blocked("MISSING_ALIGNMENT_TARGET" if operation.value is None else "AMBIGUOUS_ALIGNMENT_TARGET",
                           goal.id, "Supply exactly one alignment coordinate or reference", "DEFERRED")
        value = operation.value
        if operation.reference is not None:
            if operation.reference not in placements:
                raise _Blocked("UNPOSITIONED_REFERENCE", operation.reference.id, "Reference requires a completed rectangle", "DEFERRED")
            reference = _global(placements[operation.reference], hierarchy)
            value = getattr(reference, axis) + alignment * getattr(reference, dimension)
        return {target: value - alignment * getattr(rect, dimension) for target, rect in rects.items()}
    if operation.reference is not None or operation.value is not None:
        raise _Blocked("AMBIGUOUS_OPERATION", goal.id, "Distribution consumes explicit span or minimum gap, not reference/value")
    if operation.span is None and operation.gap is None:
        raise _Blocked("MISSING_DISTRIBUTION_SPACE", goal.id, "Supply span or minimum gap", "DEFERRED")
    count = len(rects)
    minimum = 0 if operation.gap is None else operation.gap
    sizes = [getattr(rects[target], dimension) for target in operation.ordered_targets]
    direction = 1
    if operation.span is not None:
        begin, end = operation.span
        direction = 1 if end >= begin else -1
        available = abs(end - begin)
        if available < sum(sizes) + minimum * (count - 1):
            raise _Blocked("DISTRIBUTION_SPACE_TOO_SMALL", goal.id, "Explicit span cannot contain sizes and minimum gaps")
        if count == 1 and available != sizes[0]:
            raise _Blocked("SINGLE_TARGET_DISTRIBUTION_UNKNOWN", goal.id, "One target cannot define an equal-gap distribution over extra space", "DEFERRED")
        gap = minimum if count == 1 else (available - sum(sizes)) / (count - 1)
        cursor = begin
    else:
        gap = minimum
        cursor = getattr(rects[operation.ordered_targets[0]], axis)
    result = {}
    for target, size in zip(operation.ordered_targets, sizes):
        result[target] = cursor if direction == 1 else cursor - size
        cursor += direction * (size + gap)
    return result


def _apply(placements, frames, owners, proposal, prop):
    hierarchy = FrameHierarchy(tuple(frames.values()))
    moving_frames = {target: owners[target] for target in proposal if target in owners}
    for owner, frame_id in moving_frames.items():
        for target in proposal:
            if target != owner and (_in_frame(placements[target].frame_id, frame_id, frames)
                    or target in moving_frames and _in_frame(moving_frames[target], frame_id, frames)):
                raise _Blocked("OVERLAPPING_MOVEMENT_TARGETS", owner.id, "An operation cannot move a frame and its descendant independently")
    new_placements, new_frames = dict(placements), dict(frames)
    for target, value in proposal.items():
        placement = placements[target]
        rect = _global(placement, hierarchy)
        current = rect.x if prop is X else rect.y
        delta = value - current
        if not finite(value) or not finite(delta):
            raise _Blocked("GEOMETRY_OVERFLOW", target.id, "Computed coordinate is not finite")
        if target.kind in (RefKind.BLOCK, RefKind.GROUP):
            if target not in owners:
                raise _Blocked("MISSING_OWNER_FRAME", target.id, "Block/Group movement needs an explicit owned frame", "DEFERRED")
            frame_id = owners[target]
            frame = new_frames[frame_id]
            new_frames[frame_id] = replace(frame, offset=Offset(
                frame.offset.dx + (delta if prop is X else 0),
                frame.offset.dy + (delta if prop is Y else 0)))
            # An owner rectangle may be represented inside its own frame, or in
            # its parent's frame. Only the latter needs its own local update.
            if _in_frame(placement.frame_id, frame_id, frames):
                continue
        local = placement.rect
        new_placements[target] = replace(placement, rect=LocalRect(
            local.x + (delta if prop is X else 0), local.y + (delta if prop is Y else 0), local.w, local.h))
    FrameHierarchy(tuple(new_frames.values()))
    return new_placements, new_frames


def execute_geometry_goals(model, placements, frames, operations, *, tracker,
                           completed_goal_ids=(), owner_frames=()):
    """Execute declared position Goals atomically, retaining independent results.

    Explicit descending span endpoints express descending distribution order.
    Without a span the first supplied target is the anchor, followed in the
    positive axis direction. References use execution-time global geometry.
    Multiple writers are coordinated before any writes; dynamic shared targets
    are deferred unless reference positions are independent of all writers.
    """
    if type(model) is not LayoutModel or type(tracker) is not BudgetTracker:
        raise ModelError("INVALID_GEOMETRY_GOALS", "geometry", "model/tracker", "Supply P1 model and shared P3 tracker")
    placements, frames, operations = tuple(placements), tuple(frames), tuple(operations)
    if (any(type(x) is not CandidatePlacement for x in placements)
            or any(type(x) is not CoordinateFrame for x in frames)
            or any(type(x) is not GeometryOperation for x in operations)):
        raise ModelError("INVALID_GEOMETRY_GOALS", "geometry", "inputs", "Supply typed placements, frames and operations")
    current = {x.target: x for x in placements}
    frame_table = {x.id: x for x in frames}
    goals = {x.id: x for x in model.goals}
    operation_table = {x.goal_id: x for x in operations}
    records, diagnostics, schedule = [], [], None
    completed = set(completed_goal_ids)

    def finish(status):
        return GeometryGoalResult(tuple(current.values()), tuple(frame_table.values()), tuple(records),
                                  tuple(diagnostics), schedule, tracker.snapshot(), status)

    try:
        hierarchy = FrameHierarchy(frames)
        if len(current) != len(placements) or len(operation_table) != len(operations):
            raise _Blocked("DUPLICATE_GEOMETRY_INPUT", "geometry", "Placements and operation Goal IDs must be unique")
        if set(operation_table) - set(goals) or completed - set(goals):
            raise _Blocked("UNKNOWN_GEOMETRY_GOAL", "geometry", "Operations/completed IDs must reference model Goals")
        known_targets = ({MemberRef(RefKind.ELEMENT, x.id) for x in model.elements}
                         | {MemberRef(RefKind.BLOCK, x.id) for x in model.blocks}
                         | {MemberRef(RefKind.GROUP, x.id) for x in model.groups})
        if set(current) - known_targets:
            raise _Blocked("UNKNOWN_GEOMETRY_TARGET", "geometry", "Placements must reference model objects")
        for placement in placements:
            if placement.frame_id is not None and placement.frame_id not in frame_table:
                raise _Blocked("UNKNOWN_FRAME", placement.target.id, "Placement frame does not exist")
        pairs = tuple(owner_frames)
        owners = dict(pairs)
        if (len(owners) != len(pairs) or len(set(owners.values())) != len(owners)
                or any(target not in known_targets or target.kind is RefKind.ELEMENT or frame not in frame_table
                       for target, frame in pairs)):
            raise _Blocked("INVALID_OWNER_FRAME", "geometry", "Each Block/Group owner needs one unique existing frame")
        schedule = schedule_goals(model.goals, groups=model.groups, tracker=tracker)
        if schedule.status is not ScheduleStatus.READY:
            diagnostics.extend(GeometryGoalDiagnostic(x.code, x.object_id, x.reason, "FAILED") for x in schedule.diagnostics)
            records.extend(GoalGeometryRecord(goal.id, "NOT_ATTEMPTED", "Goal scheduling did not complete")
                           for goal in model.goals)
            return finish("BUDGET_EXHAUSTED" if schedule.status is ScheduleStatus.BUDGET_EXHAUSTED else "INVALID")

        # Compile proposals and coordinate all declarations before committing.
        claims, proposals, blocked = {}, {}, {}
        for goal in model.goals:
            for access in goal.access:
                for prop in access.writes | access.protects:
                    claims.setdefault((access.target, prop), []).append((goal, prop in access.protects))
        for operation in operations:
            tracker.check()
            try:
                proposals[operation.goal_id] = _proposals(goals[operation.goal_id], operation, current, hierarchy)
            except _Blocked as error:
                blocked.setdefault(operation.goal_id, []).append(error.diagnostic)
            except CoordinateError as error:
                blocked.setdefault(operation.goal_id, []).append(GeometryGoalDiagnostic(
                    error.code, error.object_id, str(error), "FAILED"))
        for operation in operations:
            tracker.check()
            if operation.goal_id not in proposals:
                continue
            goal = goals[operation.goal_id]
            prop = OPERATIONS[operation.operation][0]
            for target, value in proposals[goal.id].items():
                peers = claims.get((target, prop), [])
                if target in owners:
                    peers += claims.get((target, GeometryProperty.OFFSET), [])
                protectors = [other.id for other, protected in peers if protected]
                writers = [other for other, protected in peers if not protected]
                issue = None
                if protectors:
                    issue = GeometryGoalDiagnostic("WRITE_PROTECT_CONFLICT", target.id,
                                                   "Protected by " + ", ".join(protectors), "DEFERRED")
                elif any(other.id not in proposals for other in writers):
                    issue = GeometryGoalDiagnostic("UNKNOWN_PROPERTY_TARGET", target.id,
                                                   "Another declared writer has no executable position proposal", "DEFERRED")
                elif len(writers) > 1:
                    dynamic = False
                    for other in writers:
                        other_operation = operation_table[other.id]
                        reference = other_operation.reference
                        if other_operation.operation.startswith("distribute_") and other_operation.span is None:
                            dynamic = True  # The first position is a mutable anchor.
                        if reference is not None:
                            dynamic |= any(not protected for _, protected in claims.get((reference, prop), ()))
                            reference_frame = current[reference].frame_id
                            dynamic |= any(_in_frame(reference_frame, frame, frame_table) and any(
                                not protected for _, protected in claims.get((owner, prop), ()))
                                           for owner, frame in owners.items())
                    if dynamic:
                        issue = GeometryGoalDiagnostic("DYNAMIC_SHARED_TARGET", target.id,
                                                       "Shared writers depend on a changing reference; explicit coordinates required", "DEFERRED")
                    else:
                        hard = [other for other in writers if other.constraint_kind is ConstraintKind.HARD]
                        preferred = hard or writers
                        values = {proposals[other.id][target] for other in preferred}
                        if len(values) > 1:
                            issue = GeometryGoalDiagnostic("INCONSISTENT_PROPERTY_TARGET", target.id,
                                                           "Multiple position writers require different values", "FAILED")
                        elif value not in values:
                            issue = GeometryGoalDiagnostic("SOFT_TARGET_REJECTED", target.id,
                                                           "Explicit hard position takes precedence", "FAILED")
                if issue:
                    blocked.setdefault(goal.id, []).append(issue)

        for step in schedule.steps:
            goal = step.goal
            tracker.check()
            if goal.id in completed:
                records.append(GoalGeometryRecord(goal.id, "ALREADY_COMPLETED", "Upstream execution result supplied"))
                continue
            if any(dependency not in completed for dependency in step.dependencies):
                records.append(GoalGeometryRecord(goal.id, "BLOCKED_DEPENDENCY", "A required Goal is incomplete"))
                diagnostics.append(GeometryGoalDiagnostic("BLOCKED_DEPENDENCY", goal.id, "A required Goal is incomplete", "DEFERRED"))
                continue
            operation = operation_table.get(goal.id)
            if operation is None:
                records.append(GoalGeometryRecord(goal.id, "DEFERRED", "No P4 operation supplied"))
                diagnostics.append(GeometryGoalDiagnostic("UNSUPPORTED_GEOMETRY_GOAL", goal.id, "No P4 operation supplied", "DEFERRED"))
                continue
            if goal.id in blocked:
                notes = blocked[goal.id]
                diagnostics.extend(notes)
                status = "FAILED" if any(x.status == "FAILED" for x in notes) else "DEFERRED"
                records.append(GoalGeometryRecord(goal.id, status, "; ".join(x.message for x in notes)))
                continue
            try:
                tracker.consume_evaluation()
                proposed = _proposals(goal, operation, current, FrameHierarchy(tuple(frame_table.values())))
                prop = OPERATIONS[operation.operation][0]
                next_placements, next_frames = _apply(current, frame_table, owners, proposed, prop)
                tracker.check()
                current, frame_table = next_placements, next_frames
                completed.add(goal.id)
                records.append(GoalGeometryRecord(goal.id, "APPLIED", "Declared geometry writes applied atomically", tuple(proposed)))
            except _Blocked as error:
                diagnostics.append(error.diagnostic)
                records.append(GoalGeometryRecord(goal.id, error.diagnostic.status, error.diagnostic.message))
            except CoordinateError as error:
                diagnostics.append(GeometryGoalDiagnostic(error.code, error.object_id, str(error), "FAILED"))
                records.append(GoalGeometryRecord(goal.id, "FAILED", str(error)))
        applied = any(row.status == "APPLIED" for row in records)
        return finish("COMPLETE" if all(row.status in ("APPLIED", "ALREADY_COMPLETED") for row in records)
                      else "PARTIAL" if applied else "NO_FEASIBLE_RESULT")
    except BudgetExceeded as error:
        diagnostics.append(GeometryGoalDiagnostic(error.code, "geometry", error.reason, "DEFERRED"))
        recorded = {x.goal_id for x in records}
        records.extend(GoalGeometryRecord(goal.id, "NOT_ATTEMPTED", "Execution budget exhausted")
                       for goal in model.goals if goal.id not in recorded)
        return finish("BUDGET_EXHAUSTED")
    except (CoordinateError, _Blocked) as error:
        diagnostics.append(error.diagnostic if isinstance(error, _Blocked) else
                           GeometryGoalDiagnostic(error.code, error.object_id, str(error), "FAILED"))
        return finish("INVALID")
