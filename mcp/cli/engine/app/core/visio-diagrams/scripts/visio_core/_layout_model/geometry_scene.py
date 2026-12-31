"""Private P4 transaction: explicit plans to immutable, traceable geometry.

No writer, routing, persistent cache, public entry point or original model writes.
All numbers consumed here are explicitly physical inches.
"""
from dataclasses import dataclass, replace
from enum import Enum

from .budget import BudgetExceeded
from .coordinates import (CoordinateError, CoordinateFrame, FrameHierarchy,
                          GlobalRect, LocalRect, Offset)
from .model import (CandidatePlacement, ConstraintKind, GeometryProperty as P,
                    MemberRef, RefKind, ModelError)
from .goal_execution import GeometryOverlay
from .combinations import Adaptation, ChildOptions
from .layout_plan import materialize_layout
from .block_geometry import prepare_block, compute_block_geometry, natural_bounds
from .scene_goal_execution import LayoutGoalBinding, execute_scene_goals


@dataclass(frozen=True)
class SceneDiagnostic:
    code: str
    object_id: str
    message: str
    status: str = "FAIL"
    blocking: bool = True


class PositionPolicy(Enum):
    HARD_FIXED = "HARD_FIXED"
    PRESERVE_IF_FEASIBLE = "PRESERVE_IF_FEASIBLE"
    MOVABLE_WITHIN_SCOPE = "MOVABLE_WITHIN_SCOPE"
    FREE = "FREE"


@dataclass(frozen=True)
class LayoutRequest:
    target: MemberRef
    candidates: tuple
    plans: tuple
    constraints: tuple = ()
    child_constraints: tuple = ()
    style: object = None
    candidate_overlays: tuple = ()
    goal_ids: tuple = ()

    def __post_init__(self):
        for field in ("candidates", "plans", "constraints", "child_constraints", "candidate_overlays", "goal_ids"):
            object.__setattr__(self, field, tuple(getattr(self, field)))
        ChildOptions(self.target, self.candidates)


@dataclass(frozen=True)
class RootPlacement:
    target: MemberRef
    offset: Offset


@dataclass(frozen=True)
class GeometryAttempt:
    target: MemberRef
    candidate_id: str
    plan: object
    layout: object
    block_geometry: object
    diagnostics: tuple
    feasible: bool
    child_candidates: tuple


@dataclass(frozen=True)
class SceneObject:
    target: MemberRef
    local_rect: LocalRect | None
    frame_id: str | None
    global_rect: GlobalRect | None
    ancestor_offsets: tuple
    source: object
    candidate_id: str | None
    size: tuple | None


@dataclass(frozen=True)
class GeometryScene:
    source_model: object
    model_revision: str
    requests: tuple
    root_placements: tuple
    dimension_overlay: GeometryOverlay
    objects: tuple
    frames: tuple
    selected_candidates: tuple
    layouts: tuple
    block_geometries: tuple
    attempts: tuple
    goal_result: object
    diagnostics: tuple
    natural_canvas: object
    budget: object
    stop_reason: str | None
    status: str
    complete: bool
    canvas_padding: object = None
    fixed_page: GlobalRect | None = None
    stages: tuple = (("dimensions", "COMPUTED"), ("block_borders", "GEOMETRY_ONLY"),
                     ("routing", "NOT_IMPLEMENTED"), ("labels", "NOT_IMPLEMENTED"),
                     ("writer", "NOT_IMPLEMENTED"), ("quality_gate", "NOT_EXECUTED"))

    def object(self, target):
        return next((x for x in self.objects if x.target == target), None)


def validate_scene_frames(scene, *, expected_revision=None):
    """Validate the snapshot's own frame graph before accepting it for reuse.

    The P6 object table preserves shared references, including the frames in
    SceneObject.ancestor_offsets. An equal ID from a discarded candidate is
    insufficient: every hop must belong to this immutable graph. No change to
    the snapshot format and no global registration or process-local cache.
    """
    issues = []

    def issue(code, owner, path, chain):
        issues.append(SceneDiagnostic(code, owner,
            f"{scene.model_revision} {owner}.{path}: " + " -> ".join(map(str, chain))))

    if expected_revision is not None and expected_revision != scene.model_revision:
        issue("STALE_SCENE_REVISION", scene.source_model.id, "model_revision",
              [expected_revision, scene.model_revision])
    try:
        forest = FrameHierarchy(scene.frames)
    except CoordinateError as exc:
        issue(exc.code, exc.object_id, exc.path, [str(exc)])
        return tuple(issues)
    frames = {f.id: f for f in forest.frames}
    owners = {}
    expected = {}
    candidates = dict(scene.selected_candidates)
    for layout in scene.layouts:
        plan = layout.plan
        if plan.frame_id in owners:
            issue("DUPLICATE_FRAME", plan.target.id, "plan.frame_id",
                  [plan.frame_id, owners[plan.frame_id].id])
        owners[plan.frame_id] = plan.target
        expected[plan.target] = plan.frame_id
        if candidates.get(plan.target) != plan.candidate_id:
            issue("STALE_FRAME_CANDIDATE", plan.target.id, "plan.candidate_id",
                  [plan.frame_id, plan.candidate_id, candidates.get(plan.target)])
        for row in layout.placements:
            if row.frame_id != plan.frame_id:
                issue("FRAME_OWNER_MISMATCH", row.target.id, "placement.frame_id",
                      [row.frame_id, plan.frame_id])
            if row.target.kind is RefKind.ELEMENT:
                expected[row.target] = plan.frame_id
    for layout in scene.layouts:
        for row in layout.placements:
            if row.target.kind is RefKind.ELEMENT:
                continue
            child_id = expected.get(row.target)
            if child_id not in frames or frames[child_id].parent_id != layout.plan.frame_id:
                issue("FRAME_OWNER_MISMATCH", row.target.id, "frame.parent_id",
                      [child_id, getattr(frames.get(child_id), "parent_id", None), layout.plan.frame_id])
    for obj in scene.objects:
        if obj.frame_id is None and not scene.complete:
            continue
        if obj.frame_id not in frames:
            issue("UNKNOWN_FRAME", obj.target.id, "frame_id", [obj.frame_id])
            continue
        if obj.target in expected and expected[obj.target] != obj.frame_id:
            issue("FRAME_OWNER_MISMATCH", obj.target.id, "frame_id", [obj.frame_id, expected[obj.target]])
            continue
        if obj.target not in expected and obj.target.kind is RefKind.GROUP and not obj.ancestor_offsets:
            # P6 can create reference-only groups with an identity frame.
            if frames[obj.frame_id] == CoordinateFrame("p4:reference:" + obj.target.id, Offset(0, 0)):
                continue
        chain = []
        current = obj.frame_id
        while current is not None:
            chain.append(frames[current])
            current = frames[current].parent_id
        if len(chain) != len(obj.ancestor_offsets) or any(a is not b for a, b in zip(chain, obj.ancestor_offsets)):
            issue("CROSS_SCENE_FRAME", obj.target.id, "ancestor_offsets", [f.id for f in chain])
        elif obj.local_rect is None or forest.rect_to_global(obj.frame_id, obj.local_rect) != obj.global_rect:
            issue("FRAME_TRANSFORM_MISMATCH", obj.target.id, "global_rect", [f.id for f in chain])
    return tuple(issues)


@dataclass(frozen=True)
class GeometryRevision:
    """The attempted scene is inspectable even if it cannot replace the last good one."""
    previous: GeometryScene
    candidate: GeometryScene

    @property
    def selected(self):
        return self.candidate if self.candidate.complete else self.previous


def revise_geometry_scene(previous, model, requests, roots, overlay, **options):
    """Attempt one immutable P4 transaction without mutating either P6 pointer."""
    if not previous.complete:
        raise ModelError("INCOMPLETE_INCREMENTAL_BASE", previous.model_revision,
                         "previous", "Only complete scenes can serve as a rollback point")
    candidate = build_geometry_scene(model, requests, roots, overlay, previous_scene=previous, **options)
    return GeometryRevision(previous, candidate)


def allocation_evidence(scene, previous=None, position_policy=()):
    """Explain actual direct allocations, including rejected attempts. Inches only."""
    from dataclasses import asdict

    owners = {m: r for r in scene.requests if r.plans for m in r.plans[0].members}
    table = {r.target:r for r in scene.requests}
    current = {l.plan.target:l for l in scene.layouts}
    prior = {l.plan.target:l for l in previous.layouts} if previous else {}
    policy = dict(position_policy)
    result = []
    for a in scene.attempts:
        layout = a.layout
        if layout is None or layout.bounds is None:
            continue
        parent = owners.get(a.target)
        parent_ref = parent.target if parent else None
        old = prior.get(parent_ref)
        new = current.get(parent_ref)
        allocated = next((p.rect for p in new.placements if p.target==a.target),None) if new else None
        old_space = next((p.rect for p in old.placements if p.target==a.target),None) if old else None
        request = table[a.target]
        own = next(p for p in request.plans if p.candidate_id == a.candidate_id)
        constraints = list(request.constraints) + list(layout.candidate.hard_constraints or ())
        if parent:
            constraints.extend(c for transfer in parent.child_constraints if transfer.target==a.target
                               for c in transfer.constraints)
        spacing = layout.spacing
        decoration = a.block_geometry.decoration if a.block_geometry else None
        # Composite sizes describe each direct child, never its descendants.
        natural, minimum = {}, {}
        for axis, dim, first, last in (("x","w","left","right"),("y","h","bottom","top")):
            items = [s for s in spacing if s.axis==axis]
            fixed = getattr(layout.bounds,dim) - sum(s.value for s in items)
            natural[dim] = fixed + sum(s.original for s in items)
            minimum[dim] = fixed
            for item in items:
                floor = item.minimum
                if item.name in (first,last) and decoration and decoration.complete:
                    floor = max(floor, decoration.spacing)
                minimum[dim] += floor if item.adjustable else item.value
            for side in (first,last):
                natural[dim] += max(0.,getattr(own.padding,side)-getattr(layout.plan.padding,side))
        result.append(dict(owner=a.target.id,parent=parent_ref.id if parent_ref else None,
            candidate=a.candidate_id,frame=a.plan.frame_id,revision=scene.model_revision,
            natural=natural,minimum=minimum,target=dict(w=layout.target_width,h=layout.target_height),
            required=asdict(layout.bounds),available_before=asdict(old_space) if old_space else None,
            allocated=asdict(allocated) if allocated and a.feasible else None,
            sizes=[dict(id=ref.id,kind=ref.kind.value,w=size[0],h=size[1]) for ref,size in layout.input_sizes],
            whitespace=[asdict(s) for s in spacing],fixed_anchors=[(r.id,asdict(pt)) for r,pt in layout.plan.anchors],
            constraints=[dict(id=c.id,axis=c.property.value,minimum=c.minimum,maximum=c.maximum,exact=c.exact)
                         for c in constraints],position_policy=policy.get(a.target,PositionPolicy.PRESERVE_IF_FEASIBLE).value,
            feasible=a.feasible,diagnostics=[dict(code=d.code,message=d.message) for d in a.diagnostics]))
    return tuple(result)


def resolve_placements(placements, frames, sources=(), candidates=()):
    """Retain local results if a raw frame forest cannot resolve globally."""
    notes, result = [], []
    sources, candidates = dict(sources), dict(candidates)
    try:
        hierarchy = FrameHierarchy(tuple(frames))
    except CoordinateError as exc:
        hierarchy = None
        notes.append(SceneDiagnostic(exc.code, exc.object_id, str(exc)))
    by_id = {f.id: f for f in frames}
    for row in placements:
        glob, chain = None, []
        if hierarchy is not None:
            try:
                glob = hierarchy.rect_to_global(row.frame_id, row.rect)
                current = row.frame_id
                while current is not None:
                    frame = by_id[current]
                    chain.append(frame)
                    current = frame.parent_id
            except (CoordinateError, KeyError) as exc:
                notes.append(SceneDiagnostic(getattr(exc, "code", "UNKNOWN_FRAME"), row.target.id, str(exc)))
        result.append(SceneObject(row.target, row.rect, row.frame_id, glob, tuple(chain),
                                  sources.get(row.target), candidates.get(row.target), (row.rect.w, row.rect.h)))
    return tuple(result), tuple(notes)


def _union(rects):
    if not rects:
        return None
    left, bottom = min(r.x for r in rects), min(r.y for r in rects)
    return LocalRect(left, bottom, max(r.x+r.w for r in rects)-left,
                     max(r.y+r.h for r in rects)-bottom)


def _overlap(a, b):
    return (a.x < b.x+b.w-1e-10 and b.x < a.x+a.w-1e-10
            and a.y < b.y+b.h-1e-10 and b.y < a.y+a.h-1e-10)


def _reserve_padding(plan, previous, decoration, declared_padding):
    """Consume only externally authorized margins, never a measured title.

    Spacing is in physical inches. A gap increase is a direct edit, not an
    invitation to rescale any other row. The original plan remains in requests.
    """
    if previous is None or not plan.adjustable or plan.arrangement not in ("horizontal", "vertical"):
        return plan
    old = next((x for x in previous.layouts if x.plan.target == plan.target), None)
    if old is None or old.plan.members != plan.members or old.plan.arrangement != plan.arrangement:
        return plan
    horizontal = plan.arrangement == "horizontal"
    axis = "gap_x" if horizontal else "gap_y"
    before, after = getattr(old.plan, axis), getattr(plan, axis)
    if before is None or after is None or after < before:
        return plan
    required = (after - before) * (len(plan.members) - 1)
    padding = plan.padding
    requested = next((p for request in previous.requests if request.target == plan.target
                      for p in request.plans if p.candidate_id == plan.candidate_id),None)
    if (requested and requested.padding == declared_padding and old.plan.candidate_id==plan.candidate_id
            and requested.adjustable == plan.adjustable and requested.limits == plan.limits
            and old.plan.fixed_top_height == plan.fixed_top_height):
        padding = old.plan.padding
    minimum = decoration.spacing if decoration and decoration.complete else 0
    for name in (("right", "left") if horizontal else ("top", "bottom")):
        if name not in plan.adjustable:
            continue
        title = plan.fixed_top_height if name == "top" else 0
        floor = max([minimum] + [s.minimum for s in plan.limits if s.name == name]) + title
        old_value = getattr(padding, name)
        new_value = min(old_value, max(floor, old_value - required))
        padding = replace(padding, **{name:new_value})
        required = max(0., required - (old_value - new_value))
    return replace(plan, padding=padding)


def _stable(layout, previous, rebalance, *, policies=None, children=None):
    """Keep released space. Only actual overlap allows a local repair."""
    if previous is None or rebalance or not layout.complete:
        return layout, ()
    old = next((x for x in previous.layouts if x.plan.target == layout.plan.target), None)
    if old is None or old.plan.members != layout.plan.members or old.plan.arrangement != layout.plan.arrangement:
        return layout, ()
    # Explicit changes to direction, spacing or anchoring are new layout intent.
    intent = ("direction_x", "direction_y", "gap_x", "gap_y", "padding", "align_x", "align_y", "anchors", "fixed_top_height", "adjustable", "limits", "u", "grid", "slots")
    if any(getattr(old.plan, k) != getattr(layout.plan, k) for k in intent):
        return layout, ()
    prior = {p.target: p for p in old.placements}
    anchors = dict(layout.plan.anchors)
    rows = []
    for p in layout.placements:
        before = prior[p.target].rect
        x, y = before.x, before.y
        if children and p.target in children and previous.object(p.target) is not None:
            child = children[p.target]
            old_child = previous.object(p.target).local_rect
            # Expanding toward negative X/Y changes the child's bounds, not
            # its frame origin. Translate only the direct allocation.
            x += child.bounds.x - old_child.x
            y += child.bounds.y - old_child.y
            if policies.get(p.target) is PositionPolicy.FREE and p.target not in anchors:
                # Fit into pre-existing slack first. If insufficient space
                # remains, grow in the requested physical reading direction.
                pad = layout.plan.padding
                for coord, dim, start, end, negative in (
                        ("x", "w", pad.left, pad.right, child.plan.direction_x == "left"),
                        ("y", "h", pad.bottom, pad.top, child.plan.direction_y == "down")):
                    delta = getattr(p.rect, dim) - getattr(before, dim)
                    if delta <= 1e-10:
                        continue
                    low = getattr(old.bounds, coord) + start
                    high = getattr(old.bounds, coord) + getattr(old.bounds, dim) - end - getattr(p.rect, dim)
                    v = getattr(before, coord) - (delta if negative else 0)
                    if high >= low:
                        v = max(low, min(v, high))
                    if coord == "x":
                        x = v
                    else:
                        y = v
        rows.append(replace(p, rect=LocalRect(x, y, p.rect.w, p.rect.h)))
    clashes = [(a.target.id, b.target.id) for i, a in enumerate(rows) for b in rows[i+1:] if _overlap(a.rect,b.rect)]
    repairs=[]
    if clashes:
        # Packing a changed axis may affect its following neighbours, but no
        # earlier member is moved merely to consume newly available space.
        axis = layout.plan.arrangement
        if axis not in ("horizontal", "vertical"):
            return replace(layout, complete=False), (SceneDiagnostic("STABILITY_CONFLICT", layout.plan.target.id, repr(clashes)),)
        anchor_targets = set(anchors)
        for i in range(1,len(rows)):
            a,b = rows[i-1].rect, rows[i].rect
            if not _overlap(a, b):
                continue
            gap_name = "gap_x" if axis == "horizontal" else "gap_y"
            gap = next((s.value for s in layout.spacing if s.name == gap_name), 0)
            if policies is not None and gap_name in layout.plan.adjustable:
                # Consume adjustable gap before propagating a real clash.
                gap = max([s.minimum for s in layout.spacing if s.name == gap_name] or [0.])
            if axis == "horizontal":
                x = max(b.x,a.x+a.w+gap) if layout.plan.direction_x == "right" else min(b.x,a.x-b.w-gap)
                new = LocalRect(x,b.y,b.w,b.h)
            else:
                y = max(b.y,a.y+a.h+gap) if layout.plan.direction_y == "up" else min(b.y,a.y-b.h-gap)
                new = LocalRect(b.x,y,b.w,b.h)
            if rows[i].target in anchor_targets and new != b:
                return replace(layout,complete=False), (SceneDiagnostic("FIXED_ANCHOR_CONFLICT", rows[i].target.id, "Local conflict repair would move a fixed anchor"),)
            if policies is not None and policies.get(rows[i].target) not in (
                    PositionPolicy.MOVABLE_WITHIN_SCOPE, PositionPolicy.FREE):
                direction = "x" if axis == "horizontal" else "y"
                overlap = min(a.x+a.w-b.x,b.x+b.w-a.x) if direction=="x" else min(a.y+a.h-b.y,b.y+b.h-a.y)
                return replace(layout,complete=False), (SceneDiagnostic("UNAUTHORIZED_NEIGHBOUR_MOVE",layout.plan.target.id,
                    f"placements.{rows[i].target.id}.{direction}: {rows[i-1].target.id} -> {rows[i].target.id}, "
                    f"overlap={overlap:.12g} in, position is protected"),)
            repairs.append(f"{rows[i-1].target.id} -> {rows[i].target.id} "
                           f"dx={new.x-b.x:.12g} dy={new.y-b.y:.12g} in")
            rows[i] = replace(rows[i],rect=new)
    # Keep all old slack and reserve both margins including the full title
    # before sending actual child extents to the next direct coordinate owner.
    content = _union([p.rect for p in rows])
    pad = layout.plan.padding
    needed = LocalRect(content.x-pad.left, content.y-pad.bottom,
                       content.w+pad.left+pad.right, content.h+pad.bottom+pad.top)
    bounds = _union([old.bounds, needed])
    if layout.target_width is not None or layout.target_height is not None:
        bounds = replace(bounds, w=max(bounds.w,layout.target_width or 0.),
                         h=max(bounds.h,layout.target_height or 0.))
    if all(abs(getattr(bounds,k)-getattr(old.bounds,k))<1e-10 for k in "xywh"):
        bounds = old.bounds
    note = SceneDiagnostic("LOCAL_CONFLICT_REPAIR" if clashes else "PRESERVED_RELEASED_SPACE",
                           layout.plan.target.id, ", ".join(repairs) or "Prior positions retained except direct allocations", "PASS", False)
    # Spacing records describe the final geometry, including released space.
    axis_cells={"x":{},"y":{}}
    slotmap={s.element_id:(s.row,s.column) for s in layout.plan.slots}
    for i,p in enumerate(rows):
        if layout.plan.arrangement=="grid": row,col=slotmap[p.target.id]
        else: row,col=(0,i) if layout.plan.arrangement=="horizontal" else (i,0)
        axis_cells["x"].setdefault(col,[]).append(p.rect)
        axis_cells["y"].setdefault(row,[]).append(p.rect)
    actual={}
    for axis,cells in axis_cells.items():
        coord,dim=("x","w") if axis=="x" else ("y","h")
        spans=sorted((min(getattr(r,coord) for r in rs),max(getattr(r,coord)+getattr(r,dim) for r in rs)) for rs in cells.values())
        first,last=("left","right") if axis=="x" else ("bottom","top")
        actual[(first,None)]=spans[0][0]-getattr(bounds,coord)
        actual[(last,None)]=getattr(bounds,coord)+getattr(bounds,dim)-spans[-1][1]-(layout.plan.fixed_top_height if axis=="y" else 0)
        for i in range(len(spans)-1): actual[("gap_"+axis,i)]=spans[i+1][0]-spans[i][1]
    spacing=tuple(replace(s,value=actual.get((s.name,s.index),s.value)) for s in layout.spacing)
    errors=[]
    for s in spacing:
        if s.value<s.minimum-1e-10 or (s.maximum is not None and s.value>s.maximum+1e-10):
            bound = s.minimum if s.value < s.minimum else s.maximum
            errors.append(SceneDiagnostic("PRESERVED_SPACE_LIMIT",layout.plan.target.id,
                f"spacing.{s.axis}.{s.name}[{s.index}]: actual={s.value:.12g} in, "
                f"limit={bound:.12g} in, difference={abs(s.value-bound):.12g} in"))
    return replace(layout,placements=tuple(rows),bounds=bounds,spacing=spacing,complete=not errors,kx=None,ky=None), (note,*errors)


def build_geometry_scene(model, requests, roots, overlay, *, tracker, model_revision,
                         measurement_session=None, model_unit=None, combination=None,
                         previous_scene=None, rebalance=False, operations=(),
                         completed_goal_ids=(), canvas_padding=None, fixed_page=None,
                         block_styles=(), position_policy=(), previous_revision=None):
    """Materialize a finite set of P3 candidates without changing their models.

    previous_scene is an explicit input snapshot for this one transaction, not a
    persistent cache/version store. Root offsets are always caller-owned.
    """
    requests, roots = tuple(requests), tuple(roots)
    policies = dict(position_policy)
    if any(type(r) is not MemberRef or type(v) is not PositionPolicy for r,v in policies.items()):
        raise ModelError("INVALID_POSITION_POLICY", model.id, "position_policy", "Expected MemberRef and PositionPolicy")
    if previous_scene is not None:
        invalid = validate_scene_frames(previous_scene, expected_revision=previous_revision)
        if previous_scene.source_model.id != model.id or not previous_scene.complete:
            invalid += (SceneDiagnostic("INVALID_PREVIOUS_SCENE", model.id,
                f"previous_scene.source_model.id: {previous_scene.source_model.id} -> {model.id}, "
                f"complete={previous_scene.complete}"),)
        if invalid:
            return replace(previous_scene, complete=False, status="PARTIAL", diagnostics=invalid,
                           attempts=(), budget=tracker.snapshot())
    notes, attempts, chosen, solved, blocks, decorations = [], [], {}, {}, {}, {}
    table = {r.target:r for r in requests}
    elements = {MemberRef(RefKind.ELEMENT,e.id):e for e in model.elements}
    logical = {MemberRef(RefKind.BLOCK,b.id):b for b in model.blocks}
    groups = {MemberRef(RefKind.GROUP,g.id):g for g in model.groups}
    # Logical ownership and coordinate ownership are independent. Measure the
    # decoration of unowned Blocks before the coordinate plans are evaluated.
    supplied_styles=dict(block_styles)
    for ref,block in logical.items():
        if ref not in table and ref in supplied_styles and measurement_session is not None:
            decorations[ref]=prepare_block(block,supplied_styles[ref],measurement_session)
    sources = {ref:obj.source for ref,obj in {**elements,**logical,**groups}.items()}
    for ref in policies:
        if ref not in sources:
            raise ModelError("UNKNOWN_POSITION_OWNER", ref.id, "position_policy", "Unknown protected object")
    dimensions = {}
    for ref,e in elements.items():
        w,h = overlay.value(ref,P.WIDTH),overlay.value(ref,P.HEIGHT)
        if (w is None or h is None) and model_unit != "in":
            notes.append(SceneDiagnostic("MODEL_SIZE_UNIT_UNKNOWN",e.id,"P1 dimensions require explicit model_unit='in'","UNKNOWN"))
        else:
            w,h = (e.width if w is None else w),(e.height if h is None else h)
            if w is not None and h is not None:
                dimensions[ref]=(w,h)
        if any(c.kind is ConstraintKind.HARD for c in e.constraints):
            notes.append(SceneDiagnostic("OPAQUE_HARD_CONSTRAINT",e.id,"A descriptive hard constraint has no executable geometry mapping","UNKNOWN"))
        if model_unit == "in" and ref in dimensions and ((e.min_width or 0)>dimensions[ref][0] or (e.min_height or 0)>dimensions[ref][1]):
            notes.append(SceneDiagnostic("BELOW_ELEMENT_MINIMUM",e.id,"Dimension result violates a declared P1 minimum"))
    owners, order, incoming = {}, [], {r.target:list(r.constraints) for r in requests}
    valid = True
    invalid_targets=set()
    def error(code,ref,message,status="FAIL"):
        nonlocal valid
        notes.append(SceneDiagnostic(code,ref.id,message,status)); valid=False
        invalid_targets.add(ref)
    if len(table)!=len(requests):
        error("DUPLICATE_LAYOUT_REQUEST",MemberRef(RefKind.GROUP,model.id),"One request per coordinate owner")
    for r in requests:
        if r.target not in logical and r.target not in groups:
            error("UNKNOWN_LAYOUT_TARGET",r.target,"Layout target must be an existing Block or Group")
            continue
        plans={p.candidate_id:p for p in r.plans}
        if len(plans)!=len(r.plans):
            error("DUPLICATE_PLAN",r.target,"One explicit plan per candidate")
        base = r.plans[0].members if r.plans else ()
        expected = logical[r.target].members if r.target in logical else groups[r.target].members
        for p in r.plans:
            if p.target!=r.target or set(p.members)!=set(expected) or set(p.members)!=set(base):
                error("MEMBERSHIP_MISMATCH",r.target,"Plans must cover exactly the original logical/computational members")
        for member in base:
            if member in owners and owners[member]!=r.target:
                error("COORDINATE_OWNER_CONFLICT",member,"Overlapping Groups cannot create multiple coordinate parents")
                invalid_targets.update((r.target,owners[member]))
            owners[member]=r.target
        for transfer in r.child_constraints:
            if transfer.target not in base or transfer.target not in table:
                error("NOT_DIRECT_CHILD",transfer.target,"Space targets transfer only to a directly laid-out child")
                invalid_targets.add(r.target)
            else:
                incoming[transfer.target].extend(transfer.constraints)
    rootmap={r.target:r for r in roots}
    if len(rootmap)!=len(roots):
        error("DUPLICATE_ROOT",roots[0].target,"Root target repeated")
    for root in roots:
        if root.target not in table or root.target in owners:
            error("INVALID_ROOT",root.target,"Root must be a defined layout with no coordinate parent")
    # Explicit DFS provides an order and diagnostic cycle, not Python recursion.
    done=set()
    for r in requests:
        trail=[]; active=set(); stack=[(r.target,False)]
        while stack:
            ref,closing=stack.pop()
            if closing:
                active.remove(ref); trail.pop(); done.add(ref); order.append(ref); continue
            if ref in done: continue
            if ref in active:
                error("LAYOUT_CYCLE",ref," -> ".join(x.id for x in trail+[ref]))
                invalid_targets.update(trail)
                break
            active.add(ref); trail.append(ref); stack.append((ref,True))
            req=table[ref]
            for child in reversed(req.plans[0].members if req.plans else ()):
                if child.kind is not RefKind.ELEMENT:
                    if child not in table:
                        error("MISSING_CHILD_PLAN",child,"A recursive child needs an explicit layout request")
                        invalid_targets.add(ref)
                    else: stack.append((child,False))
    selected={}
    if combination is not None:
        best=combination.best_feasible
        if best is None:
            notes.append(SceneDiagnostic("P3_COMBINATION_INCOMPLETE",model.id,"P3 provided no complete feasible selection","UNKNOWN"))
        else:
            selected={s.child:s.candidate.id for s in best.selections if s.candidate is not None}
    queues={}
    for r in requests:
        choices=list(r.candidates[:tracker.budget.max_candidates_per_child])
        preferred=selected.get(r.target)
        if preferred and not any(c.id==preferred for c in choices):
            error("SELECTED_CANDIDATE_UNAVAILABLE",r.target,"Selected P3 candidate is absent or outside supplied candidate budget")
        if preferred:
            index=next((i for i,c in enumerate(choices) if c.id==preferred),0)
            choices=choices[index:]
        # Input's first choice stays first. Alternatives of the same preference
        # follow the already approved P3 adaptation order.
        rank={Adaptation.ORIGINAL:0,Adaptation.SPACE:1,Adaptation.GRID:2,Adaptation.SIZE:3,Adaptation.SPECIAL:4}
        if choices:
            choices=[choices[0]]+sorted(choices[1:],key=lambda c:(c.preference if c.preference is not None else float('inf'),rank[c.adaptation]))
        queues[r.target]=choices
    stop=None
    def evaluate(ref,start=0):
        """Try only this child; siblings' selected layouts remain untouched."""
        req=table[ref]; best_failure=None
        if ref in logical and ref not in decorations:
            if req.style is None or measurement_session is None:
                notes.append(SceneDiagnostic("BLOCK_STYLE_OR_MEASUREMENT_MISSING",ref.id,"Explicit title alignment, font and measurement session are required","UNKNOWN"))
                return False
            decorations[ref]=prepare_block(logical[ref],req.style,measurement_session)
        choices=queues[ref]
        if not choices:
            tracker.exhaust("CANDIDATE_BUDGET_EXHAUSTED","No candidate is available inside max_candidates_per_child")
        for index in range(start,len(choices)):
            candidate=choices[index]
            if index>start:
                tracker.consume_downgrade()
            plan=next((p for p in req.plans if p.candidate_id==candidate.id),None)
            localnotes=[]
            if plan is None:
                localnotes.append(SceneDiagnostic("MISSING_LAYOUT_INTENT",ref.id,"Selected candidate has no explicit member/slot mapping","UNKNOWN"))
                attempts.append(GeometryAttempt(ref,candidate.id,None,None,None,tuple(localnotes),False,()))
                best_failure=attempts[-1]; continue
            if ref in decorations:
                d=decorations[ref]
                if not d.complete:
                    localnotes.extend(d.diagnostics)
                else:
                    plan=replace(plan,padding=d.effective_padding(plan.padding),fixed_top_height=d.title_height)
            if policies.get(ref) is PositionPolicy.FREE and not rebalance:
                declared_padding=next(p.padding for p in req.plans if p.candidate_id==candidate.id)
                plan=_reserve_padding(plan,previous_scene,decorations.get(ref),declared_padding)
            sizes=dict(dimensions)
            specific=dict(req.candidate_overlays).get(candidate.id)
            if specific is not None:
                # An explicit P3 size candidate is the only source of size changes.
                for member in plan.members:
                    if member.kind is RefKind.ELEMENT:
                        w,h=specific.value(member,P.WIDTH),specific.value(member,P.HEIGHT)
                        original=sizes.get(member,(None,None))
                        w,h=(original[0] if w is None else w),(original[1] if h is None else h)
                        if w is not None and h is not None:
                            sizes[member]=(w,h)
                            source=elements[member]
                            if model_unit == "in" and ((source.min_width or 0)>w or (source.min_height or 0)>h):
                                localnotes.append(SceneDiagnostic("BELOW_ELEMENT_MINIMUM",member.id,"Candidate-specific P3 overlay violates known P1 size minimum"))
                if any(value.target not in plan.members for value in specific.values):
                    localnotes.append(SceneDiagnostic("CANDIDATE_OVERLAY_SCOPE",ref.id,"Size candidate may only change this plan's direct basic elements"))
            for child in plan.members:
                if child in solved and solved[child].complete:
                    bounds=solved[child].bounds
                    sizes[child]=(bounds.w,bounds.h)
            constraints=tuple(incoming[ref])+(candidate.hard_constraints or ())
            targets={}
            for prop in (P.WIDTH,P.HEIGHT):
                exact={c.exact for c in constraints if c.property is prop and c.exact is not None}
                if len(exact)>1:
                    localnotes.append(SceneDiagnostic("CONFLICTING_SPACE_TARGETS",ref.id,"Exact targets disagree"))
                if exact: targets[prop]=next(iter(exact))
            tracker.consume_combination()
            layout=materialize_layout(candidate,plan,sizes,tracker=tracker,
                                      target_width=targets.get(P.WIDTH),target_height=targets.get(P.HEIGHT))
            # Minimum boundary is also a direct expansion request.
            if layout.complete:
                mins={prop:max([c.minimum or 0 for c in constraints if c.property is prop]+[0]) for prop in (P.WIDTH,P.HEIGHT)}
                if mins[P.WIDTH]>layout.bounds.w or mins[P.HEIGHT]>layout.bounds.h:
                    layout=materialize_layout(candidate,plan,sizes,tracker=tracker,
                        target_width=max(mins[P.WIDTH],layout.bounds.w),target_height=max(mins[P.HEIGHT],layout.bounds.h))
            layout,stable_notes=_stable(layout,previous_scene,rebalance,policies=policies,children=solved)
            localnotes.extend(layout.diagnostics); localnotes.extend(stable_notes)
            border=None
            if ref in decorations and layout.bounds is not None:
                border=compute_block_geometry(logical[ref],{p.target:p.rect for p in layout.placements},decorations[ref],allocated_bounds=layout.bounds)
                localnotes.extend(border.diagnostics)
                if border.boundary is not None:
                    layout=replace(layout,bounds=border.boundary)
            if candidate.hard_constraints is None or candidate.preference is None or candidate.local_feasible is None:
                localnotes.append(SceneDiagnostic("UNKNOWN_P3_CANDIDATE",ref.id,"P3 candidate feasibility, preference and hard constraints must be explicit","UNKNOWN"))
            if candidate.local_feasible is False:
                localnotes.append(SceneDiagnostic("P3_CANDIDATE_INFEASIBLE",ref.id,"P3 marked this candidate infeasible"))
            for d in candidate.diagnostics:
                if d.blocking or d.unknown:
                    localnotes.append(SceneDiagnostic(d.code,ref.id,d.reason,"UNKNOWN" if d.unknown else "FAIL"))
            if layout.bounds is not None:
                for c in constraints:
                    value=layout.bounds.w if c.property is P.WIDTH else layout.bounds.h
                    if not c.accepts(value):
                        bound=c.exact if c.exact is not None else (
                            c.maximum if c.maximum is not None and value>c.maximum else c.minimum)
                        owner=owners.get(ref)
                        sender=owner if owner and any(t.target==ref and c in t.constraints
                            for t in table[owner].child_constraints) else ref
                        localnotes.append(SceneDiagnostic("SPACE_CONSTRAINT_FAILED",ref.id,
                            f"{sender.id}.constraints.{c.id}.{c.property.value}: required={value:.12g} in, "
                            f"limit={bound:.12g} in, difference={abs(value-bound):.12g} in"))
            complete=layout.complete and (border is None or border.complete) and not any(d.blocking for d in localnotes)
            attempt=GeometryAttempt(ref,candidate.id,plan,layout,border,tuple(localnotes),complete,
                                    tuple((c,chosen[c][1].id) for c in plan.members if c in chosen))
            attempts.append(attempt)
            if complete:
                solved[ref]=layout; chosen[ref]=(index,candidate)
                if border is not None: blocks[ref]=border
                return True
            if best_failure is None or len(localnotes)<len(best_failure.diagnostics): best_failure=attempt
        if best_failure:
            if best_failure.layout is not None: solved[ref]=replace(best_failure.layout,complete=False)
            notes.extend(best_failure.diagnostics)
        return False
    if requests:
        try:
            blocked = {}
            for ref in order:
                tracker.check()
                if ref in invalid_targets:
                    blocked[ref] = (ref.id,)
                    continue
                members = table[ref].plans[0].members if table[ref].plans else ()
                failed = [m for m in members if m in blocked]
                if failed:
                    blocked[ref] = (ref.id, *blocked[failed[0]])
                    notes.extend(SceneDiagnostic("BLOCKED_BY_CHILD",ref.id,
                        "members: " + " -> ".join((ref.id, *blocked[m]))) for m in failed)
                    continue
                if evaluate(ref): continue
                blocked[ref] = (ref.id,)
                # A parent's verified maximum can attribute a conflict to only
                # participating children. No unrelated candidate is downgraded.
                req=table[ref]
                if not req.plans: continue
                plan=req.plans[0]
                maxes=[c for c in incoming[ref] if c.maximum is not None or c.exact is not None]
                for c in maxes:
                    bound=c.maximum if c.maximum is not None else c.exact
                    current=solved.get(ref)
                    if current is None or current.bounds is None: continue
                    value=current.bounds.w if c.property is P.WIDTH else current.bounds.h
                    if value<=bound: continue
                    pad=current.plan.padding
                    available=bound-(pad.left+pad.right if c.property is P.WIDTH else pad.top+pad.bottom)
                    summed=(plan.arrangement=="horizontal" and c.property is P.WIDTH) or (plan.arrangement=="vertical" and c.property is P.HEIGHT)
                    for child in plan.members:
                        if child not in chosen: continue
                        child_layout=solved[child]
                        childvalue=child_layout.bounds.w if c.property is P.WIDTH else child_layout.bounds.h
                        if not summed and childvalue<=available: continue
                        index=chosen[child][0]+1
                        if index>=len(queues[child]): continue
                        tracker.consume_downgrade()
                        old=solved[child],chosen[child],blocks.get(child)
                        old_notes=tuple(notes)
                        if evaluate(child,index) and evaluate(ref):
                            # Keep failed attempts, but resolved failures are not
                            # current blocking diagnostics.
                            notes[:]=[d for d in notes if d.object_id!=ref.id]
                            break
                        solved[child],chosen[child]=old[:2]
                        if old[2] is not None: blocks[child]=old[2]
                        notes[:]=old_notes
                    if ref in chosen and solved[ref].complete:
                        blocked.pop(ref,None)
                        break
        except BudgetExceeded as exc:
            stop=exc.code
            notes.append(SceneDiagnostic(exc.code,model.id,exc.reason,"UNKNOWN"))
    # Coordinate ownership is independent of Group references. A Block's local
    # boundary lives in its own frame; a parent only assigns that frame's offset.
    frames,placements=[],[]
    frame_ids={ref:layout.plan.frame_id for ref,layout in solved.items()}
    if len(set(frame_ids.values()))!=len(frame_ids):
        notes.append(SceneDiagnostic("DUPLICATE_FRAME",model.id,"Each layout owner needs a unique frame"))
    # Register parent frames before their children. Unattached partial
    # geometry remains in its attempt, with no fabricated root transform.
    allocated = {}
    for ref in reversed(order):
        layout = solved.get(ref)
        if layout is None or layout.bounds is None or not layout.complete:
            continue
        parent = owners.get(ref)
        if ref in rootmap:
            allocated[ref] = CoordinateFrame(frame_ids[ref],rootmap[ref].offset)
        elif parent in allocated:
            row = next((p for p in solved[parent].placements if p.target==ref),None)
            if row is not None:
                offset = Offset(row.rect.x-layout.bounds.x,row.rect.y-layout.bounds.y)
                old = previous_scene.object(ref) if previous_scene else None
                if old and old.ancestor_offsets and old.frame_id==frame_ids[ref]:
                    before = old.ancestor_offsets[0].offset
                    if abs(offset.dx-before.dx)<1e-12 and abs(offset.dy-before.dy)<1e-12:
                        offset = before
                allocated[ref] = CoordinateFrame(frame_ids[ref],offset,frame_ids[parent])
    detached = []
    for ref,layout in solved.items():
        if layout.bounds is None: continue
        if ref not in allocated:
            detached.append(CandidatePlacement(ref,layout.bounds,frame_ids[ref]))
            detached.extend(p for p in layout.placements if p.target.kind is RefKind.ELEMENT)
            continue
        frames.append(allocated[ref])
        placements.append(CandidatePlacement(ref,layout.bounds,frame_ids[ref]))
        placements.extend(p for p in layout.placements if p.target.kind is RefKind.ELEMENT)
    # Expose unowned computational Groups as a derived reference only; they do
    # not create a border, blank space or a second parent for any shared member.
    candidates=tuple((ref,c[1].id) for ref,c in chosen.items())
    objects,frame_notes=resolve_placements(placements,frames,tuple(sources.items()),candidates)
    notes.extend(frame_notes)
    def derive_borders(placements,frames):
        positioned={p.target:p for p in placements}
        pending=[(r,blk) for r,blk in logical.items() if r not in table]
        try:
            hierarchy=FrameHierarchy(tuple(frames))
        except CoordinateError:
            return placements,frames
        while pending:
            progressed=False
            for ref,blk in pending[:]:
                if ref not in decorations:
                    notes.append(SceneDiagnostic("BLOCK_STYLE_OR_MEASUREMENT_MISSING",ref.id,"A logical Block needs explicit style and measured title even when a Group owns its coordinates","UNKNOWN"))
                    pending.remove((ref,blk)); progressed=True; continue
                if any(m not in positioned for m in blk.members): continue
                try:
                    rects={m:hierarchy.rect_to_global(positioned[m].frame_id,positioned[m].rect) for m in blk.members}
                except CoordinateError: continue
                direct={m:LocalRect(r.x,r.y,r.w,r.h) for m,r in rects.items()}
                border=compute_block_geometry(blk,direct,decorations[ref])
                blocks[ref]=border; notes.extend(border.diagnostics)
                if border.boundary is not None:
                    frame_id="p4:border:"+ref.id
                    if not any(f.id==frame_id for f in frames): frames.append(CoordinateFrame(frame_id,Offset(0,0)))
                    positioned[ref]=CandidatePlacement(ref,border.boundary,frame_id)
                    hierarchy=FrameHierarchy(tuple(frames))
                pending.remove((ref,blk)); progressed=True
            if not progressed: break
        # Do not introduce a second coordinate owner for any member.
        return list(positioned.values()),frames
    placements,frames=derive_borders(placements,frames)
    objects,_=resolve_placements(placements,frames,tuple(sources.items()),candidates)
    global_objects={o.target:o for o in objects}
    pending=[(r,g) for r,g in groups.items() if r not in solved]
    while pending:
        progressed=False
        for ref,g in pending[:]:
            rects=[global_objects[m].global_rect for m in g.members if m in global_objects and global_objects[m].global_rect is not None]
            if len(rects)==len(g.members):
                b=_union(rects)
                frame_id="p4:reference:"+ref.id
                frames.append(CoordinateFrame(frame_id,Offset(0,0)))
                placements.append(CandidatePlacement(ref,b,frame_id))
                global_objects[ref]=SceneObject(ref,b,frame_id,GlobalRect(b.x,b.y,b.w,b.h),(),g.source,None,(b.w,b.h))
                pending.remove((ref,g)); progressed=True
        if not progressed: break
    goal_result=None
    if (model.goals or operations) and not detached:
        bindings=[]
        by_target={p.target:p for p in placements}
        by_goal={g.id:g for g in model.goals}
        for request in requests:
            layout=solved.get(request.target)
            if layout is None or not layout.complete:
                continue
            binding_rows=tuple(by_target[ref] for ref in (request.target,*layout.plan.members) if ref in by_target)
            for goal_id in request.goal_ids:
                goal=by_goal.get(goal_id)
                props={prop for access in goal.access for prop in access.writes} if goal else set()
                kind="expand_space" if props and props<={P.BOUNDS} else "recursive_layout"
                bindings.append(LayoutGoalBinding(goal_id,request.target,binding_rows,tuple(frames),kind))
        initial=tuple(CandidatePlacement(o.target,o.local_rect,o.frame_id) for o in previous_scene.objects if o.local_rect is not None) if previous_scene else ()
        goal_result=execute_scene_goals(model,tuple(placements),tuple(frames),tuple(operations),tracker=tracker,
                       completed_goal_ids=completed_goal_ids,owner_frames=tuple(frame_ids.items()),
                       layout_bindings=tuple(bindings),initial_placements=initial,
                       initial_frames=previous_scene.frames if previous_scene else model.frames)
        placements=list(goal_result.placements); frames=list(goal_result.frames)
        notes.extend(goal_result.diagnostics)
        placements,frames=derive_borders(placements,frames)
        # Reference-only Groups must reflect the final coordinates after Goals.
        by_target={p.target:p for p in placements}
        try:
            hierarchy=FrameHierarchy(tuple(frames))
            pending=[(r,g) for r,g in groups.items() if r not in solved]
            refreshed=set()
            while pending:
                progressed=False
                for ref,g in pending[:]:
                    if any(m not in by_target or (m in groups and m not in solved and m not in refreshed) for m in g.members):
                        continue
                    rects=[hierarchy.rect_to_global(by_target[m].frame_id,by_target[m].rect) for m in g.members]
                    bound=_union(rects)
                    if ref in by_target:
                        row=by_target[ref]
                        by_target[ref]=replace(row,rect=hierarchy.rect_to_local(row.frame_id,GlobalRect(bound.x,bound.y,bound.w,bound.h)))
                    pending.remove((ref,g)); refreshed.add(ref); progressed=True
                if not progressed: break
            placements=[by_target[p.target] for p in placements]
        except CoordinateError as exc:
            notes.append(SceneDiagnostic(exc.code,exc.object_id,str(exc)))
    objects,extra=resolve_placements(placements,frames,tuple(sources.items()),candidates)
    objects+=tuple(SceneObject(p.target,p.rect,None,None,(),sources.get(p.target),dict(candidates).get(p.target),
                               (p.rect.w,p.rect.h)) for p in detached)
    if previous_scene is not None:
        for obj in objects:
            if policies.get(obj.target) is PositionPolicy.HARD_FIXED:
                prior=previous_scene.object(obj.target)
                if prior is None or prior.global_rect!=obj.global_rect:
                    notes.append(SceneDiagnostic("HARD_FIXED_CONFLICT",obj.target.id,
                        "position_policy.HARD_FIXED: global_rect cannot change"))
    # Avoid repeated frame failures; every missing object is still represented.
    seen={(d.code,d.object_id,d.message) for d in notes}
    notes.extend(d for d in extra if (d.code,d.object_id,d.message) not in seen)
    existing={o.target for o in objects}
    objects+=tuple(SceneObject(ref,None,None,None,(),sources[ref],None,dimensions.get(ref))
                   for ref in sources if ref not in existing)
    visible=[o.global_rect for o in objects if o.target.kind is not RefKind.GROUP and o.global_rect is not None]
    canvas=natural_bounds(visible,padding=canvas_padding,fixed_page=fixed_page)
    blocked_scene = bool(detached) and any(d.blocking and d.status=="FAIL" for d in notes)
    if not blocked_scene:
        notes.extend(canvas.diagnostics)
    missing=[o.target.id for o in objects if o.target.kind is not RefKind.GROUP and o.global_rect is None]
    if missing and not blocked_scene: notes.append(SceneDiagnostic("UNPOSITIONED_OBJECTS",model.id,", ".join(missing),"UNKNOWN"))
    # Goal movement may expand a Block: recompute every border bottom-up and
    # diagnose if it now escapes its preallocated frame. No late silent growth.
    positions={p.target:p for p in placements}
    hierarchy=None
    try: hierarchy=FrameHierarchy(tuple(frames))
    except CoordinateError: pass
    if hierarchy:
        for ref in order:
            if ref not in blocks or ref not in allocated: continue
            direct={}
            for member in logical[ref].members:
                row=positions.get(member)
                if row:
                    try: direct[member]=hierarchy.rect_to_local(frame_ids[ref],hierarchy.rect_to_global(row.frame_id,row.rect))
                    except CoordinateError: pass
            checked=compute_block_geometry(logical[ref],direct,decorations[ref],allocated_bounds=blocks[ref].boundary)
            notes.extend(checked.diagnostics); blocks[ref]=checked
    complete=valid and not any(d.blocking for d in notes) and not missing and all(solved.get(r.target) is not None and solved[r.target].complete for r in requests)
    # A final budget stop does not erase a complete, already checked scene.
    try:
        tracker.check()
    except BudgetExceeded as exc:
        if not any(n.code==exc.code for n in notes):
            notes.append(SceneDiagnostic(exc.code,model.id,exc.reason,"UNKNOWN",not complete))
        stop=exc.code
    budget=tracker.snapshot()
    status="BUDGET_EXHAUSTED" if budget.exhausted_code else "COMPLETE" if complete else "PARTIAL"
    candidate = GeometryScene(model,model_revision,requests,roots,overlay,objects,tuple(frames),candidates,
                         tuple(solved.values()),tuple(blocks.values()),tuple(attempts),goal_result,tuple(notes),
                         canvas,budget,stop or budget.exhausted_code,status,complete,canvas_padding,fixed_page,
                         (("dimensions","COMPLETE" if all(o.size is not None for o in objects if o.target.kind is RefKind.ELEMENT) else "PARTIAL"),
                          ("local_layout","COMPLETE" if all(o.local_rect is not None for o in objects) else "PARTIAL"),
                          ("global_position","COMPLETE" if all(o.global_rect is not None for o in objects) else "PARTIAL"),
                          ("block_borders","GEOMETRY_ONLY"),("routing","NOT_IMPLEMENTED"),("labels","NOT_IMPLEMENTED"),
                          ("writer","NOT_IMPLEMENTED"),("quality_gate","NOT_EXECUTED")))
    if candidate.complete:
        errors=validate_scene_frames(candidate)
        if errors:
            return replace(candidate,complete=False,status="PARTIAL",diagnostics=candidate.diagnostics+errors)
    return candidate


def translate_scene(scene, target, offset):
    """A pure frame translation; local rectangles and descendants remain exact."""
    if scene.complete:
        errors=validate_scene_frames(scene)
        if errors:
            return replace(scene,complete=False,status="PARTIAL",diagnostics=errors)
    obj=scene.object(target)
    if obj is None or obj.frame_id is None:
        raise ModelError("UNPOSITIONED_OBJECT",target.id,"frame","No local frame can be translated")
    frames=tuple(replace(f,offset=offset) if f.id==obj.frame_id else f for f in scene.frames)
    placements=tuple(CandidatePlacement(o.target,o.local_rect,o.frame_id) for o in scene.objects if o.local_rect is not None)
    objects,notes=resolve_placements(placements,frames,tuple((o.target,o.source) for o in scene.objects),scene.selected_candidates)
    objects+=tuple(o for o in scene.objects if o.local_rect is None)
    canvas=natural_bounds([o.global_rect for o in objects if o.target.kind is not RefKind.GROUP and o.global_rect is not None],padding=scene.canvas_padding,fixed_page=scene.fixed_page)
    notes=list(notes)+list(canvas.diagnostics)
    hierarchy=FrameHierarchy(frames)
    by_target={o.target:o for o in objects}
    checked=[]
    for border in scene.block_geometries:
        ref=MemberRef(RefKind.BLOCK,border.source_block.id)
        owner=by_target.get(ref)
        if owner is None or owner.frame_id is None:
            checked.append(border); continue
        direct={m:hierarchy.rect_to_local(owner.frame_id,by_target[m].global_rect) for m in border.source_block.members
                if m in by_target and by_target[m].global_rect is not None}
        final=compute_block_geometry(border.source_block,direct,border.decoration,allocated_bounds=border.boundary)
        checked.append(final); notes.extend(final.diagnostics)
    complete=scene.complete and not any(n.blocking for n in notes)
    roots=tuple(replace(r,offset=offset) if r.target==target else r for r in scene.root_placements)
    return replace(scene,frames=frames,objects=objects,root_placements=roots,block_geometries=tuple(checked),
                   natural_canvas=canvas,diagnostics=scene.diagnostics+tuple(notes),complete=complete,
                   status=scene.status if complete else "PARTIAL")
