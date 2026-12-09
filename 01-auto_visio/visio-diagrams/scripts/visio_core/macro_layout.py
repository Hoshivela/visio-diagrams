"""Small bounded group-placement solver with hard and soft difference constraints."""
from collections import defaultdict, deque
from itertools import combinations
from math import log
from .errors import GenerationError


def plan_macro(blocks, relations, order, *, gap=.8, corridor=.0, aspect_preference=None,
               affinities=None, decision_trace=None):
    ids = list(order)
    if set(ids) != set(blocks) or len(ids) != len(blocks):
        raise GenerationError("MACRO_ORDER_AMBIGUOUS", "A unique reading order is required for every group", "$.experimentalIntent.readingOrder")
    constraints = {"x": [], "y": []}
    violations = []

    def solve_axis(axis, extra=()):
        edges = constraints[axis] + list(extra)
        nxt, degree = defaultdict(list), {k: 0 for k in ids}
        for a, b, distance, _ in edges:
            nxt[a].append((b, distance)); degree[b] += 1
        ready = deque(k for k in ids if degree[k] == 0)
        values = {k: (blocks[k].get("fixedOrigin") or (0., 0.))[0 if axis == "x" else 1] for k in ids}
        count = 0
        while ready:
            a = ready.popleft(); count += 1
            for b, distance in nxt[a]:
                need = values[a] + distance
                if blocks[b].get("fixedOrigin") is not None and need > values[b] + 1e-7:
                    return None
                values[b] = max(values[b], need)
                degree[b] -= 1
                if degree[b] == 0:
                    ready.append(b)
        return values if count == len(ids) else None

    def candidate(rel):
        a, b, kind = rel["first"], rel["second"], rel["relation"]
        if a not in blocks or b not in blocks or a == b:
            raise GenerationError("MACRO_CONSTRAINT_INVALID", "Unknown or identical groups", "$.experimentalIntent.macroRelations")
        if kind in ("right_of", "below"):
            a, b = b, a
            kind = {"right_of":"left_of", "below":"above"}[kind]
        if kind not in ("left_of", "above"):
            raise GenerationError("MACRO_CONSTRAINT_INVALID", "Unknown relation", "$.experimentalIntent.macroRelations")
        axis, dim = ("x", "w") if kind == "left_of" else ("y", "h")
        distance = blocks[a][dim] + max(float(rel.get("gap", gap)), float(rel.get("corridor", corridor)))
        return axis, (a, b, distance, rel)

    # Hard constraints always take precedence over inferred preferences.
    for rel in sorted(relations, key=lambda r: r.get("binding", "soft") != "hard"):
        axis, edge = candidate(rel)
        if solve_axis(axis, [edge]) is None:
            if rel.get("binding", "soft") == "hard":
                raise GenerationError("MACRO_HARD_CONFLICT", "Group relations or locked positions conflict", "$.experimentalIntent.macroRelations", relation=rel)
            violations.append({"reason":"SOFT_CONFLICT_DROPPED", "relation":rel})
        else:
            constraints[axis].append(edge)

    # Resolve any remaining overlaps using the requested order, trying both axes
    # and both directions without relaxing already accepted hard constraints.
    for _ in range(len(ids) * len(ids) + 1):
        x, y = solve_axis("x"), solve_axis("y")
        if x is None or y is None:
            raise GenerationError("MACRO_HARD_CONFLICT", "No feasible group positions", "$.experimentalIntent")
        overlap = next(((a,b) for a,b in combinations(ids,2)
                        if x[a] < x[b]+blocks[b]["w"]-1e-7 and x[b] < x[a]+blocks[a]["w"]-1e-7
                        and y[a] < y[b]+blocks[b]["h"]-1e-7 and y[b] < y[a]+blocks[a]["h"]-1e-7), None)
        if not overlap:
            return {k:{"x":x[k],"y":y[k],"w":blocks[k]["w"],"h":blocks[k]["h"]} for k in ids}, violations
        a,b = overlap
        added = False
        alternatives = (("y",a,b,"h"),("x",a,b,"w"),("y",b,a,"h"),("x",b,a,"w")) if aspect_preference == "portrait" else (("x",a,b,"w"),("y",a,b,"h"),("x",b,a,"w"),("y",b,a,"h"))
        possible=[]
        pair = next((p for p in (affinities or []) if set(p["groups"]) == {a,b}), None)
        pair_load = (pair["main"] + pair["auxiliary"]) if pair else 0
        pair_corridor = max(corridor, corridor + min(.30, .025*pair_load)) if pair else corridor
        for axis, first, second, dim in alternatives:
            edge = (first, second, blocks[first][dim]+max(gap,pair_corridor), {"reason":"collision_separation"})
            values=solve_axis(axis,[edge])
            if values is None:continue
            if aspect_preference == "balanced":
                xx=values if axis=="x" else x;yy=values if axis=="y" else y
                width=max(xx[k]+blocks[k]["w"] for k in ids)-min(xx.values())
                height=max(yy[k]+blocks[k]["h"] for k in ids)-min(yy.values())
                aspect = abs(log(width/height))
                if affinities:
                    # Keep a transparent, lexicographic policy: bound gross aspect
                    # distortion first, then minimize connected-group distance,
                    # then prefer the most balanced option. Semantic overlap is
                    # a small separate link weight, not a claim of direction.
                    distance = 0.
                    for p in affinities:
                        u,v = p["groups"]
                        weight = p["main"] + .7*p["auxiliary"] + .1*len(p["sharedSemanticCategories"])
                        distance += weight*(abs((xx[u]+blocks[u]["w"]/2)-(xx[v]+blocks[v]["w"]/2))+
                                            abs((yy[u]+blocks[u]["h"]/2)-(yy[v]+blocks[v]["h"]/2)))
                    possible.append(((max(0.,aspect-.22),distance,aspect),axis,edge))
                else:
                    possible.append(((aspect,),axis,edge))
            else:
                possible.append(((0,),axis,edge));break
        if possible:
            selected,axis,edge=min(possible,key=lambda item:item[0]);constraints[axis].append(edge);added=True
            if decision_trace is not None:
                decision_trace.append({"groups":[a,b],"pairEvidence":pair,"requiredCorridorIn":pair_corridor,
                    "criteria":["aspectOutsideTolerance","weightedGroupDistance","aspect"] if affinities else ["aspect"],
                    "selectedAxis":axis,"selectedValues":list(selected),
                    "alternatives":[{"axis":p[1],"values":list(p[0])} for p in possible]})
        if not added:
            raise GenerationError("MACRO_OVERLAP_CONFLICT", "Locked groups cannot be separated", "$.experimentalIntent")
    raise GenerationError("MACRO_OVERLAP_CONFLICT", "Group separation did not converge", "$.experimentalIntent")
