"""One physical route per original Connection. Bounded G4 routing and labels."""
from collections import defaultdict
from time import monotonic

from .. import routing as g4
from ..edge_labels import measure_labels, ownership_ambiguous, place_labels
from ..errors import GenerationError
from ..line_jumps import bridge_rows, intersections
from ..scene import check_track_contacts, route_checks
from ..text_layout import WindowsFont
from . import lane_routes

DETACHED = {"CYCLE_CLOSING","CROSS_SEQUENCE","BACKTRACK"}


class _PerimeterChannels(g4._SeparatedChannels):
    """Search parallel runs past the entire composition, including sibling loops."""

    def __init__(self, scene, blockers, edge, checkpoint, *, space):
        super().__init__(scene, blockers, edge, checkpoint, space=space)
        self.axis = 0 if edge["fromPort"] == "right" else 1
        pos, size = ("x","w") if self.axis == 0 else ("y","h")
        self.limit = max(n[pos]+n[size] for n in scene["nodes"])
        pitch = scene.get("routing", {}).get("minSpacing", .12)
        self.guides[self.axis].update(self.limit + k*pitch for k in range(1, 6))

    def paths(self, source, target):
        for points in super().paths(source, target):
            if len(points) == 4 and points[1][self.axis] > self.limit + 1e-6:
                yield points


def _priority(edge, nodes, attempt):
    def point(key):
        return g4.center(nodes[edge[key]])
    a, b = point("from"), point("to")
    length = sum(abs(i-j) for i,j in zip(a,b))
    straight = min(abs(i-j) for i,j in zip(a,b)) < 1.e-7
    special = not DETACHED.isdisjoint(edge["flowRoles"])
    fixed = "fromPort" in edge or "toPort" in edge
    if edge.get("_perimeter"):
        # Give shorter, nested loops the inner track before wider loops.
        axis = 1 if edge["fromPort"] == "right" else 0
        return False, False, False, abs(a[axis]-b[axis])
    if attempt == 1:
        return not fixed, not bool(edge["text"]), special, -length
    if attempt == 2:
        return not fixed, not special, not straight, length
    return not fixed, special, not straight, length


def _reuse(edge, previous, blockers, nodes, page, lanes=None):
    # Re-check the route against current obstacles. A moved endpoint invalidates
    # glue even if its ID did not change. A different label must get a fresh fit.
    if edge.get("_perimeter") or not previous or any(edge.get(k)!=previous.get(k) for k in
                           ("from","to","flowRoles","lineColor","dashed","fontSize")):
        return False
    if edge["text"] != previous.get("sourceText",previous.get("text")):
        return False
    if any(k in edge and edge[k]!=previous[k] for k in ("fromPort","toPort","label")):
        return False
    candidate = dict(edge, **{k:previous[k] for k in ("routePoints","fromPort","toPort",
                                                       "fromFraction","toFraction") if k in previous})
    try:
        route_checks(candidate,nodes,blockers,page,check_border=True)
    except GenerationError:
        return False
    if lanes and lanes.crossings(lanes.connections[edge["id"]],candidate["routePoints"]) is None:
        return False
    edge.update(candidate)
    return True


def route(scene, budget, attempt, checkpoint, log, previous=None):
    if "hierarchy" in scene:
        from . import tree_routes
        return tree_routes.route(scene, budget, attempt, checkpoint, log, previous)
    nodes = {node["id"]:node for node in scene["nodes"]}
    if len(nodes)>40 or len(scene["edges"])>80:
        raise GenerationError("ROUTER_CAPACITY","G4 supports up to 40 nodes and 80 edges")
    lanes = None
    if scene.get("swimlanes"):
        lanes = lane_routes.LaneRoutes(scene,nodes)
        scene["lane_routing"] = log["lane_routing"] = lanes.report
    blockers = list(scene["nodes"]) + lane_routes.headers(scene)
    walls = list(scene["nodes"]) + lane_routes.headers(scene,g4.CLEARANCE)
    walls.extend(dict(e["label"],id=None) for e in scene["edges"] if e.get("label"))
    with WindowsFont(scene["fontFamily"]) as font:
        measured = measure_labels(scene["edges"],font)
    used = defaultdict(list)
    claimed = {(e[end],e[end+"Port"]) for e in scene["edges"] for end in ("from","to") if end+"Port" in e}
    reserved = []
    space = g4.RouteSpace(scene,None)
    old = {e["id"]:e for e in (previous or {}).get("edges",()) if e.get("routePoints")}
    order = sorted(scene["edges"],key=lambda e:_priority(e,nodes,attempt))
    reused = set()
    if old and attempt==0 and (not lanes or lanes.policy==previous.get("cross_lane_channel_policy","auto")):
        for e in order:
            if _reuse(e,old.get(e["id"]),walls,nodes,scene["page"],lanes):
                reused.add(e["id"])
        order.sort(key=lambda e:e["id"] not in reused)
    for i,edge in enumerate(order):
        checkpoint()
        if i >= budget["router_edges"]:
            raise TimeoutError("router_edges")
        started = monotonic()
        item = dict(connection_id=edge["id"],grid_states=0,reused=edge["id"] in reused,
                    max_seconds=budget["edge_seconds"],max_states=budget["edge_states"])
        log["edges"].append(item)

        def check():
            checkpoint()
            if monotonic()-started >= budget["edge_seconds"]:
                raise TimeoutError("edge_seconds/"+edge["id"])

        def consume():
            if item["grid_states"]>=budget["edge_states"] or log["states"]>=budget["batch_states"]:
                raise TimeoutError("grid_states/"+edge["id"])
            item["grid_states"] += 1
            log["states"] += 1
            return True

        try:
            check()
            if not item["reused"]:
                # Same pitch-aware G4 channel search used by route_auto.
                partial = dict(scene,edges=reserved+[edge])
                channels = (lane_routes.LaneChannels(partial,walls,edge,check,space,lanes) if lanes
                            else (_PerimeterChannels if edge.get("_perimeter") else g4._SeparatedChannels)(
                                partial,walls,edge,check,space=space))
                ports = [g4.port_options(edge,end,nodes,used,claimed,check) for end in ("from","to")]
                if lanes:
                    item["port_options"] = {end:[dict(side=p.side,fraction=p.fraction) for p in options]
                                            for end,options in zip(("from","to"),ports)}
                item["candidates"] = g4.route_edge(edge,channels,*ports,measured.get(edge["id"]),consume)
            check()
            route_checks(edge,nodes,blockers,scene["page"],check_border=True)
            check_track_contacts(reserved+[edge])
            if lanes:
                lanes.accept(edge)
            space.accept(edge["routePoints"])
            for end in ("from","to"):
                port = g4.connector_port(edge,end,nodes)
                used[edge[end],port.side].append(port.fraction)
            reserved.append(edge)
            log["completed"].append(edge["id"])
        finally:
            item["seconds"] = monotonic()-started
    return measured


def labels(scene, measured, checkpoint):
    with WindowsFont(scene["fontFamily"]) as font:
        walls = scene["nodes"]+lane_routes.label_walls(scene)
        ownership = place_labels(scene,font,walls,measured,compatible=False,checkpoint=checkpoint)
    scene["_labelOwnership"] = ownership
    uncertain = [k for k,v in ownership.items() if ownership_ambiguous(v)]
    if uncertain:
        raise GenerationError("AMBIGUOUS_LABEL","Another track is at least as close",edgeIds=uncertain)
    return [dict(connection_id=e["id"],text=e.get("sourceText",e["text"]),frame=e["label"],
                 ownership=ownership[e["id"]]) for e in scene["edges"] if e["text"]]


def jumps(scene):
    tree = "hierarchy" in scene and "tree_routing" in scene
    if tree:
        from . import tree_routes
        scene = dict(scene, edges=tree_routes.strokes(scene))
    rows = bridge_rows(scene)
    bridges = [dict(connection_id=e["id"],segment=i,start=a,end=b,bow=bow,
                    **({"part": e["part"]} if tree else {}))
               for e in scene["edges"] for i in range(len(e["routePoints"])-1)
               for a,b,bow in rows.get((id(e),i),())]
    crossings = [dict(horizontal=h[0]["id"],vertical=v[0]["id"],point=p)
                 for h,v,p in intersections(scene["edges"])]
    if len(bridges)!=len(crossings):
        raise GenerationError("LINE_JUMP_SPACE_UNRESOLVED","Every crossing requires one bridge",
                              crossings=crossings,bridges=bridges)
    return dict(crossings=crossings,bridges=bridges)
