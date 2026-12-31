"""P4 scheduling adapter for explicit layout bindings and position operations.

Bindings reference existing P1 Goals. They expose computed candidate geometry;
they never grant write access or change logical membership. The complete P1
claim set is coordinated before the dependency-ordered, atomic execution.
"""
from dataclasses import dataclass, replace

from .budget import BudgetExceeded
from .coordinates import CoordinateError, CoordinateFrame, FrameHierarchy, GlobalRect, LocalRect, Offset
from .geometry_goals import (GeometryGoalDiagnostic, GeometryGoalResult, GoalGeometryRecord,
                             GeometryOperation, OPERATIONS, _Blocked, _apply, _proposals)
from .goal_schedule import ScheduleStatus, schedule_goals
from .model import (CandidatePlacement, ConstraintKind, GeometryProperty as P, MemberRef, RefKind)

READ_ONLY_GOALS = frozenset(("read_positions", "read_geometry"))


@dataclass(frozen=True)
class LayoutGoalBinding:
    goal_id: str
    target: MemberRef
    placements: tuple[CandidatePlacement, ...]
    frames: tuple[CoordinateFrame, ...]
    kind: str = "recursive_layout"

    def __post_init__(self):
        object.__setattr__(self, "placements", tuple(self.placements))
        object.__setattr__(self, "frames", tuple(self.frames))


def _diagnostic(code, owner, message, status="DEFERRED"):
    return GeometryGoalDiagnostic(code, owner, message, status)


def _value(target, prop, placements, frames, owners):
    if prop is P.OFFSET:
        key = owners.get(target)
        if key not in frames:
            raise _Blocked("UNKNOWN_OFFSET_VALUE", target.id, "No verified owner frame", "DEFERRED")
        return frames[key].offset
    row = placements.get(target)
    if row is None:
        raise _Blocked("UNKNOWN_GEOMETRY_VALUE", target.id, "No verified placement", "DEFERRED")
    if prop in (P.WIDTH, P.HEIGHT):
        return row.rect.w if prop is P.WIDTH else row.rect.h
    if prop is P.INTERNAL_ORDER:
        raise _Blocked("UNKNOWN_INTERNAL_ORDER", target.id, "Reading order is not inferred from IDs or membership", "DEFERRED")
    if row.frame_id is None:
        raise _Blocked("UNKNOWN_GEOMETRY_VALUE", target.id, "No verified coordinate frame", "DEFERRED")
    glob = FrameHierarchy(tuple(frames.values())).rect_to_global(row.frame_id, row.rect)
    if prop is P.X: return glob.x
    if prop is P.Y: return glob.y
    if prop is P.BOUNDS: return glob
    raise _Blocked("UNSUPPORTED_GEOMETRY_PROPERTY", target.id, str(prop), "DEFERRED")


def _aliases(target, prop, owners):
    result = {(target, prop)}
    if prop is P.BOUNDS:
        result.update((target, p) for p in (P.X, P.Y, P.WIDTH, P.HEIGHT))
    if prop is P.OFFSET:
        result.update((target, p) for p in (P.X, P.Y))
    if prop in (P.X, P.Y) and target in owners:
        result.add((target, P.OFFSET))
    return result


def _binding_proposals(goal, bindings, current, frames, owners):
    writes = {(access.target, prop) for access in goal.access for prop in access.writes}
    if not writes:
        raise _Blocked("LAYOUT_BINDING_WITHOUT_WRITES", goal.id, "A bound computation needs explicit property writes", "DEFERRED")
    proposals = {}
    for binding in bindings:
        if binding.kind not in ("recursive_layout", "expand_space"):
            raise _Blocked("UNSUPPORTED_LAYOUT_BINDING", goal.id, binding.kind, "DEFERRED")
        rows = {p.target: p for p in binding.placements}
        if len(rows) != len(binding.placements):
            raise _Blocked("DUPLICATE_BINDING_PLACEMENT", goal.id, "Each binding target needs one candidate rectangle")
        if any(type(p) is not CandidatePlacement for p in binding.placements):
            raise _Blocked("INVALID_LAYOUT_BINDING", goal.id, "Use P1 candidate placements")
        supplied_frames = {f.id: f for f in binding.frames}
        # Candidate positions are local. Already executed ancestor translations
        # remain authoritative when converting those positions to global values.
        candidate_frames = dict(supplied_frames)
        candidate_frames.update(frames)
        FrameHierarchy(tuple(candidate_frames.values()))
        for target, prop in writes:
            if target not in rows and not (target == binding.target and prop is P.OFFSET):
                continue
            if prop in (P.WIDTH, P.HEIGHT):
                raise _Blocked("P3_DIMENSION_RESULT_REQUIRED", target.id,
                               "Layout bindings cannot write basic dimensions; supply completed P3 execution", "DEFERRED")
            if prop is P.BOUNDS and target.kind is RefKind.ELEMENT:
                raise _Blocked("ELEMENT_BOUNDS_WRITE_UNSUPPORTED", target.id,
                               "P4 may not change an element's dimensions through BOUNDS", "DEFERRED")
            if prop is P.INTERNAL_ORDER:
                if target != binding.target:
                    continue
                value = tuple(p.target for p in binding.placements if p.target != binding.target)
                if not value:
                    raise _Blocked("MISSING_LAYOUT_ORDER", target.id, "Bound candidate must supply its explicit member order", "DEFERRED")
            elif prop is P.OFFSET:
                frame_id = owners.get(target)
                if frame_id not in supplied_frames:
                    raise _Blocked("MISSING_BOUND_OFFSET", target.id, "OFFSET needs an explicitly supplied owner-frame offset", "DEFERRED")
                value = supplied_frames[frame_id].offset
            else:
                value = _value(target, prop, rows, candidate_frames, owners)
            key = target, prop
            if key in proposals and proposals[key] != value:
                raise _Blocked("CONFLICTING_LAYOUT_BINDINGS", target.id, "Bindings for one Goal propose different values")
            proposals[key] = value
    if set(proposals) != writes:
        raise _Blocked("MISSING_BOUND_PROPERTY", goal.id, "Every declared write needs explicit candidate geometry", "DEFERRED")
    return proposals


def _commit_binding(goal, bindings, proposals, current, frames, owners):
    rows, next_frames = dict(current), dict(frames)
    # Position helpers preserve dimensions and translate owner frames only.
    for axis in (P.X, P.Y):
        positions = {target: value for (target, prop), value in proposals.items() if prop is axis}
        if positions:
            rows, next_frames = _apply(rows, next_frames, owners, positions, axis)
    for (target, prop), value in proposals.items():
        if prop is P.OFFSET:
            frame_id = owners.get(target)
            if frame_id not in next_frames:
                raise _Blocked("MISSING_OWNER_FRAME", target.id, "OFFSET requires an existing owned frame", "DEFERRED")
            next_frames[frame_id] = replace(next_frames[frame_id], offset=value)
        elif prop is P.BOUNDS:
            if target not in rows or rows[target].frame_id is None:
                raise _Blocked("UNPOSITIONED_BOUND_TARGET", target.id, "BOUNDS requires a positioned owner", "DEFERRED")
            row = rows[target]
            local = FrameHierarchy(tuple(next_frames.values())).rect_to_local(row.frame_id, value)
            rows[target] = replace(row, rect=local)
        # INTERNAL_ORDER is the explicit ordered binding payload retained by
        # the caller's LayoutPlan. It cannot implicitly grant member X/Y writes.
    FrameHierarchy(tuple(next_frames.values()))
    return rows, next_frames


def _refresh_reference_groups(model, placements, frames, excluded, tracker):
    """Recompute virtual reference envelopes after every committed proposal.

    Owned/bound Groups have explicit local geometry. All remaining Groups are
    views of their members and never introduce transform ownership or padding.
    """
    rows = dict(placements)
    pending = {MemberRef(RefKind.GROUP, group.id): group for group in model.groups
               if MemberRef(RefKind.GROUP, group.id) not in excluded}
    hierarchy = FrameHierarchy(tuple(frames.values()))
    while pending:
        progressed = False
        for target, group in tuple(pending.items()):
            tracker.check()
            if any(member in pending for member in group.members):
                continue
            if target in rows and all(member in rows for member in group.members):
                rects = []
                for member in group.members:
                    row = rows[member]
                    if row.frame_id is None:
                        raise _Blocked("UNKNOWN_REFERENCE_GROUP_GEOMETRY", target.id, "A member lacks its frame", "DEFERRED")
                    rects.append(hierarchy.rect_to_global(row.frame_id, row.rect))
                left, bottom = min(r.x for r in rects), min(r.y for r in rects)
                bounds = GlobalRect(left, bottom, max(r.x + r.w for r in rects) - left,
                                    max(r.y + r.h for r in rects) - bottom)
                own = rows[target]
                if own.frame_id is None:
                    raise _Blocked("UNKNOWN_REFERENCE_GROUP_GEOMETRY", target.id, "Reference Group lacks a frame", "DEFERRED")
                rows[target] = replace(own, rect=hierarchy.rect_to_local(own.frame_id, bounds))
            pending.pop(target)
            progressed = True
        if not progressed:
            raise _Blocked("REFERENCE_GROUP_CYCLE", model.id, "Cannot resolve reference Group dependencies")
    return rows


def _check_derived_protections(model, before_rows, before_frames, after_rows, after_frames, owners, verified_initial):
    # A parent translation or derived Group recomputation must not become an
    # indirect route around another object's declared protected position/bounds.
    for goal in model.goals:
        for access in goal.access:
            for prop in access.protects:
                try:
                    before = verified_initial.get((access.target, prop))
                    if before is None:
                        before = _value(access.target, prop, before_rows, before_frames, owners)
                    after = _value(access.target, prop, after_rows, after_frames, owners)
                except (_Blocked, CoordinateError):
                    continue  # Source-unknown protections already block completion.
                if before != after:
                    raise _Blocked("WRITE_PROTECT_CONFLICT", access.target.id,
                                   "Derived geometry would change " + prop.value + " protected by " + goal.id, "DEFERRED")


def execute_scene_goals(model, placements, frames, operations, *, tracker,
                        completed_goal_ids=(), owner_frames=(), layout_bindings=(),
                        initial_placements=(), initial_frames=()):
    """Coordinate candidate materialization and execute actual declared Goals.

    Initial placements/frames are the verified source geometry, not the newly
    computed candidate. Unknown protected values stay UNKNOWN. A completed Goal
    ID never bypasses the model's protections or other writers.
    """
    placements, frames, operations = tuple(placements), tuple(frames), tuple(operations)
    bindings = tuple(layout_bindings)
    rows, frame_table = {p.target: p for p in placements}, {f.id: f for f in frames}
    owners = dict(owner_frames)
    goals = {goal.id: goal for goal in model.goals}
    operation_table = {op.goal_id: op for op in operations}
    by_goal = {}
    records, diagnostics, schedule = [], [], None
    completed = set(completed_goal_ids)
    initial = {p.target: p for p in initial_placements}
    # The original P1 model is an explicit source, never a guessed coordinate.
    for element in model.elements:
        if element.rect is not None:
            initial.setdefault(MemberRef(RefKind.ELEMENT, element.id), CandidatePlacement(
                MemberRef(RefKind.ELEMENT, element.id), element.rect, element.frame_id))
    original_frames = {f.id: f for f in (tuple(initial_frames) or model.frames)}

    def finish(status):
        return GeometryGoalResult(tuple(rows.values()), tuple(frame_table.values()), tuple(records),
                                  tuple(diagnostics), schedule, tracker.snapshot(), status)

    try:
        FrameHierarchy(frames)
        if len(rows) != len(placements) or len(operation_table) != len(operations):
            raise _Blocked("DUPLICATE_SCENE_GOAL_INPUT", model.id, "Placements and operation IDs must be unique")
        for binding in bindings:
            if type(binding) is not LayoutGoalBinding or binding.goal_id not in goals:
                raise _Blocked("UNKNOWN_LAYOUT_GOAL_BINDING", model.id, "Bindings must name existing P1 Goals")
            if binding.target.kind not in (RefKind.BLOCK, RefKind.GROUP):
                raise _Blocked("INVALID_BINDING_OWNER", binding.target.id, "A layout binding belongs to a Block or Group")
            by_goal.setdefault(binding.goal_id, []).append(binding)
        if set(operation_table) - set(goals) or completed - set(goals):
            raise _Blocked("UNKNOWN_SCENE_GOAL", model.id, "Unknown operation or completed Goal ID")
        if set(operation_table) & set(by_goal):
            raise _Blocked("AMBIGUOUS_SCENE_GOAL", model.id, "A Goal cannot have both an operation and layout binding")
        schedule = schedule_goals(model.goals, groups=model.groups, tracker=tracker)
        if schedule.status is not ScheduleStatus.READY:
            diagnostics.extend(_diagnostic(x.code, x.object_id, x.reason) for x in schedule.diagnostics)
            records.extend(GoalGeometryRecord(goal.id, "NOT_ATTEMPTED", "Scheduling incomplete") for goal in model.goals)
            return finish("BUDGET_EXHAUSTED" if schedule.status is ScheduleStatus.BUDGET_EXHAUSTED else "INVALID")

        claims, planned, blocked, verified_initial = {}, {}, {}, {}
        for goal in model.goals:
            for access in goal.access:
                for prop in access.writes | access.protects:
                    claims.setdefault((access.target, prop), []).append((goal, prop in access.protects))
                for prop in access.protects:
                    try:
                        before = _value(access.target, prop, initial, original_frames, owners)
                        verified_initial[access.target, prop] = before
                        after = _value(access.target, prop, rows, frame_table, owners)
                        if before != after:
                            raise _Blocked("PROTECTED_LAYOUT_PROPERTY_CHANGED", access.target.id,
                                           "Candidate materialization changed protected " + prop.value)
                    except (_Blocked, CoordinateError) as error:
                        note = (error.diagnostic if isinstance(error, _Blocked) else
                                _diagnostic(error.code, error.object_id, str(error)))
                        blocked.setdefault(goal.id, []).append(note)
                        diagnostics.append(note)

        for goal in model.goals:
            tracker.check()
            try:
                if goal.id in by_goal:
                    planned[goal.id] = _binding_proposals(goal, by_goal[goal.id], rows, frame_table, owners)
                elif goal.id in operation_table:
                    op = operation_table[goal.id]
                    proposal = _proposals(goal, op, rows, FrameHierarchy(tuple(frame_table.values())))
                    axis = OPERATIONS[op.operation][0]
                    planned[goal.id] = {(target, axis): value for target, value in proposal.items()}
                elif goal.id in completed:
                    planned[goal.id] = {(access.target, prop): _value(access.target, prop, rows, frame_table, owners)
                                        for access in goal.access for prop in access.writes}
                elif any(access.writes for access in goal.access):
                    raise _Blocked("UNSUPPORTED_SCENE_GOAL", goal.id,
                                   "Supply an explicit operation or candidate layout binding", "DEFERRED")
                elif (goal.kind in READ_ONLY_GOALS and any(access.reads for access in goal.access)
                      or any(access.protects for access in goal.access) and not any(access.reads for access in goal.access)):
                    planned[goal.id] = {}
                else:
                    raise _Blocked("UNSUPPORTED_SCENE_GOAL", goal.id,
                                   "No executable binding, operation or readable property declaration", "DEFERRED")
            except (_Blocked, CoordinateError) as error:
                note = error.diagnostic if isinstance(error, _Blocked) else _diagnostic(error.code, error.object_id, str(error))
                blocked.setdefault(goal.id, []).append(note)

        # Shared writes and alias properties are checked against all Goals,
        # including unexecuted, completed and unsupported declarations.
        for goal_id, proposal in planned.items():
            goal = goals[goal_id]
            for key, value in proposal.items():
                target, prop = key
                aliases = _aliases(target, prop, owners)
                protection = {other.id for other_key, entries in claims.items()
                              if other_key in aliases or key in _aliases(other_key[0], other_key[1], owners)
                              for other, protected in entries if protected}
                if protection:
                    blocked.setdefault(goal_id, []).append(_diagnostic("WRITE_PROTECT_CONFLICT", target.id,
                        "Declared write overlaps protections: " + ", ".join(sorted(protection))))
                    continue
                peers = [other for other, protected in claims.get(key, ()) if not protected]
                # Non-equivalent declared writes through BOUNDS/OFFSET aliases
                # cannot silently overwrite explicit X/Y Goals.
                alias_writers = {other.id for other_key, entries in claims.items() if other_key != key
                                 and (other_key in aliases or key in _aliases(other_key[0], other_key[1], owners))
                                 for other, protected in entries
                                 if not protected and other.id != goal_id}
                if alias_writers:
                    blocked.setdefault(goal_id, []).append(_diagnostic("ALIASED_GEOMETRY_WRITERS", target.id,
                        "Coordinate/offset/bounds writers need one explicit coordinated proposal: " + ", ".join(sorted(alias_writers))))
                    continue
                if any(other.id not in planned or key not in planned[other.id] for other in peers):
                    blocked.setdefault(goal_id, []).append(_diagnostic("UNKNOWN_PROPERTY_TARGET", target.id,
                        "A declared writer has no verified candidate value"))
                    continue
                if len(peers) < 2: continue
                dynamic = any(other.id in operation_table and (
                    operation_table[other.id].reference is not None or
                    operation_table[other.id].operation.startswith("distribute_") and operation_table[other.id].span is None)
                              for other in peers)
                if dynamic:
                    blocked.setdefault(goal_id, []).append(_diagnostic("DYNAMIC_SHARED_TARGET", target.id,
                        "Multiple writers include a changing reference or anchor"))
                    continue
                hard = [other for other in peers if other.constraint_kind is ConstraintKind.HARD]
                values = {planned[other.id][key] for other in (hard or peers)}
                if len(values) > 1 or value not in values:
                    blocked.setdefault(goal_id, []).append(_diagnostic(
                        "INCONSISTENT_PROPERTY_TARGET" if len(values) > 1 else "SOFT_TARGET_REJECTED", target.id,
                        "Conflicting explicit geometry values", "FAILED"))

        for step in schedule.steps:
            tracker.check()
            goal = step.goal
            if goal.id in blocked:
                notes = blocked[goal.id]
                for note in notes:
                    if note not in diagnostics: diagnostics.append(note)
                status = "FAILED" if any(note.status in ("FAILED", "FAIL") for note in notes) else "DEFERRED"
                records.append(GoalGeometryRecord(goal.id, status, "; ".join(note.message for note in notes)))
                completed.discard(goal.id)
                continue
            if any(dependency not in completed for dependency in step.dependencies):
                diagnostics.append(_diagnostic("BLOCKED_DEPENDENCY", goal.id, "A required Goal is not complete"))
                records.append(GoalGeometryRecord(goal.id, "BLOCKED_DEPENDENCY", "A required Goal is not complete"))
                continue
            if goal.id in completed:
                records.append(GoalGeometryRecord(goal.id, "ALREADY_COMPLETED", "Explicit completed upstream result"))
                continue
            try:
                if goal.id in by_goal:
                    tracker.consume_evaluation()
                    proposal = _binding_proposals(goal, by_goal[goal.id], rows, frame_table, owners)
                    next_rows, next_frames = _commit_binding(goal, by_goal[goal.id], proposal, rows, frame_table, owners)
                    changed = tuple(dict.fromkeys(target for target, _ in proposal))
                    message = "Bound " + ", ".join(dict.fromkeys(b.kind for b in by_goal[goal.id])) + " properties applied atomically"
                elif goal.id in operation_table:
                    tracker.consume_evaluation()
                    op = operation_table[goal.id]
                    proposal = _proposals(goal, op, rows, FrameHierarchy(tuple(frame_table.values())))
                    next_rows, next_frames = _apply(rows, frame_table, owners, proposal, OPERATIONS[op.operation][0])
                    changed, message = tuple(proposal), "Explicit position operation applied atomically"
                else:
                    for access in goal.access:
                        for prop in access.reads:
                            _value(access.target, prop, rows, frame_table, owners)
                    next_rows, next_frames = rows, frame_table
                    changed, message = (), "Read-only/protection declarations checked without writes"
                excluded = set(owners) | {binding.target for binding in bindings}
                next_rows = _refresh_reference_groups(model, next_rows, next_frames, excluded, tracker)
                _check_derived_protections(model, rows, frame_table, next_rows, next_frames, owners, verified_initial)
                tracker.check()
                rows, frame_table = next_rows, next_frames
                records.append(GoalGeometryRecord(goal.id, "APPLIED", message, changed))
                completed.add(goal.id)
            except (_Blocked, CoordinateError) as error:
                note = error.diagnostic if isinstance(error, _Blocked) else _diagnostic(error.code, error.object_id, str(error), "FAILED")
                diagnostics.append(note)
                records.append(GoalGeometryRecord(goal.id, note.status, note.message))
        complete = not diagnostics and all(record.status in ("APPLIED", "ALREADY_COMPLETED") for record in records)
        return finish("COMPLETE" if complete else "PARTIAL" if any(row.status == "APPLIED" for row in records) else "NO_FEASIBLE_RESULT")
    except BudgetExceeded as error:
        diagnostics.append(_diagnostic(error.code, model.id, error.reason))
        recorded = {row.goal_id for row in records}
        records.extend(GoalGeometryRecord(goal.id, "NOT_ATTEMPTED", "Budget exhausted")
                       for goal in model.goals if goal.id not in recorded)
        return finish("BUDGET_EXHAUSTED")
    except (_Blocked, CoordinateError) as error:
        diagnostics.append(error.diagnostic if isinstance(error, _Blocked) else _diagnostic(error.code, error.object_id, str(error), "FAILED"))
        return finish("INVALID")
