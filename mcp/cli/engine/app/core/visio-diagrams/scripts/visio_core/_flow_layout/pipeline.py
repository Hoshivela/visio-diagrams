"""Private flowchart orchestration. All outputs belong to one fresh candidate directory."""
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from copy import deepcopy
import json
from pathlib import Path
from time import monotonic

from .._layout_incremental.version_store import VersionStore
from .._flow_cycles import restore
from ..errors import GenerationError
from . import geometry, hierarchy, plan, render, routes


def save(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value,stream,ensure_ascii=False,allow_nan=False,indent=2)
        stream.write("\n")


class Clock:
    """Wall limits per stage, shared by all attempts. G4 also polls inside search."""
    def __init__(self, budget):
        self.budget = budget
        self.elapsed = {k:0. for k in plan.STAGES}
        self.records = []
        self.stage = None

    @contextmanager
    def run(self, name):
        self.stage = name
        start = monotonic()
        deadline = start + self.budget[name] - self.elapsed[name]

        def check():
            if monotonic() >= deadline:
                raise TimeoutError(name)

        try:
            check()
            yield check, deadline
            if name != "version":
                check()
        finally:
            seconds = monotonic()-start
            self.elapsed[name] += seconds
            self.records.append(dict(stage=name,seconds=seconds,limit=self.budget[name],
                                     exceeded=self.elapsed[name] > self.budget[name]))


def _problem(stage, exc):
    detail = getattr(exc,"diagnostic",dict(
        code="BUDGET_EXHAUSTED" if isinstance(exc,TimeoutError) else getattr(exc,"code",type(exc).__name__),
        message=str(exc)))
    return dict(stage=stage,detail=asdict(detail) if is_dataclass(detail) else detail)


def _route(state, clock, folder, scene, prior):
    edges = [e["id"] for e in scene["edges"]]
    attempts = state["attempts"] = []
    remaining = clock.budget["batch_states"]
    best = -1
    if not clock.budget["candidates"]:
        if "hierarchy" in scene:
            problem = _problem("router", TimeoutError("candidates"))
            state["diagnostics"].append(problem)
            state.update(scene=scene, routes=dict(status="PARTIAL", completed=[], unfinished=edges,
                                                   paths=deepcopy(scene["edges"]), states=0,
                                                   diagnostic=problem))
            return False
        raise TimeoutError("candidates")
    for n in range(clock.budget["candidates"]):
        work = deepcopy(scene)
        log = dict(attempt=n, completed=[], edges=[], states=0, batch_states_left=remaining)
        attempts.append(log)
        try:
            with clock.run("router") as (check,_):
                measured = routes.route(work,dict(clock.budget,batch_states=remaining),n,check,log,prior)
            with clock.run("labels") as (check,_):
                log["labels"] = routes.labels(work,measured,check)
            with clock.run("jumps"):
                log["jumps"] = routes.jumps(work)
            log["status"] = "COMPLETE"
        except (GenerationError,TimeoutError) as exc:
            log.update(status="PARTIAL",diagnostic=_problem(clock.stage,exc))
        remaining -= log["states"]
        log["unfinished"] = [k for k in edges if k not in log["completed"]]
        log["paths"] = deepcopy(work["edges"])
        save(folder/f"attempt-{n}.json",log)
        score = (len(log["completed"])+int("labels" in log)+int("jumps" in log)
                 + int(log["status"]=="COMPLETE"))
        if score>best:
            best = score
            state.update(routes=log, scene=work)
        if log["status"]=="COMPLETE":
            return True
        if log["diagnostic"]["detail"]["code"]=="BUDGET_EXHAUSTED":
            break
    state["diagnostics"].append(attempts[-1]["diagnostic"])
    return False


def _execute(folder, raw, intent, prior, clock, state, desktop):
    with clock.run("topology"):
        if isinstance(intent, dict) and isinstance(intent.get("hierarchy"), dict):
            analysis = hierarchy.analyze(raw, intent["hierarchy"], clock.budget["topology_steps"])
        else:
            analysis = plan.topology(raw,clock.budget)
        state["analysis"] = analysis
        state["model"] = analysis["model"]
    save(folder/"analysis.json",analysis)
    with clock.run("plan"):
        layout_plan = state["plan"] = plan.make_plan(analysis,intent,clock.budget)
    tree = layout_plan.get("hierarchy_plan") is not None
    if not tree or layout_plan["status"] != "COMPLETE":
        save(folder/"FlowLayoutPlan.json",layout_plan)
    if "swimlane_plan" in layout_plan:
        save(folder/"LaneLayoutPlan.json",layout_plan["swimlane_plan"])
    if tree:
        save(folder/"HierarchyLayoutPlan.json",layout_plan["hierarchy_plan"])
    if layout_plan["status"]!="COMPLETE":
        state.update(status=layout_plan["status"],diagnostics=layout_plan["diagnostics"])
        return
    with clock.run("measure"):
        if tree:
            from .tree_geometry import measure_tree
            measured = measure_tree(layout_plan, prior)
        else:
            measured = geometry.measure(layout_plan)
        state["measured"] = measured
    if tree:
        save(folder/"measurements.json", measured)
    with clock.run("layout"):
        g = state["geometry"] = geometry.layout(layout_plan,measured,previous=prior.get("geometry"))
    if tree:
        clock.records[-1]["phases"] = g.pop("_timing", {})
    save(folder/"geometry.json",g)
    if tree:
        layout_plan.update(measurements=measured["nodes"], subtrees=g.get("subtrees", {}),
                           hierarchy_id=layout_plan["flow_id"], geometry_status=g["status"],
                           level_offsets=g.get("level_offsets"), size_notes=g.get("size_notes", []),
                           spacing=g.get("strategy"), constraints=g.get("constraints"),
                           geometry_diagnostics=g["diagnostics"])
        save(folder/"FlowLayoutPlan.json",layout_plan)
        save(folder/"subtrees.json",layout_plan["subtrees"])
    if g["status"]!="COMPLETE":
        state.update(status=g["status"],diagnostics=g["diagnostics"])
        return
    with clock.run("plan"):
        source, scene = render.adapt(layout_plan,g)
    state["source"] = source
    save(folder/"source.json",source)
    routed = _route(state,clock,folder,scene,prior.get("scene"))
    if not routed:
        save(folder/"partial.json",state["scene"])
        if tree:
            save(folder/"routes.json",state["routes"])
        return
    scene = state["scene"]
    if "lane_routing" in scene:
        save(folder/"routes.json",dict(channels=scene["lane_routing"],edges=scene["edges"]))
    if "tree_routing" in scene:
        save(folder/"routes.json",dict(channels=scene["tree_routing"],edges=scene["edges"]))
        save(folder/"GeometryScene.json",scene)
    save(folder/"labels.json",state["routes"]["labels"])
    save(folder/"jumps.json",state["routes"]["jumps"])
    with clock.run("writer"):
        writer = state["writer"] = render.write(folder,scene,source)
    save(folder/"writer.json",writer)
    save(folder/"planned.json",scene)
    # Match the bytes passed to the independent native validator (including tuples).
    scene = state["scene"] = json.loads((folder/"planned.json").read_bytes())
    with clock.run("inspector"):
        report = state["inspection"] = render.quality(folder,layout_plan,scene,source,writer)
        save(folder/"offline.json",report)
    if desktop:
        with clock.run("desktop") as (_,deadline):
            report = state["inspection"] = render.quality(folder,layout_plan,scene,source,writer,deadline)
            save(folder/"native-inspection.json", report)
    save(folder/"gate.json",report["deliveryGate"])
    state["quality"] = report["deliveryGate"]["status"]
    if report["status"]=="FAIL":
        state["diagnostics"].append(dict(stage="inspector",detail=report["diagnostics"],flow=report["flow"]["issues"]))
        state["status"]="FAILED"
    elif report["status"]=="PASS" and state["quality"]=="PASS":
        state["status"]="PASS"
    else:
        state["status"]="UNKNOWN"


def load_flow(store, version_id):
    version = store.load_version(version_id)
    data = version["state"]
    if data.get("format")!="visio.private.flow-candidate/1" or data.get("status")!="PASS":
        raise ValueError("Not a verified F5 candidate")
    if "hierarchy" in data["intent"]:
        fresh = hierarchy.analyze(data["input"], data["intent"]["hierarchy"], data["budget"]["topology_steps"])
        if (fresh["status"]!="COMPLETE" or fresh!=data["analysis"]
                or fresh["model"]!=data["plan"]["hierarchy_plan"]):
            raise ValueError("Version and hierarchy differ")
    else:
        result = restore(json.dumps(data["analysis"],ensure_ascii=False))
        fresh = json.loads(result.to_json())
    if fresh["model"]!=data["model"]:
        raise ValueError("Version and topology model differ")
    return data


def generate_flow(raw, folder, *, intent=None, budget=None, desktop=False, store=None,
                  branch_id=None, parent_version_id=None, version_id=None, select=False, _candidate=None):
    """Raw topology or actual F4 analysis. Never overwrite a previous run."""
    folder = Path(folder)
    folder.mkdir(parents=True,exist_ok=False)
    clock = Clock(plan.limits(budget))
    state = dict(format="visio.private.flow-candidate/1",status="PARTIAL",quality="UNKNOWN",
                 diagnostics=[],budget=clock.budget,intent={} if intent is None else deepcopy(intent),
                 context=dict(branch=branch_id,parent=parent_version_id,candidate=folder.name))
    version = None
    started = monotonic()
    try:
        # Private two-phase review may supply geometry from an isolated comparison.
        # It never imports a quality verdict or writes through this function.
        previous = {} if _candidate is None else _candidate.get("reference", {})
        if store is not None and not isinstance(store,VersionStore):
            raise TypeError("Expected a P6 VersionStore")
        if parent_version_id is not None and store is None:
            raise ValueError("Explicit version store required for incremental layout")
        if store is not None and parent_version_id is None and store.pointers()["branch_head_version_id"].get(branch_id):
            raise ValueError("Supply the previous version for a nonempty branch")
        if parent_version_id is not None:
            with clock.run("version") as (check,_):
                previous = load_flow(store,parent_version_id)
                check()
        if isinstance(raw,dict):
            state["input"] = deepcopy(raw)
        else:
            state["input"] = json.loads(raw.to_json()) if hasattr(raw,"to_json") else raw
        save(folder/"input.json",dict(topology=state["input"],intent=state["intent"]))
        _execute(folder,raw,intent,previous,clock,state,desktop)
        if _candidate is not None:
            _candidate["state"] = state
        elif store is not None and state["status"]=="PASS":
            with clock.run("version"):
                version = store.save_version(state,branch_id=branch_id,parent_version_id=parent_version_id,
                    version_id=version_id,select=select,source="F5 flow layout",intent=json.dumps(intent or {},ensure_ascii=False),
                    statuses=dict(generation="GENERATED",structure="PASS",quality=state["quality"]),
                    artifacts={name:folder/name for name in ("flow.vsdx","preview.svg","planned.json","gate.json")})
    except (ValueError,KeyError,TypeError,OSError,GenerationError,TimeoutError) as exc:
        state["diagnostics"].append(_problem(clock.stage,exc))
        state["status"] = "PARTIAL" if isinstance(exc,TimeoutError) else "FAILED"
    receipt = dict(status=state["status"],quality=state["quality"],generation=(folder/"flow.vsdx").is_file(),
                   topology=state.get("analysis",{}).get("status"),plan=state.get("plan",{}).get("status"),
                   geometry=state.get("geometry",{}).get("status"),router=state.get("routes",{}).get("status"),
                   writer=state.get("writer",{}).get("status"),inspection=state.get("inspection",{}).get("status"),
                   diagnostics=state["diagnostics"],version=version,stages=clock.records,elapsed=clock.elapsed,
                   limits=clock.budget,seconds=monotonic()-started)
    save(folder/"receipt.json",receipt)
    return receipt
