"""Keep independent, auditable intent checks; never replace the product gates."""
from math import hypot


def evaluate_intent(scene, intent):
    nodes = {n["id"]:n for n in scene["nodes"]}
    groups = {g["id"]:g for g in scene.get("groups", [])}
    checks = []
    def record(kind, subject, ok, **details):
        checks.append({"kind":kind, "subject":subject, "met":bool(ok), **details})
    for spec in intent.group_intents:
        seq = spec.get("mainSequence", [])
        if not seq or not all(k in nodes for k in seq):
            continue
        boxes = [nodes[k] for k in seq]
        centers = [(n["x"]+n["w"]/2, n["y"]+n["h"]/2) for n in boxes]
        strategy = spec["layoutStrategy"]
        steps = spec.get("foldPolicy", {}).get("steps", []) if strategy == "folded_chain" else [spec.get("direction", "right" if strategy == "horizontal_row" else "down")]*(len(seq)-1)
        vectors = {"right":(1,0),"left":(-1,0),"down":(0,1),"up":(0,-1),"down_left":(-1,1),"down_right":(1,1),"up_left":(-1,-1),"up_right":(1,-1)}
        for i, step in enumerate(steps):
            vx,vy = vectors[step]; dx=centers[i+1][0]-centers[i][0]; dy=centers[i+1][1]-centers[i][1]
            ok = (not vx or dx*vx > 1e-7) and (not vy or dy*vy > 1e-7)
            if strategy == "folded_chain" and (not vx or not vy):
                ok = ok and abs(dx if not vx else dy) <= .04
            record("fold_step" if strategy == "folded_chain" else "axis_order", spec["groupId"], ok, first=seq[i], second=seq[i+1], requested=step, binding=spec.get("binding","soft"), source=spec.get("source","default"))
            distances=[]
            if vx: distances.append(abs(dx)-(boxes[i]["w"]+boxes[i+1]["w"])/2)
            if vy: distances.append(abs(dy)-(boxes[i]["h"]+boxes[i+1]["h"])/2)
            actual=min(distances); requested=float(spec.get("spacing",.8))
            record("group_spacing",spec["groupId"],actual+1e-7>=requested,first=seq[i],second=seq[i+1],
                   gapIn=actual,requestedIn=requested,binding=spec.get("binding","soft"),source=spec.get("source","default"))
        if strategy in ("horizontal_row", "vertical_column"):
            axis = 1 if strategy == "horizontal_row" else 0
            alignment=spec.get("alignment","center")
            dim = "h" if axis else "w"
            field = "y" if axis else "x"
            values = [n[field]+(n[dim]/2 if alignment == "center" else n[dim] if alignment == "end" else 0) for n in boxes]
            spread = max(values)-min(values)
            record("alignment", spec["groupId"], spread <= .04, spreadIn=spread, binding=spec.get("binding","soft"), source=spec.get("source","default"))
        pairs = {(e["from"],e["to"]) for e in scene["edges"] if e.get("role","main") == "main"}
        if strategy == "folded_chain":
            record("main_sequence", spec["groupId"], all((a,b) in pairs for a,b in zip(seq,seq[1:])), binding=spec.get("binding","soft"), source=spec.get("source","default"))
    for rel in intent.macro_relations:
        if rel["first"] not in groups or rel["second"] not in groups:
            continue
        a,b=groups[rel["first"]],groups[rel["second"]]
        dist = {"left_of":b["x"]-(a["x"]+a["w"]), "right_of":a["x"]-(b["x"]+b["w"]),
                "above":b["y"]-(a["y"]+a["h"]), "below":a["y"]-(b["y"]+b["h"])}[rel["relation"]]
        corridor_met = dist+1e-7>=rel.get("corridor",0)
        record("macro_relation", rel["first"]+":"+rel["second"], dist >= -1e-7, relation=rel["relation"], gapIn=dist, binding=rel.get("binding","soft"), source=rel.get("source","default"))
        record("macro_corridor", rel["first"]+":"+rel["second"], corridor_met, relation=rel["relation"], gapIn=dist, requiredCorridorIn=rel.get("corridor",0), binding=rel.get("binding","soft"), source=rel.get("source","default"))
    if groups and intent.overall_aspect_preference in ("portrait","landscape","balanced"):
        left=min(g["x"] for g in groups.values());right=max(g["x"]+g["w"] for g in groups.values())
        top=min(g["y"] for g in groups.values());bottom=max(g["y"]+g["h"] for g in groups.values())
        ratio=(right-left)/(bottom-top)
        met=(ratio<=1 if intent.overall_aspect_preference=="portrait" else ratio>=1 if intent.overall_aspect_preference=="landscape" else .75<=ratio<=1.33)
        record("aspect_preference","group_envelope",met,
               ratio=ratio,requested=intent.overall_aspect_preference,binding=intent.binding,source=intent.source)
    from .region_extent import evaluate as evaluate_regions
    checks.extend(evaluate_regions(scene.get('groups',[]), intent.regions, intent.region_constraints))
    counts = {}
    for row in checks:
        c=counts.setdefault(row["kind"], {"met":0,"total":0})
        c["total"]+=1; c["met"]+=int(row["met"])
    return {"counts":counts,"checks":checks,"unmet":[r for r in checks if not r["met"]]}


def movement(before, after):
    old={n["id"]:n for n in before["nodes"]}; new={n["id"]:n for n in after["nodes"]}
    return [{"node":k,"dxIn":new[k]["x"]-old[k]["x"],"dyIn":new[k]["y"]-old[k]["y"],
             "distanceIn":hypot(new[k]["x"]-old[k]["x"],new[k]["y"]-old[k]["y"])}
            for k in old.keys() & new.keys() if abs(new[k]["x"]-old[k]["x"])>1e-7 or abs(new[k]["y"]-old[k]["y"])>1e-7]
