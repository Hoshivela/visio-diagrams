"""Reuse proven routes/labels; recompute only affected channels using old solvers."""
from copy import deepcopy
from dataclasses import dataclass
import json

from .._layout_model.coordinates import LegacyPoint, LegacyRect
from .._layout_model.budget import BudgetExceeded
from .._layout_render.adapter import encoded, serialize
from .._layout_render.routing_adapter import routing_obstacles, _label_obstacles
from ..routing import route_auto
from ..edge_labels import measure_labels, place_labels, fit_fixed_label,route_tracks,ownership
from ..scene import route_checks, check_track_contacts
from ..text_layout import WindowsFont
from ..errors import GenerationError
from .rendering import transform_of


@dataclass(frozen=True)
class RouteUpdate:
    scene_json: str
    evidence_json: str
    dirty_routes: tuple
    dirty_labels: tuple
    reused_routes: tuple
    reused_labels: tuple
    diagnostics: tuple
    status: str

    @property
    def scene(self): return json.loads(self.scene_json)


def _global_rect(rect,transform):
    return transform.inverse_rectangle(LegacyRect(*(rect[k] for k in ("x","y","w","h"))))


def _intersects(a,b):
    return a[0]<=b[2] and b[0]<=a[2] and a[1]<=b[3] and b[1]<=a[3]


def _segments(points,margin=.10):
    return [(min(a[0],b[0])-margin,min(a[1],b[1])-margin,max(a[0],b[0])+margin,max(a[1],b[1])+margin)
            for a,b in zip(points,points[1:])]


def _box(rect): return (rect.x,rect.y,rect.x+rect.w,rect.y+rect.h)


def _same_rect(a,b):
    if a is None or b is None: return a is b
    return all(abs(getattr(a,k)-getattr(b,k))<=1e-9 for k in ("x","y","w","h"))


def _label_boxes(scene,transform):
    # Four outlines share one ID, so preserve every side instead of using ID keys.
    return [_global_rect(n,transform) for n in _label_obstacles(scene,routing_obstacles(scene))]


def channel_dependencies(scene):
    """Existing path corridors only; moved-into-corridor obstacles are tested later."""
    from .dependencies import PropertyKey
    result={}
    for edge in scene["edges"]:
        regions=_segments(edge.get("routePoints",()))
        result[edge["id"]]=tuple(PropertyKey("obstacle",str(n["id"]),"bounds") for n in routing_obstacles(scene)
            if any(_intersects(region,(n["x"],n["y"],n["x"]+n["w"],n["y"]+n["h"])) for region in regions))
    return result


def update_routes(snapshot, scene, *, tracker):
    old=snapshot.render_scene; work=deepcopy(scene); diagnostics=[]; reasons={}
    ot,nt=transform_of(old),transform_of(work)
    old_edges={e["id"]:e for e in old["edges"]}; old_nodes={n["id"]:n for n in old["nodes"]}
    new_nodes={n["id"]:n for n in work["nodes"]}
    blockers=routing_obstacles(work); label_blockers=_label_obstacles(work,blockers)
    before_obstacles={n["id"]:_global_rect(n,ot) for n in routing_obstacles(old)}
    after_obstacles={n["id"]:_global_rect(n,nt) for n in blockers}
    changed_obstacles={key for key in before_obstacles.keys()|after_obstacles.keys()
                       if not _same_rect(before_obstacles.get(key),after_obstacles.get(key))}
    changed_boxes=[_box(table[k]) for k in changed_obstacles for table in (before_obstacles,after_obstacles) if k in table]
    old_label_boxes,new_label_boxes=_label_boxes(old,ot),_label_boxes(work,nt)
    changed_label_boxes=[_box(r) for r in old_label_boxes if not any(_same_rect(r,n) for n in new_label_boxes)]
    changed_label_boxes.extend(_box(r) for r in new_label_boxes if not any(_same_rect(r,n) for n in old_label_boxes))
    dirty_routes=set(); dirty_labels=set(); measured_ids=[]; routed_ids=[]; completed_routes=[]; fixed_validated=[]
    previous_evidence=json.loads(snapshot.routing_evidence_json or "{}")
    measured=deepcopy(previous_evidence.get("label_measurements",{}))
    authored=deepcopy(work["edges"])
    originals={e["id"]:e for e in authored}
    old_ownership=deepcopy(old.get("_labelOwnership",{}))
    for i,edge in enumerate(work["edges"]):
        key=edge["id"]; prior=old_edges.get(key)
        reason=[]
        if prior is None or not prior.get("routePoints"):
            reason.append("MISSING_PATH_DEPENDENCY_UNKNOWN")
        else:
            points=[ot.inverse_point(LegacyPoint(*p)) for p in prior["routePoints"]]
            global_points=[(p.x,p.y) for p in points]
            for end in ("from","to"):
                if edge[end]!=prior[end] or not _same_rect(_global_rect(old_nodes[prior[end]],ot),_global_rect(new_nodes[edge[end]],nt)):
                    reason.append("ENDPOINT_GEOMETRY_CHANGED")
            for name in ("fromPort","toPort","fromFraction","toFraction","fixedRoute"):
                # Compare source intent, not old automatically selected ports.
                original_old=next((e for e in snapshot.description["edges"] if e["id"]==key),{})
                source_key="route" if name=="fixedRoute" else name
                new_value=edge.get(name)
                if new_value != original_old.get(source_key): reason.append("AUTHORED_"+name+"_CHANGED")
            if any(_intersects(region,box) for region in _segments(global_points) for box in changed_boxes):
                reason.append("OBSTACLE_CHANNEL_CHANGED")
            if work.get("_p6RoutingAttempts",{}).get(key,0)!=old.get("_p6RoutingAttempts",{}).get(key,0):
                reason.append("ROUTING_POLICY_CHANGED")
            merged=deepcopy(prior); merged.update(edge)
            if "fixedRoute" not in edge: merged.pop("fixedRoute",None)
            merged["routePoints"]=[[p.x,p.y] for p in nt.path(points)]
            if prior.get("label"):
                global_label=_global_rect(prior["label"],ot)
                mapped=nt.rectangle(global_label)
                merged["label"]={"x":mapped.x,"y":mapped.y,"w":mapped.w,"h":mapped.h}
                if any(_intersects(_box(global_label),box) for box in changed_label_boxes): dirty_labels.add(key)
            if edge.get("text","")!=prior.get("sourceText",prior.get("text","")) or any(
                    edge.get(k,d)!=prior.get(k,d) for k,d in (("fontSize",10),("bold",False))):
                dirty_labels.add(key); measured.pop(key,None); merged.pop("sourceText",None)
            else:
                merged["text"]=prior.get("text","")
            if not reason:
                merged["fixedRoute"]=deepcopy(merged["routePoints"])
            else:
                for name in ("fromPort","toPort","fromFraction","toFraction"):
                    if name not in edge: merged.pop(name,None)
            edge=merged; work["edges"][i]=edge
        if reason:
            dirty_routes.add(key); dirty_labels.add(key); reasons[key]=sorted(set(reason))
        if key in dirty_labels and "label" not in originals[key]: edge.pop("label",None)
    def finish(status):
        evidence={"dirty_routes":sorted(dirty_routes),"dirty_labels":sorted(dirty_labels),
                  "route_reasons":reasons,"changed_obstacles":sorted(changed_obstacles),
                  "actual_routing_calls":routed_ids,"actual_label_measurements":measured_ids,
                  "completed_routes":completed_routes,"validated_fixed_routes":fixed_validated,
                  "pending_routes":sorted(dirty_routes-set(completed_routes)-set(fixed_validated)),
                  "label_measurements":measured,"diagnostics":diagnostics,
                  "coordinate_rebase":"P5 page -> P4 global inches -> new P5 page; no logical reroute for page-only changes"}
        return RouteUpdate(encoded(work),encoded(evidence),tuple(sorted(dirty_routes)),tuple(sorted(dirty_labels)),
            tuple(sorted(set(old_edges)-dirty_routes)),tuple(sorted(e["id"] for e in work["edges"] if e.get("text") and e["id"] not in dirty_labels)),
            tuple(diagnostics),status)
    try:
        tracker.check()
        if len(work["nodes"])>40 or len(work["edges"])>80: raise ValueError("ROUTER_CAPACITY: 40 render nodes / 80 edges")
        with WindowsFont(work["fontFamily"]) as font:
            needing=[e for e in work["edges"] if e.get("text") and e["id"] in dirty_labels and e["id"] not in measured]
            if needing:
                tracker.consume_evaluation(); measured.update(measure_labels(needing,font)); measured_ids.extend(e["id"] for e in needing)
            for edge in work["edges"]:
                if edge["id"] in dirty_labels and edge.get("label"): fit_fixed_label(font,edge)
        if dirty_routes:
            policies=work.get("_p6RoutingAttempts",{})
            attempts={policies.get(key,0) for key in dirty_routes}
            if len(attempts)>1: raise ValueError("MIXED_ROUTING_POLICY_UNSUPPORTED: existing Router uses one ordering per invocation")
            attempt=next(iter(attempts))
            if type(attempt) is not int or attempt not in (0,1,2): raise ValueError("INVALID_ROUTING_POLICY")
            # The old router copies its edge list and does not return partial
            # work on an exception. Use its existing ordering callback, then
            # commit one solved edge at a time. CLEAN and already completed
            # paths remain reservations; a failed later edge cannot erase them.
            class OrderReady(Exception): pass
            order=[]
            def ordered(ids):order.extend(ids);raise OrderReady()
            try:route_auto(work,blockers,measured,attempt,checkpoint=tracker.check,order_key=ordered)
            except OrderReady:pass
            table={e["id"]:e for e in work["edges"]}
            reserved=[deepcopy(e) for e in work["edges"] if e.get("fixedRoute")]
            for edge in reserved:
                if edge["id"] in dirty_routes:
                    edge["routePoints"]=deepcopy(edge["fixedRoute"])
                    route_checks(edge,new_nodes,blockers,work["page"])
                    table[edge["id"]].update(deepcopy(edge));fixed_validated.append(edge["id"])
            for key in order:
                edge=table[key]
                if edge.get("fixedRoute"):continue
                def observe(kind,count=1):
                    if kind=="routingEdges":
                        tracker.consume_evaluation();routed_ids.append(key)
                candidate=dict(work,edges=[*reserved,deepcopy(edge)])
                solved=route_auto(candidate,blockers,measured,attempt,checkpoint=tracker.check,observe=observe)
                actual=next(e for e in solved["edges"] if e["id"]==key)
                edge.update(deepcopy(actual));completed_routes.append(key)
                reserved.append(dict(deepcopy(actual),fixedRoute=deepcopy(actual["routePoints"])))
            work["_routingValidation"]={"algorithm":"Existing route_auto ordering and per-edge solver; completed paths reserved",
                                       "plannedEdges":len(work["edges"]),"completedIncrementalRoutes":list(completed_routes)}
        # Clean paths are reservations, never disposable initial suggestions.
        for edge in work["edges"]:
            route_checks(edge,new_nodes,blockers,work["page"])
            if edge["id"] not in dirty_routes:
                assert edge["routePoints"]==edge["fixedRoute"],"CLEAN route was changed"
            if "fixedRoute" not in originals[edge["id"]]: edge.pop("fixedRoute",None)
        check_track_contacts(work["edges"])
        # A changed path can obstruct an otherwise unchanged label. This is a
        # real geometric dependency, not an unrelated-edge invalidation.
        changed_tracks=[r for e in work["edges"] if e["id"] in dirty_routes for r in _segments(e["routePoints"],.03)]
        all_tracks=route_tracks(work["edges"],tracker.check)
        for edge in work["edges"]:
            label=edge.get("label")
            if label and edge["id"] not in dirty_labels and (any(_intersects(
                    (label["x"],label["y"],label["x"]+label["w"],label["y"]+label["h"]),r) for r in changed_tracks)
                    or dirty_routes and ownership(edge,all_tracks,None,tracker.check)["ambiguous"]):
                dirty_labels.add(edge["id"])
                if "label" not in originals[edge["id"]]: edge.pop("label",None)
        needing=[e for e in work["edges"] if e.get("text") and e["id"] in dirty_labels and e["id"] not in measured]
        if needing:
            with WindowsFont(work["fontFamily"]) as font:
                tracker.consume_evaluation(); measured.update(measure_labels(needing,font)); measured_ids.extend(e["id"] for e in needing)
        if dirty_labels:
            tracker.consume_evaluation()
            work["_labelOwnership"]=place_labels(work,None,label_blockers,measured,compatible=False,
                                                 authored_edges=authored,checkpoint=tracker.check)
        else: work["_labelOwnership"]=old_ownership
        return finish("PASS")
    except (GenerationError,BudgetExceeded,ValueError,AssertionError,KeyError) as error:
        diagnostics.append({"code":getattr(error,"code",getattr(error,"diagnostic",{}).get("code","INCREMENTAL_ROUTE_FAILED")),
                            "message":str(error),"status":"UNKNOWN" if isinstance(error,BudgetExceeded) else "FAIL"})
        return finish("UNKNOWN" if isinstance(error,BudgetExceeded) else "FAIL")
