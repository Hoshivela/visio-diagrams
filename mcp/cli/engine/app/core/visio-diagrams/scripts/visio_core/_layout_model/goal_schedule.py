"""P3 dependency planning and mandatory pre-write coordination discovery.

This module never executes a Goal or mutates geometry. Group references collect
computations; they do not invent an order between sibling business members.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, IntEnum
import heapq

from .budget import BudgetExceeded, BudgetSnapshot, BudgetTracker
from .model import GeometryProperty, Goal, Group, MemberRef, ModelError, RefKind, Source


class GoalBatch(IntEnum):
    SIZE = 0
    X = 1
    Y = 2
    SPACE = 3
    RECURSIVE = 4
    UNKNOWN = 5


class GoalCapability(Enum):
    READY_FOR_COORDINATION = "ready_for_coordination"
    DEFERRED_P4 = "deferred_p4"
    DEFERRED_UNKNOWN = "deferred_unknown"
    BLOCKED_DEPENDENCY = "blocked_dependency"


class ScheduleStatus(Enum):
    READY = "ready"
    INVALID = "invalid"
    BUDGET_EXHAUSTED = "budget_exhausted"


@dataclass(frozen=True)
class ScheduleDiagnostic:
    code: str
    object_id: str
    goal_ids: tuple[str, ...]
    path: str
    reason: str
    cycle_path: tuple[str, ...] = ()


@dataclass(frozen=True)
class CoordinationStage:
    target: MemberRef
    property: GeometryProperty
    goal_ids: tuple[str, ...]
    writers: tuple[str, ...]
    readers: tuple[str, ...]
    protectors: tuple[str, ...]
    reasons: tuple[str, ...]
    phase: str = "coordinate_before_writes"


@dataclass(frozen=True)
class GroupExpansion:
    group_id: str
    goal_ids: tuple[str, ...]
    child_group_ids: tuple[str, ...]


@dataclass(frozen=True)
class ScheduleStep:
    goal: Goal
    batch: GoalBatch
    dependencies: tuple[str, ...]
    capability: GoalCapability
    reason: str
    group_ids: tuple[str, ...]

    @property
    def goal_id(self):
        return self.goal.id

    @property
    def source(self):
        return self.goal.source


@dataclass(frozen=True)
class GoalSchedule:
    status: ScheduleStatus
    steps: tuple[ScheduleStep, ...]
    coordination: tuple[CoordinationStage, ...]
    diagnostics: tuple[ScheduleDiagnostic, ...]
    group_expansions: tuple[GroupExpansion, ...]
    selected_goal_ids: tuple[str, ...]
    pending_goal_ids: tuple[str, ...]
    budget: BudgetSnapshot

    @property
    def ordered_goal_ids(self):
        return tuple(step.goal_id for step in self.steps)


def _sequence(values, expected, path):
    if not isinstance(values, (tuple, list)) or any(type(value) is not expected for value in values):
        raise ModelError("INVALID_SCHEDULE_INPUT", "schedule", path, f"Expected an ordered sequence of {expected.__name__}")
    return tuple(values)


def _cycle(edges, tracker):
    """Return one concrete closed path, using bounded iterative DFS."""
    complete = set()
    for root in edges:
        tracker.check()
        if root in complete:
            continue
        path, active = [root], {root: 0}
        stack = [(root, iter(edges[root]))]
        while stack:
            tracker.check()
            node, children = stack[-1]
            child = next(children, None)
            if child is None:
                stack.pop()
                complete.add(node)
                active.pop(node)
                path.pop()
            elif child in active:
                return tuple(path[active[child]:] + [child])
            elif child not in complete:
                active[child] = len(path)
                path.append(child)
                stack.append((child, iter(edges[child])))
    return ()


def _batch(goal, explicit, tracker):
    tracker.check()
    properties = {property for access in goal.access for property in access.writes}
    if not properties:
        properties = {property for access in goal.access for property in access.reads | access.protects}
    if not properties:
        return GoalBatch.UNKNOWN if explicit is None else explicit
    order = {GeometryProperty.WIDTH: GoalBatch.SIZE, GeometryProperty.HEIGHT: GoalBatch.SIZE,
             GeometryProperty.X: GoalBatch.X, GeometryProperty.Y: GoalBatch.Y,
             GeometryProperty.BOUNDS: GoalBatch.SPACE, GeometryProperty.OFFSET: GoalBatch.RECURSIVE,
             GeometryProperty.INTERNAL_ORDER: GoalBatch.RECURSIVE}
    inferred = max(order[property] for property in properties)
    # An explicit advanced phase may defer a computation, but cannot label an
    # X/Y/offset write as executable size work.
    return inferred if explicit is None else max(inferred, explicit)


def schedule_goals(goals, *, tracker, groups=(), root_group_ids=None, batches=None):
    """Create a deterministic dependency plan with a global coordination stage.

    All inputs are P1 records, even for a graph rejected by LayoutModel. Actual
    dependencies win over default SIZE/X/Y/SPACE/RECURSIVE batches. Ready Goals
    in the same batch retain input order; IDs and business member order never
    rank them. Goal priority is retained as provenance, not reinterpreted here.

    Explicit ``batches`` maps Goal IDs to GoalBatch for opaque advanced kinds.
    Without it the latest written property (or reads/protects if no writes)
    determines the batch. An override cannot promote later geometry to SIZE. SIZE means
    ready for the separate dimension coordinator, not successful execution.
    Root selection expands referenced Groups plus explicit Goal dependencies.
    Unselected input Goals still contribute claims against selected writers.
    """
    if type(tracker) is not BudgetTracker:
        raise ModelError("INVALID_SCHEDULE_INPUT", "schedule", "tracker", "Supply the shared P3 BudgetTracker")
    goals = _sequence(goals, Goal, "goals")
    groups = _sequence(groups, Group, "groups")
    if batches is None:
        batches = {}
    if not isinstance(batches, Mapping) or any(type(value) is not GoalBatch for value in batches.values()):
        raise ModelError("INVALID_SCHEDULE_INPUT", "schedule", "batches", "Map Goal IDs to explicit GoalBatch values")
    if root_group_ids is not None and (not isinstance(root_group_ids, (tuple, list))
            or any(not isinstance(key, str) for key in root_group_ids)):
        raise ModelError("INVALID_SCHEDULE_INPUT", "schedule", "root_group_ids", "Supply ordered Group IDs or None")
    steps, coordination, notes, expansions = [], [], [], []
    expansion_owners = {}
    selected = tuple(goal.id for goal in goals)

    def finish(status):
        done = {step.goal_id for step in steps}
        return GoalSchedule(status, tuple(steps), tuple(coordination), tuple(notes), tuple(expansions),
                            selected, tuple(key for key in selected if key not in done), tracker.snapshot())

    def issue(code, owner, ids, path, reason, cycle=()):
        notes.append(ScheduleDiagnostic(code, owner, tuple(ids), path, reason, tuple(cycle)))

    try:
        tracker.check()
        goal_table, group_table = {}, {}
        for name, values, table in (("goals", goals, goal_table), ("groups", groups, group_table)):
            for item in values:
                tracker.check()
                if item.id in table:
                    issue("DUPLICATE_ID", item.id, (item.id,) if name == "goals" else (), name, "Input IDs must be unique")
                table[item.id] = item
        for key in batches:
            tracker.check()
            if key not in goal_table:
                issue("UNKNOWN_GOAL_BATCH", str(key), (), "batches", "Batch override names a missing Goal")
        edges = {}
        for goal in goals:
            tracker.check()
            dependencies = tuple(item.goal_id for item in goal.dependencies)
            edges[goal.id] = dependencies
            access_targets = [access.target for access in goal.access]
            if len(set(access_targets)) != len(access_targets):
                issue("DUPLICATE_ACCESS_TARGET", goal.id, (goal.id,), "access", "A Goal must use one PropertyAccess per target, as required by P1")
            if len(set(goal.targets)) != len(goal.targets):
                issue("DUPLICATE_GOAL_TARGET", goal.id, (goal.id,), "targets", "Repeated Goal target is invalid")
            if any(target not in goal.targets for target in access_targets):
                issue("ACCESS_SCOPE", goal.id, (goal.id,), "access", "Access declaration lies outside Goal targets")
            if len(set(dependencies)) != len(dependencies):
                issue("DUPLICATE_DEPENDENCY", goal.id, (goal.id,), "dependencies", "Repeated dependency is not a distinct execution requirement")
            for index, dependency in enumerate(dependencies):
                tracker.check()
                if dependency not in goal_table:
                    issue("MISSING_DEPENDENCY", goal.id, (goal.id, dependency), f"dependencies[{index}]", "Dependency Goal is not supplied")
        group_edges, bindings = {}, {}
        for group in groups:
            tracker.check()
            children = tuple(ref.id for ref in group.members if ref.kind is RefKind.GROUP)
            group_edges[group.id] = children
            if len(set(group.members)) != len(group.members):
                issue("DUPLICATE_GROUP_MEMBER", group.id, (), "members", "Repeated Group members are invalid under P1")
            for child in children:
                tracker.check()
                if child not in group_table:
                    issue("MISSING_GROUP", group.id, (), "members", f"Referenced Group {child!r} is not supplied")
            if group.goal_id is not None:
                if group.goal_id not in goal_table:
                    issue("MISSING_GROUP_GOAL", group.id, (group.goal_id,), "goal_id", "Bound Goal is not supplied")
                elif group.goal_id in bindings:
                    issue("SHARED_GOAL_BINDING", group.id, (group.goal_id,), "goal_id", "A basic Goal must have one owning Group")
                else:
                    bindings[group.goal_id] = group.id
                    if not set(goal_table[group.goal_id].targets) <= set(group.members):
                        issue("GOAL_SCOPE", group.id, (group.goal_id,), "goal_id", "Bound Goal targets must be explicit members of its Group")
        if notes:
            return finish(ScheduleStatus.INVALID)
        goal_cycle = _cycle(edges, tracker)
        if goal_cycle:
            issue("GOAL_DEPENDENCY_CYCLE", goal_cycle[0], goal_cycle[:-1], "dependencies",
                  "Explicit dependencies form a cycle", goal_cycle)
        group_cycle = _cycle(group_edges, tracker)
        if group_cycle:
            issue("GROUP_COMPOSITION_CYCLE", group_cycle[0], (), "groups.members",
                  "Group composition forms a cycle", group_cycle)
        if notes:
            return finish(ScheduleStatus.INVALID)
        if root_group_ids is None:
            referenced = {child for children in group_edges.values() for child in children}
            roots = tuple(group.id for group in groups if group.id not in referenced)
        else:
            roots = tuple(root_group_ids)
            if len(set(roots)) != len(roots):
                issue("DUPLICATE_ROOT_GROUP", "schedule", (), "root_group_ids", "Repeated computation root")
            for root in roots:
                if root not in group_table:
                    issue("MISSING_ROOT_GROUP", root, (), "root_group_ids", "Computation root is not supplied")
            if notes:
                return finish(ScheduleStatus.INVALID)
        collected = set()
        for root in roots:
            found, visited, pending = [], set(), [root]
            while pending:
                tracker.check()
                key = pending.pop()
                if key in visited:
                    continue
                visited.add(key)
                group = group_table[key]
                if group.goal_id is not None:
                    found.append(group.goal_id)
                    collected.add(group.goal_id)
                pending.extend(reversed(group_edges[key]))
            expansions.append(GroupExpansion(root, tuple(found), group_edges[root]))
            for goal_id in found:
                tracker.check()
                expansion_owners.setdefault(goal_id, []).append(root)
        if root_group_ids is not None:
            pending = [goal.id for goal in reversed(goals) if goal.id in collected]
            while pending:
                tracker.check()
                key = pending.pop()
                for dependency in edges[key]:
                    if dependency not in collected:
                        collected.add(dependency)
                        pending.append(dependency)
            selected = tuple(goal.id for goal in goals if goal.id in collected)
        selected_set = set(selected)
        claims = {}
        for goal in goals:
            tracker.check()
            for access in goal.access:
                tracker.check()
                for property in GeometryProperty:
                    if property in access.reads | access.writes | access.protects:
                        claim = claims.setdefault((access.target, property), {"all": [], "writers": [], "readers": [], "protectors": []})
                        claim["all"].append(goal.id)
                        for name, values in (("writers", access.writes), ("readers", access.reads), ("protectors", access.protects)):
                            if property in values:
                                claim[name].append(goal.id)
        for (target, property), claim in claims.items():
            tracker.check()
            if not selected_set.intersection(claim["writers"]) or len(claim["all"]) < 2:
                continue
            reasons = []
            if len(claim["writers"]) > 1:
                reasons.append("multiple_writers")
            if claim["protectors"]:
                reasons.append("write_protection")
            writers = set(claim["writers"])
            if any(key not in writers for key in claim["readers"]):
                reasons.append("read_write_dependency")
            coordination.append(CoordinationStage(target, property, tuple(claim["all"]), tuple(claim["writers"]),
                                                  tuple(claim["readers"]), tuple(claim["protectors"]), tuple(reasons)))
        indegree = {key: len(edges[key]) for key in selected}
        dependents = {key: [] for key in selected}
        for key in selected:
            tracker.check()
            for dependency in edges[key]:
                dependents[dependency].append(key)
        input_order = {goal.id: index for index, goal in enumerate(goals)}
        category = {key: _batch(goal_table[key], batches.get(key), tracker) for key in selected}
        ready = [(category[key], input_order[key], key) for key in selected if not indegree[key]]
        heapq.heapify(ready)
        capabilities = {}
        while ready:
            tracker.check()
            batch, _, key = heapq.heappop(ready)
            goal = goal_table[key]
            dependencies = edges[key]
            unsupported = tuple(dep for dep in dependencies if capabilities[dep] is not GoalCapability.READY_FOR_COORDINATION)
            if batch is GoalBatch.UNKNOWN:
                capability = GoalCapability.DEFERRED_UNKNOWN
                reason = "No declared geometry property or explicit batch identifies a supported computation"
            elif batch is not GoalBatch.SIZE:
                capability = GoalCapability.DEFERRED_P4
                reason = "Ordered for dependency planning only; P3 does not execute this geometry phase"
            elif unsupported:
                capability = GoalCapability.BLOCKED_DEPENDENCY
                reason = "Required Goal capability is unavailable: " + ", ".join(unsupported)
            else:
                capability = GoalCapability.READY_FOR_COORDINATION
                reason = "Dependencies precede this size Goal; coordinate declared properties before candidate execution"
            if dependencies:
                reason += "; explicit dependencies take precedence over default batch order"
            else:
                reason += "; default batch then original input position, without ID or business-member ranking"
            capabilities[key] = capability
            groups_for_goal = tuple(expansion_owners.get(key, ()))
            steps.append(ScheduleStep(goal, batch, dependencies, capability, reason, groups_for_goal))
            for dependent in dependents[key]:
                indegree[dependent] -= 1
                if not indegree[dependent]:
                    heapq.heappush(ready, (category[dependent], input_order[dependent], dependent))
        return finish(ScheduleStatus.READY)
    except BudgetExceeded as error:
        issue(error.code, "schedule", (), "budget", error.reason)
        return finish(ScheduleStatus.BUDGET_EXHAUSTED)
