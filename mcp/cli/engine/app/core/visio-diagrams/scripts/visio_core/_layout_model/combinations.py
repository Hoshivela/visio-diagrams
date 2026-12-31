"""Bounded P3 combinations of explicit child summaries; never place elements."""
from collections import deque
from dataclasses import dataclass
from enum import Enum

from .budget import BudgetExceeded, BudgetTracker
from .grids import GridCandidate, GridPadding
from .model import GeometryProperty, MemberRef, ModelError, Source, finite, identifier
from .size_groups import SizeRelation


class CombinationStatus(Enum):
    FEASIBLE = "FEASIBLE"
    DEGRADED_FEASIBLE = "DEGRADED_FEASIBLE"
    NO_FEASIBLE_CANDIDATE = "NO_FEASIBLE_CANDIDATE"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"


class Adaptation(Enum):
    ORIGINAL = "original"
    SPACE = "space_allocation_or_spacing"
    GRID = "grid_structure"
    SIZE = "size_grouping"
    SPECIAL = "special_element"


def _sequence(value, expected, owner, field):
    if not isinstance(value, (tuple, list)) or any(type(x) is not expected for x in value):
        raise ModelError("INVALID_TYPE", owner, field, f"Expected ordered {expected.__name__} records")
    return tuple(value)


def _dimension(value, owner, field, *, unknown=False):
    if value is None and unknown:
        return
    if not finite(value) or value <= 0:
        raise ModelError("INVALID_SIZE", owner, field, "Expected a finite positive size or explicit unknown")


@dataclass(frozen=True)
class DimensionConstraint:
    id: str
    property: GeometryProperty
    minimum: float | None = None
    maximum: float | None = None
    exact: float | None = None

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        if self.property not in (GeometryProperty.WIDTH, GeometryProperty.HEIGHT):
            raise ModelError("UNSUPPORTED_CONSTRAINT", self.id, "property", "P3 compares width and height only")
        values = (self.minimum, self.maximum, self.exact)
        if all(x is None for x in values):
            raise ModelError("EMPTY_CONSTRAINT", self.id, "bounds", "Declare at least one hard dimension bound")
        for name in ("minimum", "maximum", "exact"):
            _dimension(getattr(self, name), self.id, name, unknown=True)
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ModelError("INCONSISTENT_CONSTRAINT", self.id, "bounds", "Minimum exceeds maximum")

    def accepts(self, value):
        return ((self.minimum is None or value >= self.minimum)
                and (self.maximum is None or value <= self.maximum)
                and (self.exact is None or value == self.exact))


@dataclass(frozen=True)
class StructureComplexity:
    depth: int
    groups: int
    combination_nodes: int
    exceptions: int

    def __post_init__(self):
        for name in ("depth", "groups", "combination_nodes", "exceptions"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 0:
                raise ModelError("INVALID_COMPLEXITY", "candidate", name, "Structural counts must be nonnegative integers")


@dataclass(frozen=True)
class CombinationDiagnostic:
    code: str
    reason: str
    child_ids: tuple[str, ...] = ()
    property: GeometryProperty | None = None
    candidate_ids: tuple[str, ...] = ()
    constraint_id: str | None = None
    unknown: bool = False
    blocking: bool = True

    def __post_init__(self):
        if type(self.unknown) is not bool or type(self.blocking) is not bool:
            raise ModelError("INVALID_DIAGNOSTIC", self.code, "unknown/blocking", "Diagnostic states must be explicit booleans")
        object.__setattr__(self, "child_ids", tuple(self.child_ids))
        object.__setattr__(self, "candidate_ids", tuple(self.candidate_ids))


@dataclass(frozen=True)
class CandidateOption:
    id: str
    source: Source
    preference: int | None
    width: float | None
    height: float | None
    hard_constraints: tuple[DimensionConstraint, ...] | None
    local_feasible: bool | None
    complexity: StructureComplexity
    grid: GridCandidate | None = None
    size_relations: tuple[SizeRelation, ...] = ()
    diagnostics: tuple[CombinationDiagnostic, ...] = ()
    adaptation: Adaptation = Adaptation.ORIGINAL
    unit: str = "in"

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        if type(self.source) is not Source or type(self.complexity) is not StructureComplexity:
            raise ModelError("INVALID_TYPE", self.id, "source/complexity", "Supply P1 Source and structural counts")
        if self.preference is not None and (type(self.preference) is not int or self.preference < 0):
            raise ModelError("INVALID_PRIORITY", self.id, "preference", "Expected explicit nonnegative preference or None")
        for field in ("width", "height"):
            _dimension(getattr(self, field), self.id, field, unknown=True)
        if self.local_feasible is not None and type(self.local_feasible) is not bool:
            raise ModelError("INVALID_TYPE", self.id, "local_feasible", "Local feasibility must be True, False or unknown")
        if self.hard_constraints is not None:
            object.__setattr__(self, "hard_constraints", _sequence(self.hard_constraints, DimensionConstraint, self.id, "hard_constraints"))
        for field, cls in (("size_relations", SizeRelation), ("diagnostics", CombinationDiagnostic)):
            object.__setattr__(self, field, _sequence(getattr(self, field), cls, self.id, field))
        if self.grid is not None and type(self.grid) is not GridCandidate:
            raise ModelError("INVALID_TYPE", self.id, "grid", "Expected the unchanged P2 GridCandidate")
        if type(self.adaptation) is not Adaptation or self.unit != "in":
            raise ModelError("INVALID_CANDIDATE_METADATA", self.id, "adaptation/unit", "Supply typed adaptation and physical inches")


@dataclass(frozen=True)
class ChildOptions:
    target: MemberRef
    candidates: tuple[CandidateOption, ...]

    def __post_init__(self):
        if type(self.target) is not MemberRef:
            raise ModelError("INVALID_TYPE", "child", "target", "Expected P1 MemberRef")
        object.__setattr__(self, "candidates", _sequence(self.candidates, CandidateOption, self.target.id, "candidates"))
        if len({x.id for x in self.candidates}) != len(self.candidates):
            raise ModelError("DUPLICATE_ID", self.target.id, "candidates", "Candidate IDs are stable and unique within a child")
        known = [x.preference for x in self.candidates if x.preference is not None]
        if known != sorted(known):
            raise ModelError("PREFERENCE_ORDER", self.target.id, "candidates", "Input order must agree with explicit preference; no reordering is inferred")


@dataclass(frozen=True)
class ChildConstraint:
    target: MemberRef
    constraints: tuple[DimensionConstraint, ...]

    def __post_init__(self):
        if type(self.target) is not MemberRef:
            raise ModelError("INVALID_TYPE", "constraint", "target", "Expected P1 MemberRef")
        object.__setattr__(self, "constraints", _sequence(self.constraints, DimensionConstraint, self.target.id, "constraints"))


@dataclass(frozen=True)
class ParentSpace:
    target: MemberRef
    arrangement: str | None
    gap: float | None
    padding: GridPadding | None
    constraints: tuple[DimensionConstraint, ...] | None
    child_constraints: tuple[ChildConstraint, ...] = ()

    def __post_init__(self):
        if type(self.target) is not MemberRef:
            raise ModelError("INVALID_TYPE", "parent", "target", "Expected P1 MemberRef")
        if self.arrangement not in (None, "horizontal", "vertical"):
            raise ModelError("UNSUPPORTED_ARRANGEMENT", self.target.id, "arrangement", "Provide an explicit horizontal or vertical summary composition")
        if self.gap is not None and (not finite(self.gap) or self.gap < 0):
            raise ModelError("INVALID_GAP", self.target.id, "gap", "Expected nonnegative finite gap or unknown")
        if self.padding is not None and type(self.padding) is not GridPadding:
            raise ModelError("INVALID_TYPE", self.target.id, "padding", "Expected explicit P2 GridPadding or unknown")
        if self.constraints is not None:
            object.__setattr__(self, "constraints", _sequence(self.constraints, DimensionConstraint, self.target.id, "constraints"))
        object.__setattr__(self, "child_constraints", _sequence(self.child_constraints, ChildConstraint, self.target.id, "child_constraints"))
        if len({x.target for x in self.child_constraints}) != len(self.child_constraints):
            raise ModelError("DUPLICATE_REFERENCE", self.target.id, "child_constraints", "A direct child's explicit constraints occur once")


@dataclass(frozen=True)
class CompositionEdge:
    parent: MemberRef
    child: MemberRef

    def __post_init__(self):
        if type(self.parent) is not MemberRef or type(self.child) is not MemberRef:
            raise ModelError("INVALID_TYPE", "composition", "edge", "Expected typed P1 references")


@dataclass(frozen=True)
class DirectConstraintTransfer:
    parent: MemberRef
    child: MemberRef
    constraints: tuple[DimensionConstraint, ...]


@dataclass(frozen=True)
class SelectedCandidate:
    child: MemberRef
    candidate: CandidateOption | None


@dataclass(frozen=True)
class CombinationAttempt:
    index: int
    selections: tuple[SelectedCandidate, ...]
    preference: tuple[int | None, ...]
    width: float | None
    height: float | None
    feasible: bool
    evaluated: bool
    diagnostics: tuple[CombinationDiagnostic, ...]
    changed_child_id: str | None
    reason: str
    complexity: tuple[int, ...]
    degraded_child_ids: tuple[str, ...]
    unit: str = "in"


@dataclass(frozen=True)
class CombinationResult:
    status: CombinationStatus
    best_feasible: CombinationAttempt | None
    best_attempt: CombinationAttempt
    attempts: tuple[CombinationAttempt, ...]
    diagnostics: tuple[CombinationDiagnostic, ...]
    transfers: tuple[DirectConstraintTransfer, ...]
    budget: object
    selection_reason: str


def _cycle(edges, tracker):
    graph = {}
    for edge in edges:
        tracker.check()
        graph.setdefault(edge.parent, []).append(edge.child)
        graph.setdefault(edge.child, [])
    done = set()
    for start in graph:
        stack = [(start, 0)]
        active = {start: 0}
        trail = [start]
        if start in done:
            continue
        while stack:
            tracker.check()
            node, offset = stack[-1]
            if offset == len(graph[node]):
                done.add(node); active.pop(node, None); stack.pop(); trail.pop()
                continue
            child = graph[node][offset]
            stack[-1] = (node, offset + 1)
            if child in active:
                return tuple(x.id for x in trail[active[child]:] + [child])
            if child not in done:
                active[child] = len(trail); trail.append(child); stack.append((child, 0))
    return ()


def _complexity(selections, degraded):
    items = [x.candidate.complexity for x in selections if x.candidate is not None]
    return (max((x.depth for x in items), default=0), sum(x.groups for x in items),
            sum(x.combination_nodes for x in items), len(degraded), sum(x.exceptions for x in items))


def _attempt(index, children, options, indices, changed, reason, diagnostics=(), *, width=None, height=None, evaluated=False):
    selected = tuple(SelectedCandidate(child.target, choices[position] if choices else None)
                     for child, choices, position in zip(children, options, indices))
    preference = tuple(x.candidate.preference if x.candidate is not None else None for x in selected)
    degraded = tuple(child.target.id for child, choices, position in zip(children, options, indices)
                     if choices and choices[position].preference != choices[0].preference)
    feasible = evaluated and not any(note.blocking or note.unknown for note in diagnostics)
    return CombinationAttempt(index, selected, preference, width, height, feasible, evaluated,
                              tuple(diagnostics), changed, reason, _complexity(selected, degraded), degraded)


def _checks(constraints, width, height, child_ids, candidate_ids):
    result = []
    for constraint in constraints:
        value = width if constraint.property is GeometryProperty.WIDTH else height
        if value is None:
            result.append(CombinationDiagnostic("GEOMETRY_UNKNOWN", "Cannot verify an explicit hard constraint without its dimension", child_ids,
                                                constraint.property, candidate_ids, constraint.id, True))
        elif not constraint.accepts(value):
            result.append(CombinationDiagnostic("HARD_CONSTRAINT_FAILED", f"Required {constraint.property.value} {value} violates explicit bound", child_ids,
                                                constraint.property, candidate_ids, constraint.id))
    return result



def _parent_checks(children, options, indices, parent, width, height, tracker):
    """Attribute an envelope failure to actual or explicitly changeable contributors."""
    notes = []
    for constraint in parent.constraints:
        tracker.check()
        value = width if constraint.property is GeometryProperty.WIDTH else height
        if constraint.accepts(value):
            continue
        field = constraint.property.value
        values = [getattr(choices[position], field) for choices, position in zip(options, indices)]
        padding = (parent.padding.left + parent.padding.right if field == "width"
                   else parent.padding.top + parent.padding.bottom)
        summed = ((parent.arrangement == "horizontal" and field == "width")
                  or (parent.arrangement == "vertical" and field == "height"))
        fixed = padding + ((len(children) - 1) * parent.gap if summed else 0)
        upper = constraint.exact if constraint.exact is not None and value > constraint.exact else constraint.maximum
        is_upper_failure = upper is not None and value > upper
        if is_upper_failure:
            # Fixed parent space cannot be repaired by shrinking child summaries.
            indexes = (() if fixed >= upper else tuple(range(len(children))) if summed
                       else tuple(i for i, actual in enumerate(values) if actual > upper - fixed))
            reason = "Parent upper bound failed; only actual contributing children are eligible for local alternatives"
        else:
            # No automatic growth/allocation: only supplied later alternatives
            # that can raise this aggregate establish an adjustment opportunity.
            indexes = []
            for i, (choices, position) in enumerate(zip(options, indices)):
                tracker.check()
                current_level = values[i] if summed else max(values)
                if any(getattr(candidate, field) is not None and getattr(candidate, field) > current_level
                       for candidate in choices[position + 1:]):
                    indexes.append(i)
            reason = "Parent lower bound failed; eligible children have explicit alternatives that can raise the envelope"
        affected = tuple(children[i].target.id for i in indexes)
        candidate_ids = tuple(options[i][indices[i]].id for i in indexes)
        if not affected:
            reason += "; no attributable child adjustment is available, so no blanket downgrade is inferred"
        notes.append(CombinationDiagnostic("HARD_CONSTRAINT_FAILED", reason, affected, constraint.property,
                                            candidate_ids, constraint.id))
    return notes


def _evaluate(children, options, indices, parent, tracker, index, changed, reason):
    notes = []
    child_bounds = {x.target: x.constraints for x in parent.child_constraints}
    for child, choices, position in zip(children, options, indices):
        try:
            tracker.consume_evaluation()
        except BudgetExceeded as error:
            notes.append(CombinationDiagnostic(error.code, error.reason, (child.target.id,), unknown=True))
            return _attempt(index, children, options, indices, changed, reason, notes), error
        candidate = choices[position]
        ids, cids = (child.target.id,), (candidate.id,)
        if any(option.preference is None for option in choices):
            notes.append(CombinationDiagnostic("PREFERENCE_UNKNOWN", "This child's explicit candidate preference is incomplete", ids, candidate_ids=cids, unknown=True))
        if candidate.local_feasible is not True:
            notes.append(CombinationDiagnostic("CHILD_UNKNOWN" if candidate.local_feasible is None else "CHILD_INFEASIBLE",
                                                "Child's local execution is unknown or failed", ids, candidate_ids=cids, unknown=candidate.local_feasible is None))
        notes.extend(candidate.diagnostics)
        if candidate.width is None or candidate.height is None:
            notes.append(CombinationDiagnostic("GEOMETRY_UNKNOWN", "Both required dimensions must be supplied", ids, candidate_ids=cids, unknown=True))
        if candidate.hard_constraints is None:
            notes.append(CombinationDiagnostic("CONSTRAINTS_UNKNOWN", "Declare local hard constraints or explicitly supply an empty tuple", ids, candidate_ids=cids, unknown=True))
        else:
            notes.extend(_checks(candidate.hard_constraints, candidate.width, candidate.height, ids, cids))
        notes.extend(_checks(child_bounds.get(child.target, ()), candidate.width, candidate.height, ids, cids))
    width = height = None
    if parent.arrangement is None or parent.gap is None or parent.padding is None or parent.constraints is None:
        notes.append(CombinationDiagnostic("PARENT_GEOMETRY_UNKNOWN", "Arrangement, gap, padding and hard-constraint declaration are required", unknown=True))
    elif all(choices[position].width is not None and choices[position].height is not None for choices, position in zip(options, indices)):
        widths = [choices[position].width for choices, position in zip(options, indices)]
        heights = [choices[position].height for choices, position in zip(options, indices)]
        if parent.arrangement == "horizontal":
            width, height = sum(widths) + (len(widths) - 1) * parent.gap, max(heights)
        else:
            width, height = max(widths), sum(heights) + (len(heights) - 1) * parent.gap
        width += parent.padding.left + parent.padding.right
        height += parent.padding.top + parent.padding.bottom
        if not finite(width) or not finite(height):
            width = height = None
            notes.append(CombinationDiagnostic("GEOMETRY_OVERFLOW", "Candidate envelope overflowed; no finite geometry may be claimed", unknown=True))
        else:
            try:
                notes.extend(_parent_checks(children, options, indices, parent, width, height, tracker))
            except BudgetExceeded as error:
                notes.append(CombinationDiagnostic(error.code, error.reason, unknown=True))
                return _attempt(index, children, options, indices, changed, reason, notes, width=width, height=height), error
    try:
        tracker.check()
    except BudgetExceeded as error:
        notes.append(CombinationDiagnostic(error.code, error.reason, unknown=True))
        return _attempt(index, children, options, indices, changed, reason, notes, width=width, height=height), error
    return _attempt(index, children, options, indices, changed, reason, notes, width=width, height=height, evaluated=True), None


def _dominates(a, b):
    return all(x <= y for x, y in zip(a, b)) and any(x < y for x, y in zip(a, b))



def _alternative_order(choices):
    """Keep P1 first; same-preference alternatives use explicit adaptation stages.

    The input tuple is unchanged. Different numeric preferences never move past
    one another, and structural simplicity still determines feasible ties.
    """
    if len(choices) < 3:
        return choices
    stages = {kind: index for index, kind in enumerate(Adaptation)}
    ordered = [choices[0]]
    start = 1
    while start < len(choices):
        end = start + 1
        while end < len(choices) and choices[end].preference == choices[start].preference:
            end += 1
        ordered.extend(sorted(choices[start:end], key=lambda candidate: stages[candidate.adaptation]))
        start = end
    return tuple(ordered)


def combine_candidates(children, parent, *, tracker, composition_edges=()):
    """Try explicit local alternatives, preserving a bounded deterministic prefix.

    No global weighting between different children is invented. Component-wise
    preference dominance wins; equal/incomparable feasible preference vectors
    use structural complexity, then discovery order. Only failed children are
    downgraded; same-preference alternatives can be compared for simplicity.
    Parent space is a scalar envelope, never an X/Y placement or final border.
    """
    children = _sequence(children, ChildOptions, "combination", "children")
    composition_edges = _sequence(composition_edges, CompositionEdge, "combination", "composition_edges")
    if type(parent) is not ParentSpace or not isinstance(tracker, BudgetTracker):
        raise ModelError("INVALID_TYPE", "combination", "parent/tracker", "Supply ParentSpace and a shared BudgetTracker")
    if len({child.target for child in children}) != len(children):
        raise ModelError("DUPLICATE_REFERENCE", parent.target.id, "children", "Direct children occur once")
    original = tuple(child.candidates for child in children)
    zero = (0,) * len(children)
    best_attempt = _attempt(0, children, original, zero, None, "All first-choice child candidates; not evaluated")
    best = None
    frontier = []
    attempts, notes, transfers = [], [], []
    limited = False
    try:
        tracker.check()
        path = _cycle((*tuple(CompositionEdge(parent.target, child.target) for child in children), *composition_edges), tracker)
        if path:
            notes.append(CombinationDiagnostic("COMPOSITION_CYCLE", " -> ".join(path), path))
        targets = {child.target for child in children}
        for constraint in parent.child_constraints:
            tracker.check()
            if constraint.target not in targets:
                notes.append(CombinationDiagnostic("CONSTRAINT_SCOPE", "Parent constraints can target direct children only", (constraint.target.id,)))
            else:
                transfers.append(DirectConstraintTransfer(parent.target, constraint.target, constraint.constraints))
        if not children or any(not child.candidates for child in children):
            notes.append(CombinationDiagnostic("NO_CHILD_CANDIDATES", "Every direct child must provide at least one candidate", tuple(child.target.id for child in children if not child.candidates), unknown=True))
        if notes:
            best_attempt = _attempt(0, children, original, zero, None, "Input combination is not evaluable", notes)
            return CombinationResult(CombinationStatus.NO_FEASIBLE_CANDIDATE, None, best_attempt, (), tuple(notes), tuple(transfers), tracker.snapshot(), "Input structure or candidate data prevents evaluation")
        options = tuple(choices[:tracker.budget.max_candidates_per_child] for choices in original)
        for child, choices, kept in zip(children, original, options):
            if len(kept) < len(choices):
                limited = True
                notes.append(CombinationDiagnostic("CHILD_CANDIDATE_LIMIT", "Only the configured candidate prefix may be evaluated", (child.target.id,), candidate_ids=tuple(x.id for x in choices[len(kept):])))
        if any(not choices for choices in options):
            tracker.exhaust("CHILD_CANDIDATE_LIMIT", "Candidate budget leaves no child candidate to evaluate")
        options = tuple(_alternative_order(choices) for choices in options)
        queue = deque([(zero, None, "All first-choice child candidates", False)])
        queued = {zero}
        while queue:
            tracker.check()
            indices, changed, reason, downgrade = queue.popleft()
            preference = tuple(choices[pos].preference for choices, pos in zip(options, indices))
            if None not in preference and any(_dominates(item.preference, preference) for item in frontier):
                continue  # No descendant can improve an already feasible preference vector.
            if downgrade:
                tracker.consume_downgrade()
            tracker.consume_combination()
            attempt, interrupted = _evaluate(children, options, indices, parent, tracker, len(attempts) + 1, changed, reason)
            attempts.append(attempt)
            if (best_attempt.index == 0 or (sum(d.blocking and not d.unknown for d in attempt.diagnostics), sum(d.blocking or d.unknown for d in attempt.diagnostics))
                    < (sum(d.blocking and not d.unknown for d in best_attempt.diagnostics), sum(d.blocking or d.unknown for d in best_attempt.diagnostics))):
                best_attempt = attempt
            if interrupted is not None:
                raise interrupted
            if attempt.feasible:
                if not any(_dominates(item.preference, attempt.preference) for item in frontier):
                    frontier = [item for item in frontier if not _dominates(attempt.preference, item.preference)]
                    frontier.append(attempt)
                    best = min(frontier, key=lambda item: (item.complexity, item.index))
                eligible = set(child.target.id for child in children)
            else:
                eligible = {key for diagnostic in attempt.diagnostics if diagnostic.blocking or diagnostic.unknown for key in diagnostic.child_ids}
            for i, (child, choices, position) in enumerate(zip(children, options, indices)):
                tracker.check()
                if child.target.id not in eligible or position + 1 >= len(choices):
                    continue
                current, following = choices[position], choices[position + 1]
                if attempt.feasible and following.preference != current.preference:
                    continue
                proposal = (*indices[:i], position + 1, *indices[i + 1:])
                if proposal in queued:
                    continue
                queued.add(proposal)
                is_downgrade = following.preference != current.preference
                queue.append((proposal, child.target.id,
                              "Conflicting child only: try next explicit alternative" if not attempt.feasible else "Same preference: compare structural simplicity",
                              is_downgrade))
    except BudgetExceeded as error:
        limited = True
        notes.append(CombinationDiagnostic(error.code, error.reason, unknown=True))
        if not attempts:
            best_attempt = _attempt(0, children, original, zero, None, "Budget ended before candidate evaluation", notes)
    if best is not None:
        best_attempt = best
    status = (CombinationStatus.BUDGET_EXHAUSTED if limited else
              (CombinationStatus.DEGRADED_FEASIBLE if best.degraded_child_ids else CombinationStatus.FEASIBLE) if best is not None
              else CombinationStatus.NO_FEASIBLE_CANDIDATE)
    selection_reason = ("Hard constraints satisfied; component-wise Agent preference precedes structural complexity; discovery order breaks an exact tie"
                        if best is not None else "No verified feasible result; retain the attempt with the fewest failed checks, then fewest total diagnostics")
    return CombinationResult(status, best, best_attempt, tuple(attempts), tuple(notes), tuple(transfers), tracker.snapshot(), selection_reason)
