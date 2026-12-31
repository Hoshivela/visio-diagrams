"""Bounded local spacing repair from a complete intent scene's ownership."""
from copy import deepcopy
from itertools import combinations
import math

from .edge_labels import ownership_ambiguous
from .geometry import EPS, MIN_VISIBLE_CLEARANCE, in_page, intersects
from .intent_layout import frame_group


def _move(node, axis, amount):
    node[axis] += amount
    for key in ("_textFrame", "_titleFrame", "_detailFrame"):
        if key in node:
            node[key][axis] += amount


def repair_ownership(original, completed, font, measured, *, checkpoint=lambda:None):
    """Propose one reroutable geometry; return None for unsupported constraints."""
    issues=[(key,value) for key,value in completed.get("_labelOwnership",{}).items()
            if ownership_ambiguous(value) and key in measured]
    if not issues or len(issues)>8 or not original.get("layout",{}).get("groups"):
        return None
    candidate=deepcopy(completed)
    nodes={n["id"]:n for n in candidate["nodes"]}
    authored_nodes={n["id"]:n for n in original["nodes"]}
    actual_edges={e["id"]:e for e in completed["edges"]}
    authored_edges={e["id"]:e for e in original["edges"]}
    definitions={g["id"]:g for g in original["layout"]["groups"]}
    group_of={m:g["id"] for g in definitions.values() for m in g["members"]}
    route_locked={n for e in original["edges"] if e.get("route") or e.get("fixedRoute")
                  for n in (e["from"],e["to"])}
    degree=lambda ident:sum(ident in (e["from"],e["to"]) for e in original["edges"])
    changes=[]
    moved_nodes=set()
    for edge_id,evidence in issues:
        checkpoint()
        edge=actual_edges[edge_id];authored=authored_edges[edge_id]
        if any(authored.get(k) for k in ("route","fixedRoute","label","fromPort","toPort","fromFraction","toFraction")):
            return None
        points=edge.get("routePoints",());segments=list(zip(points,points[1:]))
        if not segments:return None
        a,b=max(segments,key=lambda pair:math.dist(*pair))
        if abs(a[0]-b[0])<=EPS:axis=1
        elif abs(a[1]-b[1])<=EPS:axis=0
        else:return None
        variant=min(measured[edge_id],key=lambda v:(v["text"].count("\n"),
                                                       (v["width"]+.02)*(v["height"]+.02)))
        width,height=variant["width"]+.02,variant["height"]+.02
        gap=max(.04,min(.12,.32*variant["lineHeight"]))
        first,last=group_of.get(edge["from"]),group_of.get(edge["to"])
        if not first or not last:return None
        individual=False
        if first==last and len(segments)==1:
            coordinate,span="xy"[axis],"wh"[axis]
            left,right=sorted((nodes[edge["from"]],nodes[edge["to"]]),key=lambda n:n[coordinate])
            available=right[coordinate]-left[coordinate]-left[span]
            if available < -EPS:return None
            along,depth=(width,height) if axis==0 else (height,width)
            needed=along+2*MIN_VISIBLE_CLEARANCE+depth+gap
            if needed-available>1e-6:
                amount=needed-available;cut=right[coordinate]+right[span]/2;group_id=first
                rule="straight_interval"
            else:
                coordinate,span="yx"[axis],"hw"[axis];group_id=first
                endpoint=min((nodes[edge["from"]],nodes[edge["to"]]),
                             key=lambda n:(n["id"] in moved_nodes,degree(n["id"]),n["id"]))
                cut=endpoint[coordinate]+endpoint[span]/2
                amount=(width if coordinate=="x" else height)+2*MIN_VISIBLE_CLEARANCE+gap
                individual=True;rule="stagger_track_blocked_endpoint"
        elif first==last:
            coordinate,span="yx"[axis],"hw"[axis];group_id=first
            endpoint=min((nodes[edge["from"]],nodes[edge["to"]]),
                         key=lambda n:(n["id"] in moved_nodes,degree(n["id"]),n["id"]))
            other=nodes[edge["to"] if endpoint["id"]==edge["from"] else edge["from"]]
            cut=endpoint[coordinate]+endpoint[span]/2
            amount=(width if coordinate=="x" else height)+2*MIN_VISIBLE_CLEARANCE+gap
            if cut<other[coordinate]+other[span]/2-EPS:amount=-amount
            individual=True;rule="stagger_folded_endpoint"
        else:
            coordinate,span="yx"[axis],"hw"[axis];group_id=first;endpoint=nodes[edge["from"]]
            cut=endpoint[coordinate]+endpoint[span]/2
            amount=(width if coordinate=="x" else height)+2*MIN_VISIBLE_CLEARANCE+gap
            rule="cross_group_corridor"
        group=next((g for g in candidate["groups"] if g["id"]==group_id),None)
        if group is None:return None
        moving=[nodes[k] for k in group["members"] if nodes[k][coordinate]+nodes[k][span]/2>=cut-EPS]
        if individual or (first!=last and len(moving)==len(group["members"])):
            moving=[endpoint]
        if not moving or any(authored_nodes[n["id"]].get("position") is not None or
                             authored_nodes[n["id"]].get("fixed") or n["id"] in route_locked for n in moving):
            return None
        for node in moving:_move(node,coordinate,amount)
        moved_nodes.update(node["id"] for node in moving)
        candidate["groups"][candidate["groups"].index(group)]=frame_group(definitions[group_id],nodes,font)
        changes.append({"edgeId":edge_id,"rule":rule,"axis":coordinate,"amountIn":amount,
                        "movedNodes":[n["id"] for n in moving],"priorOwnership":evidence})
    # A larger local corridor may enlarge a group frame. Keep groups separate by
    # shifting the lower whole group; fixed nodes and fixed routes remain strict.
    for _ in range(len(candidate["groups"])**2):
        collision=next(((a,b) for a,b in combinations(candidate["groups"],2)
                        if intersects(a,b)),None)
        if collision is None:
            break
        upper,lower=sorted(collision,key=lambda g:g["y"]+g["h"]/2)
        moving=[nodes[key] for key in lower["members"]]
        if any(authored_nodes[n["id"]].get("position") is not None or
               authored_nodes[n["id"]].get("fixed") or n["id"] in route_locked for n in moving):
            return None
        amount=upper["y"]+upper["h"]+.12-lower["y"]
        for node in moving:_move(node,"y",amount)
        candidate["groups"][candidate["groups"].index(lower)]=frame_group(definitions[lower["id"]],nodes,font)
        changes.append({"rule":"separate_group_frames","axis":"y","amountIn":amount,
                        "movedNodes":[node["id"] for node in moving]})
    page=candidate["page"]
    for axis,span,dimension in (("x","w","width"),("y","h","height")):
        if dimension not in original.get("page",{}):
            page[dimension]=max(page[dimension],max(g[axis]+g[span] for g in candidate["groups"])+.8)
    if any(not in_page(g,page) for g in candidate["groups"]):return None
    if any(intersects(a,b) for a,b in combinations(candidate["groups"],2)):return None
    if any(intersects(a,b) for a,b in combinations(candidate["nodes"],2)):return None
    for group in candidate["groups"]:
        if any(intersects(group,n) for n in candidate["nodes"] if n["id"] not in group["members"]):return None
    # Every route, automatic port, label and wrap will be recomputed by the
    # existing Router from the authoritative source, not reused from the trial.
    candidate["edges"]=deepcopy(original["edges"])
    for key in ("_routingValidation","_labelOwnership","_intentPlacement","page_fit"):
        candidate.pop(key,None)
    return candidate,changes
