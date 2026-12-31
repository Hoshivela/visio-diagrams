"""Read-only P2 size proposals over the unchanged P1 logical model.

A proposal is not a geometry update, a selected candidate or a Goal executor.
Overlapping proposals are diagnosed, never silently resolved or written.
"""
from collections.abc import Mapping
from dataclasses import dataclass, replace
import json

from .grids import GridCandidate, generate_grid_candidates
from .model import (GeometryProperty, Goal, Group, LayoutModel, MemberRef,
                    ModelError, PropertyAccess, RefKind, Source, SourceKind,
                    finite, identifier)


DIMENSIONS = (GeometryProperty.WIDTH, GeometryProperty.HEIGHT)
SOURCE = Source(SourceKind.ALGORITHM, "P2 size-unification suggestion; no geometry writes")


@dataclass(frozen=True)
class SizeMinimum:
    """Measured content minimum including element padding; physical inches."""
    width: float
    height: float
    unit: str = "in"

    def __post_init__(self):
        for name in ("width", "height"):
            value = getattr(self, name)
            if not finite(value) or value <= 0:
                raise ModelError("INVALID_MINIMUM", "size", name, "Expected a finite positive measured dimension")
        if self.unit != "in":
            raise ModelError("UNIT_MISMATCH", "size", "unit", "P2 size minima must be explicitly in inches")


@dataclass(frozen=True)
class SizeDiagnostic:
    code: str
    object_ids: tuple[str, ...]
    reason: str

    def __post_init__(self):
        object.__setattr__(self, "object_ids", tuple(self.object_ids))


@dataclass(frozen=True)
class SizeRelation:
    id: str
    targets: tuple[MemberRef, ...]
    property: GeometryProperty
    target_size: float | None
    reason: str
    unit: str = "in"
    deferred: bool = False

    def __post_init__(self):
        identifier(self.id, self.id, "id")
        if not isinstance(self.targets, (tuple, list)):
            raise ModelError("INVALID_TYPE", self.id, "targets", "Expected ordered P1 MemberRef objects")
        object.__setattr__(self, "targets", tuple(self.targets))
        if len(self.targets) < 2 or any(type(x) is not MemberRef for x in self.targets) or len(set(self.targets)) != len(self.targets):
            raise ModelError("INVALID_SIZE_TARGETS", self.id, "targets", "Equality requires at least two distinct P1 references")
        if self.property not in DIMENSIONS:
            raise ModelError("INVALID_SIZE_PROPERTY", self.id, "property", "Only width and height equality are P2 size relations")
        if self.target_size is not None and (not finite(self.target_size) or self.target_size <= 0):
            raise ModelError("INVALID_SIZE", self.id, "target_size", "Expected a positive size or an unresolved derived target")
        if self.unit != "in":
            raise ModelError("UNIT_MISMATCH", self.id, "unit", "P2 size relations use inches")
        if not isinstance(self.reason, str) or not self.reason:
            raise ModelError("MISSING_REASON", self.id, "reason", "Record why this relation is proposed")
        if type(self.deferred) is not bool:
            raise ModelError("INVALID_TYPE", self.id, "deferred", "Expected bool")


@dataclass(frozen=True)
class BlockGridOptions:
    block_id: str
    member_order: tuple[MemberRef, ...]
    grids: tuple[GridCandidate, ...]


@dataclass(frozen=True)
class SizePlan:
    relations: tuple[SizeRelation, ...] = ()
    groups: tuple[Group, ...] = ()
    goals: tuple[Goal, ...] = ()
    diagnostics: tuple[SizeDiagnostic, ...] = ()
    block_grids: tuple[BlockGridOptions, ...] = ()


def _inputs(model, minima):
    if type(model) is not LayoutModel or not isinstance(minima, Mapping):
        raise ModelError("INVALID_TYPE", "size", "model/minima", "Supply a P1 LayoutModel and a mapping of measured minima")
    elements = {element.id: element for element in model.elements}
    for key, value in minima.items():
        if key not in elements:
            raise ModelError("UNKNOWN_ELEMENT", str(key), "minima", "Measurement does not belong to this model")
        if type(value) is not SizeMinimum:
            raise ModelError("INVALID_TYPE", key, "minima", "Expected SizeMinimum with an explicit physical unit")
    return elements


def size_relation(model, minima, *, relation_id, element_ids, property, reason):
    """Form one independently requested width or height equality suggestion."""
    elements = _inputs(model, minima)
    if not isinstance(element_ids, (tuple, list)):
        raise ModelError("INVALID_TYPE", relation_id, "element_ids", "Supply explicit ordered element IDs")
    if property not in DIMENSIONS:
        raise ModelError("INVALID_SIZE_PROPERTY", relation_id, "property", "Only width and height equality are supported")
    for key in element_ids:
        if key not in elements:
            raise ModelError("UNKNOWN_ELEMENT", str(key), "element_ids", "Element is not in this P1 model")
        if key not in minima:
            raise ModelError("UNMEASURED_ELEMENT", key, "minima", "Cannot infer an unmeasured content minimum")
    return SizeRelation(relation_id, tuple(MemberRef(RefKind.ELEMENT, key) for key in element_ids),
                        property, max((getattr(minima[key], property.value) for key in element_ids), default=None), reason)


def build_size_plan(model, relations, *, diagnostics=(), block_grids=()):
    """Detect overlaps and retain suggestions as read-only P1 Group/Goal records.

    Relations never declare writes. Same-property overlaps, even with equal
    numeric targets, stay deferred for later coordination. Different properties
    are independent. No ordering, priority choice or conflict solving occurs.
    """
    if type(model) is not LayoutModel or not isinstance(relations, (tuple, list)):
        raise ModelError("INVALID_TYPE", "size", "model/relations", "Expected LayoutModel and an ordered relation sequence")
    by_ref = {MemberRef(RefKind.ELEMENT, x.id) for x in model.elements}
    by_ref.update(MemberRef(RefKind.BLOCK, x.id) for x in model.blocks)
    occupied_ids = {x.id for items in (model.elements, model.blocks, model.groups, model.goals, model.candidates) for x in items}
    notes = list(diagnostics)
    claims = {}
    deferred = set()
    for index, relation in enumerate(relations):
        if type(relation) is not SizeRelation:
            raise ModelError("INVALID_TYPE", "size", "relations", "Expected SizeRelation")
        for generated_id in (relation.id, relation.id + ":goal"):
            if generated_id in occupied_ids:
                raise ModelError("DUPLICATE_ID", generated_id, "relations", "Proposal IDs must not collide with model or other proposals")
            occupied_ids.add(generated_id)
        for target in relation.targets:
            if target not in by_ref:
                raise ModelError("DANGLING_REFERENCE", relation.id, "targets", "Size target is not an element or Block in this model")
            claim = (target, relation.property)
            claims.setdefault(claim, []).append(index)
        if relation.deferred:
            deferred.add(index)
    for (target, property), indexes in claims.items():
        if len(indexes) > 1:
            deferred.update(indexes)
            notes.append(SizeDiagnostic("SIZE_RELATION_OVERLAP", (target.id, *(relations[i].id for i in indexes)),
                                        f"Multiple {property.value} suggestions require later coordination; none is applied"))
        blockers = tuple(goal.id for goal in model.goals for access in goal.access
                         if access.target == target and property in access.writes | access.protects)
        if blockers:
            deferred.update(indexes)
            notes.append(SizeDiagnostic("EXISTING_PROPERTY_CLAIM", (target.id, *blockers),
                                        f"Existing write/protect declarations for {property.value} require later coordination"))
    result = tuple(replace(relation, deferred=True) if index in deferred else relation
                   for index, relation in enumerate(relations))
    goals = tuple(Goal(relation.id + ":goal", "size_equality_candidate", relation.targets,
                       tuple(PropertyAccess(target, reads=frozenset((relation.property,))) for target in relation.targets),
                       SOURCE) for relation in result)
    groups = tuple(Group(relation.id, relation.targets, SOURCE, goal.id) for relation, goal in zip(result, goals))
    return SizePlan(result, groups, goals, tuple(notes), tuple(block_grids))


def local_size_candidates(model, minima):
    """Group direct members by exact known role+level inside each Block only."""
    elements = _inputs(model, minima)
    relations, notes = [], []
    for element in model.elements:
        if element.block_id is None:
            notes.append(SizeDiagnostic("BLOCK_SCOPE_UNKNOWN", (element.id,), "No Block owner; no global size group is inferred"))
    for block_index, block in enumerate(model.blocks):
        buckets = {}
        for ref in block.members:
            if ref.kind is not RefKind.ELEMENT:
                continue
            element = elements[ref.id]
            if not element.visual_role or not element.visual_level:
                notes.append(SizeDiagnostic("VISUAL_ROLE_UNKNOWN", (element.id,), "Visual role/level is unknown; preserve it without inferred business classification"))
                continue
            buckets.setdefault((element.visual_role, element.visual_level), []).append(element.id)
        for bucket_index, ids in enumerate(buckets.values()):
            if len(ids) < 2:
                continue
            missing = tuple(key for key in ids if key not in minima)
            if missing:
                notes.append(SizeDiagnostic("UNMEASURED_ELEMENT", missing, "The complete size group needs measured content minima"))
                continue
            for property in DIMENSIONS:
                relations.append(size_relation(model, minima, relation_id=f"p2:local:{block_index}:{bucket_index}:{property.value}",
                                               element_ids=ids, property=property,
                                               reason=f"Same known visual role/level among direct members of Block {block.id}"))
    return build_size_plan(model, relations, diagnostics=notes)


def sibling_size_candidates(model, minima, block_ids, *, namespace=None):
    """Count only explicitly selected sibling Blocks with direct leaf members.

    Equal counts yield element width+height suggestions. Unequal counts yield
    element height and Block height relations only. A Block height remains a
    derived target (None) until explicit arrangement/gap/padding are available.
    All grids remain alternatives, and every member order remains input-owned.
    Namespaces identify separate proposal sets; the default encodes selected
    Block IDs without sorting. A caller can name repeated alternative sets.
    """
    _inputs(model, minima)
    if not isinstance(block_ids, (tuple, list)) or any(not isinstance(key, str) for key in block_ids):
        raise ModelError("INVALID_TYPE", "size", "block_ids", "Supply explicit ordered Block IDs")
    if len(set(block_ids)) != len(block_ids):
        raise ModelError("DUPLICATE_REFERENCE", "size", "block_ids", "Repeated sibling Block")
    blocks = {block.id: block for block in model.blocks}
    for key in block_ids:
        if key not in blocks:
            raise ModelError("UNKNOWN_BLOCK", key, "block_ids", "Block is not in this P1 model")
    selected = tuple(blocks[key] for key in block_ids)
    if namespace is None:
        namespace = "p2:siblings:" + json.dumps(list(block_ids), ensure_ascii=True, separators=(",", ":"))
    identifier(namespace, "size", "namespace")
    notes = []
    if len(selected) < 2:
        notes.append(SizeDiagnostic("INSUFFICIENT_SIBLINGS", tuple(block_ids), "At least two Blocks are needed for a sibling relation"))
    elif len({block.parent_id for block in selected}) != 1:
        notes.append(SizeDiagnostic("NOT_SIBLING_BLOCKS", tuple(block_ids), "Selected Blocks do not have the same direct parent"))
    for block in selected:
        kinds = {ref.kind for ref in block.members}
        if not kinds:
            notes.append(SizeDiagnostic("EMPTY_BLOCK_DEFERRED", (block.id,), "No direct elements; no counting or grid policy is inferred"))
        elif kinds != {RefKind.ELEMENT}:
            code = "MIXED_NESTING_DEFERRED" if RefKind.ELEMENT in kinds else "NESTED_BLOCK_COUNT_DEFERRED"
            notes.append(SizeDiagnostic(code, (block.id,), "Only direct basic-element collections have an approved sibling count rule"))
    if notes:
        return build_size_plan(model, (), diagnostics=notes)
    options = tuple(BlockGridOptions(block.id, block.members, generate_grid_candidates(len(block.members))) for block in selected)
    ids = [ref.id for block in selected for ref in block.members]
    missing = tuple(key for key in ids if key not in minima)
    if missing:
        return build_size_plan(model, (), diagnostics=(SizeDiagnostic("UNMEASURED_ELEMENT", missing, "Cannot unify incomplete measured minima"),), block_grids=options)
    equal = len({len(block.members) for block in selected}) == 1
    relations = []
    for property in DIMENSIONS if equal else (GeometryProperty.HEIGHT,):
        relations.append(size_relation(model, minima, relation_id=f"{namespace}:elements:{property.value}", element_ids=ids,
                                       property=property, reason="Equal-count sibling direct elements" if equal else "Unequal-count sibling internal elements must share height"))
    if not equal:
        relations.append(SizeRelation(f"{namespace}:blocks:height", tuple(MemberRef(RefKind.BLOCK, block.id) for block in selected),
                                      GeometryProperty.HEIGHT, None, "Unequal-count sibling Block heights must be equal; derive the target from later grid/gap/padding choices"))
    return build_size_plan(model, relations, block_grids=options)
