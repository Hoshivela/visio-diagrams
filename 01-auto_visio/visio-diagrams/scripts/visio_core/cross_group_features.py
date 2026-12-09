"""Extract external graph facts separately from optional text evidence."""
from collections import Counter


def extract(original, layout, semantic=None):
    owner = {n: g["id"] for g in layout["groups"] for n in g["members"]}
    labels = {n["id"]: n.get("text", "") for n in original["nodes"]}
    external = [e for e in original["edges"] if owner[e["from"]] != owner[e["to"]]]
    result = {}
    for group in layout["groups"]:
        members = group["members"]
        incoming = {n: [e for e in external if e["to"] == n] for n in members}
        outgoing = {n: [e for e in external if e["from"] == n] for n in members}
        rows = {}
        for n in members:
            up = {e["from"] for e in incoming[n]}; down = {e["to"] for e in outgoing[n]}
            shared_up = {other: sorted(up & {e["from"] for e in incoming[other]}) for other in members if other != n}
            shared_down = {other: sorted(down & {e["to"] for e in outgoing[other]}) for other in members if other != n}
            shared_up = {k:v for k,v in shared_up.items() if v}; shared_down = {k:v for k,v in shared_down.items() if v}
            def edge_row(e, endpoint):
                neighbor = e[endpoint]
                row = {"edgeId":e["id"], "node":neighbor, "group":owner[neighbor], "nodeText":labels[neighbor],
                       "role":e.get("role", "main"), "type":e.get("type", "UNKNOWN"), "text":e.get("text", "")}
                if semantic:
                    row["neighborFunctions"] = semantic["nodes"][neighbor]["functionalCategory"]
                    row["relationEvidence"] = semantic["edges"][e["id"]]["evidence"]
                return row
            up_rows = [edge_row(e, "from") for e in incoming[n]]
            down_rows = [edge_row(e, "to") for e in outgoing[n]]
            rows[n] = {"upstreamGroups": sorted({x["group"] for x in up_rows}),
                "downstreamGroups": sorted({x["group"] for x in down_rows}),
                "upstreamNodes":up_rows, "downstreamNodes":down_rows,
                "upstreamNodeCount":len(up), "downstreamNodeCount":len(down),
                "relationRoles":dict(Counter(x["role"] for x in up_rows + down_rows)),
                "externalDegree":len(up_rows)+len(down_rows),
                "inOutRatio":{"in":len(up_rows),"out":len(down_rows)},
                "sharedDependencies":shared_up, "sharedConsumers":shared_down,
                "functionalNeighbors": [{"node":x["node"],"functions":x.get("neighborFunctions", ["UNKNOWN"])} for x in up_rows+down_rows],
                "functionalStage":"UNKNOWN"}
        result[group["id"]] = rows
    pair_counts = {}
    for edge in external:
        a,b = owner[edge["from"]],owner[edge["to"]]
        key = tuple(sorted((a,b)))
        item = pair_counts.setdefault(key, {"groups":list(key),"main":0,"auxiliary":0,"directions":[],"edges":[]})
        role = "main" if edge.get("role", "main") == "main" else "auxiliary"
        item[role] += 1
        item["directions"].append({"from":a,"to":b,"edgeId":edge["id"]})
        item["edges"].append(edge["id"])
    for (a,b), item in pair_counts.items():
        left = set(semantic["groups"][a]["functionalClusters"]) if semantic else set()
        right = set(semantic["groups"][b]["functionalClusters"]) if semantic else set()
        item["sharedSemanticCategories"] = sorted(left & right)
    return {"groups":result, "groupPairs":list(pair_counts.values()),
            "basis":"Observed directed relationships, roles, and optional supplied text; no inferred physical direction."}
