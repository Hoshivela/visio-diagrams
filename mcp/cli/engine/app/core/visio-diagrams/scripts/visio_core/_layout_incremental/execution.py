"""P6 event execution using existing P2/P3/P4 computation contracts.

Events are checked in sequence against their predecessor values before any
measurement. A P3 projection includes every competing writer/protector and its
prerequisites; it never replaces the logical model or executes CLEAN Goals.
"""
from dataclasses import dataclass, fields, replace
import json

from .._layout_model.budget import BudgetExceeded, BudgetTracker
from .._layout_model.coordinates import Offset
from .._layout_model.geometry_scene import SceneDiagnostic
from .._layout_model.goal_execution import (ExecutionResult, ExecutionStatus, GeometryOverlay,
    ProposedValue, compile_size_plan, execute_dimensions)
from .._layout_model.grids import GridPadding
from .._layout_model.measurement import FontContext, MeasurementSession, MeasurementSettings
from .._layout_model.model import (ConstraintKind, GeometryProperty as P, Goal, Group,
    MemberRef, PropertyAccess, RefKind, finite)
from .._layout_model.size_groups import SizeMinimum, SizePlan
from .._layout_model.sizing import InitialSize, initial_size
from .dependencies import ChangeEvent, PropertyKey, STRUCTURAL_PROPERTIES
from .geometry import IncrementalGeometryResult, update_geometry
from .state import LayoutSnapshot, PhaseRecord


@dataclass(frozen=True)
class ChangeExecution:
    snapshot: LayoutSnapshot
    geometry_result: object
    measured_elements: tuple
    coordinated_properties: tuple
    diagnostics: tuple
    status: str


class _ChangeError(ValueError):
    def __init__(self, code, owner, message, status="FAIL"):
        self.note = SceneDiagnostic(code, owner, message, status)
        super().__init__(message)


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _plain(value):
    if hasattr(value, "__dataclass_fields__"):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, (tuple, list)): return [_plain(x) for x in value]
    if isinstance(value, dict): return {k: _plain(v) for k, v in value.items()}
    if hasattr(value, "value"): return value.value
    return value


def _phase_values(snapshot, name):
    phase = snapshot.phase(name)
    return phase.value if isinstance(phase.value, dict) else {}


def _phases(snapshot, *records):
    updates = {p.name: p for p in records}
    return tuple(updates.pop(p.name, p) for p in snapshot.phases) + tuple(updates.values())


def _sizes(snapshot):
    values = _phase_values(snapshot, "P2").get("initial_sizes", ())
    if isinstance(values, dict): values = tuple(values.values())
    return {s.element_id: s for s in values if type(s) is InitialSize}


def _check_before(event, actual, *, patch=False):
    before, after = event.before, event.after
    if patch:
        if not isinstance(before, dict) or not isinstance(after, dict) or set(before) != set(after):
            raise _ChangeError("INVALID_PATCH", event.id, "A dictionary edit supplies the same explicit fields in before and after")
        if not isinstance(actual, dict) or not set(before) <= set(actual):
            raise _ChangeError("UNKNOWN_PROPERTY", event.id, "The edit contains unsupported dictionary fields")
        actual = {key: actual[key] for key in before}
    if _encoded(before) != _encoded(actual):
        raise _ChangeError("BEFORE_VALUE_MISMATCH", event.id, "The event before value differs from the current property")


def _number(value, owner, *, positive=False):
    if not finite(value) or (positive and value <= 0):
        raise _ChangeError("INVALID_CHANGE_VALUE", owner, "Expected a finite " + ("positive dimension" if positive else "coordinate"))
    return value


def _preflight(snapshot, events):
    """Build a new input view without touching measurement, budgets or geometry."""
    model = snapshot.geometry.source_model
    elements = {e.id: e for e in model.elements}; blocks = {b.id: b for b in model.blocks}
    requests = {r.target: r for r in snapshot.geometry.requests}
    description = snapshot.description
    nodes = {n["id"]: n for n in description.get("nodes", ())}
    edges = {e["id"]: e for e in description.get("edges", ())}
    sizes = _sizes(snapshot); fonts = {}; dirty_text = set(); dimensions = {}
    local = {}; frames = {}; spaces = {}; dirty_deco = set(); dirty_layout = set()
    layouts = {l.plan.target: l for l in snapshot.geometry.layouts}
    frame_table = {f.id: f for f in snapshot.geometry.frames}
    dimension_events = {}; rebalance = False
    aliases = {"font_size": "font_size_pt", "font_family": "font_family", "bold": "bold"}
    owned = {member for request in requests.values() for member in request.plans[0].members}
    parent_placements = {p.target: p.rect for layout in snapshot.geometry.layouts for p in layout.placements}
    edge_fields = {"from": "from", "to": "to", "from_port": "fromPort", "to_port": "toPort",
        "from_fraction": "fromFraction", "to_fraction": "toFraction", "fromport": "fromPort", "toport": "toPort",
        "fromfraction": "fromFraction", "tofraction": "toFraction", "route": "route",
        "label_text": "text"}
    for event in events:
        if event.target.property in STRUCTURAL_PROPERTIES:
            raise _ChangeError("STRUCTURAL_CHANGE_REQUIRES_EXPLICIT_WORKFLOW", event.id, "Ordinary P6 edits retain members and parent ownership")
        kind, identity, prop = event.target.kind, event.target.id, event.target.property
        value = event.after
        if kind == "element":
            if identity not in elements or identity not in nodes:
                raise _ChangeError("UNKNOWN_CHANGE_TARGET", event.id, "Element is absent from the model or authored description")
            element, node = elements[identity], nodes[identity]
            ref = MemberRef(RefKind.ELEMENT, identity)
            if prop == "text":
                _check_before(event, element.content)
                if not isinstance(value, str): raise _ChangeError("INVALID_CHANGE_VALUE", event.id, "Text remains a string")
                elements[identity] = replace(element, content=value); node["text"] = value; dirty_text.add(identity)
            elif prop in ("font", "font_family", "font_size", "bold"):
                size = sizes.get(identity)
                if size is None or type(size.measurement.context) is not FontContext:
                    raise _ChangeError("MEASUREMENT_CONTEXT_UNKNOWN", identity, "Original P2 InitialSize and FontContext are required", "UNKNOWN")
                font = fonts.get(identity, size.measurement.context)
                current = _plain(font)
                if prop == "font":
                    _check_before(event, current, patch=True); new = dict(current, **value)
                else:
                    name = aliases[prop]; _check_before(event, current[name]); new = dict(current, **{name: value})
                font = FontContext(**new)
                if font.font_family != snapshot.render_options.get("font_family", "Microsoft YaHei"):
                    raise _ChangeError("PER_NODE_FONT_FAMILY_UNSUPPORTED", identity, "P5 records one document font family; a different per-node family has no rendering contract", "UNKNOWN")
                fonts[identity] = font; node.update(fontSize=font.font_size_pt, bold=font.bold); dirty_text.add(identity)
            elif prop in ("width", "height"):
                key = (ref, P(prop)); actual = dimensions.get(key, snapshot.geometry.dimension_overlay.value(*key))
                _check_before(event, actual); dimensions[key] = _number(value, event.id, positive=True); dimension_events[key] = event
            elif prop in ("x", "y"):
                obj = snapshot.geometry.object(ref)
                if obj is None or obj.local_rect is None: raise _ChangeError("LOCAL_COORDINATE_UNKNOWN", identity, "An existing local rectangle is required", "UNKNOWN")
                _check_before(event, local.get(ref, {}).get(prop, getattr(obj.local_rect, prop)))
                local.setdefault(ref, {})[prop] = _number(value, event.id)
            else:
                raise _ChangeError("UNSUPPORTED_CHANGE_PROPERTY", event.id, "Element property has no P6 execution contract: " + prop, "UNKNOWN")
        elif kind == "block":
            if identity not in blocks: raise _ChangeError("UNKNOWN_CHANGE_TARGET", event.id, "Block does not exist")
            ref = MemberRef(RefKind.BLOCK, identity); block = blocks[identity]; request = requests.get(ref)
            if request is None: raise _ChangeError("COORDINATE_OWNER_UNKNOWN", identity, "Block has no existing layout request", "UNKNOWN")
            # P6 modifies the existing selected plan and retains every candidate binding.
            selected_id = dict(snapshot.geometry.selected_candidates).get(ref)
            plan = next((p for p in request.plans if p.candidate_id == selected_id), request.plans[0])
            updated_plan = plan
            if prop == "title":
                _check_before(event, block.title)
                if not isinstance(value, str): raise _ChangeError("INVALID_CHANGE_VALUE", event.id, "Title remains a string")
                blocks[identity] = replace(block, title=value); dirty_deco.add(ref)
            elif prop == "style":
                _check_before(event, _plain(request.style), patch=True)
                changes = dict(value)
                if "base_font" in changes: changes["base_font"] = FontContext(**changes["base_font"])
                requests[ref] = replace(request, style=replace(request.style, **changes)); dirty_deco.add(ref)
            elif prop == "internal_order":
                _check_before(event, [m.id for m in plan.members])
                if not isinstance(value, list) or len(value) != len(plan.members) or set(value) != {m.id for m in plan.members}:
                    raise _ChangeError("STRUCTURAL_CHANGE_REQUIRES_EXPLICIT_WORKFLOW", event.id, "Order edits retain the exact existing member set")
                members = {m.id: m for m in plan.members}; updated_plan = replace(plan, members=tuple(members[k] for k in value))
            elif prop in ("direction", "layout", "gap_x", "gap_y", "adjustable"):
                if prop == "layout":
                    allowed = {k: getattr(plan, k) for k in ("arrangement", "direction_x", "direction_y", "align_x", "align_y", "gap_x", "gap_y", "adjustable")}
                    _check_before(event, allowed, patch=True); changes = value
                elif prop == "direction":
                    _check_before(event, plan.arrangement); changes = {"arrangement": value}
                else:
                    _check_before(event, getattr(plan, prop)); changes = {prop: value}
                updated_plan = replace(plan, **changes)
            elif prop == "padding":
                _check_before(event, _plain(plan.padding), patch=True)
                updated_plan = replace(plan, padding=replace(plan.padding, **value))
            elif prop in ("target_width", "target_height"):
                field = prop.removeprefix("target_")
                actual = spaces.get(ref, {}).get(field, getattr(layouts[ref], prop))
                _check_before(event, actual)
                spaces.setdefault(ref, {})[field] = None if value is None else _number(value, event.id, positive=True)
            elif prop == "offset":
                actual = frames.get(plan.frame_id, frame_table[plan.frame_id].offset)
                _check_before(event, _plain(actual), patch=True)
                frames[plan.frame_id] = replace(actual, **value)
                if ref in owned:
                    bound = layouts[ref].bounds
                    local.setdefault(ref, {}).update(x=frames[plan.frame_id].dx + bound.x,
                        y=frames[plan.frame_id].dy + bound.y)
            elif prop in ("x", "y"):
                rectangle = parent_placements.get(ref)
                if rectangle is None: raise _ChangeError("LOCAL_COORDINATE_UNKNOWN", identity, "Block X/Y require its placement in an existing parent frame; use OFFSET for a root", "UNKNOWN")
                _check_before(event, local.get(ref, {}).get(prop, getattr(rectangle, prop)))
                local.setdefault(ref, {})[prop] = _number(value, event.id)
                if ref in owned:
                    offset = frames.get(plan.frame_id, frame_table[plan.frame_id].offset)
                    frames[plan.frame_id] = replace(offset, **{("dx" if prop == "x" else "dy"): value - getattr(layouts[ref].bounds, prop)})
            elif prop == "rebalance":
                _check_before(event, False)
                if value is not True: raise _ChangeError("INVALID_CHANGE_VALUE", event.id, "Explicit rebalance is a true-valued command")
                dirty_layout.add(ref)
                # Geometry's global rebalance is deliberately not used for a local command.
                raise _ChangeError("LOCAL_REBALANCE_UNSUPPORTED", event.id, "The current P4 rebalance control is scene-wide; P6 will not broaden a local event", "UNKNOWN")
            else: raise _ChangeError("UNSUPPORTED_CHANGE_PROPERTY", event.id, "Block property has no P6 execution contract: " + prop, "UNKNOWN")
            if updated_plan is not plan:
                requests[ref] = replace(request, plans=tuple(updated_plan if p is plan else p for p in request.plans)); dirty_layout.add(ref)
        elif kind == "edge":
            if identity not in edges: raise _ChangeError("UNKNOWN_CHANGE_TARGET", event.id, "Edge does not exist")
            edge = edges[identity]
            if prop == "route_policy":
                attempts = description.setdefault("_p6RoutingAttempts", {})
                _check_before(event, attempts.get(identity, 0))
                if type(value) is not int or value not in (0, 1, 2):
                    raise _ChangeError("UNSUPPORTED_ROUTE_POLICY", event.id, "The existing P5 route policy is attempt 0, 1 or 2")
                attempts[identity] = value
            elif prop == "label_style":
                actual = {"fontSize": edge.get("fontSize", 10), "bold": edge.get("bold", False)}
                _check_before(event, actual, patch=True)
                FontContext(snapshot.render_options.get("font_family", "Microsoft YaHei"), value.get("fontSize", actual["fontSize"]), value.get("bold", actual["bold"]))
                edge.update(value)
            elif prop in edge_fields:
                name = edge_fields[prop]; actual = edge.get(name, "" if name == "text" else None)
                _check_before(event, actual)
                if name in ("from", "to") and value not in nodes:
                    raise _ChangeError("UNKNOWN_EDGE_ENDPOINT", event.id, "An endpoint names an existing BasicElement")
                if name == "text" and not isinstance(value, str): raise _ChangeError("INVALID_CHANGE_VALUE", event.id, "Edge text remains a string")
                if value is None: edge.pop(name, None)
                else: edge[name] = value
            else: raise _ChangeError("UNSUPPORTED_CHANGE_PROPERTY", event.id, "Edge property has no P6 execution contract: " + prop, "UNKNOWN")
        elif kind == "scene" and identity == model.id and prop == "rebalance":
            _check_before(event, False)
            if value is not True: raise _ChangeError("INVALID_CHANGE_VALUE", event.id, "Explicit whole-scene rebalance is a true-valued command")
            rebalance = True
        else: raise _ChangeError("UNSUPPORTED_CHANGE_TARGET", event.id, "Supported targets are existing elements, Blocks, edges and explicit scene rebalance", "UNKNOWN")
    model = replace(model, elements=tuple(elements.values()), blocks=tuple(blocks.values()))
    return dict(model=model, description=description, requests=tuple(requests.values()), fonts=fonts,
        dirty_text=dirty_text, dimensions=dimensions, dimension_events=dimension_events, local=local,
        frames=frames, spaces=spaces, dirty_deco=dirty_deco, dirty_layout=dirty_layout, rebalance=rebalance)


def _dimension_execution(snapshot, prepared, sizes, events, tracker):
    """Reuse P3's protection/conflict/atomic-Goal semantics on an affected view."""
    model = prepared["model"]; old = snapshot.geometry.dimension_overlay
    data = _phase_values(snapshot, "P3"); previous = data.get("dimensions"); plan = data.get("size_plan")
    if type(previous) is not ExecutionResult or type(plan) is not SizePlan:
        raise _ChangeError("DIMENSION_CONTEXT_UNKNOWN", model.id, "P3 ExecutionResult and SizePlan are required for size edits", "UNKNOWN")
    minima = {key: SizeMinimum(s.width, s.height, s.unit) for key, s in sizes.items() if s.measured and s.width and s.height}
    keys = set(prepared["dimensions"])
    for identity in prepared["dirty_text"]:
        keys.update((MemberRef(RefKind.ELEMENT, identity), prop) for prop in (P.WIDTH, P.HEIGHT))
    selected_goals = set(); selected_relations = set(); goal_table = {g.id: g for g in model.goals}
    # Property equality, atomic writers and their dependencies determine closure.
    while True:
        signature = (len(keys), len(selected_goals), len(selected_relations))
        for relation in plan.relations:
            relation_keys = {(target, relation.property) for target in relation.targets}
            if keys & relation_keys:
                selected_relations.add(relation.id); keys.update(relation_keys)
        for goal in model.goals:
            claims = {(a.target, prop) for a in goal.access for prop in a.writes | a.protects}
            if keys & claims or goal.id in selected_goals:
                selected_goals.add(goal.id)
                keys.update((a.target, prop) for a in goal.access for prop in a.writes)
                selected_goals.update(d.goal_id for d in goal.dependencies)
        if signature == (len(keys), len(selected_goals), len(selected_relations)): break
    if any(ref.kind is not RefKind.ELEMENT or prop not in (P.WIDTH, P.HEIGHT) for ref, prop in keys):
        raise _ChangeError("MIXED_GOAL_EXECUTION_UNKNOWN", model.id, "A required atomic Goal writes properties outside the P3 dimension contract", "UNKNOWN")
    if any(ref.id not in minima for ref, _ in keys):
        raise _ChangeError("MEASURED_MINIMUM_UNKNOWN", model.id, "Every affected size target requires its original or newly measured P2 minimum", "UNKNOWN")
    # Equality components get one target. Shrinking text retains allocated space;
    # an explicit dimension event can shrink it subject to all measured minima.
    component = {key: {key} for key in keys}
    for relation in plan.relations:
        if relation.id not in selected_relations: continue
        relation_keys = {(target, relation.property) for target in relation.targets}
        union = set().union(*(component[key] for key in relation_keys))
        for key in union: component[key] = union
    targets = {}
    for key in keys:
        explicit = {prepared["dimensions"][k] for k in component[key] if k in prepared["dimensions"]}
        if len(explicit) > 1:
            raise _ChangeError("INCONSISTENT_PROPERTY_TARGET", key[0].id, "One equality component received different explicit dimension targets")
        targets[key] = next(iter(explicit)) if explicit else max(
            max(getattr(minima[ref.id], prop.value), old.value(ref, prop) or 0) for ref, prop in component[key])
    updated_plan = replace(plan, relations=tuple(replace(r, target_size=targets[(r.targets[0], r.property)])
        if r.id in selected_relations else r for r in plan.relations))
    compiled = compile_size_plan(updated_plan)
    relation_proposals = [p for p in compiled.proposals if p.relation_id in selected_relations]
    relation_goal_ids = {p.goal_id for p in relation_proposals}
    selected_goals.update(relation_goal_ids & goal_table.keys())
    new_goals = [g for g in compiled.goals if g.id in relation_goal_ids and g.id not in goal_table]
    new_groups = [g for g in compiled.groups if g.goal_id in {x.id for x in new_goals}]
    proposals = {(p.goal_id, p.target, p.property): p for p in relation_proposals}
    historical_proposals = list(data.get("property_proposals", ()))
    if previous.coordination:
        for decision in previous.coordination.decisions:
            historical_proposals.extend(decision.proposals)
    for proposal in historical_proposals:
        if proposal.goal_id in selected_goals:
            proposals.setdefault((proposal.goal_id, proposal.target, proposal.property), proposal)
    # P3's supplied original writer proposals remain exact; missing proposals are
    # intentionally left missing and coordinate_properties reports UNKNOWN.
    covered = {(p.target, p.property) for p in relation_proposals}
    for ref, prop in sorted(keys, key=lambda k: (k[0].id, k[1].value)):
        explicit_event = prepared["dimension_events"].get((ref, prop))
        if (ref, prop) in covered and explicit_event is None: continue
        if explicit_event is None and ref.id not in prepared["dirty_text"]: continue
        source_event = explicit_event or next(e for e in events if e.target.kind == "element" and e.target.id == ref.id)
        goal_id = "p6:change:" + source_event.id + ":" + ref.id + ":" + prop.value
        goal = Goal(goal_id, "incremental_dimension", (ref,),
            (PropertyAccess(ref, writes=frozenset((prop,))),), source_event.source,
            ConstraintKind.HARD if explicit_event else ConstraintKind.OBJECTIVE)
        new_goals.append(goal); new_groups.append(Group(goal_id + ":group", (ref,), source_event.source, goal_id))
        proposal = ProposedValue(goal_id, ref, prop, targets[(ref, prop)])
        proposals[(goal_id, ref, prop)] = proposal
    # Include Groups referenced by selected Goals/candidates and their own Goal
    # declarations, rather than silently deleting a dependency from the view.
    groups = {g.id: g for g in model.groups}; group_ids = set()
    changed = True
    while changed:
        before = (len(selected_goals), len(group_ids))
        group_ids.update(g.id for g in model.groups if g.goal_id in selected_goals)
        group_ids.update(r.id for gid in selected_goals for r in goal_table[gid].targets if r.kind is RefKind.GROUP)
        group_ids.update(p.target.id for c in model.candidates for p in c.placements if p.target.kind is RefKind.GROUP)
        for gid in tuple(group_ids):
            group = groups[gid]
            group_ids.update(r.id for r in group.members if r.kind is RefKind.GROUP)
            if group.goal_id: selected_goals.add(group.goal_id)
        for gid in tuple(selected_goals): selected_goals.update(d.goal_id for d in goal_table[gid].dependencies)
        changed = before != (len(selected_goals), len(group_ids))
    projection = replace(model, groups=tuple(g for g in model.groups if g.id in group_ids),
        goals=tuple(g for g in model.goals if g.id in selected_goals))
    for goal in projection.goals:
        for access in goal.access:
            if any((access.target, prop) not in keys for prop in access.writes):
                raise _ChangeError("GOAL_PROJECTION_UNKNOWN", goal.id, "A referenced computational Group adds unrelated writes; no implicit wider execution is permitted", "UNKNOWN")
    required = tuple(g.id for g in (*projection.goals, *new_goals) if any(a.writes for a in g.access))
    result = execute_dimensions(projection, new_goals, tuple(proposals.values()), minima,
        tracker=tracker, groups=new_groups, required_goal_ids=required, source_plan=updated_plan,
        measurement_evidence=tuple(sizes.values()), model_size_unit=data.get("model_size_unit"))
    replacements = {(v.target, v.property): v for v in result.overlay.values}
    merged = GeometryOverlay(tuple(replacements.pop((v.target, v.property), v) for v in old.values) + tuple(replacements.values()))
    coordinated = tuple(PropertyKey(ref.kind.value, ref.id, prop.value) for ref, prop in sorted(keys, key=lambda k: (k[0].id, k[1].value)))
    return result, merged, updated_plan, coordinated


def execute_changes(snapshot, events, *, tracker):
    """Execute an ordered immutable event batch, retaining partial evidence."""
    if type(snapshot) is not LayoutSnapshot or type(tracker) is not BudgetTracker:
        raise TypeError("execute_changes requires LayoutSnapshot and the shared BudgetTracker")
    events = tuple(events); measured = []; coordinated = (); notes = []; geometry_result = None
    current = snapshot; p2_attempt = None; p3_attempt = None
    try:
        if any(type(e) is not ChangeEvent for e in events): raise _ChangeError("INVALID_CHANGE_EVENT", "events", "Use typed immutable ChangeEvent records")
        if len({e.id for e in events}) != len(events) or len({e.sequence for e in events}) != len(events):
            raise _ChangeError("DUPLICATE_CHANGE_EVENT", "events", "Event IDs and sequence numbers must be unique")
        if len({e.base_version_id for e in events}) > 1: raise _ChangeError("EVENT_BASE_MISMATCH", "events", "One batch references one historical base")
        events = tuple(sorted(events, key=lambda e: e.sequence))
        prepared = _preflight(snapshot, events)
        sizes = _sizes(snapshot)
        for identity in prepared["dirty_text"]:
            if identity not in sizes or not sizes[identity].measured:
                raise _ChangeError("MEASUREMENT_CONTEXT_UNKNOWN", identity, "Original measured InitialSize with parameters, font and width constraint is required", "UNKNOWN")
        if prepared["dirty_text"]:
            settings = _phase_values(snapshot, "P2").get("settings", MeasurementSettings())
            with MeasurementSession(settings) as session:
                elements = {e.id: e for e in prepared["model"].elements}
                for identity in sorted(prepared["dirty_text"]):
                    tracker.consume_evaluation(); original = sizes[identity]
                    result = initial_size(elements[identity], prepared["fonts"].get(identity, original.measurement.context),
                        session=session, parameters=original.parameters, target_content_width=original.target_content_width)
                    sizes[identity] = result; measured.append(identity); p2_attempt = tuple(sizes.values())
                    if not result.measured:
                        raise _ChangeError("TEXT_MEASUREMENT_FAILED", identity, result.diagnostic.message if result.diagnostic else result.measurement.status.value, "UNKNOWN")
        overlay = snapshot.geometry.dimension_overlay; new_plan = None
        if prepared["dirty_text"] or prepared["dimensions"]:
            p3_attempt, overlay, new_plan, coordinated = _dimension_execution(snapshot, prepared, sizes, events, tracker)
            notes.extend(p3_attempt.diagnostics)
            if not p3_attempt.feasible:
                if p3_attempt.status is ExecutionStatus.BUDGET_EXHAUSTED:
                    raise _ChangeError("DIMENSION_BUDGET_EXHAUSTED", "P3", "Partial P3 results retained without a complete geometry claim", "BUDGET_EXHAUSTED")
                unknown = not p3_attempt.failed_goal_ids and any(o.status in ("DEFERRED", "BLOCKED_DEPENDENCY", "NOT_ATTEMPTED") for o in p3_attempt.outcomes)
                raise _ChangeError("DIMENSION_COORDINATION_INCOMPLETE", "P3", "All affected dimension writers must satisfy the original P3 coordination rules", "UNKNOWN" if unknown else "FAIL")
        tracker.check()
        geometry_changed = (prepared["rebalance"] or prepared["model"] != snapshot.geometry.source_model or prepared["requests"] != snapshot.geometry.requests
            or overlay != snapshot.geometry.dimension_overlay or prepared["local"] or prepared["frames"] or prepared["spaces"])
        if geometry_changed:
            kwargs = dict(model=prepared["model"], requests=prepared["requests"], overlay=overlay,
                dirty_layouts=prepared["dirty_layout"], dirty_decorations=prepared["dirty_deco"],
                local_updates=prepared["local"], frame_updates=prepared["frames"], target_spaces=prepared["spaces"],
                tracker=tracker, rebalance=prepared["rebalance"])
            if prepared["dirty_deco"]:
                with MeasurementSession() as session: geometry_result = update_geometry(snapshot.geometry, measurement_session=session, **kwargs)
            else: geometry_result = update_geometry(snapshot.geometry, **kwargs)
        else:
            geometry_result = IncrementalGeometryResult(snapshot.geometry, (), tuple(l.plan.target for l in snapshot.geometry.layouts), (), (), "COMPLETE")
        notes.extend(geometry_result.diagnostics)
        phase_updates = []
        if prepared["dirty_text"]:
            phase_updates.append(PhaseRecord("P2", "AVAILABLE", dict(_phase_values(snapshot, "P2"), initial_sizes=tuple(sizes.values()))))
        if p3_attempt is not None:
            prior = _phase_values(snapshot, "P3")
            prior_dimensions = prior.get("dimensions")
            proposals = {(p.goal_id, p.target, p.property): p for p in prior.get("property_proposals", ())}
            if prior_dimensions.coordination:
                for decision in prior_dimensions.coordination.decisions:
                    for p in decision.proposals: proposals[(p.goal_id, p.target, p.property)] = p
            if p3_attempt.coordination:
                for decision in p3_attempt.coordination.decisions:
                    for p in decision.proposals: proposals[(p.goal_id, p.target, p.property)] = p
            phase_updates.append(PhaseRecord("P3", "AVAILABLE", dict(_phase_values(snapshot, "P3"),
                dimensions=p3_attempt, size_plan=new_plan, dimension_overlay=overlay, property_proposals=tuple(proposals.values()),
                combinations_status="REUSED_PRIOR_COMPUTATION")))
        if geometry_changed:
            phase_updates.extend((PhaseRecord("P1", "AVAILABLE", prepared["model"]),
                PhaseRecord("P4", "AVAILABLE" if geometry_result.scene.complete else "PARTIAL", geometry_result.scene)))
        current = replace(snapshot, geometry=geometry_result.scene, description_json=_encoded(prepared["description"]),
            phases=_phases(snapshot, *phase_updates))
        status = "COMPLETE" if geometry_result.status == "COMPLETE" else geometry_result.status
    except (ValueError, TypeError, KeyError, BudgetExceeded) as error:
        if isinstance(error, _ChangeError): note = error.note
        elif isinstance(error, BudgetExceeded): note = SceneDiagnostic(error.code, "execution", error.reason, "BUDGET_EXHAUSTED")
        else: note = SceneDiagnostic(getattr(error, "code", "INVALID_CHANGE_INPUT"), "execution", str(error))
        notes.append(note)
        status = "BUDGET_EXHAUSTED" if note.status == "BUDGET_EXHAUSTED" else "UNKNOWN" if note.status == "UNKNOWN" else "FAILED"
        # The coherent historical base remains executable. Attempted P2/P3
        # records are explicit evidence, never mislabelled as its active values.
        updates = []
        if p2_attempt is not None:
            updates.append(PhaseRecord("P2", "PARTIAL", dict(_phase_values(snapshot, "P2"), attempted_initial_sizes=p2_attempt)))
        if p3_attempt is not None:
            updates.append(PhaseRecord("P3", "PARTIAL", dict(_phase_values(snapshot, "P3"), attempted_dimensions=p3_attempt)))
        current = replace(snapshot, phases=_phases(snapshot, *updates))
    summary = dict(status=status, measured_elements=measured,
        coordinated_properties=[p.token for p in coordinated], diagnostics=[_plain(n) for n in notes],
        event_ids=[e.id for e in events if type(e) is ChangeEvent], budget=_plain(tracker.snapshot()))
    current = replace(current, execution_json=_encoded(summary))
    return ChangeExecution(current, geometry_result, tuple(measured), coordinated, tuple(notes), status)
