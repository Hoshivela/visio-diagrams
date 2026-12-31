"""P1 internal records and structural validation; no layout or constraint solver.

Collection order is caller-owned. References do not imply coordinate parenting.
Nothing in this module reinterprets the public ``layout.groups`` field.
"""
from dataclasses import dataclass, replace
from enum import Enum
import math

from .coordinates import CoordinateFrame, FrameHierarchy, LocalPoint, LocalRect


class ModelError(ValueError):
    def __init__(self, code, object_id, path, message):
        self.code, self.object_id, self.path = code, object_id, path
        self.message = message
        super().__init__(f"{code}: {object_id!r} at {path}: {message}")


def fail(code, owner, path, message):
    raise ModelError(code, owner, path, message)


def identifier(value, owner, path):
    if not isinstance(value, str) or not value or value.strip() != value:
        fail("INVALID_ID", owner, path, "Expected a nonempty identifier without surrounding whitespace")


def typed(value, expected, owner, path):
    if type(value) is not expected:
        fail("INVALID_TYPE", owner, path, f"Expected {expected.__name__}")


def sequence(obj, name, expected):
    value = getattr(obj, name)
    if not isinstance(value, (tuple, list)):
        fail("INVALID_TYPE", obj.id, name, "Expected an ordered list or tuple")
    result = tuple(value)
    for index, item in enumerate(result):
        typed(item, expected, obj.id, f"{name}[{index}]")
    object.__setattr__(obj, name, result)


def priority(value, owner):
    if type(value) is not int or value < 0:
        fail("INVALID_PRIORITY", owner, "priority", "Expected a nonnegative integer; no ranking is performed")


def finite(value):
    if type(value) not in (float, int):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


class SourceKind(Enum):
    AGENT = "agent_explicit"
    ALGORITHM = "algorithm_derived"
    USER = "user_modified"
    PARENT = "parent_composed"


class ConstraintKind(Enum):
    HARD = "hard"
    PREFERENCE = "preference"
    OBJECTIVE = "objective"


class State(Enum):
    PENDING = "pending"
    COMPLETE = "complete"
    FAILED = "failed"


class RefKind(Enum):
    ELEMENT = "element"
    BLOCK = "block"
    GROUP = "group"


class GeometryProperty(Enum):
    WIDTH = "width"
    HEIGHT = "height"
    X = "x"
    Y = "y"
    INTERNAL_ORDER = "internal_order"
    OFFSET = "offset"
    BOUNDS = "bounds"


@dataclass(frozen=True)
class Source:
    kind: SourceKind
    detail: str = ""

    def __post_init__(self):
        typed(self.kind, SourceKind, "source", "kind")
        typed(self.detail, str, "source", "detail")


@dataclass(frozen=True)
class Constraint:
    kind: ConstraintKind
    description: str
    source: Source

    def __post_init__(self):
        typed(self.kind, ConstraintKind, "constraint", "kind")
        typed(self.description, str, "constraint", "description")
        typed(self.source, Source, "constraint", "source")


@dataclass(frozen=True)
class MemberRef:
    kind: RefKind
    id: str

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        typed(self.kind, RefKind, self.id, "kind")


@dataclass(frozen=True)
class PropertyAccess:
    target: MemberRef
    reads: frozenset[GeometryProperty] = frozenset()
    writes: frozenset[GeometryProperty] = frozenset()
    protects: frozenset[GeometryProperty] = frozenset()

    def __post_init__(self):
        typed(self.target, MemberRef, "access", "target")
        for name in ("reads", "writes", "protects"):
            values = getattr(self, name)
            if not isinstance(values, (set, frozenset, list, tuple)):
                fail("INVALID_TYPE", self.target.id, name, "Expected a collection of geometry properties")
            for item in values:
                typed(item, GeometryProperty, self.target.id, name)
            object.__setattr__(self, name, frozenset(values))
        if self.writes & self.protects:
            fail("ACCESS_CONFLICT", self.target.id, "writes/protects", "A goal cannot write its own protected property")


@dataclass(frozen=True)
class GoalDependency:
    goal_id: str

    def __post_init__(self):
        identifier(self.goal_id, self.goal_id, "goal_id")


@dataclass(frozen=True)
class BasicElement:
    """Content and geometry observations, including unfinished layouts.

    Unknown measurements/positions remain None. Current dimensions may be below
    observed minima: P1 records that state and does not solve or certify it.
    ``frame_id=None`` means coordinate-frame ownership is not yet specified.
    Position and rect remain local; they do not implicitly become global.
    Global conversion requires an explicitly assigned, defined coordinate frame.
    """
    id: str
    content: str
    source: Source
    position: LocalPoint | None = None
    width: float | None = None
    height: float | None = None
    min_width: float | None = None
    min_height: float | None = None
    block_id: str | None = None
    frame_id: str | None = None
    visual_role: str | None = None
    visual_level: str | None = None
    constraints: tuple[Constraint, ...] = ()

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        typed(self.content, str, self.id, "content")
        typed(self.source, Source, self.id, "source")
        if self.position is not None:
            typed(self.position, LocalPoint, self.id, "position")
        for name in ("width", "height"):
            value = getattr(self, name)
            if value is not None and (not finite(value) or value <= 0):
                fail("INVALID_SIZE", self.id, name, "Expected a finite positive current size or None")
        for name in ("min_width", "min_height"):
            value = getattr(self, name)
            if value is not None and (not finite(value) or value < 0):
                fail("INVALID_MINIMUM", self.id, name, "Expected a finite nonnegative minimum or None (unmeasured)")
        for name in ("block_id", "frame_id"):
            if getattr(self, name) is not None:
                identifier(getattr(self, name), self.id, name)
        for name in ("visual_role", "visual_level"):
            if getattr(self, name) is not None:
                typed(getattr(self, name), str, self.id, name)
        sequence(self, "constraints", Constraint)

    @property
    def rect(self):
        if self.position is None or self.width is None or self.height is None:
            return None
        return LocalRect(self.position.x, self.position.y, self.width, self.height)


@dataclass(frozen=True)
class Block:
    id: str
    title: str
    members: tuple[MemberRef, ...]
    source: Source
    parent_id: str | None = None

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        typed(self.title, str, self.id, "title")
        typed(self.source, Source, self.id, "source")
        sequence(self, "members", MemberRef)
        if self.parent_id is not None:
            identifier(self.parent_id, self.id, "parent_id")
        if any(ref.kind is RefKind.GROUP for ref in self.members):
            fail("BLOCK_MEMBER_KIND", self.id, "members", "Logical Block membership cannot contain a computational Group")


@dataclass(frozen=True)
class Goal:
    """Opaque internal goal name plus access contract, not an executable API.

    State/outcome are caller observations; COMPLETE does not grant acceptance.
    """
    id: str
    kind: str
    targets: tuple[MemberRef, ...]
    access: tuple[PropertyAccess, ...]
    source: Source
    constraint_kind: ConstraintKind = ConstraintKind.OBJECTIVE
    dependencies: tuple[GoalDependency, ...] = ()
    state: State = State.PENDING
    priority: int = 0
    outcome: str | None = None

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        identifier(self.kind, self.id, "kind")
        typed(self.source, Source, self.id, "source")
        typed(self.constraint_kind, ConstraintKind, self.id, "constraint_kind")
        typed(self.state, State, self.id, "state")
        priority(self.priority, self.id)
        for name, expected in (("targets", MemberRef), ("access", PropertyAccess), ("dependencies", GoalDependency)):
            sequence(self, name, expected)
        if not self.targets:
            fail("EMPTY_GOAL", self.id, "targets", "A goal requires explicit target members")
        if self.outcome is not None:
            typed(self.outcome, str, self.id, "outcome")


@dataclass(frozen=True)
class Group:
    id: str
    members: tuple[MemberRef, ...]
    source: Source
    goal_id: str | None = None
    frame_id: str | None = None

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        typed(self.source, Source, self.id, "source")
        sequence(self, "members", MemberRef)
        if not self.members:
            fail("EMPTY_GROUP", self.id, "members", "A group requires members")
        for name in ("goal_id", "frame_id"):
            if getattr(self, name) is not None:
                identifier(getattr(self, name), self.id, name)
        if self.goal_id is None and any(ref.kind is not RefKind.GROUP for ref in self.members):
            fail("GOAL_REQUIRED", self.id, "goal_id", "A basic Group has one Goal; a goal-less composite contains only Groups")


@dataclass(frozen=True)
class CandidatePlacement:
    target: MemberRef
    rect: LocalRect
    frame_id: str | None = None

    def __post_init__(self):
        typed(self.target, MemberRef, "placement", "target")
        typed(self.rect, LocalRect, self.target.id, "rect")
        if self.frame_id is not None:
            identifier(self.frame_id, self.target.id, "frame_id")


@dataclass(frozen=True)
class CandidateLayout:
    id: str
    source: Source
    placements: tuple[CandidatePlacement, ...] = ()
    priority: int = 0
    state: State = State.PENDING
    outcome: str | None = None

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        typed(self.source, Source, self.id, "source")
        typed(self.state, State, self.id, "state")
        sequence(self, "placements", CandidatePlacement)
        priority(self.priority, self.id)
        if self.outcome is not None:
            typed(self.outcome, str, self.id, "outcome")


def unique(items, owner, path):
    seen = set()
    for index, item in enumerate(items):
        if item in seen:
            fail("DUPLICATE_REFERENCE", owner, f"{path}[{index}]", f"Repeated reference {item!r}")
        seen.add(item)


def acyclic(edges, path):
    """Iterative traversal validates structure without a recursive evaluator."""
    done = set()
    for root in edges:
        if root in done:
            continue
        active = set()
        stack = [(root, False)]
        while stack:
            node, leaving = stack.pop()
            if leaving:
                active.remove(node)
                done.add(node)
            elif node in active:
                fail("REFERENCE_CYCLE", node, path, "Cyclic reference; no cyclic computation semantics are defined")
            elif node not in done:
                active.add(node)
                stack.append((node, True))
                stack.extend((child, False) for child in reversed(edges[node]))


@dataclass(frozen=True)
class LayoutModel:
    elements: tuple[BasicElement, ...] = ()
    blocks: tuple[Block, ...] = ()
    groups: tuple[Group, ...] = ()
    goals: tuple[Goal, ...] = ()
    frames: tuple[CoordinateFrame, ...] = ()
    candidates: tuple[CandidateLayout, ...] = ()
    id: str = "layout"

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        kinds = (("elements", BasicElement), ("blocks", Block), ("groups", Group),
                 ("goals", Goal), ("frames", CoordinateFrame), ("candidates", CandidateLayout))
        for name, expected in kinds:
            sequence(self, name, expected)
        # Frame IDs belong to an independent coordinate namespace.
        FrameHierarchy(self.frames)
        frame_ids = {f.id for f in self.frames}
        ids = set()
        for name, _ in kinds:
            if name == "frames":
                continue
            for item in getattr(self, name):
                if item.id in ids:
                    fail("DUPLICATE_ID", item.id, name, "IDs must be unique across layout objects")
                ids.add(item.id)
        tables = {RefKind.ELEMENT: {x.id: x for x in self.elements},
                  RefKind.BLOCK: {x.id: x for x in self.blocks},
                  RefKind.GROUP: {x.id: x for x in self.groups}}
        goals = {g.id: g for g in self.goals}

        def refs(values, owner, path):
            unique(values, owner, path)
            for index, ref in enumerate(values):
                if ref.id not in tables[ref.kind]:
                    fail("DANGLING_REFERENCE", owner, f"{path}[{index}]", f"Unknown {ref.kind.value} {ref.id!r}")

        def frame(value, owner, path):
            if value is not None and value not in frame_ids:
                fail("DANGLING_FRAME", owner, path, f"Unknown coordinate frame {value!r}")

        owners = {}
        for block in self.blocks:
            refs(block.members, block.id, "members")
            for ref in block.members:
                if ref in owners:
                    fail("MULTIPLE_BLOCK_OWNERS", ref.id, "members", f"Member occurs in {owners[ref]!r} and {block.id!r}")
                owners[ref] = block.id
        owned = [(e, RefKind.ELEMENT, "block_id") for e in self.elements]
        owned.extend((b, RefKind.BLOCK, "parent_id") for b in self.blocks)
        for item, kind, field_name in owned:
            parent = getattr(item, field_name)
            if parent is not None and parent not in tables[RefKind.BLOCK]:
                fail("DANGLING_BLOCK", item.id, field_name, f"Unknown Block {parent!r}")
            if owners.get(MemberRef(kind, item.id)) != parent:
                fail("MEMBERSHIP_MISMATCH", item.id, field_name, "Owner reference and explicit Block members must agree")
        acyclic({b.id: tuple(r.id for r in b.members if r.kind is RefKind.BLOCK) for b in self.blocks}, "blocks.members")
        for element in self.elements:
            frame(element.frame_id, element.id, "frame_id")
        bound = set()
        for group in self.groups:
            refs(group.members, group.id, "members")
            frame(group.frame_id, group.id, "frame_id")
            if group.goal_id is not None:
                if group.goal_id not in goals:
                    fail("DANGLING_GOAL", group.id, "goal_id", f"Unknown Goal {group.goal_id!r}")
                if group.goal_id in bound:
                    fail("SHARED_GOAL_BINDING", group.id, "goal_id", "Each basic Group owns its own Goal record")
                bound.add(group.goal_id)
                if not set(goals[group.goal_id].targets) <= set(group.members):
                    fail("GOAL_SCOPE", group.id, "goal_id", "Goal targets must be explicit Group members")
        acyclic({g.id: tuple(r.id for r in g.members if r.kind is RefKind.GROUP) for g in self.groups}, "groups.members")
        for goal in self.goals:
            refs(goal.targets, goal.id, "targets")
            if goal.id not in bound:
                fail("UNBOUND_GOAL", goal.id, "groups", "A Goal record belongs to one basic Group")
            unique([a.target for a in goal.access], goal.id, "access")
            for index, access in enumerate(goal.access):
                if access.target not in goal.targets:
                    fail("ACCESS_SCOPE", goal.id, f"access[{index}]", f"Target {access.target.id!r} is outside this Goal")
            unique(goal.dependencies, goal.id, "dependencies")
            for index, dependency in enumerate(goal.dependencies):
                if dependency.goal_id not in goals:
                    fail("DANGLING_DEPENDENCY", goal.id, f"dependencies[{index}]", f"Unknown Goal {dependency.goal_id!r}")
        acyclic({g.id: tuple(d.goal_id for d in g.dependencies) for g in self.goals}, "goals.dependencies")
        for candidate in self.candidates:
            refs(tuple(p.target for p in candidate.placements), candidate.id, "placements")
            for index, placement in enumerate(candidate.placements):
                frame(placement.frame_id, candidate.id, f"placements[{index}].frame_id")

    def update_geometry(self, element_id, rect):
        """Return a new model; this operation cannot write membership or frames."""
        typed(rect, LocalRect, element_id, "rect")
        if not any(e.id == element_id for e in self.elements):
            fail("UNKNOWN_ELEMENT", element_id, "elements", "Cannot update a missing element")
        return replace(self, elements=tuple(
            replace(e, position=LocalPoint(rect.x, rect.y), width=rect.w, height=rect.h)
            if e.id == element_id else e for e in self.elements))

    def with_computation(self, groups, goals):
        """Replace computational declarations without rewriting logical structure."""
        return replace(self, groups=groups, goals=goals)
