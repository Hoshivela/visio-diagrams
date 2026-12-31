"""P8 opt-in routing. This only plans candidates. Publication still requires G1–G5."""
from copy import deepcopy
from dataclasses import asdict, replace
import math

from .._layout_model.budget import BudgetExceeded
from ..errors import GenerationError
from ..geometry import EPS
from ..line_jumps import intersections
from ..routing import CLEARANCE, center
from .channel_assignment import allocate, refresh, resolve_corridor
from .routing_adapter import RoutingDiagnostic, RoutingResult, _json, _valid_rect, route_render_scene


def preflight_candidate(spec, edge_ids):
    """Validate before P4. A rejection never enters the router or spends a trial."""
    result = []
    known = set(edge_ids)
    cfg = spec if isinstance(spec, dict) else {}
    source = cfg.get("source", "private candidate")
    if not isinstance(source, str) or not source.strip():
        source = "private candidate"

    def reject(key, values, code="INVALID_ROUTING_PARAMETER", status="FAIL"):
        path = "candidate." + key
        result.append(RoutingDiagnostic(code, path, f"Expected {values} at {path}", "preflight", status,
                                        _json(dict(path=path, allowed=values, source=source,
                                                   received=repr(cfg.get(key))[:500]))))

    fields = ("strategy", "attempt", "source", "categories", "corridor", "forbidden", "preferred", "shared")
    if not isinstance(spec, dict):
        reject("spec", "a mapping")
        return tuple(result)
    for field in cfg:
        if field not in fields:
            reject(str(field), fields)
    if "source" in cfg and cfg["source"] != source:
        reject("source", "nonempty string")
    if type(cfg.get("attempt", 0)) is not int or cfg.get("attempt", 0) not in (0, 1, 2):
        reject("attempt", [0, 1, 2], "INVALID_ROUTING_ATTEMPT")
    if cfg.get("strategy") not in ("standard", "A", "B", "C"):
        reject("strategy", ["standard", "A", "B", "C"], "INVALID_ROUTING_STRATEGY")

    def strings(seq):
        return isinstance(seq, (tuple, list)) and all(isinstance(k, str) and k.strip() for k in seq) and len(seq)==len(set(seq))

    if "corridor" in cfg or cfg.get("strategy") in ("A", "B", "C"):
        if not strings(cfg.get("corridor")) or len(cfg["corridor"]) != 2:
            reject("corridor", "two distinct visible region IDs")
    cats = cfg.get("categories", {})
    if not isinstance(cats, dict) or not set(cats)<=known or any(
            value is not None and (not isinstance(value, str) or not value.strip()) for value in cats.values()):
        reject("categories", "connection ID to explicit category string or null")
    elif cfg.get("strategy") == "C" and any(not cats.get(k) for k in known):
        reject("categories", "explicit category for every connection", "SEMANTICS_REQUIRED", "UNKNOWN")
    pref = cfg.get("preferred", [])
    if not strings(pref) or not set(pref)<=known:
        reject("preferred", sorted(known))
    shared = cfg.get("shared", [])
    if (not isinstance(shared, (tuple, list)) or
        any(not strings(group) or len(group)<2 or not set(group)<=known for group in shared) or
        len({k for group in shared for k in group}) != sum(map(len, shared))):
        reject("shared", "disjoint lists of at least two connection IDs")
    obstacles = cfg.get("forbidden", [])
    if not isinstance(obstacles, (tuple, list)) or any(not _valid_rect(box) for box in obstacles):
        reject("forbidden", "list of finite rectangles with positive width and height")
    return tuple(result)


def _attempt(scene, spec, mode, order, changes, corridor, checkpoint, observe, font_family):
    source = deepcopy(scene)
    authored = {e["id"]: e for e in scene["edges"]}
    record = dict(mode=mode, attempt=order, ports={}, channel={}, changesRequested=changes)
    for e in source["edges"]:
        if e.get("fixedRoute"):
            continue
        prefer = changes.get(e["id"], {})
        if corridor and mode in ("distribute", "separate"):
            sides = corridor.facing(e)
            if sides:
                prefer = dict(fromPort=sides[0], toPort=sides[1])
        additions = {k:v for k,v in prefer.items() if k not in e}
        if additions:
            record["ports"][e["id"]] = additions
            e.update(additions)
    forbidden = [dict(id=f"forbidden:{i}", **{k:b[k] for k in "xywh"}) for i,b in enumerate(spec.get("forbidden", []))]

    def organize(work, blockers):
        if mode == "distribute" and corridor:
            allocate(work, blockers, corridor, spec, checkpoint, record["channel"])
        if record["ports"] or record["channel"]:
            refresh(work, authored, checkpoint)

    r = route_render_scene(source, font_family=font_family, checkpoint=checkpoint, observe=observe, attempt=order,
                           first_edges=spec.get("preferred", ()), forbidden=forbidden, organize=organize)
    s = r.scene
    diagnostics = list(r.diagnostics)
    by_id = {edge["id"]:edge for edge in s["edges"]}
    ambiguities = {}
    for key, owner in s.get("_labelOwnership", {}).items():
        if not owner.get("ambiguous"):
            continue
        points = by_id[key]["routePoints"]
        problem = dict(connection_id=key, ownership=owner, segments=list(zip(points, points[1:])),
                       frame=by_id[key].get("label"), locked=bool(authored[key].get("label")))
        diagnostics.append(RoutingDiagnostic("AMBIGUOUS_LABEL", key, "Competing track is equally close or closer",
                                             "labels", "UNKNOWN", _json(problem)))
        ambiguities[key] = owner["nearestOtherEdge"]
    quality = s.get("_routingValidation", {}).get("routeQuality", {})
    if quality.get("severeDetours"):
        diagnostics.append(RoutingDiagnostic("SEVERE_DETOUR", "connections", "Severe unconstrained detour",
                                             "routing", "FAIL", _json(quality)))
    r = replace(r, diagnostics=tuple(diagnostics))
    stats = s.get("_routingValidation", {})
    crossings = [p for _,_,p in intersections(s["edges"])] if r.routing_status=="PASS" else []
    if corridor:
        crossings = [p for p in crossings if corridor.intersects(p,p)]
    peak = max((sum(math.dist(p,q) <= 2*CLEARANCE for q in crossings) for p in crossings), default=0)
    record.update(routing=r.routing_status, labels=r.label_status, diagnostics=[asdict(d) for d in diagnostics],
                  paths={k:e.get("routePoints") for k,e in by_id.items()},
                  ownership=s.get("_labelOwnership", {}), ambiguities=ambiguities,
                  metrics={k:stats.get(k) for k in ("totalBends", "routeLengthIn", "crossings", "routeQuality")},
                  localCrossings=len(crossings), peakNeighborhood=peak,
                  jumpCandidates=len(r.evidence.get("line_jumps", {}).get("bridge_candidates", [])))
    # Hard errors dominate. The read-only density signal only breaks ties.
    record["rank"] = [int(r.routing_status!="PASS"), int(r.label_status!="PASS"),
                      sum(d.status=="FAIL" for d in diagnostics), len(diagnostics),
                      stats.get("totalBends", 0),stats.get("routeLengthIn", 0),peak,len(crossings)]
    return r, record


def _repair(scene, record, alternate):
    """Move competing arrivals to the nearer transverse side before diverting a straight main route."""
    nodes = {node["id"]:node for node in scene["nodes"]}
    edges = {e["id"]:e for e in scene["edges"]}
    changes = {}
    for key, rival in record["ambiguities"].items():
        if not rival or rival not in edges or edges[rival]["to"] != edges[key]["to"]:
            continue
        target = edges[key]["to"]
        a, b = center(nodes[edges[key]["from"]]), center(nodes[target])
        axis = 1 if abs(a[0]-b[0]) >= abs(a[1]-b[1]) else 0
        threshold = center(nodes[edges[rival]["from"]])[axis] - b[axis]
        if abs(threshold) <= EPS:
            continue
        side = (("left","right"),("top","bottom"))[axis][threshold>0]
        for e in edges.values():
            if e["to"]!=target or e["id"]==key or e.get("toPort") or e.get("fixedRoute"):
                continue
            gap = center(nodes[e["from"]])[axis] - b[axis]
            if gap/threshold >= 1-EPS:
                changes[e["id"]] = {"toPort":side}
    if changes and not alternate:
        return changes
    for defect in record["diagnostics"]:
        key = defect["object_id"]
        e = edges.get(key)
        if not e or defect["code"] not in ("AMBIGUOUS_LABEL","LABEL_NO_SPACE") or e.get("fixedRoute") or e.get("label"):
            continue
        a,b = center(nodes[e["from"]]),center(nodes[e["to"]])
        sides = ("bottom","top") if abs(a[0]-b[0]) >= abs(a[1]-b[1]) else ("right","left")
        changes[key] = {"toPort":sides[alternate]}
    return changes


def route_candidate(scene, spec, *, font_family, tracker, checkpoint=None, observe=None):
    """One isolated private candidate, including at most two bounded repair rounds."""
    history = []
    def stopped(problems):
        return RoutingResult(_json(scene), "NOT_RUN", "NOT_RUN", tuple(problems),
                             _json({"planning":{"history":history,"rejected":[asdict(p) for p in problems]}}))
    if problems := preflight_candidate(spec, (e.get("id") for e in scene["edges"])):
        return stopped(problems)
    try:
        corridor = resolve_corridor(scene, spec["corridor"]) if "corridor" in spec else None
    except GenerationError as err:
        detail=err.diagnostic
        return stopped([RoutingDiagnostic(detail["code"],"corridor",detail["message"],"preflight",
                                          "FAIL",_json(detail))])

    def check():
        tracker.check()
        if checkpoint is not None:
            checkpoint()

    mode = "standard" if spec["strategy"]=="standard" else "distribute"
    order = spec.get("attempt", 0)
    changes = {}
    best = selected = None
    stop = None
    for j in range(min(3, tracker.budget.max_candidates_per_child)):
        try:
            check()
            tracker.consume_evaluation()
            result, record = _attempt(scene, spec, mode, order, changes, corridor, check, observe, font_family)
        except BudgetExceeded as error:
            stop = RoutingDiagnostic(error.code, "candidate", error.reason, "budget", "UNKNOWN")
            break
        history.append(record)
        if best is None or record["rank"] < history[selected]["rank"]:
            best,selected = result,j
        if record["rank"][:4] == [0,0,0,0]:
            break
        if any("BUDGET" in d.code or d.stage=="routing" and not d.status=="FAIL" for d in result.diagnostics):
            break
        if j==0 and corridor:
            mode, order, changes = "separate", 1 if order != 1 else 2, {}
        else:
            mode = "repair"
            changes = _repair(scene, record, j!=0)
            if not changes:
                order = (order+1)%3
    if best is None:
        return stopped([stop or RoutingDiagnostic("CANDIDATE_BUDGET_EXHAUSTED", "candidate",
                        "No candidate slots available","budget","UNKNOWN")])
    evidence = best.evidence
    evidence["planning"] = dict(spec=spec, selected=selected, history=history,
        reason="First feasible proposal, otherwise least blocking diagnostics then bends, length and concentration",
        native="NOT_VERIFIED", evaluations=len(history), stopped=asdict(stop) if stop else None)
    return replace(best, evidence_json=_json(evidence), diagnostics=best.diagnostics+((stop,) if stop else ()))

