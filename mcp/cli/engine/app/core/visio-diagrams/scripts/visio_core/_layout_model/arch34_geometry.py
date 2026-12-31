"""Private P2/P3/P4 adapter for TASK-19, with independent visual decorations.

All layouts are scratch proposals in the same P1 root frame. No new Group,
Block or coordinate owner is made for a visual frame or an extent expression.
"""
from dataclasses import dataclass, replace

from ..text_layout import TEXT_MARGIN, VERTICAL_MARGIN
from .arch34_spatial import element, envelope, spatial_checks, spatial_goals
from .block_geometry import natural_bounds
from .budget import BudgetExceeded
from .combinations import CandidateOption, StructureComplexity
from .coordinates import GlobalRect, LocalRect
from .goal_schedule import ScheduleStatus, schedule_goals
from .geometry_scene import GeometryScene, SceneDiagnostic, resolve_placements
from .goal_execution import (GeometryOverlay, ProposedValue, coordinate_properties,
                             execute_dimensions)
from .grids import GridPadding
from .layout_plan import LayoutDiagnostic, LayoutPlan, LocalLayout, materialize_layout
from .measurement import (FontContext, LEGACY_HEIGHT_ALLOWANCE, LEGACY_WIDTH_ALLOWANCE,
                          MeasurementSession)
from .model import (CandidatePlacement, ConstraintKind, GeometryProperty as P, Goal,
                    GoalDependency, PropertyAccess, Source, SourceKind, finite)
from .size_groups import SizeMinimum
from .sizing import initial_size


@dataclass(frozen=True)
class Spacing:
    gap_x: float = .85
    gap_y: float = .85
    padding: float = .36
    corridor_x: float = 1.2
    corridor_y: float = .8
    page_margin: float = .65
    title_gap: float = .25
    fold_share: float = .48

    def __post_init__(self):
        if any(not finite(v) or v < 0 for v in vars(self).values()) or self.fold_share > 1:
            raise ValueError("Invalid ARCH34 whitespace")


@dataclass(frozen=True)
class VisualGeometry:
    id: str
    title: str
    members: tuple
    frame: GlobalRect
    title_box: GlobalRect
    font_size: float
    bold: bool
    measurement: object


@dataclass(frozen=True)
class TitleGeometry:
    title: str
    title_box: GlobalRect
    font_size: float
    bold: bool
    measurement: object


@dataclass(frozen=True)
class FoldPlan:
    target: object
    candidate_id: str
    members: tuple
    steps: tuple
    gap_x: float
    gap_y: float
    frame_id: str = "root"
    arrangement: str = "folded_chain"


@dataclass(frozen=True)
class Attempt:
    id: str
    layouts: tuple
    placements: tuple
    groups: tuple
    regions: tuple
    checks: tuple

    @property
    def feasible(self):
        return all(c.met for c in self.checks) and all(layout.complete for layout in self.layouts)


@dataclass(frozen=True)
class ArchGeometry:
    scene: GeometryScene
    groups: tuple
    page_title: TitleGeometry | None
    regions: tuple
    checks: tuple
    schedule: object
    dimensions: object
    spacing: Spacing
    complete: bool


def _required_frame(measurement):
    if not measurement.measured:
        raise ValueError(str(measurement.diagnostic))
    return (measurement.width * LEGACY_WIDTH_ALLOWANCE + 2 * TEXT_MARGIN + .06,
            measurement.height * LEGACY_HEIGHT_ALLOWANCE + 2 * VERTICAL_MARGIN + .04)


def _measure(intent, tracker):
    styles = {row["id"]: row for row in intent.normalized["nodes"]}
    evidence, goals, proposals, minima = [], [], [], {}
    with MeasurementSession() as session:
        for row in intent.model.elements:
            tracker.check()
            style = styles[row.id]
            font = FontContext("Microsoft YaHei", style.get("fontSize", 11), style.get("bold", False))
            size = initial_size(row, font, session=session)
            evidence.append(size)
            w, h = _required_frame(size.measurement)
            minima[row.id] = SizeMinimum(max(size.width, w), max(size.height, h))
            target = element(row.id)
            goal = Goal("size." + row.id, "native_text_size", (target,),
                        (PropertyAccess(target, writes=(P.WIDTH, P.HEIGHT)),), row.source, ConstraintKind.HARD)
            goals.append(goal)
            for prop in (P.WIDTH, P.HEIGHT):
                proposals.append(ProposedValue(goal.id, target, prop, getattr(minima[row.id], prop.value)))
        titles = {g.id: session.measure(g.title, FontContext("Microsoft YaHei", 11, True)) for g in intent.groups}
        page = session.measure(intent.page_title, FontContext("Microsoft YaHei", 16, True))
    return execute_dimensions(intent.model, goals, proposals, minima, tracker=tracker,
                              measurement_evidence=evidence, model_size_unit="in"), titles, page


_FOLD = ("right", "down", "left", "down", "right", "down")


def materialize_fold(candidate, plan, sizes, *, tracker):
    """Walk seven real slots. Column and row envelopes account for unequal boxes."""
    tracker.consume_evaluation()
    if len(plan.members) != 7 or len(set(plan.members)) != 7 or plan.steps != _FOLD:
        raise ValueError("Invalid TASK-19 folded chain")
    if candidate.id != plan.candidate_id or any(not finite(x) or x < 0 for x in (plan.gap_x, plan.gap_y)):
        raise ValueError("Invalid fold candidate or spacing")
    cells = [(0, 0)]
    for step in plan.steps:
        x, y = cells[-1]
        cells.append((x + {"right": 1, "left": -1}.get(step, 0), y + (step == "down")))
    widths, heights = [0., 0.], [0.] * 4
    for member, (x, y) in zip(plan.members, cells):
        w, h = sizes[member]
        widths[x], heights[y] = max(widths[x], w), max(heights[y], h)
    bounds = LocalRect(0, 0, sum(widths) + plan.gap_x, sum(heights) + 3 * plan.gap_y)
    placements = []
    for member, (x, y) in zip(plan.members, cells):
        w, h = sizes[member]
        left = sum(widths[:x]) + x * plan.gap_x + (widths[x] - w) / 2
        bottom = sum(heights[y+1:]) + (3 - y) * plan.gap_y + (heights[y] - h) / 2
        placements.append(CandidatePlacement(member, LocalRect(left, bottom, w, h), plan.frame_id))
    notes = []
    if not candidate.local_feasible or candidate.hard_constraints is None:
        notes.append(LayoutDiagnostic("FOLD_NOT_FEASIBLE", candidate.id, "Check P3 measurements and bounds"))
    for limit in candidate.hard_constraints or ():
        value = bounds.w if limit.property is P.WIDTH else bounds.h
        if not limit.accepts(value):
            notes.append(LayoutDiagnostic("FOLD_HARD_CONSTRAINT", limit.id,
                                          f"{limit.property.value}={value} violates {limit}"))
    return LocalLayout(plan, candidate, tuple(placements), bounds, (), tuple(notes), not notes, tracker.snapshot(),
                       input_sizes=tuple((r, sizes[r]) for r in plan.members))


def _arrange(group, spec, sizes, spacing, tracker, *, extra_x=0., extra_y=0.):
    refs = tuple(element(name) for name in spec["mainSequence"])
    if tuple(ref.id for ref in refs) != tuple(group.members):
        raise ValueError("Sequence mismatch for " + group.id)
    source = Source(SourceKind.AGENT, "$.layout.semantic.groupLayouts." + group.id)
    measured = all(r in sizes and all(finite(v) and v > 0 for v in sizes[r]) for r in refs)
    candidate = CandidateOption("plan." + group.id, source, 0, None, None, (), measured,
                                StructureComplexity(1, 0, 1, 0))
    # The first real element identifies the run for P4 diagnostics only.
    if spec["layoutStrategy"] == "folded_chain":
        plan = FoldPlan(refs[0], candidate.id, refs, tuple(spec["foldPolicy"]["steps"]),
                        spacing.gap_x + extra_x, spacing.gap_y + extra_y / 3)
        return materialize_fold(candidate, plan, sizes, tracker=tracker)
    horizontal = spec["layoutStrategy"] == "horizontal_row"
    plan = LayoutPlan(refs[0], candidate.id, "root", refs, "horizontal" if horizontal else "vertical",
                      source, direction_x=spec["direction"] if horizontal else None,
                      direction_y=None if horizontal else spec["direction"],
                      gap_x=spacing.gap_x + extra_x / (len(refs) - 1),
                      gap_y=spacing.gap_y + extra_y / (len(refs) - 1),
                      align_x="center", align_y="center")
    result = materialize_layout(candidate, plan, sizes, tracker=tracker)
    tracker.check()
    if not result.complete:
        raise ValueError(str(result.diagnostics))
    return result


def _visual(group, boxes, measured, spacing, side):
    body = envelope(boxes[name] for name in group.members)
    tw, th = _required_frame(measured)
    px = max(side, (tw + 2 * spacing.padding - body.w) / 2)
    py = spacing.padding
    frame = GlobalRect(body.x - px, body.y - py, body.w + 2 * px,
                       body.h + 2 * py + th + spacing.title_gap)
    title = GlobalRect(frame.x + py, frame.y + frame.h - py - th, tw, th)
    return VisualGeometry(group.id, group.title, tuple(group.members), frame, title,
                          measured.context.font_size_pt, measured.context.bold, measured)

def _proposal(intent, sizes, measurements, spacing, tracker, prior=None, schedule=None):
    """Evaluate initial runs or project the common spans using only elastic whitespace."""
    if tracker.budget.max_candidates_per_child < (2 if prior else 1):
        tracker.exhaust("CANDIDATE_BUDGET_EXHAUSTED", "Insufficient per-run layout candidates")
    tracker.consume_combination()
    semantic = intent.semantic
    by_group = {g.id: g for g in intent.groups}
    specs = {s["groupId"]: s for s in semantic.group_intents}
    dx = max(spacing.corridor_x, *(r["corridor"] for r in semantic.macro_relations if r["relation"] == "left_of"))
    dy = max(spacing.corridor_y, *(r["corridor"] for r in semantic.macro_relations if r["relation"] == "above"))
    # One extra micron of clearance avoids roundoff at exact contact in the downstream transform.
    dx, dy = dx + .00004, dy + .00004
    extras = {key: (0., 0.) for key in by_group}
    sides = {key: spacing.padding for key in by_group}
    if prior:
        bounds = {r.id: r.frame for r in prior.regions}
        frames = {g.id: g.frame for g in prior.groups}
        across, vertical = (next(c for c in semantic.region_constraints if c["axis"] == axis)
                            for axis in ("x", "y"))
        width = max(bounds[name].w for name in across["regions"])
        height = max(bounds[name].h for name in vertical["regions"])
        slack = width - max(bounds["middle_upper"].w, bounds["middle_lower"].w)
        sides["data"] += slack * (1 - spacing.fold_share) / 4
        dx += slack * (1 - spacing.fold_share) / 2
        right = max(frames["access"].w, frames["business"].w) + slack * spacing.fold_share
        for key in ("channel", "ops"):
            extras[key] = (max(0., width - frames[key].w), 0.)
        extras["data"] = (0., max(0., height - frames["data"].h))
        increase = max(0., height - bounds["right_stack_height"].h) / 2
        for key in ("access", "business"):
            extras[key] = (max(0., right - frames[key].w), increase)

    runs, local = {}, {}
    order = semantic.reading_order if schedule is None else tuple(
        step.goal_id.removeprefix("layout.") for step in schedule.steps if step.goal.kind == "ordered_layout")
    if order != semantic.reading_order:
        raise ValueError("A spatial dependency would change the explicit reading order")
    for key in order:
        gx, gy = extras[key]
        run = _arrange(by_group[key], specs[key], sizes, spacing, tracker, extra_x=gx, extra_y=gy)
        runs[key] = run
        local[key] = _visual(by_group[key], {p.target.id: p.rect for p in run.placements},
                             measurements[key], spacing, sides[key]).frame

    # Recursively compose the two middle runs above the lower row. The scratch
    # offsets are flattened to 'root' before any coordinate placement is published.
    offsets = {}
    def origin(key):
        if key not in offsets:
            if key == "ops":
                value = (0., 0.)
            elif key == "data":
                value = (0., origin("ops")[1] + local["ops"].h + dy)
            elif key == "business":
                value = (origin("data")[0] + local["data"].w + dx, origin("data")[1])
            elif key == "access":
                x, y = origin("business")
                value = (x, y + local["business"].h + dy)
            else:
                value = (0., max(origin(k)[1] + local[k].h for k in ("data", "access")) + dy)
            offsets[key] = value
        return offsets[key]

    placements, boxes = [], {}
    for key, run in runs.items():
        x, y = origin(key)
        for row in run.placements:
            r = row.rect
            rect = LocalRect(x + r.x - local[key].x, y + r.y - local[key].y, r.w, r.h)
            placements.append(replace(row, rect=rect))
            boxes[row.target.id] = rect
    groups = tuple(_visual(g, boxes, measurements[g.id], spacing, sides[g.id]) for g in intent.groups)
    regions, checks = spatial_checks(semantic, intent.alignments, {g.id: g.frame for g in groups})
    return Attempt("coordinated" if prior else "natural", tuple(runs.values()), tuple(placements),
                   groups, regions, checks)


def _schedule(intent, attempt, tracker):
    goals = tuple(spatial_goals(intent, attempt.regions, attempt.checks))
    targets = tuple(p.target for p in attempt.placements)
    publication = Goal("publish.positions", "arch34_atomic_positions", targets,
                       tuple(PropertyAccess(ref, reads=(P.BOUNDS,), writes=(P.X, P.Y),
                                            protects=(P.WIDTH, P.HEIGHT, P.INTERNAL_ORDER)) for ref in targets),
                       Source(SourceKind.ALGORITHM, "ARCH34 spatial coordination"), ConstraintKind.HARD,
                       tuple(GoalDependency(check.id) for check in attempt.checks))
    return schedule_goals((*goals, publication), tracker=tracker)


def _coordinate(schedule, tracker):
    # P3 must defer these X/Y proposals to P4 and must reject protected writes.
    claims = coordinate_properties(tuple(step.goal for step in schedule.steps), (), tracker=tracker)
    for row in claims.decisions:
        if (row.status != "DEFERRED" or row.property not in (P.X, P.Y)
                or {d.code for d in row.diagnostics} != {"P4_GEOMETRY_DEFERRED"}):
            raise ValueError(f"Position conflict {row.target.id} {row.property} {row.diagnostics}")
    for stage in schedule.coordination:
        if stage.protectors or len(stage.writers) > 1:
            raise ValueError(f"Position conflict {stage.target.id} {stage.property} {stage.goal_ids}")


def _publish(attempt, schedule, sizes, tracker):
    """Resolve the scheduled read dependencies before writing any P4 coordinate."""
    runs = {row.candidate.id.removeprefix("plan."): row for row in attempt.layouts}
    frames = {g.id: g.frame for g in attempt.groups}
    regions = {r.id: r for r in attempt.regions}
    checks = {c.id: c for c in attempt.checks}
    done = set()
    for step in schedule.steps:
        tracker.consume_evaluation()
        if not done.issuperset(step.dependencies):
            continue
        goal = step.goal
        if goal.kind == "ordered_layout":
            run = runs[goal.id.removeprefix("layout.")]
            if not run.complete or tuple(p.target for p in run.placements) != goal.targets:
                raise ValueError("Failed ordered placement " + goal.id)
        elif goal.kind == "frame_union":
            r = regions[goal.id.removeprefix("region.")]
            if r.frame != envelope(frames[g] for g in r.groups):
                raise ValueError("Region envelope differs from final member frames " + goal.id)
        elif goal.kind == "arch34_atomic_positions":
            if (tuple(p.target for p in attempt.placements) != goal.targets
                    or set(goal.targets) != set(sizes)
                    or any(sizes[p.target] != (p.rect.w, p.rect.h) for p in attempt.placements)):
                raise ValueError("Spatial proposal violates protected membership or dimensions")
            return attempt.feasible
        elif not checks[goal.id].met:
            continue
        done.add(step.goal_id)
    return False


def build_arch34_geometry(intent, tracker, *, spacing=Spacing()):
    """One measured dimension transaction, then at most two complete spatial proposals."""
    attempts, notes = [], []
    dimensions = selected = page = schedule = None
    overlay = GeometryOverlay()
    objects = groups = regions = checks = layouts = ()
    canvas = natural_bounds(())
    committed = False
    margin = GridPadding(*([spacing.page_margin] * 4))
    try:
        dimensions, labels, title = _measure(intent, tracker)
        tracker.check()
        _required_frame(title)
        overlay = dimensions.overlay
        if not dimensions.feasible:
            raise ValueError(str(dimensions.diagnostics))
        sizes = {ref: (overlay.value(ref, P.WIDTH), overlay.value(ref, P.HEIGHT))
                 for ref in (element(e.id) for e in intent.model.elements)}
        selected = _proposal(intent, sizes, labels, spacing, tracker)
        attempts.append(selected)
        schedule = _schedule(intent, selected, tracker)
        tracker.check()
        if schedule.status is not ScheduleStatus.READY:
            raise ValueError(str(schedule.diagnostics))
        _coordinate(schedule, tracker)
        if not selected.feasible:
            selected = _proposal(intent, sizes, labels, spacing, tracker, selected, schedule)
            attempts.append(selected)
        committed = _publish(selected, schedule, sizes, tracker)
    except BudgetExceeded as exc:
        notes.append(SceneDiagnostic(exc.code, intent.model.id, exc.reason, "UNKNOWN"))
    except ValueError as exc:
        notes.append(SceneDiagnostic("ARCH34_PLAN_FAILED", intent.model.id, str(exc)))

    if selected:
        groups, layouts, regions, checks = selected.groups, selected.layouts, selected.regions, selected.checks
        for layout in layouts:
            notes.extend(layout.diagnostics)
        for check in checks:
            if not check.met:
                notes.append(SceneDiagnostic("ARCH34_HARD_CONFLICT", check.id,
                    f"{check.subjects} axis={check.axis} error={check.error} limit={check.limit}"))
        sources = tuple((element(e.id), e.source) for e in intent.model.elements)
        objects, failures = resolve_placements(selected.placements, intent.model.frames, sources,
                                               tuple((p.target, selected.id) for p in selected.placements))
        notes.extend(failures)
        body = envelope(g.frame for g in groups)
        w, h = _required_frame(title)
        page = TitleGeometry(intent.page_title,
                             GlobalRect(body.x + (body.w - w) / 2, body.y + body.h + spacing.title_gap, w, h),
                             title.context.font_size_pt, title.context.bold, title)
        canvas = natural_bounds([*(o.global_rect for o in objects), *(g.frame for g in groups),
                                 *(g.title_box for g in groups), page.title_box], margin)
        notes.extend(canvas.diagnostics)
    budget = tracker.snapshot()
    complete = committed and not notes
    status = "BUDGET_EXHAUSTED" if budget.exhausted_code else "COMPLETE" if complete else "PARTIAL"
    scene = GeometryScene(intent.model, intent.source_sha256, (), (), overlay, objects, intent.model.frames,
                          tuple((o.target, o.candidate_id) for o in objects), layouts, (), tuple(attempts),
                          schedule, tuple(notes), canvas, budget, budget.exhausted_code, status, complete, margin,
                          stages=(("dimensions", "COMPLETE" if dimensions and dimensions.feasible else "PARTIAL"),
                                  ("local_layout", "COMPLETE" if layouts else "PARTIAL"),
                                  ("spatial_coordination", status), ("global_position", status),
                                  ("visual_frames", "COMPLETE" if groups else "PARTIAL"),
                                  ("routing", "NOT_IMPLEMENTED"), ("labels", "NOT_IMPLEMENTED"),
                                  ("writer", "NOT_IMPLEMENTED"), ("quality_gate", "NOT_EXECUTED")))
    return ArchGeometry(scene, groups, page, regions, checks, schedule, dimensions, spacing, complete)
