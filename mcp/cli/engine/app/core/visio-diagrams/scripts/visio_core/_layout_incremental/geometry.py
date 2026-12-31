"""P6 local execution over immutable P4 records; no whole-scene layout call.

The existing P4 primitives remain the geometry authority. CLEAN LocalLayout and
BlockGeometry records are reused, including object identity, until an input
they actually read changes. All dimensions and offsets are physical inches.
"""
from dataclasses import dataclass, replace

from .._layout_model.block_geometry import BlockDecoration, compute_block_geometry, natural_bounds, prepare_block
from .._layout_model.budget import BudgetExceeded
from .._layout_model.coordinates import CoordinateFrame, FrameHierarchy, GlobalRect, LocalRect, Offset
from .._layout_model.geometry_goals import GeometryGoalDiagnostic, GeometryGoalResult, GoalGeometryRecord, _Blocked
from .._layout_model.geometry_scene import (GeometryAttempt, SceneDiagnostic, SceneObject,
                                          _stable, resolve_placements, validate_scene_frames)
from .._layout_model.layout_plan import materialize_layout
from .._layout_model.measurement import MeasurementSession
from .._layout_model.model import CandidatePlacement, GeometryProperty as P, MemberRef, RefKind, finite
from .._layout_model.scene_goal_execution import LayoutGoalBinding, READ_ONLY_GOALS, _binding_proposals, _value


@dataclass(frozen=True)
class IncrementalGeometryResult:
    scene: object
    recomputed_layouts: tuple
    reused_layouts: tuple
    changed_global_refs: tuple
    diagnostics: tuple
    status: str
    actual_calls: tuple = ()
    changed_local_refs: tuple = ()


def _union(rectangles):
    rectangles = tuple(r for r in rectangles if r is not None)
    if not rectangles:
        return None
    first = rectangles[0]
    if all(r.x >= first.x-1e-10 and r.y >= first.y-1e-10 and
           r.x+r.w <= first.x+first.w+1e-10 and r.y+r.h <= first.y+first.h+1e-10 for r in rectangles[1:]):
        return LocalRect(first.x,first.y,first.w,first.h)
    left, bottom = min(r.x for r in rectangles), min(r.y for r in rectangles)
    return LocalRect(left, bottom, max(r.x+r.w for r in rectangles)-left,
                     max(r.y+r.h for r in rectangles)-bottom)


def _overlap(a, b):
    return a.x < b.x+b.w-1e-10 and b.x < a.x+a.w-1e-10 and a.y < b.y+b.h-1e-10 and b.y < a.y+a.h-1e-10


def _structure(model):
    return (tuple((e.id,e.block_id) for e in model.elements),
            tuple((b.id,b.members,b.parent_id) for b in model.blocks))


def _sort(ref): return ref.kind.value, ref.id


def update_geometry(previous_scene, *, model=None, requests=None, overlay=None,
                    dirty_layouts=(), dirty_decorations=(), local_updates=(), frame_updates=(),
                    target_spaces=(), tracker, measurement_session=None, rebalance=False):
    """Execute only affected P4 local owners and necessary ancestors.

    ``local_updates`` maps MemberRef to x/y (or sizes already coordinated in the
    supplied overlay). ``frame_updates`` maps an existing frame ID to Offset.
    ``target_spaces`` maps an owner to explicit width/height space targets.
    Basic text measurement and P3 dimension coordination are caller-owned.
    """
    model = previous_scene.source_model if model is None else model
    requests = previous_scene.requests if requests is None else tuple(requests)
    overlay = previous_scene.dimension_overlay if overlay is None else overlay
    notes, calls, recomputed, attempts = [], [], [], []
    if not previous_scene.complete:
        notes.extend(previous_scene.diagnostics)
        notes.append(SceneDiagnostic("INCOMPLETE_INCREMENTAL_BASE",model.id,"The source snapshot is partial; retained results are not a complete baseline","UNKNOWN"))
    else:
        # Check graph identity before a dict can silently absorb duplicate IDs.
        # A clean object must still refer to this snapshot's own ancestor frames.
        invalid = validate_scene_frames(previous_scene)
        if invalid:
            rejected = replace(previous_scene, diagnostics=previous_scene.diagnostics + invalid,
                               complete=False, status="PARTIAL", budget=tracker.snapshot())
            return IncrementalGeometryResult(rejected, (), (), (), invalid, "FAILED")
    old_layouts = {layout.plan.target:layout for layout in previous_scene.layouts}
    layouts = dict(old_layouts)
    old_borders = {MemberRef(RefKind.BLOCK,b.source_block.id):b for b in previous_scene.block_geometries}
    borders = dict(old_borders)
    old_objects = {o.target:o for o in previous_scene.objects}
    table = {r.target:r for r in requests}
    old_requests = {r.target:r for r in previous_scene.requests}
    blocks = {MemberRef(RefKind.BLOCK,b.id):b for b in model.blocks}
    elements = {MemberRef(RefKind.ELEMENT,e.id):e for e in model.elements}
    groups = {MemberRef(RefKind.GROUP,g.id):g for g in model.groups}
    old_groups = {MemberRef(RefKind.GROUP,g.id):g for g in previous_scene.source_model.groups}
    changed_groups = {ref for ref,group in groups.items() if group != old_groups.get(ref)}
    selections = dict(previous_scene.selected_candidates)
    all_refs = set(elements)|set(blocks)|set(groups)
    frames = {f.id:f for f in previous_scene.frames}
    old_frames = dict(frames)
    changed_local = set()
    failed = set()
    stop = None

    def issue(code, ref, message, status="FAIL", blocking=True):
        notes.append(SceneDiagnostic(code,getattr(ref,"id",str(ref)),message,status,blocking))

    def ref_value(value):
        if isinstance(value,MemberRef): return value
        matches = [ref for ref in all_refs if ref.id == value]
        if len(matches) != 1: raise ValueError("Expected an unambiguous P1 MemberRef: "+str(value))
        return matches[0]

    def finish_early(code, message, status="FAIL"):
        issue(code, model.id, message, status)
        scene = replace(previous_scene,source_model=model,requests=tuple(requests),dimension_overlay=overlay,
                        diagnostics=previous_scene.diagnostics+tuple(notes),complete=False,status="PARTIAL",budget=tracker.snapshot(),goal_result=None)
        return IncrementalGeometryResult(scene,(),tuple(old_layouts),(),tuple(notes),"FAILED",tuple(calls),())

    if _structure(model) != _structure(previous_scene.source_model):
        return finish_early("STRUCTURAL_CHANGE_REQUIRES_EXPLICIT_WORKFLOW","P6 geometry does not change elements, Block membership or parent hierarchy")
    if model.goals != previous_scene.source_model.goals:
        return finish_early("GOAL_DEFINITION_CHANGE_REQUIRES_EXPLICIT_WORKFLOW","Ordinary incremental execution retains the prior Goal definitions and dependency schedule","UNKNOWN")
    if len(table) != len(requests) or set(table) != set(old_requests):
        return finish_early("COORDINATE_OWNERSHIP_CHANGE","Ordinary incremental geometry retains the existing owner request set")
    owners = {}
    for ref, request in table.items():
        previous = old_requests[ref]
        if not request.plans or not previous.plans:
            return finish_early("MISSING_LAYOUT_INTENT","Every owner needs a complete existing explicit plan")
        if (set(request.plans[0].members) != set(previous.plans[0].members)
                or any(plan.frame_id != previous.plans[0].frame_id for plan in request.plans)):
            return finish_early("STRUCTURAL_CHANGE_REQUIRES_EXPLICIT_WORKFLOW","Incremental plans retain members and coordinate owner frames")
        for member in request.plans[0].members:
            if member in owners and owners[member] != ref:
                return finish_early("COORDINATE_OWNER_CONFLICT","Overlapping Groups do not create a second coordinate owner")
            owners[member] = ref
    try:
        dirty = {ref_value(x) for x in dirty_layouts}
        deco_dirty = {ref_value(x) for x in dirty_decorations}
        updates = {ref_value(key):dict(value) for key,value in dict(local_updates).items()}
        spaces = {ref_value(key):dict(value) for key,value in dict(target_spaces).items()}
        frame_changes = dict(frame_updates)
    except (TypeError,ValueError) as exc:
        return finish_early("INVALID_INCREMENTAL_INPUT",str(exc))
    if not dirty <= set(table) or not deco_dirty <= set(blocks) or not set(spaces) <= set(table):
        return finish_early("UNKNOWN_INCREMENTAL_TARGET","Dirty layouts, decorations and target spaces must name existing P4 owners")
    if any(set(value)-{"width","height"} or any(v is not None and (not finite(v) or v<=0) for v in value.values()) for value in spaces.values()):
        return finish_early("INVALID_TARGET_SPACE","Use explicit positive width/height target inches or None")
    if rebalance: dirty.update(table)
    dirty.update(spaces)
    for ref, request in table.items():
        old = old_requests[ref]
        if (request.plans != old.plans or request.candidates != old.candidates
                or request.constraints != old.constraints or request.child_constraints != old.child_constraints
                or request.candidate_overlays != old.candidate_overlays):
            dirty.add(ref)
        if ref in blocks and (request.style != old.style or ref not in old_borders or blocks[ref] != old_borders[ref].source_block):
            deco_dirty.add(ref)
    for ref,block in blocks.items():
        if ref not in old_borders or block != old_borders[ref].source_block:deco_dirty.add(ref)
    old_elements = {e.id:e for e in previous_scene.source_model.elements}
    for ref, element in elements.items():
        for prop in (P.WIDTH,P.HEIGHT):
            before, after = previous_scene.dimension_overlay.value(ref,prop), overlay.value(ref,prop)
            if before != after and ref in owners:
                dirty.add(owners[ref])
        if element.content != old_elements[element.id].content:
            issue("NODE_MEASUREMENT_CALLER_OWNED",ref,"Changed content is carried by the model; measured dimensions must be supplied by the P3 caller","PASS",False)
    frame_owners = {layout.plan.frame_id:ref for ref,layout in layouts.items()}
    for frame_id, offset in frame_changes.items():
        if frame_id not in frames or type(offset) is not Offset:
            return finish_early("INVALID_FRAME_UPDATE","Use an existing frame ID and typed Offset")
        ref = frame_owners.get(frame_id)
        derived = [obj for obj in old_objects.values() if obj.frame_id == frame_id and obj.target.kind is RefKind.BLOCK]
        if ref is None and derived:
            return finish_early("OFFSET_REQUIRES_COORDINATE_OWNER","A derived Block frame does not own its members; ordinary OFFSET cannot move only its border","UNKNOWN")
        if ref in owners and ref in layouts:
            bound = layouts[ref].bounds
            updates.setdefault(ref,{}).update(x=offset.dx+bound.x,y=offset.dy+bound.y)
        else:
            frames[frame_id] = replace(frames[frame_id],offset=offset)
            calls.append(("frame_offset",frame_id))
    manual = {}
    for ref, values in updates.items():
        if ref not in all_refs or ref not in owners or not values or set(values)-{"x","y","w","h"}:
            return finish_early("INVALID_LOCAL_UPDATE","Local updates require an existing member and x/y/w/h fields")
        if any(not finite(value) or (key in ("w","h") and value <= 0) for key,value in values.items()):
            return finish_early("INVALID_LOCAL_UPDATE","Local coordinates must be finite; dimensions must be positive")
        if ref.kind is RefKind.ELEMENT:
            for key, prop in (("w",P.WIDTH),("h",P.HEIGHT)):
                if key in values and values[key] != overlay.value(ref,prop):
                    return finish_early("DIMENSION_COORDINATION_REQUIRED","Local dimensions must already match the caller's coordinated P3 overlay")
        elif set(values)&{"w","h"}:
            return finish_early("BLOCK_SIZE_REQUIRES_SPACE_TARGET","Change a Block's target space through target_spaces, not its member rectangle")
        manual.setdefault(owners[ref],{})[ref] = values
    incoming = {ref:list(request.constraints) for ref,request in table.items()}
    for ref,request in table.items():
        for transfer in request.child_constraints:
            if transfer.target not in request.plans[0].members or transfer.target not in incoming:
                return finish_early("NOT_DIRECT_CHILD","Space transfer must identify an existing directly laid-out child")
            incoming[transfer.target].extend(transfer.constraints)
    order, seen, visiting = [], set(), set()
    def visit(ref):
        if ref in seen:return
        if ref in visiting:raise ValueError("Coordinate owner cycle")
        visiting.add(ref)
        for member in table[ref].plans[0].members:
            if member in table:visit(member)
        visiting.remove(ref);seen.add(ref);order.append(ref)
    try:
        for ref in table:visit(ref)
    except ValueError as exc:
        return finish_early("LAYOUT_CYCLE",str(exc))

    class DecorationSession(MeasurementSession):
        """Feed CLEAN metrics to unchanged P4 prepare_block without measuring."""
        def __init__(self, prior, ref): self.prior,self.ref = prior,ref
        def measure(self,text,context,**kwargs):
            old = self.prior.title_measurement if self.prior else None
            if old and old.original_text == text and old.context == context:return old
            if measurement_session is None:raise ValueError("Changed title needs a P2 MeasurementSession")
            tracker.consume_evaluation();calls.append(("title_measurement",self.ref.id))
            return measurement_session.measure(text,context,**kwargs)
        def measure_u(self,context):
            old = self.prior.spacing_measurement if self.prior else None
            if old and old.context == context:return old
            if measurement_session is None:raise ValueError("Changed spacing context needs a P2 MeasurementSession")
            tracker.consume_evaluation();calls.append(("spacing_measurement",self.ref.id))
            return measurement_session.measure_u(context)
    decorations = {ref:border.decoration for ref,border in borders.items()}

    def constraints_ok(ref, layout, candidate):
        errors = []
        constraints = tuple(incoming[ref])+(candidate.hard_constraints or ())
        if candidate.preference is None or candidate.local_feasible is not True or candidate.hard_constraints is None:
            errors.append(SceneDiagnostic("UNKNOWN_P3_CANDIDATE",ref.id,"P3 candidate feasibility/preference/constraints must be explicit","UNKNOWN"))
        for diagnostic in candidate.diagnostics:
            if diagnostic.blocking or diagnostic.unknown:
                errors.append(SceneDiagnostic(diagnostic.code,ref.id,diagnostic.reason,"UNKNOWN" if diagnostic.unknown else "FAIL"))
        if layout.bounds:
            for constraint in constraints:
                value = layout.bounds.w if constraint.property is P.WIDTH else layout.bounds.h
                if not constraint.accepts(value):
                    errors.append(SceneDiagnostic("SPACE_CONSTRAINT_FAILED",ref.id,f"{constraint.id}: {value} violates explicit dimension constraint"))
        return errors

    def refresh_spacing(layout):
        # A local position patch preserves policy fields while reporting the
        # actual final first/last margins and gaps, including released space.
        bounds = layout.bounds
        if bounds is None or not layout.placements:return layout
        cells = {"x":{},"y":{}}
        slots = {slot.element_id:(slot.row,slot.column) for slot in layout.plan.slots}
        for index,row in enumerate(layout.placements):
            if layout.plan.arrangement == "grid":r,c = slots[row.target.id]
            else:r,c = (0,index) if layout.plan.arrangement == "horizontal" else (index,0)
            cells["x"].setdefault(c,[]).append(row.rect);cells["y"].setdefault(r,[]).append(row.rect)
        values = {}
        for axis,buckets in cells.items():
            coordinate,extent = ("x","w") if axis == "x" else ("y","h")
            spans = sorted((min(getattr(r,coordinate) for r in rows),max(getattr(r,coordinate)+getattr(r,extent) for r in rows)) for rows in buckets.values())
            first,last = ("left","right") if axis == "x" else ("bottom","top")
            values[first,None] = spans[0][0]-getattr(bounds,coordinate)
            values[last,None] = getattr(bounds,coordinate)+getattr(bounds,extent)-spans[-1][1]-(layout.plan.fixed_top_height if axis == "y" else 0)
            for i in range(len(spans)-1):values["gap_"+axis,i] = spans[i+1][0]-spans[i][1]
        spacing = tuple(replace(s,value=values.get((s.name,s.index),s.value)) for s in layout.spacing)
        bad = [s for s in spacing if s.value<s.minimum-1e-10 or s.maximum is not None and s.value>s.maximum+1e-10]
        if bad:issue("PRESERVED_SPACE_LIMIT",layout.plan.target,"Explicit position violates a spacing bound")
        return replace(layout,spacing=spacing,complete=layout.complete and not bad,kx=None,ky=None)

    def patch_positions(ref, layout, changes):
        tracker.consume_evaluation();calls.append(("local_position",ref.id))
        rows = [replace(row,rect=replace(row.rect,**changes[row.target])) if row.target in changes else row for row in layout.placements]
        clashes = [(a.target,b.target) for index,a in enumerate(rows) for b in rows[index+1:] if _overlap(a.rect,b.rect)]
        if clashes:
            if layout.plan.arrangement not in ("horizontal","vertical"):
                issue("STABILITY_CONFLICT",ref,"Explicit local move conflicts in a non-linear layout; no unrelated reflow is allowed")
                return replace(layout,placements=tuple(rows),complete=False)
            anchor_targets = {target for target,_ in layout.plan.anchors}
            axis = "x" if layout.plan.arrangement == "horizontal" else "y"
            extent = "w" if axis == "x" else "h"
            sign = 1 if (layout.plan.direction_x == "right" if axis == "x" else layout.plan.direction_y == "up") else -1
            gap = getattr(layout.plan,"gap_"+axis) or 0
            for i in range(1,len(rows)):
                earlier, row = rows[i-1], rows[i]
                if not _overlap(earlier.rect,row.rect):continue
                if row.target in changes or row.target in anchor_targets:
                    issue("FIXED_ANCHOR_CONFLICT",row.target,"Conflict repair cannot move another explicit update or fixed anchor")
                    return replace(layout,placements=tuple(rows),complete=False)
                coordinate = (getattr(earlier.rect,axis)+getattr(earlier.rect,extent)+gap if sign>0 else
                              getattr(earlier.rect,axis)-getattr(row.rect,extent)-gap)
                rows[i] = replace(row,rect=replace(row.rect,**{axis:coordinate}))
                issue("LOCAL_CONFLICT_REPAIR",row.target,f"Moved only actual conflicting neighbour on {axis}; source={earlier.target.id}","PASS",False)
            if any(_overlap(a.rect,b.rect) for i,a in enumerate(rows) for b in rows[i+1:]):
                issue("STABILITY_CONFLICT",ref,"Remaining explicit local conflict needs caller-owned intent")
                return replace(layout,placements=tuple(rows),complete=False)
        # Test spacing only after extending the owner's real allocation,
        # including its retained padding and title strip. Testing the bare
        # moved content first would incorrectly reject an expandable parent.
        content = _union(row.rect for row in rows)
        padding = layout.plan.padding
        required = LocalRect(content.x-padding.left,content.y-padding.bottom,
                             content.w+padding.left+padding.right,
                             content.h+padding.bottom+padding.top)
        bound = _union([layout.bounds,required])
        return refresh_spacing(replace(layout,placements=tuple(rows),bounds=bound))

    try:
        for ref in sorted(deco_dirty,key=_sort):
            tracker.check()
            prior = decorations.get(ref)
            style = table[ref].style if ref in table else prior.style if prior else None
            if style is None:
                issue("BLOCK_STYLE_OR_MEASUREMENT_MISSING",ref,"A changed Block needs an explicit P4 style","UNKNOWN");failed.add(ref);continue
            try:
                decoration = prepare_block(blocks[ref],style,DecorationSession(prior,ref))
            except ValueError as exc:
                issue("BLOCK_STYLE_OR_MEASUREMENT_MISSING",ref,str(exc),"UNKNOWN");failed.add(ref);continue
            decorations[ref] = decoration
            if not decoration.complete:
                notes.extend(decoration.diagnostics);failed.add(ref)
            if prior is None or decoration.spacing != prior.spacing or decoration.title_height != prior.title_height:
                if ref in table:dirty.add(ref)
            calls.append(("block_decoration",ref.id))
        for ref in order:
            tracker.check()
            request = table[ref]
            old = old_layouts.get(ref)
            if ref in failed:
                if ref in owners:failed.add(owners[ref])
                continue
            if any(member in failed for member in request.plans[0].members):
                issue("PENDING_LAYOUT_DEPENDENCY",ref,"Waiting for a failed or incomplete child","UNKNOWN");failed.add(ref);continue
            if ref not in dirty and ref not in manual and ref not in deco_dirty:continue
            layout = layouts.get(ref)
            if ref in dirty:
                old_id = old.candidate.id if old else None
                choices = list(request.candidates[:tracker.budget.max_candidates_per_child])
                if not choices:tracker.exhaust("CANDIDATE_BUDGET_EXHAUSTED","No candidate is available for changed owner")
                # An unchanged selected candidate stays first unless callers
                # explicitly changed their candidate preference/order.
                if request.candidates == old_requests[ref].candidates:
                    choices.sort(key=lambda candidate:candidate.id != old_id)
                best = None
                accepted = False
                for index,candidate in enumerate(choices):
                    if index:tracker.consume_downgrade()
                    plan = next((p for p in request.plans if p.candidate_id == candidate.id),None)
                    if plan is None:
                        issue("MISSING_LAYOUT_INTENT",ref,"A changed candidate has no explicit plan","UNKNOWN");continue
                    decoration = decorations.get(ref)
                    if ref in blocks:
                        if decoration is None or not decoration.complete:
                            issue("BLOCK_DECORATION_UNKNOWN",ref,"A Block needs completed cached or updated decoration","UNKNOWN");break
                        plan = replace(plan,padding=decoration.effective_padding(plan.padding),fixed_top_height=decoration.title_height)
                    specific = dict(request.candidate_overlays).get(candidate.id,overlay)
                    sizes = {}
                    for member in plan.members:
                        if member in elements:
                            sizes[member] = tuple(specific.value(member,p) or overlay.value(member,p) for p in (P.WIDTH,P.HEIGHT))
                        elif member in layouts and layouts[member].complete and layouts[member].bounds:
                            bound = layouts[member].bounds;sizes[member] = (bound.w,bound.h)
                    constraints = tuple(incoming[ref])+(candidate.hard_constraints or ())
                    targets = {}
                    for prop,key in ((P.WIDTH,"width"),(P.HEIGHT,"height")):
                        exact = {c.exact for c in constraints if c.property is prop and c.exact is not None}
                        if len(exact)>1:
                            issue("CONFLICTING_SPACE_TARGETS",ref,"Exact targets disagree");failed.add(ref);break
                        prior_target = getattr(old,"target_"+key) if old else None
                        targets[key] = spaces.get(ref,{}).get(key,next(iter(exact)) if exact else prior_target)
                    if ref in failed:break
                    tracker.consume_combination();calls.append(("materialize_layout",ref.id))
                    candidate_layout = materialize_layout(candidate,plan,sizes,tracker=tracker,
                                     target_width=targets.get("width"),target_height=targets.get("height"))
                    if candidate_layout.complete:
                        mins = {p:max([c.minimum or 0 for c in constraints if c.property is p]+[0]) for p in (P.WIDTH,P.HEIGHT)}
                        if mins[P.WIDTH]>candidate_layout.bounds.w or mins[P.HEIGHT]>candidate_layout.bounds.h:
                            calls.append(("materialize_layout",ref.id))
                            candidate_layout = materialize_layout(candidate,plan,sizes,tracker=tracker,
                                target_width=max(mins[P.WIDTH],candidate_layout.bounds.w),target_height=max(mins[P.HEIGHT],candidate_layout.bounds.h))
                    stable_scene = replace(previous_scene,layouts=tuple(layouts.values()))
                    candidate_layout, stable_notes = _stable(candidate_layout,stable_scene,rebalance or ref in spaces)
                    local_notes = [*candidate_layout.diagnostics,*stable_notes,*constraints_ok(ref,candidate_layout,candidate)]
                    valid = candidate_layout.complete and not any(n.blocking for n in local_notes)
                    attempts.append(GeometryAttempt(ref,candidate.id,plan,candidate_layout,None,tuple(local_notes),valid,()))
                    if best is None:best = candidate_layout
                    if valid:
                        layout = candidate_layout;notes.extend(stable_notes);accepted = True;selections[ref] = candidate.id;break
                else:layout = None
                if not accepted or layout is None or not layout.complete or ref in failed:
                    if best is not None:layouts[ref] = replace(best,complete=False)
                    notes.extend(attempts[-1].diagnostics if attempts and attempts[-1].target == ref else ())
                    failed.add(ref)
                    if ref in owners:failed.add(owners[ref])
                    continue
                if ref not in recomputed:recomputed.append(ref)
            if layout is None:
                issue("MISSING_CACHED_LAYOUT",ref,"No CLEAN result exists for a requested local patch","UNKNOWN");failed.add(ref);continue
            if ref in manual:
                layout = patch_positions(ref,layout,manual[ref])
                if ref not in recomputed:recomputed.append(ref)
            if not layout.complete:
                layouts[ref] = layout;failed.add(ref);continue
            if ref in blocks:
                decoration = decorations.get(ref)
                if decoration is None:
                    issue("BLOCK_DECORATION_UNKNOWN",ref,"No measured decoration is available","UNKNOWN");failed.add(ref);continue
                direct = {row.target:row.rect for row in layout.placements}
                if ref in manual:
                    # Maintain the previous allocation and add only actual
                    # required margin/title extent. Released space stays owned.
                    minimal = compute_block_geometry(blocks[ref],direct,decoration)
                    layout = replace(layout,bounds=_union([layout.bounds,minimal.boundary]))
                    layout = refresh_spacing(layout)
                calls.append(("compute_block_geometry",ref.id))
                border = compute_block_geometry(blocks[ref],direct,decoration,allocated_bounds=layout.bounds)
                borders[ref] = border;notes.extend(border.diagnostics)
                if not border.complete:failed.add(ref)
            layouts[ref] = layout
            if old is None or layout.placements != old.placements or layout.bounds != old.bounds:
                changed_local.add(ref)
                changed_local.update(row.target for row in layout.placements if old is None or row != next((x for x in old.placements if x.target == row.target),None))
            if old is None or layout.bounds != old.bounds:
                if ref in owners:
                    parent = owners[ref]
                    if parent in layouts and old is not None:
                        # Keep the child's coordinate frame origin when its
                        # boundary origin changes through an explicit move.
                        parent_layout = layouts[parent]
                        placements = tuple(replace(row,rect=LocalRect(row.rect.x+layout.bounds.x-old.bounds.x,
                                      row.rect.y+layout.bounds.y-old.bounds.y,layout.bounds.w,layout.bounds.h)) if row.target == ref else row
                                      for row in parent_layout.placements)
                        layouts[parent] = replace(parent_layout,placements=placements)
                    dirty.add(parent)
    except BudgetExceeded as exc:
        stop = exc.code;issue(exc.code,model.id,exc.reason,"UNKNOWN")
        failed.update(ref for ref in dirty|set(manual)|deco_dirty if ref not in recomputed)

    # Compose frames only from completed local records. This is coordinate
    # propagation, never another layout run or a clean sibling re-materialize.
    for ref,layout in layouts.items():
        if layout.bounds is None:continue
        frame_id = layout.plan.frame_id
        parent = owners.get(ref)
        if parent in layouts:
            row = next((p for p in layouts[parent].placements if p.target == ref),None)
            if row is not None:
                offset = Offset(row.rect.x-layout.bounds.x,row.rect.y-layout.bounds.y)
                wanted = CoordinateFrame(frame_id,offset,layouts[parent].plan.frame_id)
                frames[frame_id] = old_frames.get(frame_id) if old_frames.get(frame_id) == wanted else wanted
    placements = {}
    for ref,layout in layouts.items():
        if layout.bounds is None:continue
        placements[ref] = CandidatePlacement(ref,layout.bounds,layout.plan.frame_id)
        for row in layout.placements:
            if row.target.kind is RefKind.ELEMENT:placements[row.target] = row
    for ref,obj in old_objects.items():
        if ref not in placements and obj.local_rect is not None:
            placements[ref] = CandidatePlacement(ref,obj.local_rect,obj.frame_id)
    objects = dict(old_objects)
    try:
        hierarchy = FrameHierarchy(tuple(frames.values()))
        affected = set()
        for ref,row in placements.items():
            old = old_objects.get(ref)
            if old is None or row.rect != old.local_rect or row.frame_id != old.frame_id or selections.get(ref) != old.candidate_id:
                affected.add(ref);continue
            current = row.frame_id
            while current is not None:
                if frames[current] != old_frames.get(current):affected.add(ref);break
                current = frames[current].parent_id
        sources = {ref:item.source for ref,item in {**elements,**blocks,**groups}.items()}
        resolved, problems = resolve_placements(tuple(placements[ref] for ref in placements if ref in affected),
                                  tuple(frames.values()),tuple(sources.items()),tuple(selections.items()))
        objects.update((obj.target,obj) for obj in resolved);notes.extend(problems)
        calls.extend(("resolve_global",ref.id) for ref in sorted(affected,key=_sort))
        # Read-only computational Groups derive global bounds only when a
        # member changes; they never become coordinate parents or borders.
        pending = [(ref,group) for ref,group in groups.items() if ref not in layouts]
        completed = set()
        while pending:
            progress = False
            for ref,group in pending[:]:
                if any(member in groups and member not in layouts and member not in completed for member in group.members):continue
                if ref in changed_groups or any(member in affected for member in group.members):
                    known = [objects.get(member) for member in group.members]
                    if any(obj is None or obj.global_rect is None for obj in known):
                        issue("PENDING_GROUP_BOUNDS",ref,"A changed Group member has no global bounds","UNKNOWN");failed.add(ref)
                    else:
                        bound = _union(obj.global_rect for obj in known)
                        prior = objects.get(ref)
                        frame_id = prior.frame_id if prior else "p4:reference:"+ref.id
                        if frame_id not in frames:
                            frames[frame_id] = CoordinateFrame(frame_id,Offset(0,0));hierarchy = FrameHierarchy(tuple(frames.values()))
                        local = hierarchy.rect_to_local(frame_id,GlobalRect(bound.x,bound.y,bound.w,bound.h))
                        objects[ref] = SceneObject(ref,local,frame_id,GlobalRect(bound.x,bound.y,bound.w,bound.h),
                                                 prior.ancestor_offsets if prior else (),group.source,None,(bound.w,bound.h))
                        affected.add(ref);calls.append(("group_bounds",ref.id))
                completed.add(ref);pending.remove((ref,group));progress = True
            if not progress:
                for ref,_ in pending:issue("PENDING_GROUP_BOUNDS",ref,"Derived Group dependencies are incomplete","UNKNOWN")
                break
        # Logical Blocks whose coordinates are owned by a Group are refreshed
        # from direct logical members without changing those memberships.
        pending = [(ref,block) for ref,block in blocks.items() if ref not in layouts]
        while pending:
            progress = False
            for ref,block in pending[:]:
                if any(member in blocks and member not in layouts and any(other == member for other,_ in pending) for member in block.members):continue
                if ref in deco_dirty or any(member in affected for member in block.members):
                    prior = objects.get(ref);decoration = decorations.get(ref)
                    if prior is None or prior.frame_id is None or decoration is None:
                        issue("BLOCK_GEOMETRY_UNKNOWN",ref,"A derived Block lacks its prior frame or measured decoration","UNKNOWN");failed.add(ref)
                    else:
                        direct = {member:hierarchy.rect_to_local(prior.frame_id,objects[member].global_rect)
                                  for member in block.members if member in objects and objects[member].global_rect is not None}
                        minimal = compute_block_geometry(block,direct,decoration)
                        bound = _union([old_borders[ref].boundary,minimal.boundary])
                        border = compute_block_geometry(block,direct,decoration,allocated_bounds=bound)
                        borders[ref] = border;notes.extend(border.diagnostics);calls.append(("compute_block_geometry",ref.id))
                        if border.boundary:
                            global_rect = hierarchy.rect_to_global(prior.frame_id,border.boundary)
                            objects[ref] = replace(prior,local_rect=border.boundary,global_rect=global_rect,size=(border.boundary.w,border.boundary.h))
                            affected.add(ref)
                        if not border.complete:failed.add(ref)
                pending.remove((ref,block));progress = True
            if not progress:
                for ref,_ in pending:issue("PENDING_BLOCK_BOUNDS",ref,"A derived Block dependency remains incomplete","UNKNOWN")
                break
    except (ValueError,KeyError) as exc:
        issue("GLOBAL_GEOMETRY_UNKNOWN",model.id,str(exc),"UNKNOWN")
    changed_globals = tuple(ref for ref in objects if ref not in old_objects or objects[ref].global_rect != old_objects[ref].global_rect)
    # P4 snapshots retain execution results, but not independent operation
    # inputs. Recheck only changed readers/bindings; missing writer sources
    # cannot be represented as successful execution in the new snapshot.
    goal_result = previous_scene.goal_result
    if model.goals:
        changed_properties = set()
        for ref in all_refs:
            before,after = old_objects.get(ref),objects.get(ref)
            for prop,key in ((P.WIDTH,"w"),(P.HEIGHT,"h"),(P.X,"x"),(P.Y,"y")):
                left = before.global_rect if before else None
                right = after.global_rect if after else None
                if left is None or right is None or getattr(left,key) != getattr(right,key):changed_properties.add((ref,prop))
            if before is None or after is None or before.global_rect != after.global_rect:changed_properties.add((ref,P.BOUNDS))
            if before is None or after is None or old_frames.get(before.frame_id) != frames.get(after.frame_id):changed_properties.add((ref,P.OFFSET))
            old,new = old_layouts.get(ref),layouts.get(ref)
            if (old.plan.members if old else None) != (new.plan.members if new else None):changed_properties.add((ref,P.INTERNAL_ORDER))
        old_goals = {goal.id:goal for goal in previous_scene.source_model.goals}
        prior_records = {record.goal_id:record for record in goal_result.records} if goal_result else {}
        impacted = {goal.id for goal in model.goals if goal != old_goals.get(goal.id) or
                    any((access.target,prop) in changed_properties for access in goal.access
                        for prop in access.reads|access.writes|access.protects)}
        for ref,request in table.items():
            if ref in recomputed or request.goal_ids != old_requests[ref].goal_ids:impacted.update(request.goal_ids)
        while True:
            following = {goal.id for goal in model.goals if any(dependency.goal_id in impacted for dependency in goal.dependencies)}
            if following <= impacted:break
            impacted.update(following)
        rows = {ref:CandidatePlacement(ref,obj.local_rect,obj.frame_id) for ref,obj in objects.items() if ref in all_refs and obj.local_rect is not None}
        owner_frames = {ref:layout.plan.frame_id for ref,layout in layouts.items()}
        bindings = {}
        by_goal = {goal.id:goal for goal in model.goals}
        for ref,request in table.items():
            layout = layouts[ref]
            for goal_id in request.goal_ids:
                goal = by_goal.get(goal_id)
                if goal is None:continue
                props = {prop for access in goal.access for prop in access.writes}
                binding_rows = tuple(rows[target] for target in (ref,*layout.plan.members) if target in rows)
                bindings.setdefault(goal_id,[]).append(LayoutGoalBinding(goal_id,ref,binding_rows,tuple(frames.values()),
                         "expand_space" if props and props <= {P.BOUNDS} else "recursive_layout"))
        goal_records,goal_notes = [],[]
        schedule = previous_scene.goal_result.schedule if previous_scene.goal_result else None
        order_ids = [step.goal.id for step in schedule.steps] if schedule else []
        ordered_goals = [by_goal[identity] for identity in order_ids if identity in by_goal]
        ordered_goals.extend(goal for goal in model.goals if goal.id not in order_ids)
        finished = {}
        for goal in ordered_goals:
            if goal.id not in impacted and goal.id in prior_records:
                goal_records.append(prior_records[goal.id]);finished[goal.id] = prior_records[goal.id].status;continue
            props = {prop for access in goal.access for prop in access.writes}
            if props and props <= {P.WIDTH,P.HEIGHT}:
                # update_geometry accepts an already coordinated P3 overlay;
                # the P6 execution caller owns that upstream execution record.
                goal_records.append(GoalGeometryRecord(goal.id,"ALREADY_COMPLETED","Dimensions supplied by the caller's coordinated P3 overlay"));finished[goal.id] = "ALREADY_COMPLETED";continue
            try:
                if goal.id not in impacted:
                    raise _Blocked("MISSING_PREVIOUS_GOAL_RECORD",goal.id,"No verified prior result is available for reuse","UNKNOWN")
                if stop:raise _Blocked("PENDING_INCREMENTAL_GOAL",goal.id,"Geometry execution stopped before Goal revalidation","UNKNOWN")
                dependencies = next((step.dependencies for step in schedule.steps if step.goal.id == goal.id),()) if schedule else tuple(d.goal_id for d in goal.dependencies)
                if any(identity in impacted and finished.get(identity) not in ("APPLIED","ALREADY_COMPLETED") for identity in dependencies):
                    raise _Blocked("PENDING_INCREMENTAL_GOAL_DEPENDENCY",goal.id,"An affected upstream Goal is not verified complete","UNKNOWN")
                tracker.consume_evaluation()
                if goal.id in bindings:
                    if any(binding.target in failed for binding in bindings[goal.id]):
                        raise _Blocked("PENDING_LAYOUT_BINDING",goal.id,"A required local layout is incomplete","UNKNOWN")
                    _binding_proposals(goal,bindings[goal.id],rows,frames,owner_frames)
                    calls.append(("goal_binding",goal.id))
                    goal_records.append(GoalGeometryRecord(goal.id,"APPLIED","Current explicit layout binding validated",tuple(dict.fromkeys(a.target for a in goal.access if a.writes))))
                elif props:
                    raise _Blocked("MISSING_INCREMENTAL_GEOMETRY_OPERATION",goal.id,"An affected independent geometry writer needs its original explicit operation source","UNKNOWN")
                elif goal.kind in READ_ONLY_GOALS or any(access.protects for access in goal.access) and not any(access.reads for access in goal.access):
                    for access in goal.access:
                        for prop in access.reads:_value(access.target,prop,rows,frames,owner_frames)
                    calls.append(("goal_read",goal.id))
                    goal_records.append(GoalGeometryRecord(goal.id,"APPLIED","Current geometry read without writes"))
                else:
                    raise _Blocked("UNSUPPORTED_INCREMENTAL_GOAL",goal.id,"An affected Goal has no executable read or binding source","UNKNOWN")
            except BudgetExceeded as exc:
                stop = exc.code
                note = GeometryGoalDiagnostic(exc.code,goal.id,exc.reason,"UNKNOWN")
                goal_notes.append(note);notes.append(note)
                goal_records.append(GoalGeometryRecord(goal.id,"NOT_ATTEMPTED",exc.reason))
            except (_Blocked,ValueError,KeyError) as exc:
                note = exc.diagnostic if isinstance(exc,_Blocked) else GeometryGoalDiagnostic("INCREMENTAL_GOAL_UNKNOWN",goal.id,str(exc),"UNKNOWN")
                goal_notes.append(note);notes.append(note)
                goal_records.append(GoalGeometryRecord(goal.id,"UNKNOWN",note.message))
            finished[goal.id] = goal_records[-1].status
        goal_result = GeometryGoalResult(tuple(rows.values()),tuple(frames.values()),tuple(goal_records),tuple(goal_notes),
                      previous_scene.goal_result.schedule if previous_scene.goal_result else None,tracker.snapshot(),
                      "BUDGET_EXHAUSTED" if stop else "PARTIAL" if goal_notes else "COMPLETE")
    # Protect declarations retain their P3 meaning even through ancestor moves.
    for goal in model.goals:
        for access in goal.access:
            before, after = old_objects.get(access.target),objects.get(access.target)
            for prop in access.protects:
                if before is None or after is None or before.local_rect is None or after.local_rect is None:
                    issue("PROTECTED_GEOMETRY_UNKNOWN",access.target,"Cannot establish an original protected property","UNKNOWN");continue
                if prop in (P.WIDTH,P.HEIGHT):
                    key = "w" if prop is P.WIDTH else "h";changed = getattr(before.local_rect,key) != getattr(after.local_rect,key)
                elif prop in (P.X,P.Y):
                    key = prop.value;changed = before.global_rect is None or after.global_rect is None or getattr(before.global_rect,key) != getattr(after.global_rect,key)
                elif prop is P.OFFSET:changed = old_frames.get(before.frame_id) != frames.get(after.frame_id)
                elif prop is P.BOUNDS:changed = before.global_rect != after.global_rect
                else:
                    old = old_layouts.get(access.target);new = layouts.get(access.target)
                    changed = old is None or new is None or old.plan.members != new.plan.members
                if changed:issue("WRITE_PROTECT_CONFLICT",access.target,"Changed "+prop.value+" is protected by "+goal.id)
    visible = [objects[ref].global_rect for ref in all_refs if ref.kind is not RefKind.GROUP and ref in objects]
    if changed_globals:
        canvas = natural_bounds(visible,padding=previous_scene.canvas_padding,fixed_page=previous_scene.fixed_page)
        calls.append(("natural_bounds",model.id));notes.extend(canvas.diagnostics)
    else:canvas = previous_scene.natural_canvas
    root_placements = tuple(replace(root,offset=frames[layouts[root.target].plan.frame_id].offset)
                            if root.target in layouts else root for root in previous_scene.root_placements)
    complete = previous_scene.complete and not failed and not any(note.blocking for note in notes)
    status = "BUDGET_EXHAUSTED" if stop else "COMPLETE" if complete else "PARTIAL"
    scene = replace(previous_scene,source_model=model,requests=tuple(requests),dimension_overlay=overlay,
                    root_placements=root_placements,objects=tuple(objects[ref] for ref in objects if ref in all_refs),
                    frames=tuple(frames.values()),layouts=tuple(layouts[ref] for ref in old_layouts),
                    selected_candidates=tuple(selections.items()),
                    block_geometries=tuple(borders[ref] for ref in old_borders),
                    goal_result=goal_result,
                    attempts=previous_scene.attempts+tuple(attempts),diagnostics=tuple(notes),
                    natural_canvas=canvas,budget=tracker.snapshot(),stop_reason=stop,status=status,complete=complete)
    if complete:
        invalid = validate_scene_frames(scene)
        if invalid:
            complete = False
            notes.extend(invalid)
            scene = replace(scene, diagnostics=tuple(notes), status="PARTIAL", complete=False)
    reused = tuple(ref for ref in old_layouts if layouts[ref] is old_layouts[ref])
    return IncrementalGeometryResult(scene,tuple(recomputed),reused,changed_globals,tuple(notes),
                                     "COMPLETE" if complete else "BUDGET_EXHAUSTED" if stop else "FAILED",
                                     tuple(calls),tuple(sorted(changed_local,key=_sort)))
