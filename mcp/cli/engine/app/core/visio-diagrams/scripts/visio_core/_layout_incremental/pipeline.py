"""Explicit P6 versioned entry. Existing public/default generation is untouched."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from .._layout_model.budget import BudgetTracker, BudgetExceeded
from .._layout_model.grids import GridPadding
from .._layout_model.coordinates import GlobalRect
from .._layout_render.adapter import encoded,serialize
from .._layout_render.pipeline import generate_experimental,_label_backgrounds
from .._layout_render.writer_adapter import write_render_vsdx,write_render_preview
from .._layout_render.inspection import inspect_render
from ..page_fit import PagePolicy,apply_page
from .state import LayoutSnapshot,PhaseRecord
from .dependencies import (build_dependency_graph,plan_incremental,complete_plan,
    PropertyKey,Invalidation,ComputationState,DependencyDiagnostic,_task_dependencies)
from .rendering import update_render
from .routing import update_routes,channel_dependencies


def _phases(snapshot, records):
    table={p.name:p for p in snapshot.phases}; table.update({p.name:p for p in records})
    return tuple(table[k] for k in sorted(table))


def _jsonfile(path,value):
    with Path(path).open("x",encoding="utf-8") as stream:
        json.dump(serialize(value),stream,ensure_ascii=False,indent=2,allow_nan=False)


def _refine_plan(plan, routed=None):
    """Retain runtime corridor discoveries as explicit property dependencies."""
    tasks={c.id:c for c in plan.graph.computations}; seeds={"output:scene":"requested formal output generation"}
    if routed is not None:
        evidence=json.loads(routed.evidence_json)
        obstacles=tuple(PropertyKey("obstacle",key,"bounds") for key in evidence.get("changed_obstacles",()))
        for identity in routed.dirty_routes:
            key="route:"+identity
            reasons=evidence.get("route_reasons",{}).get(identity,("actual channel invalidation",))
            seeds[key]="runtime routing dependency: "+", ".join(reasons)
            tasks[key]=replace(tasks[key],reads=tuple(dict.fromkeys((*tasks[key].reads,*obstacles))))
        tracks=tuple(PropertyKey("edge",identity,"route_path") for identity in routed.dirty_routes)
        for identity in routed.dirty_labels:
            key="label:"+identity; seeds[key]="runtime label obstacle or changed-track dependency"
            tasks[key]=replace(tasks[key],reads=tuple(dict.fromkeys((*tasks[key].reads,*obstacles,*tracks))))
        for identity in evidence.get("actual_label_measurements",()):
            seeds["label-measure:"+identity]="actual missing or changed label measurement"
    graph=replace(plan.graph,computations=tuple(tasks[c.id] for c in plan.graph.computations))
    dependencies=_task_dependencies(graph); readers={}
    for task in graph.computations:
        for prop in task.reads: readers.setdefault(prop,[]).append(task.id)
    rows={s.id:s for s in plan.states}; invalidations=list(plan.invalidations)
    touched=set(plan.affected_tasks); queue=list(seeds); expanded=set()
    events=tuple(e.id for e in plan.events)
    while queue:
        key=queue.pop(0)
        if key in expanded or key not in tasks: continue
        expanded.add(key)
        reason=seeds.get(key,"downstream of observed runtime dependency")
        invalidations.append(Invalidation(key,None,events,("runtime:dependency-refinement",key),reason))
        touched.add(key)
        for output in tasks[key].writes: queue.extend(readers.get(output,()))
        queue.extend(c.id for c in graph.computations if key in c.dependencies)
    pending=set(touched); order=[]
    while pending:
        ready=[c.id for c in graph.computations if c.id in pending and not (set(dependencies[c.id]) & pending)]
        if not ready: break
        order.extend(ready); pending.difference_update(ready)
    states=[]
    for task in graph.computations:
        old=rows[task.id]
        state=old.state
        if task.id in touched:
            state="UNKNOWN" if task.id in pending else "PENDING" if any(d in touched for d in dependencies[task.id]) else "DIRTY"
        states.append(replace(old,state=state,dependencies=dependencies[task.id],event_ids=old.event_ids or (events if task.id in touched else ())))
    return replace(plan,graph=graph,states=tuple(states),invalidations=tuple(invalidations),execution_order=tuple(order),
        reused_results=tuple(k for k in plan.reused_results if k not in touched))


def _phase_data(snapshot,name):
    value=snapshot.phase(name).value
    return value if isinstance(value,dict) else {}


def _execution_outcomes(plan, original, changed=None, rendered=None, routed=None):
    """Issue a success only from concrete calls or explicitly verified reuse."""
    outcomes={}; current=changed.snapshot if changed else original
    geometry=changed.geometry_result if changed else None
    calls=tuple(geometry.actual_calls) if geometry else ()
    old_layouts={r.plan.target.id:r for r in original.geometry.layouts}
    layouts={r.plan.target.id:r for r in current.geometry.layouts}
    old_borders={b.source_block.id:b for b in original.geometry.block_geometries}
    borders={b.source_block.id:b for b in current.geometry.block_geometries}
    old_objects={(o.target.kind.value,o.target.id):o for o in original.geometry.objects}
    objects={(o.target.kind.value,o.target.id):o for o in current.geometry.objects}
    old_sizes={s.element_id:s for s in _phase_data(original,"P2").get("initial_sizes",())}
    p2=_phase_data(current,"P2")
    fresh_p2=current.phase("P2") is not original.phase("P2")
    sizes={s.element_id:s for s in (p2.get("attempted_initial_sizes",()) if fresh_p2 and current.phase("P2").status=="PARTIAL" else p2.get("initial_sizes",()))}
    p3=_phase_data(current,"P3"); old_p3=_phase_data(original,"P3")
    dimension_result=p3.get("attempted_dimensions") or p3.get("dimensions")
    new_p3=current.phase("P3") is not original.phase("P3") and dimension_result is not old_p3.get("dimensions")
    p3_goals={r.goal_id:r for r in getattr(dimension_result,"outcomes",())} if new_p3 else {}
    geo_goals={r.goal_id:r for r in getattr(current.geometry.goal_result,"records",())}
    old_geo_goals={r.goal_id:r for r in getattr(original.geometry.goal_result,"records",())}
    evidence=json.loads(routed.evidence_json) if routed else {}
    measured_labels=set(evidence.get("actual_label_measurements",()))
    label_cache=evidence.get("label_measurements",{})
    def done(key,reason,mode="EXECUTED"):
        outcomes[key]={"status":"PASS","reason":reason,"mode":mode,"dependencies_verified":True}
    def unchanged_goal(goal_id):
        goal=next((g for g in current.geometry.source_model.goals if g.id==goal_id),None)
        if goal is None: return False
        for access in goal.access:
            pair=(access.target.kind.value,access.target.id)
            before,after=old_objects.get(pair),objects.get(pair)
            for prop in access.reads|access.writes|access.protects:
                name=prop.value
                if name in ("width","height","x","y","bounds"):
                    if before is None or after is None or before.global_rect is None or after.global_rect is None: return False
                    if name=="bounds": left,right=before.global_rect,after.global_rect
                    else:
                        field={"width":"w","height":"h"}.get(name,name)
                        left,right=getattr(before.global_rect,field),getattr(after.global_rect,field)
                elif name=="offset":
                    if before is None or after is None: return False
                    left=next((f for f in original.geometry.frames if f.id==before.frame_id),None)
                    right=next((f for f in current.geometry.frames if f.id==after.frame_id),None)
                    if left is None or right is None: return False
                elif name=="internal_order":
                    left,right=old_layouts.get(access.target.id),layouts.get(access.target.id)
                    if left is None or right is None: return False
                    left,right=left.plan.members,right.plan.members
                else: return False
                if left!=right: return False
        return True
    for task in plan.graph.computations:
        key=task.id
        if key not in plan.affected_tasks or task.stage=="output": continue
        identity=key.split(":",1)[1]
        if task.stage=="measurement":
            if changed and identity in changed.measured_elements and sizes.get(identity) and sizes[identity].measured:
                done(key,"P2 initial_size returned a measured result")
        elif task.stage=="dimensions":
            prop=key.split(":",1)[0].removeprefix("dimension-")
            if changed and PropertyKey("element",identity,prop) in changed.coordinated_properties and getattr(dimension_result,"feasible",False):
                done(key,"P3 coordinated this dimension against measured minima and original writers")
            elif sizes.get(identity) is not None and sizes.get(identity)==old_sizes.get(identity):
                done(key,"Retained identical P2 minimum; this dimension's input did not change","VERIFIED_REUSE")
        elif task.stage=="goal":
            result=p3_goals.get(identity)
            geometry_outcome=geo_goals.get(identity)
            if result is not None:
                outcomes[key]={"status":"PASS" if result.status=="APPLIED" else "FAILED" if result.status=="FAILED" else "UNKNOWN",
                    "reason":"P3 Goal outcome: "+result.reason,"mode":"EXECUTED","dependencies_verified":True}
            elif geometry_outcome is not None and geometry_outcome.status in ("UNKNOWN","NOT_ATTEMPTED","FAILED","FAIL"):
                outcomes[key]={"status":"FAILED" if geometry_outcome.status in ("FAILED","FAIL") else "UNKNOWN",
                    "reason":"P4 Goal did not complete: "+geometry_outcome.message,"mode":"NOT_COMPLETED"}
            elif ("goal_binding",identity) in calls or ("goal_read",identity) in calls:
                result=geo_goals.get(identity)
                if result and result.status=="APPLIED": done(key,"P4 explicit Goal binding/read completed")
            elif unchanged_goal(identity) and (task.cache_available or identity in old_geo_goals):
                done(key,"Compared every declared Goal geometry property; retained prior result","VERIFIED_REUSE")
        elif task.stage=="decoration":
            if ("block_decoration",identity) in calls and borders.get(identity): done(key,"P4 block decoration completed")
            elif borders.get(identity) is not None and borders[identity]==old_borders.get(identity):
                done(key,"Retained identical measured Block decoration","VERIFIED_REUSE")
        elif task.stage=="layout":
            layout=layouts.get(identity)
            if geometry and layout and layout.complete:
                if any(ref.id==identity for ref in geometry.recomputed_layouts): done(key,"P4 local layout computation completed")
                elif any(ref.id==identity for ref in geometry.reused_layouts):
                    done(key,"P4 retained the exact CLEAN LocalLayout after ancestor conflict checks","VERIFIED_REUSE")
        elif task.stage=="bounds":
            border=borders.get(identity)
            if geometry and border and border.complete:
                if ("compute_block_geometry",identity) in calls: done(key,"P4 local Block boundary computed")
                elif border==old_borders.get(identity): done(key,"Local boundary inputs checked and existing Block geometry retained","VERIFIED_REUSE")
        elif task.stage in ("global","group"):
            if geometry and geometry.status=="COMPLETE":
                if key=="canvas:scene":
                    if current.geometry.natural_canvas.bounds is not None: done(key,"P4 natural canvas computed or verified unchanged","EXECUTED" if any(c[0]=="natural_bounds" for c in calls) else "VERIFIED_REUSE")
                else:
                    pair=("group",identity) if task.stage=="group" else tuple(key.split(":",2)[1:])
                    obj=objects.get(pair)
                    if obj and obj.global_rect is not None:
                        done(key,"P4 global rectangle resolved or verified identical","EXECUTED" if any(c[1]==pair[1] and c[0] in ("resolve_global","group_bounds") for c in calls) else "VERIFIED_REUSE")
        elif task.stage=="obstacle":
            if routed and routed.status=="PASS": done(key,"P5 compared actual old/new obstacle bounds in the common global frame","VERIFIED_REUSE")
        elif task.stage=="routing":
            if routed and routed.status=="PASS" and identity in (*routed.dirty_routes,*routed.reused_routes):
                done(key,"P5 route and contacts verified; "+("affected channel processed" if identity in routed.dirty_routes else "retained path unchanged"),"EXECUTED" if identity in routed.dirty_routes else "VERIFIED_REUSE")
        elif task.stage=="label_measurement":
            if routed and identity in measured_labels: done(key,"P5 measured changed or missing label text")
            elif routed and identity in label_cache: done(key,"P5 reused retained measured label metrics","VERIFIED_REUSE")
            elif routed and not next((e.get("text") for e in routed.scene["edges"] if e["id"]==identity),None):
                done(key,"Empty label requires no glyph measurement","VERIFIED_REUSE")
        elif task.stage=="labels":
            if routed and routed.status=="PASS":
                done(key,"P5 label placement completed" if identity in routed.dirty_labels else "P5 retained verified label placement","EXECUTED" if identity in routed.dirty_labels else "VERIFIED_REUSE")
        elif task.stage=="render" and rendered is not None and not rendered.diagnostics and (not key.startswith("render:edge:") or routed and routed.status=="PASS"):
            done(key,"P5 current geometry and page transform adapted to retained native render identities")
    return outcomes


def initialize_snapshot(snapshot,output_root,*,desktop=False):
    """One initial full P5 computation; subsequent edits use incremental entry."""
    options=snapshot.render_options
    report=generate_experimental(snapshot.geometry,snapshot.description,output_root,
        font_family=options.get("font_family","Microsoft YaHei"),
        canvas_padding=GridPadding(**options["canvas_padding"]) if options.get("canvas_padding") else None,
        fixed_page=GlobalRect(**options["fixed_page"]) if options.get("fixed_page") else None,desktop=desktop)
    def content(key):
        path=report["artifacts"].get(key)
        return Path(path).read_text(encoding="utf-8") if path else None
    snapshot=replace(snapshot,render_scene_json=content("scene"),render_source_json=content("source"),
        provenance_json=encoded(report.get("provenance",[])),routing_evidence_json=content("routing"),p5_report_json=encoded(report),
        phases=_phases(snapshot,(PhaseRecord("P5","AVAILABLE" if report["generation_status"]=="GENERATED" else "FAILED",report),)))
    return snapshot,report


def emit_snapshot(snapshot,output_root,*,desktop=False,diagnostics=(),execution=None,plan=None,outcomes=None,restore_exact=False):
    """Regenerate exact retained Render Scene via unchanged P5 Writer/checks."""
    folder=Path(output_root).resolve()/("p6-"+uuid4().hex); folder.mkdir(parents=True,exist_ok=False)
    report={"identity":{"runId":folder.name,"phase":"P6","experimental":True},"status":"FAILED",
        "generation_status":"FAILED","structure_status":"NOT_RUN","quality_status":"NOT_RUN",
        "inspection_status":"NOT_RUN","artifacts":{},"hashes":{},"diagnostics":list(diagnostics),"stages":{}}
    execution={} if execution is None else execution
    def save(name,value,key=None):
        path=folder/name
        try:
            _jsonfile(path,value)
            json.loads(path.read_text(encoding="utf-8"))
            if key:
                report["artifacts"][key]=str(path); report["hashes"][key]=sha256(path.read_bytes()).hexdigest()
            return path
        except Exception as error:
            report["diagnostics"].append({"code":"EVIDENCE_WRITE_FAILED","path":name,"message":str(error)})
            return None
    save("geometry.json",snapshot.geometry,"geometry")
    save("input.json",snapshot.description,"input")
    scene=snapshot.render_scene
    if scene is not None:
        try:
            source=json.loads(snapshot.render_source_json)
            if not restore_exact:
                for edge in scene["edges"]: edge.pop("_p5Background",None)
                _label_backgrounds(scene)
                config=SimpleNamespace(page_policy=PagePolicy("explicit_target",(),0.,8.,("P6.final_page_bounds",),True,True),
                                       target_width_mm=None,target_height_mm=None)
                scene["page_fit"]=apply_page(scene,source,{},config,None)
        except Exception as error:
            report["diagnostics"].append({"code":"EMISSION_PREPARATION_FAILED","message":str(error)})
            report["stages"]["preparation"]={"status":"FAILED","message":str(error)}
            scene=None
    if scene is not None:
        planned=save("scene.json",scene,"scene"); save("source.json",source,"source")
        output=folder/"drawing.vsdx"
        try:
            report["stages"]["writer"]=write_render_vsdx(deepcopy(scene),output)
        except Exception as error:
            report["stages"]["writer"]={"status":"FAILED","message":str(error)}
        if output.is_file() and report["stages"]["writer"].get("status")=="PASS":
            report["generation_status"]="GENERATED"; report["artifacts"]["vsdx"]=str(output)
            report["hashes"]["vsdx"]=sha256(output.read_bytes()).hexdigest()
        try:
            preview=write_render_preview(deepcopy(scene),folder/"preview.svg",report["hashes"].get("scene","MISSING"))
            report["stages"]["preview"]=preview; report["artifacts"]["preview"]=preview["path"]
            report["hashes"]["preview"]=preview["sha256"]
        except Exception as error: report["stages"]["preview"]={"status":"FAILED","message":str(error)}
        try:
            inspected=inspect_render(output,source,scene,planned_path=planned,desktop=desktop,
                evidence_dir=folder/"native",provenance=json.loads(snapshot.provenance_json),minimum_pt=8)
            report.update(inspection=inspected,inspection_status=inspected["status"],deliveryGate=inspected["deliveryGate"],
                structure_status=inspected["structure"]["status"],quality_status=inspected["deliveryGate"]["status"],native=inspected["native"])
            save("inspection.json",inspected,"inspection")
        except Exception as error:
            report.update(inspection_status="UNKNOWN",quality_status="UNKNOWN")
            report["diagnostics"].append({"code":"INSPECTION_FAILED","message":str(error)})
        snapshot=replace(snapshot,render_scene_json=encoded(scene))
    stage_status={"writer":report["stages"].get("writer",{}).get("status","NOT_RUN"),
        "preview":report["stages"].get("preview",{}).get("status","NOT_RUN"),
        "structure":report["structure_status"],"quality":report["quality_status"],"inspection":report["inspection_status"],
        "native":report.get("native",{}).get("status","NOT_RUN")}
    execution["output_stages"]=stage_status
    if plan is not None:
        outcomes=dict(outcomes or {})
        if scene is not None or "preparation" in report["stages"]:
            required=[stage_status[k] for k in ("writer","preview","structure","quality","inspection")]
            state="FAILED" if any(s in ("FAIL","FAILED") for s in required) or "preparation" in report["stages"] else "PASS" if all(s=="PASS" for s in required) else "UNKNOWN"
            outcomes["output:scene"]={"status":state,"reason":"Actual Writer, preview, structure and full quality gate outcomes retained separately","mode":"EXECUTED"}
        final_plan=complete_plan(plan,outcomes)
        execution.update(final_plan=serialize(final_plan),outcomes=outcomes)
        if execution.get("status") not in ("FAILED","UNKNOWN"):
            execution["status"]="PASS" if final_plan.status=="COMPLETE" else "FAILED" if final_plan.status=="FAILED" else "UNKNOWN"
        report["execution_status"]=execution["status"]
    if report["generation_status"]=="GENERATED":
        good=report["inspection_status"]=="PASS" and not report["diagnostics"] and all(s["status"]=="PASS" for s in report["stages"].values())
        report["status"]="GENERATED" if good else "DEGRADED"
    save("execution.json",execution,"execution")
    report["artifacts"]["report"]=str(folder/"receipt.json")
    if save("receipt.json",report) is None: report["artifacts"].pop("report",None)
    snapshot=replace(snapshot,p5_report_json=encoded(report),execution_json=encoded(execution),phases=_phases(snapshot,
        (PhaseRecord("P5","AVAILABLE" if report["generation_status"]=="GENERATED" else "FAILED",report),)))
    return snapshot,report,folder


def persist_output(store,snapshot,report,*,branch_id,parent_version_id=None,events=(),intent="",version_id=None,select=False,source="P6 generation",_fork=False):
    artifacts={}
    path=report.get("artifacts",{}).get("report")
    if path:
        folder=Path(path).parent
        artifacts={p.relative_to(folder).as_posix():p for p in folder.rglob("*") if p.is_file()}
    return store.save_version(snapshot,branch_id=branch_id,parent_version_id=parent_version_id,version_id=version_id,
        artifacts=artifacts,source=source,events=events,intent=intent,select=select,_fork=_fork,
        statuses={"generation":report["generation_status"],"structure":report["structure_status"],"quality":report["quality_status"]})


def create_initial_version(store,snapshot,output_root,*,branch_id,desktop=False,version_id=None,select=False):
    try:
        snapshot,report=initialize_snapshot(snapshot,output_root,desktop=desktop)
    except Exception as error:
        report={"status":"FAILED","generation_status":"FAILED","structure_status":"NOT_RUN","quality_status":"NOT_RUN",
            "inspection_status":"NOT_RUN","artifacts":{},"diagnostics":[{"code":"INITIAL_GENERATION_FAILED","message":str(error)}]}
        snapshot=replace(snapshot,p5_report_json=encoded(report),phases=_phases(snapshot,(PhaseRecord("P5","FAILED",report),)))
    metadata=persist_output(store,snapshot,report,branch_id=branch_id,version_id=version_id,select=select,source="initial generation")
    return {"metadata":metadata,"snapshot":snapshot,"report":report}


def revise_version(store,base_version_id,events,output_root,*,budget,branch_id=None,desktop=False,version_id=None,select=False):
    """Every authorized attempt has a full immutable snapshot, even failed edits."""
    from .execution import execute_changes
    loaded=store.load_version(base_version_id); snapshot=loaded["state"]
    branch=branch_id or loaded["metadata"]["branch_id"]
    fork = branch_id is None and store.pointers()["branch_head_version_id"].get(branch)!=base_version_id
    tracker=BudgetTracker(budget)
    p2=snapshot.phase("P2").value or {}
    available=["measure:"+s.element_id for s in p2.get("initial_sizes",())]
    graph=build_dependency_graph(snapshot.geometry,snapshot.description,render_scene=snapshot.render_scene,
        route_dependencies=channel_dependencies(snapshot.render_scene) if snapshot.render_scene else None,available_results=available)
    plan=plan_incremental(graph,events,base_version_id,tracker=tracker)
    diagnostics=[]; execution={"initial_plan":serialize(plan)}; current=snapshot
    refined=_refine_plan(plan); changed=rendered=routed=None
    try:
        if plan.status=="REJECTED": raise ValueError("CHANGE_PLAN_REJECTED: "+repr(serialize(plan.diagnostics)))
        changed=execute_changes(snapshot,events,tracker=tracker)
        current=changed.snapshot
        execution["geometry_execution"]={"status":changed.status,"measured_elements":serialize(changed.measured_elements),
            "coordinated_properties":serialize(changed.coordinated_properties),"diagnostics":serialize(changed.diagnostics)}
        if changed.geometry_result is not None:
            result=changed.geometry_result
            execution["geometry_execution"]["geometry_result"]={name:serialize(getattr(result,name)) for name in
                ("recomputed_layouts","reused_layouts","changed_global_refs","diagnostics","status","actual_calls","changed_local_refs")}
        if changed.status not in ("PASS","COMPLETE"):
            execution["status"]="UNKNOWN" if changed.status in ("UNKNOWN","BUDGET_EXHAUSTED") else "FAILED"
            raise ValueError("INCREMENTAL_GEOMETRY_INCOMPLETE: "+repr(serialize(changed.diagnostics)))
        rendered=update_render(snapshot,current.geometry,current.description,tracker=tracker)
        execution["render_update"]={"measured_nodes":rendered.measured_nodes,"reused_text_nodes":rendered.reused_text_nodes,
                                     "diagnostics":rendered.diagnostics}
        if rendered.diagnostics: raise ValueError("RENDER_ADAPTATION_FAILED: "+repr(rendered.diagnostics))
        routed=update_routes(snapshot,rendered.scene,tracker=tracker)
        execution["routing"]=json.loads(routed.evidence_json)
        if routed.status!="PASS":
            execution["status"]="UNKNOWN" if routed.status=="UNKNOWN" else "FAILED"
            raise ValueError("INCREMENTAL_ROUTING_INCOMPLETE: "+repr(routed.diagnostics))
        refined=_refine_plan(plan,routed)
        execution.update(budget=serialize(tracker.snapshot()),status="READY_FOR_OUTPUT")
        current=replace(current,render_scene_json=routed.scene_json,render_source_json=rendered.source_json,
            provenance_json=rendered.provenance_json,routing_evidence_json=routed.evidence_json,execution_json=encoded(execution))
    except Exception as error:
        diagnostics.append({"code":getattr(error,"code","INCREMENTAL_ATTEMPT_FAILED"),"message":str(error),
                            "status":"UNKNOWN" if isinstance(error,BudgetExceeded) else "FAIL"})
        execution.update(status="UNKNOWN" if isinstance(error,BudgetExceeded) or execution.get("status")=="UNKNOWN" else "FAILED",diagnostics=diagnostics,budget=serialize(tracker.snapshot()))
        failed_phases=[PhaseRecord("P5","NOT_EXECUTED",reason="Incremental prerequisite did not complete")]
        if rendered is not None or routed is not None:
            failed_phases.append(PhaseRecord("P5_ATTEMPT","PARTIAL",{
                "scene":routed.scene if routed is not None else rendered.scene,
                "source":json.loads(rendered.source_json) if rendered is not None else None,
                "provenance":json.loads(rendered.provenance_json) if rendered is not None else None,
                "routing":json.loads(routed.evidence_json) if routed is not None else None,
                "render_diagnostics":serialize(rendered.diagnostics) if rendered is not None else (),
                "diagnostics":diagnostics},reason="Actual partial P5 results retained; not an active deliverable Render Scene"))
        current=replace(current,render_scene_json=None,render_source_json=None,p5_report_json=None,execution_json=encoded(execution),
            phases=_phases(current,failed_phases))
    if routed is not None: refined=_refine_plan(plan,routed)
    outcomes=_execution_outcomes(refined,snapshot,changed,rendered,routed)
    execution["refined_plan"]=serialize(refined)
    execution["outcomes"]=outcomes
    execution["final_plan"]=serialize(complete_plan(refined,outcomes))
    try:
        current,report,_=emit_snapshot(current,output_root,desktop=desktop,diagnostics=diagnostics,execution=execution,plan=refined,outcomes=outcomes)
    except Exception as error:
        # A failed output location must not erase the coherent partial attempt.
        diagnostics.append({"code":"OUTPUT_ATTEMPT_FAILED","message":str(error),"status":"FAIL"})
        execution.update(status="FAILED",diagnostics=diagnostics)
        report={"status":"FAILED","generation_status":"FAILED","structure_status":"NOT_RUN","quality_status":"NOT_RUN",
                "inspection_status":"NOT_RUN","artifacts":{},"diagnostics":diagnostics,"execution_status":"FAILED"}
        current=replace(current,p5_report_json=encoded(report),execution_json=encoded(execution),
                        phases=_phases(current,(PhaseRecord("P5","FAILED",report),)))
    metadata=persist_output(store,current,report,branch_id=branch,parent_version_id=base_version_id,events=events,
        version_id=version_id,select=select,intent="; ".join(e.intent for e in events),source="incremental modification",_fork=fork)
    return {"metadata":metadata,"snapshot":current,"report":report,"execution":json.loads(current.execution_json)}


def regenerate_version(store,version_id,output_root,*,desktop=False):
    """Read and verify a historical snapshot; no selection/history mutation."""
    loaded=store.load_version(version_id)
    snapshot=loaded["state"]
    if snapshot.render_scene is None: raise ValueError("VERSION_RENDER_NOT_AVAILABLE")
    regenerated,report,folder=emit_snapshot(snapshot,output_root,desktop=desktop,restore_exact=True,
        execution={"restored_from_version_id":version_id,"source_manifest_verified":True,"layout_recomputation":"NOT_RUN"})
    return {"snapshot":regenerated,"report":report,"folder":str(folder),"restored_from_version_id":version_id}
