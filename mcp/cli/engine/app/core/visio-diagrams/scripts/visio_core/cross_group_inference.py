"""Private bounded strategy inference for the TASK-13 experiment.

Groups and node identifiers are data, never decision rules. All candidate
directions are proposals rather than claimed facts about the author.
"""
from copy import deepcopy
from time import monotonic
from .cross_group_features import extract
from .layout_intent import LayoutIntent
from .layout_intent_inference import infer_layout_intent
from .semantic_evidence import profiles


def infer(original, layout, font=None, mode="D"):
    if mode not in "ABCD" or len(mode) != 1:
        raise ValueError("mode must be A, B, C or D")
    began = monotonic()
    owner = {m:g["id"] for g in layout["groups"] for m in g["members"]}
    graph = deepcopy(original)
    if mode == "A":
        graph["edges"] = [e for e in graph["edges"] if owner[e["from"]] == owner[e["to"]]]
    semantic = profiles(original, layout) if mode in ("C", "D") else None
    cross = extract(original, layout, semantic) if mode != "A" else None
    # D is the only ablation using global feedback protection. The legacy
    # topology inference has its own A/B/C feedback mode, not these ablation IDs.
    raw, trace = infer_layout_intent(graph, layout, font, protection_mode="C" if mode == "D" else "A")
    reports = {g["groupId"]:g for g in trace["groups"]}
    for spec in raw["groupIntents"]:
        gid = spec["groupId"]; report = reports[gid]
        feature = report["features"]
        authored_order = any(set(seq) == set(spec["mainSequence"]) for seq in layout.get("order", []))
        if cross and not feature["uniqueMainChain"] and spec.get("binding") != "hard" and not authored_order:
            rows = cross["groups"][gid]
            def key(n):
                row = rows[n]
                structural = (-len(row["sharedConsumers"]), -len(row["sharedDependencies"]),
                              -row["upstreamNodeCount"], -row["downstreamNodeCount"],
                              -len(row["upstreamGroups"]), -len(row["downstreamGroups"]))
                categories = tuple(semantic["nodes"][n]["relatedFunctions"]) if semantic else ()
                return structural + (categories,)
            # Python's stable sort preserves supplied membership order for ties;
            # this is a rendering fallback, not an inferred order of symmetric nodes.
            spec["mainSequence"] = sorted(spec["mainSequence"], key=key)
            signatures = {}
            for n in spec["mainSequence"]:
                signatures.setdefault(str(key(n)), []).append(n)
            report["externalOrdering"] = {"basis":"shared actual dependencies/consumers and external degrees" +
                 ("; text categories break structural ties" if semantic else ""),
                 "sequence":spec["mainSequence"], "unresolvedTies":[v for v in signatures.values() if len(v)>1],
                 "physicalDirection":"UNKNOWN"}
        report["crossGroupFacts"] = cross["groups"][gid] if cross else "NOT_USED"
        report["semanticEvidence"] = semantic["groups"][gid] if semantic else "NOT_USED"
        report["strategyCandidates"] = [{"strategy":s,"physicalDirection":"UNKNOWN",
             "status":"COMPATIBLE" if s != "folded_chain" or len(feature["uniqueMainChain"]) == feature["nodeCount"] else "UNSUPPORTED_NO_UNIQUE_SPANNING_MAIN_CHAIN"}
             for s in ("horizontal_row","vertical_column","folded_chain")]
    trace.update(ablation=mode, infoSources={"internalTopology":True,"crossGroupTopology":cross is not None,
         "semanticEvidence":semantic is not None,"globalIntentProtection":mode == "D"},
         crossGroup=cross, semantics=semantic, referenceFilesRead=[], inferenceSeconds=monotonic()-began)
    return raw, trace


def candidates(raw, trace):
    """One default plus one evidence-compatible alternative per eligible group.

    No Cartesian product is explored. Each candidate is independently planned
    from measured boxes; an option changes a strategy, not existing coordinates.
    """
    baseline = deepcopy(raw)
    reports = {r["groupId"]:r for r in trace["groups"]}
    cross = trace.get("crossGroup") or {"groups":{}}
    plans = [{"name":"baseline", "changedGroup":None, "reason":"Existing supported strategies", "intent":baseline}]
    alternatives = []
    for i,spec in enumerate(baseline["groupIntents"]):
        if spec.get("binding") == "hard":
            continue
        gid=spec["groupId"]; f=reports[gid]["features"]
        row = deepcopy(spec); strategy=spec["layoutStrategy"]
        external = sum(r["externalDegree"] for r in cross["groups"].get(gid, {}).values())
        if strategy == "folded_chain":
            row.update(layoutStrategy="vertical_column",direction="down",mainAxis="y")
            row.pop("foldPolicy",None)
            reason="Compare compact folded unique main chain with a straight main chain."
            priority=1
        elif not f["mainEdges"] and f["auxiliaryEdges"] and strategy == "horizontal_row":
            row.update(layoutStrategy="horizontal_row",direction="left",mainAxis="x")
            reason="Reverse row remains physically compatible; auxiliary links do not prove direction."
            priority=3
        else:
            other = "vertical_column" if strategy == "horizontal_row" else "horizontal_row"
            row.update(layoutStrategy=other,direction="down" if other == "vertical_column" else "right",
                       mainAxis="y" if other == "vertical_column" else "x")
            row.pop("foldPolicy",None)
            reason="Compare independently planned row and column; observed graph does not establish axis."
            # Sparse groups with the strongest external evidence first.
            priority=0 if not f["directedInternalEdges"] else 2
        candidate=deepcopy(baseline);candidate["groupIntents"][i]=row
        alternatives.append((priority,-external,i,{"name":"alternative_"+str(i+1), "changedGroup":gid,
               "reason":reason,"intent":candidate}))
    alternatives.sort(key=lambda item:item[:3])
    return plans + [item[3] for item in alternatives]


def materialize(plan):
    return LayoutIntent.from_dict(plan["intent"])
