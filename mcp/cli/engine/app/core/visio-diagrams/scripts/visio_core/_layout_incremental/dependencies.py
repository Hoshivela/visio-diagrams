"""Private P6 property dependencies and deterministic invalidation plans.

No geometry is executed here. Potential geometry writes are separate from the
actual changed obstacle index consumed by the incremental routing adapter.
"""
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
import json

from .._layout_model.budget import BudgetExceeded
from .._layout_model.model import GeometryProperty, RefKind, Source


STATES = frozenset(("CLEAN", "DIRTY", "PENDING", "FAILED", "UNKNOWN"))
STRUCTURAL_PROPERTIES = frozenset(("members", "membership", "parent", "parent_id", "block_id", "business_group"))


def _id(value, name):
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError("Expected nonempty " + name)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True, order=True)
class PropertyKey:
    kind: str
    id: str
    property: str

    def __post_init__(self):
        for name in ("kind", "property"):
            value = getattr(self, name)
            if isinstance(value, Enum): value = value.value
            if isinstance(value, str): value = value.lower()
            object.__setattr__(self, name, value)
        for name in ("kind", "id", "property"): _id(getattr(self, name), name)

    @property
    def token(self): return self.kind + ":" + self.id + "." + self.property


AttrRef = PropertyKey


@dataclass(frozen=True)
class ChangeEvent:
    id: str
    target: PropertyKey
    before_json: str
    after_json: str
    source: Source
    base_version_id: str
    intent: str
    sequence: int
    created_at: str

    def __post_init__(self):
        for name in ("id", "base_version_id", "intent", "created_at"): _id(getattr(self, name), name)
        if type(self.target) is not PropertyKey or type(self.source) is not Source:
            raise ValueError("Events require a PropertyKey and the existing P1 Source")
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("Event sequence must be a nonnegative integer")
        stamp = datetime.fromisoformat(self.created_at.replace("Z", "+00:00"))
        if stamp.utcoffset() is None: raise ValueError("Event time must have an explicit timezone")
        # Canonical JSON provides immutable, safe value evidence; getters isolate
        # nested values from caller mutation without persisting runtime handles.
        object.__setattr__(self, "before_json", _json(json.loads(self.before_json)))
        object.__setattr__(self, "after_json", _json(json.loads(self.after_json)))

    @property
    def before(self): return json.loads(self.before_json)
    @property
    def after(self): return json.loads(self.after_json)


def create_event(id, target, before, after, *, source, base_version_id, intent, sequence, created_at):
    return ChangeEvent(id, target, _json(before), _json(after), source, base_version_id, intent, sequence, created_at)


@dataclass(frozen=True)
class Computation:
    id: str
    stage: str
    reads: tuple[PropertyKey, ...]
    writes: tuple[PropertyKey, ...]
    source: str
    dependencies: tuple[str, ...] = ()
    scope: str = "local"
    cacheable: bool = True
    dependencies_complete: bool = True
    cache_available: bool = True

    def __post_init__(self):
        for name in ("id", "stage", "source"): _id(getattr(self, name), name)
        for name in ("reads", "writes"):
            values = tuple(dict.fromkeys(getattr(self, name)))
            if any(type(v) is not PropertyKey for v in values): raise ValueError("Typed property keys required")
            object.__setattr__(self, name, values)
        object.__setattr__(self, "dependencies", tuple(dict.fromkeys(self.dependencies)))
        if self.scope not in ("local", "global"): raise ValueError("Unknown dependency scope")


@dataclass(frozen=True)
class DependencyDiagnostic:
    code: str
    object_id: str
    message: str
    status: str = "UNKNOWN"
    blocking: bool = True


@dataclass(frozen=True)
class DependencyGraph:
    computations: tuple[Computation, ...]
    known_inputs: tuple[PropertyKey, ...] = ()
    diagnostics: tuple[DependencyDiagnostic, ...] = ()
    values: tuple[tuple[PropertyKey, str], ...] = ()

    def __post_init__(self):
        for name in ("computations", "known_inputs", "diagnostics", "values"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        ids = [c.id for c in self.computations]
        if len(ids) != len(set(ids)): raise ValueError("Duplicate computation ID")

    @property
    def properties(self):
        return tuple(dict.fromkeys((*self.known_inputs, *(p for c in self.computations for p in (*c.reads, *c.writes)))))


@dataclass(frozen=True)
class Invalidation:
    computation_id: str
    property: PropertyKey | None
    event_ids: tuple[str, ...]
    path: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class ComputationState:
    id: str
    state: str
    dependencies: tuple[str, ...] = ()
    event_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class StateTransition:
    computation_id: str
    before: str
    after: str
    reason: str


@dataclass(frozen=True)
class IncrementalExecutionPlan:
    graph: DependencyGraph
    events: tuple[ChangeEvent, ...]
    changed_properties: tuple[PropertyKey, ...]
    states: tuple[ComputationState, ...]
    execution_order: tuple[str, ...]
    reused_results: tuple[str, ...]
    invalidations: tuple[Invalidation, ...]
    diagnostics: tuple[DependencyDiagnostic, ...]
    status: str
    transitions: tuple[StateTransition, ...] = ()
    budget: object = None
    stop_reason: str | None = None

    def state_of(self, id): return next(row.state for row in self.states if row.id == id)
    @property
    def affected_tasks(self): return tuple(dict.fromkeys(row.computation_id for row in self.invalidations))
    @property
    def affected_route_ids(self): return tuple(x[6:] for x in self.affected_tasks if x.startswith("route:"))
    @property
    def affected_label_ids(self): return tuple(x[6:] for x in self.affected_tasks if x.startswith("label:"))
    def with_results(self, outcomes): return complete_plan(self, outcomes)


def _task_dependencies(graph):
    """Stage boundaries break read/write feedback; P3 coordinates same-stage claims.

    Explicit Goal dependencies remain authoritative. Same-property Goals do not
    acquire an invented evaluation order from their IDs or reference order.
    """
    rank = {"measurement":0, "dimensions":1, "goal":2, "decoration":2,
            "layout":3, "bounds":4, "global":5, "group":6, "obstacle":6,
            "routing":7, "label_measurement":0, "labels":8, "render":9, "output":10}
    result = {c.id:list(c.dependencies) for c in graph.computations}
    for consumer in graph.computations:
        for producer in graph.computations:
            if (producer.id != consumer.id and set(producer.writes) & set(consumer.reads)
                    and rank.get(producer.stage,99) < rank.get(consumer.stage,99)):
                result[consumer.id].append(producer.id)
    return {key:tuple(dict.fromkeys(value)) for key,value in result.items()}


def plan_incremental(graph, events, base_version_id, *, tracker=None):
    """Compute a finite property closure and an honest deterministic task plan."""
    if type(graph) is not DependencyGraph: raise ValueError("DependencyGraph required")
    events = tuple(sorted(events, key=lambda e:(e.sequence,e.id)))
    if any(type(e) is not ChangeEvent for e in events): raise ValueError("ChangeEvent required")
    notes = list(graph.diagnostics)
    if len({e.id for e in events}) != len(events) or len({e.sequence for e in events}) != len(events):
        notes.append(DependencyDiagnostic("DUPLICATE_EVENT", "events", "Event IDs and sequence values must be unique", "FAILED"))
    for event in events:
        if event.base_version_id != base_version_id:
            notes.append(DependencyDiagnostic("STALE_BASE_VERSION", event.id, "Event does not target this selected base version", "FAILED"))
        if event.target.property in STRUCTURAL_PROPERTIES:
            notes.append(DependencyDiagnostic("STRUCTURAL_CHANGE_REQUIRES_EXPLICIT_WORKFLOW", event.id,
                         "Block membership and parenting cannot change through ordinary geometry events", "FAILED"))
    tasks = {c.id:c for c in graph.computations}
    dependencies = _task_dependencies(graph)
    supplied_properties=set(graph.known_inputs) | {p for c in graph.computations for p in c.writes}
    missing_inputs={c.id:tuple(p for p in c.reads if p not in supplied_properties) for c in graph.computations}
    values = dict(graph.values)
    for event in events:
        if event.target in values and values[event.target] != event.before_json:
            notes.append(DependencyDiagnostic("STALE_PROPERTY_VALUE", event.id, "Event before-value does not match the base or preceding event", "FAILED"))
        values[event.target] = event.after_json
    initial = {c.id: "CLEAN" if c.cacheable and c.cache_available and c.dependencies_complete and not missing_inputs[c.id] else "UNKNOWN"
               for c in graph.computations}
    if any(n.status == "FAILED" for n in notes):
        return IncrementalExecutionPlan(graph,events,(),tuple(ComputationState(c.id,initial[c.id],dependencies[c.id]) for c in graph.computations),
                     (),tuple(k for k,v in initial.items() if v=="CLEAN"),(),tuple(notes),"REJECTED")
    readers = {}
    for task in graph.computations:
        for key in task.reads: readers.setdefault(key,[]).append(task.id)
    explicit_dependents = {}
    for task in graph.computations:
        for dep in task.dependencies: explicit_dependents.setdefault(dep,[]).append(task.id)
    known = set(graph.properties)
    changed = tuple(dict.fromkeys(e.target for e in events if e.before_json != e.after_json))
    queue = deque()
    for event in events:
        if event.before_json == event.after_json: continue
        if event.target not in known:
            notes.append(DependencyDiagnostic("DEPENDENCY_INFORMATION_MISSING", event.id,
                         "No declared dependency for "+event.target.token))
        queue.append((event.target,(event.id,),("event:"+event.id,event.target.token),None))
    invalidations, touched, seen, activated = [], set(), set(), set()
    unknown = set()
    stopped = None
    def invalidate(task_id, key, event_ids, path, reason):
        activation=(task_id,event_ids)
        if activation in activated: return
        activated.add(activation)
        touched.add(task_id)
        task = tasks[task_id]
        invalidations.append(Invalidation(task_id,key,event_ids,(*path,task_id),reason))
        if not task.dependencies_complete or missing_inputs[task_id]:
            unknown.add(task_id)
            notes.append(DependencyDiagnostic("DEPENDENCY_INFORMATION_MISSING",task_id,
                         "Dependencies are incomplete; conservatively recompute this result and its downstream"))
        for output in task.writes:
            queue.append((output,event_ids,(*path,task_id,output.token),task_id))
        for dependent in explicit_dependents.get(task_id,()):
            invalidate(dependent,None,event_ids,(*path,task_id),"explicit computation dependency")
    try:
        while queue:
            if tracker: tracker.check()
            key, event_ids, path, origin = queue.popleft()
            if (key,event_ids) in seen: continue
            seen.add((key,event_ids))
            for task_id in readers.get(key,()):
                invalidate(task_id,key,event_ids,path,"declared property read")
        # An unknown source property cannot justify CLEAN output. Restrict the
        # conservative fallback to known local consumers for that owner first;
        # only a truly unknown owner requires every non-measurement downstream.
        for event in events:
            if event.target in known or event.before_json == event.after_json: continue
            related = [c.id for c in graph.computations if any(p.kind==event.target.kind and p.id==event.target.id for p in c.reads)]
            if not related: related = [c.id for c in graph.computations if c.stage not in ("measurement","dimensions","label_measurement")]
            for task_id in related:
                invalidate(task_id,event.target,(event.id,),("event:"+event.id,event.target.token),"unknown property; conservative related downstream")
                unknown.add(task_id)
        while queue:
            if tracker: tracker.check()
            key, event_ids, path, origin = queue.popleft()
            if (key,event_ids) in seen: continue
            seen.add((key,event_ids))
            for task_id in readers.get(key,()): invalidate(task_id,key,event_ids,path,"downstream of conservative invalidation")
    except BudgetExceeded as exc:
        stopped = exc.code
        notes.append(DependencyDiagnostic(exc.code,"plan",str(exc)))
        # Unvisited computations cannot be declared safe after interrupted graph
        # traversal. Preserve prior results but mark the remaining plan UNKNOWN.
        unknown.update(tasks)
    missing = {c.id for c in graph.computations if any(dep not in tasks for dep in dependencies[c.id])}
    unknown.update(missing & touched)
    for task_id in sorted(missing & touched):
        notes.append(DependencyDiagnostic("MISSING_COMPUTATION_DEPENDENCY",task_id,"An explicit upstream computation is absent"))
    pending = set(touched)
    ordered = []
    while pending:
        ready = [c.id for c in graph.computations if c.id in pending and not (set(dependencies[c.id]) & pending)]
        if not ready:
            unknown.update(pending)
            notes.append(DependencyDiagnostic("DEPENDENCY_CYCLE", ",".join(sorted(pending)), "Execution dependencies are cyclic; no arbitrary order was invented"))
            break
        ordered.extend(ready)
        pending.difference_update(ready)
    causes = {task_id:tuple(dict.fromkeys(e for row in invalidations if row.computation_id==task_id for e in row.event_ids)) for task_id in touched}
    states = []
    for c in graph.computations:
        state = initial[c.id]
        if c.id in unknown: state="UNKNOWN"
        elif c.id in touched: state="PENDING" if any(dep in touched for dep in dependencies[c.id]) else "DIRTY"
        states.append(ComputationState(c.id,state,dependencies[c.id],causes.get(c.id,())))
    status = "BUDGET_EXHAUSTED" if stopped else "UNKNOWN" if unknown & touched or any(e.target not in known for e in events) else "READY"
    return IncrementalExecutionPlan(graph,events,changed,tuple(states),tuple(ordered),
                tuple(s.id for s in states if s.id not in touched and s.state=="CLEAN"),
                tuple(invalidations),tuple(notes),status,budget=tracker.snapshot() if tracker else None,stop_reason=stopped)


plan_changes = plan_incremental


def complete_plan(plan, outcomes):
    """Advance only actual executed results; unsuccessful upstream blocks CLEAN."""
    rows = {s.id:s for s in plan.states}
    transitions, notes = list(plan.transitions), list(plan.diagnostics)
    touched = set(plan.affected_tasks)
    tasks = {c.id:c for c in plan.graph.computations}
    supplied=set(plan.graph.known_inputs) | {p for c in plan.graph.computations for p in c.writes}
    for task_id in outcomes:
        if task_id not in rows or task_id not in touched:
            raise ValueError("Cannot overwrite an unaffected or unknown computation: "+task_id)
    for task_id in plan.execution_order:
        if task_id not in outcomes: continue
        outcome = outcomes[task_id]
        detail = outcome if isinstance(outcome,dict) else {"status":outcome}
        state = {"PASS":"CLEAN", "COMPLETE":"CLEAN", "FAIL":"FAILED", "NOT_RUN":"PENDING"}.get(detail["status"],detail["status"])
        if state not in STATES: raise ValueError("Unknown execution state")
        previous = rows[task_id]
        if state == "CLEAN":
            blocked = [dep for dep in previous.dependencies if dep not in rows or rows[dep].state != "CLEAN"]
            if blocked:
                state = "PENDING"
                notes.append(DependencyDiagnostic("UPSTREAM_NOT_CLEAN",task_id,"Unsuccessful upstream: "+", ".join(blocked)))
            elif ((not tasks[task_id].dependencies_complete or any(p not in supplied for p in tasks[task_id].reads)
                   or any(row.computation_id==task_id and row.reason.startswith("unknown property") for row in plan.invalidations))
                  and not detail.get("dependencies_verified",False)):
                state="UNKNOWN"
                notes.append(DependencyDiagnostic("UNVERIFIED_DEPENDENCIES",task_id,"Fresh result needs verified conservative dependencies before it is reusable"))
        rows[task_id]=replace(previous,state=state)
        transitions.append(StateTransition(task_id,previous.state,state,detail.get("reason","actual execution outcome")))
    status = ("FAILED" if any(rows[key].state=="FAILED" for key in touched) else
              "COMPLETE" if all(rows[key].state=="CLEAN" for key in touched) and plan.status!="REJECTED" else
              "PARTIAL")
    return replace(plan,states=tuple(rows[s.id] for s in plan.states),transitions=tuple(transitions),
                   diagnostics=tuple(notes),status=status)


def build_dependency_graph(geometry, description, render_scene=None, route_dependencies=None, *, available_results=()):
    """Describe current P1-P5 reads; Group references never become containment.

    ``route_dependencies`` maps each edge ID to actual relevant obstacle keys,
    or {"route": keys, "label": keys}. Missing indexes are UNKNOWN and read all
    possible obstacle bounds conservatively. Routing is finalized after actual
    geometry comparison; this graph's parent-layout writes are potential writes.
    """
    model=geometry.source_model
    rows=[]; inputs=[]; notes=[]; values=[]
    available=set(available_results)
    key=lambda kind,id,p:PropertyKey(kind,id,p)
    def add(id,stage,reads,writes,source,**options):
        rows.append(Computation(id,stage,tuple(reads),tuple(writes),source,**options))
    def inp(kind,id,p,value=None,record=False):
        result=key(kind,id,p); inputs.append(result)
        if record: values.append((result,_json(value)))
        return result
    elements={e.id:e for e in model.elements}; blocks={b.id:b for b in model.blocks}
    global_rebalance=inp("scene",model.id,"rebalance",False,True)
    layouts={layout.plan.target.id:layout for layout in geometry.layouts}
    descriptions={n["id"]:n for n in description.get("nodes",())}
    for e in model.elements:
        ctx=[inp("element",e.id,"text",e.content,True)]
        ctx += [inp("element",e.id,p) for p in ("font","font_family","font_size","bold","measurement_context")]
        measured=key("element",e.id,"measurement")
        add("measure:"+e.id,"measurement",ctx,[measured],"P2 MeasurementSession.measure / initial_size",cache_available="measure:"+e.id in available)
        for p in ("width","height"):
            dim=inp("element",e.id,p)
            add("dimension-"+p+":"+e.id,"dimensions",[measured],[dim],"P2 initial_size and P3 dimension overlay")
        for p in ("x","y","style"): inp("element",e.id,p)
    completed_goals={g for item in geometry.dimension_overlay.values for g in item.goal_ids}
    if geometry.goal_result:
        completed_goals.update(r.goal_id for r in geometry.goal_result.records if r.status in ("APPLIED","READ","COMPLETE"))
    for goal in model.goals:
        reads=[]; writes=[]
        for access in goal.access:
            # A direct property edit must revisit competing writers/protectors
            # through the original P3 coordinator, not bypass their claims.
            for p in sorted(access.reads | access.writes | access.protects,key=lambda p:p.value):
                reads.append(key(access.target.kind.value,access.target.id,p.value))
                if p.value in ("x","y","bounds"):
                    # P4 GoalGeometry evaluates these in scene coordinates;
                    # an ancestor Offset can change them without a local edit.
                    reads.append(key(access.target.kind.value,access.target.id,"global_"+p.value))
            for p in sorted(access.writes,key=lambda p:p.value): writes.append(key(access.target.kind.value,access.target.id,p.value))
        reads += [key("goal",d.goal_id,"result") for d in goal.dependencies]
        writes.append(key("goal",goal.id,"result"))
        add("goal:"+goal.id,"goal",reads,writes,"P1 Goal.access / GoalDependency; same-property writes use P3 coordination",
            dependencies=tuple("goal:"+d.goal_id for d in goal.dependencies),cache_available=goal.id in completed_goals,
            dependencies_complete=bool(goal.access) or bool(goal.dependencies))
    for block in model.blocks:
        style_inputs=[inp("block",block.id,"title",block.title,True),inp("block",block.id,"style")]
        decoration=key("block",block.id,"decoration")
        add("decoration:"+block.id,"decoration",style_inputs,[decoration],"P4 prepare_block, measured title and nested spacing")
        intent=[global_rebalance,*[inp("block",block.id,p) for p in ("internal_order","layout","direction","padding","target_width","target_height","gap_x","gap_y","adjustable","rebalance")]]
        inp("block",block.id,"offset")
        inp("block",block.id,"x"); inp("block",block.id,"y")
        members=block.members
        dims=[key(m.kind.value,m.id,p) for m in members for p in (("width","height","bounds") if m.kind is RefKind.BLOCK else ("width","height"))]
        layout_result=key("block",block.id,"local_layout")
        # Parent composition may change child offsets only when its actual
        # conflict check proves a move. These are potential writes in this plan.
        local_writes=[key(m.kind.value,m.id,p) for m in members for p in (("offset",) if m.kind is RefKind.BLOCK else ("x","y"))]
        add("layout:"+block.id,"layout",[*intent,*dims,decoration],[layout_result,*local_writes],
            "P4 LayoutPlan/materialize_layout; prior CLEAN child local layouts retained",
            cache_available=block.id in layouts,
            dependencies=tuple("bounds:"+m.id for m in members if m.kind is RefKind.BLOCK))
        member_geometry=[key(m.kind.value,m.id,p) for m in members for p in (("offset","bounds") if m.kind is RefKind.BLOCK else ("x","y","width","height"))]
        add("bounds:"+block.id,"bounds",[layout_result,decoration,*member_geometry],
            [key("block",block.id,p) for p in ("bounds","width","height")],"P4 compute_block_geometry / actual local member bounds")
    def offsets(kind,id):
        current=id if kind=="block" else elements[id].block_id
        found=[]
        while current is not None:
            found.append(key("block",current,"offset")); current=blocks[current].parent_id
        return found
    global_keys=[]
    for kind,items in (("element",model.elements),("block",model.blocks)):
        for obj in items:
            for axis in ("x","y"):
                add("global-"+axis+":"+kind+":"+obj.id,"global",[key(kind,obj.id,axis),*offsets(kind,obj.id),*([key(kind,obj.id,"bounds")] if kind=="block" else [])],
                    [key(kind,obj.id,"global_"+axis)],"P4 CoordinateFrame/FrameHierarchy; axis-specific transform",scope="global")
            bound=key(kind,obj.id,"global_bounds"); global_keys.append(bound)
            add("global-bounds:"+kind+":"+obj.id,"global",[key(kind,obj.id,p) for p in (("global_x","global_y","width","height","bounds") if kind=="block" else ("global_x","global_y","width","height"))],
                [bound],"P4 global rectangle from global origin and unchanged dimensions",scope="global",
                dependencies=("global-x:"+kind+":"+obj.id,"global-y:"+kind+":"+obj.id))
    for group in model.groups:
        reads=[key(member.kind.value,member.id,"global_bounds") for member in group.members]
        if group.goal_id: reads.append(key("goal",group.goal_id,"result"))
        add("group:"+group.id,"group",reads,[key("group",group.id,"global_bounds")],
            "P1 computational Group references / P4 virtual group envelope",scope="global")
    canvas=inp("page","page","bounds")
    add("canvas:scene","global",global_keys,[canvas],"P4 natural_bounds; no reverse local dependency",scope="global",
        dependencies=tuple("global-bounds:"+kind+":"+obj.id for kind,items in (("element",model.elements),("block",model.blocks)) for obj in items))
    # P5 obstacle IDs are render identities. Link their real provenance rather
    # than treating a corridor index as an unexplained external dependency.
    for node in (render_scene or {}).get("nodes",()):
        if node.get("_p5Block"):
            block_id=node["_p5Block"]["id"]
            obstacle_ids=("__heading_"+node["id"],"block-border:"+node["id"])
            reads=(key("block",block_id,"global_bounds"),key("block",block_id,"decoration"))
        elif node.get("_p5Title"):
            block_id=node["_p5Title"]["blockId"]
            obstacle_ids=(node["id"],)
            reads=(key("block",block_id,"global_bounds"),key("block",block_id,"decoration"))
        elif node["id"] in elements:
            obstacle_ids=(node["id"],)
            reads=(key("element",node["id"],"global_bounds"),)
        else:
            obstacle_ids=(node["id"],)
            reads=tuple(global_keys)
        for obstacle_id in obstacle_ids:
            add("obstacle:"+obstacle_id,"obstacle",reads,[key("obstacle",obstacle_id,"bounds")],
                "P5 routing_obstacles and label-outline provenance from P4 global geometry",scope="global",
                dependencies_complete=bool(node.get("_p5Block") or node.get("_p5Title") or node["id"] in elements))
    actual_edges={e["id"]:e for e in (render_scene or {}).get("edges",())}
    for edge in description.get("edges",()):
        id=edge["id"]
        original=[inp("edge",id,p) for p in ("from","to","from_port","to_port","from_fraction","to_fraction","route","route_policy")]
        # Native old spelling remains supported as an explicit event key.
        original += [inp("edge",id,p) for p in ("fromport","toport","fromfraction","tofraction")]
        original += [key("element",edge[end],"global_bounds") for end in ("from","to")]
        known=route_dependencies is not None and id in route_dependencies
        dependencies=route_dependencies.get(id,()) if known else global_keys
        if isinstance(dependencies,dict): route_deps=dependencies.get("route",()); label_deps=dependencies.get("label",route_deps)
        else: route_deps=label_deps=dependencies
        path=key("edge",id,"route_path")
        add("route:"+id,"routing",[*original,*route_deps],[path],
            "P5 real endpoints/ports plus actual global obstacle/channel dependency index",scope="global",
            dependencies_complete=known,cache_available=bool(actual_edges.get(id,{}).get("routePoints")))
        label_input=[inp("edge",id,p) for p in ("label_text","label_style")]
        measurement=key("edge",id,"label_measurement")
        add("label-measure:"+id,"label_measurement",label_input,[measurement],"P5 old Edge Label text and font measurement",
            cache_available=bool(actual_edges.get(id,{}).get("label")) or not edge.get("text"))
        label=key("edge",id,"label_position")
        add("label:"+id,"labels",[path,measurement,*label_deps],[label],"P5 actual route-dependent label placement and obstacles",
            dependencies_complete=known,cache_available=bool(actual_edges.get(id,{}).get("label")) or not edge.get("text"))
        add("render:edge:"+id,"render",[path,label,canvas],[key("edge",id,"render")],"P5 central page transform; logical routes remain global",scope="global")
    for kind,items in (("element",model.elements),("block",model.blocks)):
        for obj in items:
            extras=[key(kind,obj.id,p) for p in (("text","font","style") if kind=="element" else ("title","decoration","style"))]
            add("render:"+kind+":"+obj.id,"render",[key(kind,obj.id,"global_bounds"),canvas,*extras],
                [key(kind,obj.id,"render")],"P5 Render Scene from retained P4 geometry and source style",scope="global")
    add("output:scene","output",[p for row in rows if row.stage=="render" for p in row.writes],
        [key("artifact","scene","output")],"P5 Writer / preview / Inspector / full G1-G5",scope="global",cacheable=False)
    return DependencyGraph(tuple(rows),tuple(dict.fromkeys(inputs)),tuple(notes),tuple(values))
