"""P3 dimension coordination and isolated candidate execution over P1/P2.

All property claims are coordinated before any candidate value is committed.
An equality Goal applies atomically. No source model or SizePlan is rewritten.
"""
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import Enum

from .budget import BudgetExceeded, BudgetSnapshot, BudgetTracker
from .goal_schedule import GoalCapability, GoalSchedule, ScheduleStatus, schedule_goals
from .model import (ConstraintKind, GeometryProperty, Goal, GoalDependency, Group, LayoutModel,
                    MemberRef, ModelError, PropertyAccess, RefKind, finite, identifier)
from .size_groups import SizeMinimum, SizePlan

DIMENSIONS = (GeometryProperty.WIDTH, GeometryProperty.HEIGHT)


@dataclass(frozen=True)
class ExecutionDiagnostic:
    code: str
    object_id: str
    property: GeometryProperty | None
    goal_ids: tuple[str, ...]
    reason: str

    def __post_init__(self):
        object.__setattr__(self, "goal_ids", tuple(self.goal_ids))


@dataclass(frozen=True)
class ProposedValue:
    goal_id: str
    target: MemberRef
    property: GeometryProperty
    value: float | None
    relation_id: str | None = None
    unit: str = "in"

    def __post_init__(self):
        identifier(self.goal_id, "proposal", "goal_id")
        if type(self.target) is not MemberRef or type(self.property) is not GeometryProperty:
            raise ModelError("INVALID_PROPOSAL", self.goal_id, "target/property", "Use P1 typed property references")
        if self.value is not None and (not finite(self.value) or self.value <= 0):
            raise ModelError("INVALID_PROPOSAL", self.goal_id, "value", "Supply a positive finite dimension or None")
        if self.unit != "in":
            raise ModelError("UNIT_MISMATCH", self.goal_id, "unit", "P3 dimensions use explicit physical inches")


@dataclass(frozen=True)
class PropertyDecision:
    target: MemberRef
    property: GeometryProperty
    status: str
    value: float | None
    accepted_goal_ids: tuple[str, ...]
    rejected_goal_ids: tuple[str, ...]
    proposals: tuple[ProposedValue, ...]
    diagnostics: tuple[ExecutionDiagnostic, ...]


@dataclass(frozen=True)
class CoordinatedProperties:
    decisions: tuple[PropertyDecision, ...]
    diagnostics: tuple[ExecutionDiagnostic, ...]


@dataclass(frozen=True)
class GeometryValue:
    target: MemberRef
    property: GeometryProperty
    value: float
    goal_ids: tuple[str, ...]
    unit: str = "in"

    def __post_init__(self):
        if type(self.target) is not MemberRef or self.target.kind is not RefKind.ELEMENT or self.property not in DIMENSIONS:
            raise ModelError("P3_GEOMETRY_BOUNDARY", "overlay", "target/property", "P3 executes only basic-element width/height")
        if not finite(self.value) or self.value <= 0 or self.unit != "in":
            raise ModelError("INVALID_GEOMETRY_VALUE", self.target.id, "value/unit", "Use a positive physical dimension in inches")
        object.__setattr__(self, "goal_ids", tuple(self.goal_ids))


@dataclass(frozen=True)
class GeometryOverlay:
    values: tuple[GeometryValue, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "values", tuple(self.values))
        if any(type(value) is not GeometryValue for value in self.values):
            raise ModelError("INVALID_OVERLAY", "overlay", "values", "Expected GeometryValue records")
        keys = [(value.target, value.property) for value in self.values]
        if len(keys) != len(set(keys)):
            raise ModelError("DUPLICATE_PROPERTY", "overlay", "values", "One coordinated value per property is required")

    def value(self, target, property):
        return next((value.value for value in self.values if value.target == target and value.property is property), None)


class ExecutionStatus(Enum):
    FEASIBLE = "feasible"
    PARTIAL = "partial"
    NO_FEASIBLE_CANDIDATE = "no_feasible_candidate"
    BUDGET_EXHAUSTED = "budget_exhausted"
    INVALID = "invalid"


@dataclass(frozen=True)
class GoalOutcome:
    goal_id: str
    status: str
    reason: str


@dataclass(frozen=True)
class CompiledSizePlan:
    original_plan: SizePlan
    groups: tuple[Group, ...]
    goals: tuple[Goal, ...]
    proposals: tuple[ProposedValue, ...]


@dataclass(frozen=True)
class ExecutionResult:
    status: ExecutionStatus
    overlay: GeometryOverlay
    outcomes: tuple[GoalOutcome, ...]
    diagnostics: tuple[ExecutionDiagnostic, ...]
    schedule: GoalSchedule
    coordination: CoordinatedProperties | None
    source_model: LayoutModel
    source_plan: SizePlan | None
    measured_minima: tuple[tuple[str, SizeMinimum], ...]
    measurement_evidence: tuple
    budget: BudgetSnapshot

    @property
    def feasible(self):
        return self.status is ExecutionStatus.FEASIBLE

    @property
    def applied_goal_ids(self):
        return tuple(row.goal_id for row in self.outcomes if row.status == "APPLIED")

    @property
    def deferred_goal_ids(self):
        return tuple(row.goal_id for row in self.outcomes if row.status in ("DEFERRED", "BLOCKED_DEPENDENCY", "NOT_ATTEMPTED"))

    @property
    def failed_goal_ids(self):
        return tuple(row.goal_id for row in self.outcomes if row.status == "FAILED")


def coordinate_properties(goals, proposals, *, tracker):
    """Coordinate all claims, independent of Goal order or dependency order.

    Exact equal numeric dimensions can coalesce with every source retained.
    Unequal hard targets conflict. A single agreed hard value rejects different
    soft values. Conflicting soft values are not averaged, min/maxed or ranked.
    Missing numeric definitions remain deferred. Protection always blocks writes.
    """
    if type(tracker) is not BudgetTracker:
        raise ModelError("INVALID_EXECUTION_INPUT", "execution", "tracker", "Supply the shared budget tracker")
    goals, proposals = tuple(goals), tuple(proposals)
    if any(type(g) is not Goal for g in goals) or len({g.id for g in goals}) != len(goals):
        raise ModelError("INVALID_GOALS", "execution", "goals", "Supply unique P1 Goals")
    by_id = {goal.id: goal for goal in goals}
    lookup = {}
    for proposal in proposals:
        tracker.check()
        if type(proposal) is not ProposedValue or proposal.goal_id not in by_id:
            raise ModelError("UNKNOWN_PROPOSAL_GOAL", "execution", "proposals", "Every proposal must name an input Goal")
        key = (proposal.goal_id, proposal.target, proposal.property)
        if key in lookup:
            raise ModelError("DUPLICATE_PROPOSAL", proposal.goal_id, "proposals", "Duplicate numeric definition")
        goal = by_id[proposal.goal_id]
        if not any(access.target == proposal.target and proposal.property in access.writes for access in goal.access):
            raise ModelError("UNDECLARED_WRITE", proposal.goal_id, "proposals", "A candidate may write only an explicitly declared property")
        lookup[key] = proposal
    claims = {}
    for goal in goals:
        tracker.check()
        for access in goal.access:
            for property in GeometryProperty:
                if property in access.writes | access.protects | access.reads:
                    claims.setdefault((access.target, property), []).append((goal, access))
    decisions, notes = [], []
    for (target, property), entries in claims.items():
        tracker.check()
        writers = tuple(goal for goal, access in entries if property in access.writes)
        if not writers:
            continue  # Shared reads do not create a conflict or a candidate write.
        protectors = tuple(goal.id for goal, access in entries if property in access.protects)
        values = tuple(lookup[(goal.id, target, property)] for goal in writers if (goal.id, target, property) in lookup)
        ids = tuple(goal.id for goal in writers)
        accepted, rejected, value, issues = (), (), None, []
        def issue(code, sources, reason):
            issues.append(ExecutionDiagnostic(code, target.id, property, tuple(sources), reason))
        if protectors:
            status = "PROTECTED"
            issue("WRITE_PROTECT_CONFLICT", (*ids, *protectors), "Protection is evaluated before execution and cannot be bypassed by ordering")
        elif property not in DIMENSIONS or target.kind is not RefKind.ELEMENT:
            status = "DEFERRED"
            issue("P4_GEOMETRY_DEFERRED", ids, "Only basic-element WIDTH/HEIGHT writes execute in P3; Block envelopes remain summaries")
        elif len(values) != len(writers) or any(row.value is None for row in values):
            status = "DEFERRED"
            issue("UNKNOWN_PROPERTY_TARGET", ids, "Every writer needs an explicit numeric definition; equivalence cannot be guessed")
        else:
            hard = tuple(row for row in values if by_id[row.goal_id].constraint_kind is ConstraintKind.HARD)
            considered = hard or values
            if len({row.value for row in considered}) > 1:
                status = "CONFLICT"
                issue("INCONSISTENT_PROPERTY_TARGET", tuple(row.goal_id for row in considered), "Different targets have no approved reconciliation rule; no last writer, average or arbitrary min/max")
            else:
                status, value = "COORDINATED", considered[0].value
                accepted = tuple(row.goal_id for row in values if row.value == value)
                rejected = tuple(row.goal_id for row in values if row.value != value)
                if rejected:
                    issue("SOFT_TARGET_REJECTED", (*accepted, *rejected), "An agreed hard target takes precedence over incompatible soft targets")
                if len(accepted) > 1:
                    issue("IDENTICAL_TARGETS_COALESCED", accepted, "Exact dimension equality in the same unit; all source Goals and proposals retained")
        notes.extend(issues)
        decisions.append(PropertyDecision(target, property, status, value, accepted, rejected, values, tuple(issues)))
    return CoordinatedProperties(tuple(decisions), tuple(notes))


def compile_size_plan(plan, *, namespace="p3"):
    """Make new explicitly writable Goals; never change the P2 read-only plan."""
    if type(plan) is not SizePlan:
        raise ModelError("INVALID_SIZE_PLAN", "execution", "plan", "Expected P2 SizePlan")
    identifier(namespace, "execution", "namespace")
    groups = {group.id: group for group in plan.groups}
    goals = {goal.id: goal for goal in plan.goals}
    if len(groups) != len(plan.groups) or len(goals) != len(plan.goals):
        raise ModelError("DUPLICATE_ID", "execution", "plan", "P2 plan computation IDs must be unique")
    pairs = []
    for relation in plan.relations:
        group = groups.get(relation.id)
        goal = None if group is None else goals.get(group.goal_id)
        if (goal is None or group.members != relation.targets or goal.targets != relation.targets
                or any(access.writes or access.protects for access in goal.access)):
            raise ModelError("SIZE_PLAN_BINDING", relation.id, "plan", "Expected the preserved P2 read-only Group/Goal relation binding")
        pairs.append((relation, group, goal))
    remap = {goal.id: namespace + ":execute:" + goal.id for _, _, goal in pairs}
    compiled_groups, compiled_goals, proposals = [], [], []
    for relation, group, goal in pairs:
        new_id = remap[goal.id]
        accesses = tuple(PropertyAccess(target, reads=frozenset((relation.property,)), writes=frozenset((relation.property,)))
                         for target in relation.targets)
        new_goal = replace(goal, id=new_id, access=accesses,
                           dependencies=tuple(GoalDependency(remap.get(dep.goal_id, dep.goal_id)) for dep in goal.dependencies))
        compiled_goals.append(new_goal)
        compiled_groups.append(replace(group, id=namespace + ":execute:" + group.id, goal_id=new_id))
        proposals.extend(ProposedValue(new_id, target, relation.property, relation.target_size, relation.id)
                         for target in relation.targets)
    return CompiledSizePlan(plan, tuple(compiled_groups), tuple(compiled_goals), tuple(proposals))


def execute_dimensions(model, goals, proposals, minima, *, tracker, groups=(), required_goal_ids=None,
                       source_plan=None, measurement_evidence=(), model_size_unit=None):
    """Execute one isolated dimension candidate; failed Goals cannot partially apply.

    Existing model declarations always participate, including protections and
    writers without a numeric definition. Unknown external Goal algorithms are
    not fabricated. Required IDs define this candidate's completion boundary.
    """
    if type(model) is not LayoutModel or not isinstance(minima, Mapping):
        raise ModelError("INVALID_EXECUTION_INPUT", "execution", "model/minima", "Expected P1 model and explicit measured minima")
    if model_size_unit not in (None, "in"):
        raise ModelError("UNIT_MISMATCH", "execution", "model_size_unit", "Explicitly convert source minima into inches before execution")
    elements = {element.id: element for element in model.elements}
    for key, minimum in minima.items():
        if key not in elements or type(minimum) is not SizeMinimum:
            raise ModelError("INVALID_MINIMUM", str(key), "minima", "Minima must name existing P1 elements and use SizeMinimum")
    goals, proposals, groups = tuple(goals), tuple(proposals), tuple(groups)
    occupied_ids = {item.id for collection in (model.elements, model.blocks, model.groups, model.goals, model.candidates) for item in collection}
    new_ids = [item.id for item in (*goals, *groups)]
    if len(set(new_ids)) != len(new_ids) or set(new_ids) & occupied_ids:
        raise ModelError("DUPLICATE_ID", "execution", "goals/groups", "Candidate computation IDs must preserve the P1 global object-ID namespace")
    all_goals, all_groups = (*model.goals, *goals), (*model.groups, *groups)
    required = tuple(goal.id for goal in goals) if required_goal_ids is None else tuple(required_goal_ids)
    if len(set(required)) != len(required) or not set(required) <= {g.id for g in all_goals}:
        raise ModelError("INVALID_REQUIRED_GOALS", "execution", "required_goal_ids", "Expected distinct input Goal IDs")
    references = {MemberRef(RefKind.ELEMENT, x.id) for x in model.elements}
    references.update(MemberRef(RefKind.BLOCK, x.id) for x in model.blocks)
    references.update(MemberRef(RefKind.GROUP, x.id) for x in all_groups)
    for goal in all_goals:
        if any(target not in references for target in goal.targets):
            raise ModelError("DANGLING_REFERENCE", goal.id, "targets", "Goal target does not exist in model/candidate computation")
    schedule = schedule_goals(all_goals, tracker=tracker, groups=all_groups)
    notes, outcomes, applied, coordinated = [], {}, set(), None
    for diagnostic in schedule.diagnostics:
        notes.append(ExecutionDiagnostic(diagnostic.code, diagnostic.object_id, None, diagnostic.goal_ids, diagnostic.reason))

    def finish(status):
        for key in required:
            outcomes.setdefault(key, GoalOutcome(key, "NOT_ATTEMPTED", "Candidate stopped before this Goal could be applied"))
        values = []
        if coordinated is not None:
            for decision in coordinated.decisions:
                sources = tuple(key for key in decision.accepted_goal_ids if key in applied)
                if sources:
                    values.append(GeometryValue(decision.target, decision.property, decision.value, sources))
        return ExecutionResult(status, GeometryOverlay(tuple(values)), tuple(outcomes.values()), tuple(notes), schedule,
                               coordinated, model, source_plan, tuple(minima.items()), tuple(measurement_evidence), tracker.snapshot())
    if schedule.status is ScheduleStatus.INVALID:
        return finish(ExecutionStatus.INVALID)
    if schedule.status is ScheduleStatus.BUDGET_EXHAUSTED:
        return finish(ExecutionStatus.BUDGET_EXHAUSTED)
    try:
        coordinated = coordinate_properties(all_goals, proposals, tracker=tracker)
        notes.extend(coordinated.diagnostics)
        by_key = {(row.target, row.property): row for row in coordinated.decisions}
        for step in schedule.steps:
            tracker.check()
            goal = step.goal
            if step.capability is not GoalCapability.READY_FOR_COORDINATION:
                outcomes[goal.id] = GoalOutcome(goal.id, "DEFERRED", step.reason)
                continue
            if any(outcomes.get(dep) is None or outcomes[dep].status != "APPLIED" for dep in step.dependencies):
                outcomes[goal.id] = GoalOutcome(goal.id, "BLOCKED_DEPENDENCY", "A required predecessor is not applied in this candidate")
                notes.append(ExecutionDiagnostic("DEPENDENCY_NOT_APPLIED", goal.id, None, (goal.id, *step.dependencies), "No downstream execution after failed/deferred prerequisite"))
                continue
            writes = tuple((access.target, prop) for access in goal.access for prop in GeometryProperty if prop in access.writes)
            if not writes:
                outcomes[goal.id] = GoalOutcome(goal.id, "DEFERRED", "Read/protect declarations are respected, but no executable algorithm was supplied")
                continue
            tracker.consume_evaluation()
            blocked = [by_key[key] for key in writes if by_key[key].status != "COORDINATED" or goal.id not in by_key[key].accepted_goal_ids]
            if blocked:
                status = "DEFERRED" if any(row.status == "DEFERRED" for row in blocked) else "FAILED"
                outcomes[goal.id] = GoalOutcome(goal.id, status, "All declared writes must coordinate before this Goal can apply atomically")
                continue
            missing, too_small, unknown_units, opaque_constraints = [], [], [], []
            for target, prop in writes:
                tracker.check()
                if target.id not in minima:
                    missing.append((target, prop))
                    continue
                if any(constraint.kind is ConstraintKind.HARD for constraint in elements[target.id].constraints):
                    opaque_constraints.append((target, prop))
                    continue
                recorded_minimum = getattr(elements[target.id], "min_" + prop.value)
                if recorded_minimum is not None and model_size_unit is None:
                    unknown_units.append((target, prop))
                    continue
                minimum = max(getattr(minima[target.id], prop.value), recorded_minimum or 0)
                if by_key[(target, prop)].value < minimum:
                    too_small.append((target, prop, minimum))
            for target, prop in missing:
                notes.append(ExecutionDiagnostic("UNMEASURED_ELEMENT", target.id, prop, (goal.id,), "Content containment cannot be verified without the measured minimum"))
            for target, prop, minimum in too_small:
                notes.append(ExecutionDiagnostic("CONTENT_MINIMUM_VIOLATION", target.id, prop, (goal.id,), f"Proposed value is below measured minimum {minimum}; target is not silently enlarged"))
            for target, prop in unknown_units:
                notes.append(ExecutionDiagnostic("MODEL_SIZE_UNIT_UNKNOWN", target.id, prop, (goal.id,), "P1 stored minima have no implicit physical unit; explicitly declare inches or supply a converted source model"))
            for target, prop in opaque_constraints:
                notes.append(ExecutionDiagnostic("OPAQUE_HARD_CONSTRAINT", target.id, prop, (goal.id,), "P1 descriptive hard constraints need an explicit property/number mapping; their meaning is not guessed"))
            if missing or too_small or unknown_units or opaque_constraints:
                outcomes[goal.id] = GoalOutcome(goal.id, "DEFERRED" if missing or unknown_units or opaque_constraints else "FAILED", "Content minima prevent atomic application")
                continue
            tracker.check()
            applied.add(goal.id)
            outcomes[goal.id] = GoalOutcome(goal.id, "APPLIED", "Every declared dimension write coordinated and contains measured content; isolated overlay only")
    except BudgetExceeded as error:
        notes.append(ExecutionDiagnostic(error.code, "budget", None, tuple(required), error.reason))
        return finish(ExecutionStatus.BUDGET_EXHAUSTED)
    if required and all(key in applied for key in required):
        return finish(ExecutionStatus.FEASIBLE)
    return finish(ExecutionStatus.PARTIAL if applied & set(required) else ExecutionStatus.NO_FEASIBLE_CANDIDATE)


def execute_size_plan(model, plan, minima, *, tracker, measurement_evidence=(), namespace="p3", model_size_unit=None):
    compiled = compile_size_plan(plan, namespace=namespace)
    return execute_dimensions(model, compiled.goals, compiled.proposals, minima, tracker=tracker,
                              groups=compiled.groups, source_plan=plan, measurement_evidence=measurement_evidence, model_size_unit=model_size_unit)
