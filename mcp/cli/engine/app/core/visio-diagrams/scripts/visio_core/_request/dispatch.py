"""Explicit private comparison entry. No public registration or automatic fallback."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from . import analyze_request
from .graphs import raw_graph


def _architecture_input(analysis):
    """Project validated public fields onto the semantic planner's input."""
    receipt = analysis["receipt"]
    if (receipt["action"], receipt["planned_engine"], receipt["topology"]) != (
            "READY_FOR_COMPARE", "P.intent", "COMPLETE"):
        raise ValueError("需要已核实的完整架构分区与语义约束")
    request = analysis["normalized"]
    content = request["content"]
    edges = []
    for edge in content["edges"]:
        row = {key: edge[key] for key in ("id", "from", "to", "role") if key in edge}
        if "label" in edge:
            row["text"] = edge["label"]
        edges.append(row)
    return {
        "schema": "visio.diagram/1.0",
        "page": {"title": content["title"]} if "title" in content else {},
        "layout": {
            "mode": "intent",
            "groups": [dict(id=g["id"], title=g["title"], members=list(g["members"]))
                       for g in content["groups"]],
            "semantic": deepcopy(request["layout_intent"]["semantic"]),
        },
        "nodes": [dict(id=n["id"], text=n["text"], kind="box") for n in content["nodes"]],
        "edges": edges,
    }


def _check_plan(result):
    """Enforce the single-canvas handoff even when Python assertions are disabled."""
    checks = result["checks"]
    scene = checks["scene"]
    delivery = result["deliveryLayout"]
    failures = [
        name for name, row in (("semanticSpatial", checks["semanticSpatial"]), ("scene", scene),
                               ("visualSpacing", scene["visualSpacing"]), ("routeQuality", scene["routeQuality"]))
        if row["status"] != "PASS"
    ]
    if checks["workflowAlignment"]["status"] not in ("PASS", "NOT_APPLICABLE"):
        failures.append("workflowAlignment")
    if checks["finalCanvasLabels"]["obstructions"] or any(
            d["code"] == "LABEL_NEAR_OTHER_EDGE" for d in result["diagnostics"]):
        failures.append("labelOwnership")
    if delivery["readabilityStatus"] != "MEETS_TARGET" or delivery["conflicts"]:
        failures.append("readability")
    if result["placement"]["macroViolations"] or (result["layout"] or {}).get("status") == "DEGRADED":
        failures.append("layout")
    if result["unplannedEdges"]:
        failures.append("routing")
    if failures:
        raise ValueError("Architecture plan failed final checks: " + ", ".join(failures))


def plan_architecture(analysis, scratch, family):
    """Resolve the semantic scene under the bounded planner and stop before export."""
    from dataclasses import replace
    import os
    from .. import service, semantic_layout
    from ..pagination import can_paginate

    source = _architecture_input(analysis)
    # The target identifies a fresh search ledger, never an export destination.
    scratch = Path(scratch)
    scratch.mkdir()  # fresh per-job progress and candidate ledger
    target = scratch / "architecture"
    execution = service.Execution(os.urandom(16).hex())
    result = dict(status="FAILED", source=source, identity=dict(runId=execution.run_id),
                  checks={}, diagnostics=[], artifacts={})
    config = service.GenerationConfig(min_font_pt=8, single_sheet=True, verify_delivery=True)
    token = service._active.set(execution)
    try:
        execution.initialize(config.time_budget_seconds, scratch / "progress.jsonl", {target})
        with semantic_layout.public_scope(source, target, result) as ledger:
            if not ledger or not ledger.final_canvas_labels or not ledger.spatial_acceptance:
                raise RuntimeError("Missing semantic planning checks")
            service.poll()
            service.validate_target(config, allow_paper=True)
            original, layout, compatible = service.normalize(service.load(source, identity=result["identity"]))
            config = replace(config, page_policy=service.make_policy(original, config))
            paginated = can_paginate(original, layout, compatible, config)
            if compatible or layout["mode"] != "intent" or paginated or config.page_policy.is_a4:
                raise ValueError("Expected explicit intent on one natural-size canvas")
            service.check_router_capacity(original, paginatable=paginated)
            layout["_directionExplicit"] = "direction" in source["layout"]
            result["strategy"] = dict(layout=layout["mode"], direction=layout["direction"], rejected={})
            execution.set_stage("resources")
            with service.WindowsFont(family) as font:
                # Preserve first-candidate search scheduling; only the current pipeline delivers.
                execution.probe_first_candidate = config.verify_delivery
                work, placement, router = service.resolve(original, layout, layout["mode"], compatible,
                                                          font, config, result, execution=execution)
                scene = service.finish_plan(work, placement, router, original, layout["mode"], layout,
                                            compatible, font, config, result, execution)
                _check_plan(result)
                execution.check()
                result["status"] = "PLAN_ONLY"
    finally:
        execution.resume_candidates = None
        service._active.reset(token)
        execution.close()
    result["execution"] = execution.summary(timing_scope="PLAN_ONLY")
    result["semanticLayout"]["searchLedger"] = ledger.path.relative_to(scratch).as_posix()
    return scene, result


def _flow_input(analysis):
    q = analysis["normalized"]
    content, layout = q["content"], q["layout_intent"]
    facts = analysis["facts"]
    if (content.get("title") and q["diagram_type"] != "swimlane") or q.get("visual_intent"):
        raise ValueError("F_TITLE_OR_VISUAL_INTENT_UNMAPPED")
    intent = dict(direction=layout["direction"])
    if q["diagram_type"] == "tree":
        tree = facts["tree"]
        intent["hierarchy"] = {k: tree[k] for k in ("kind", "leaf_orientation", "uniform_levels",
                                                    "fit_level_widths") if k in tree}
        topology = raw_graph(content)
    else:
        topology = deepcopy(facts["topology_input"])
        if q["diagram_type"] == "swimlane":
            intent.update(lanes=deepcopy(content["lanes"]), orientation=layout["orientation"])
            if "title" in content:
                intent["page_title"] = content["title"]
            if intent["direction"] == "down":
                # Drawing inches between levels and inside lane boundaries.
                # Keep the engine's cross-axis spacing and all explicit overrides.
                intent.setdefault("gap", .72)
                intent.setdefault("lane_gap", .76)
        if layout.get("return_route") == "perimeter":
            returns = [e["id"] for e in content["edges"] if e.get("role") == "return"]
            if not returns:
                raise ValueError("NO_RETURN_EDGE_FOR_PERIMETER")
            # The ordinary composer stacks detached components on its positive
            # cross axis. Request an exterior departure, then check the actual route.
            side = "right" if layout["direction"] == "down" else "bottom"
            intent["edge_styles"] = {key: dict(fromPort=side, toPort=side, perimeter=True) for key in returns}
    return dict(topology=topology, intent=intent)


def perimeter(scene, key, direction):
    """Require an actual exterior run parallel to the flow axis, not a port hint."""
    axis = 0 if direction == "down" else 1
    coord, size = ("x", "w") if axis == 0 else ("y", "h")
    low = min(n[coord] for n in scene["nodes"])
    high = max(n[coord] + n[size] for n in scene["nodes"])
    edge = next(e for e in scene["edges"] if e["id"] == key)
    points = edge["routePoints"]
    runs = []
    for start, end in zip(points, points[1:]):
        clearance = max(start[axis] - high, low - start[axis])
        if (clearance > 1e-6 and abs(start[axis] - end[axis]) < 1e-6
                and abs(start[1-axis] - end[1-axis]) > 1e-6):
            runs.append(dict(start=start, end=end, clearance_in=clearance))
    return dict(id=key, bounds_in=[low, high], points=points, exterior=runs,
                passed=bool(runs) and "BACKTRACK" in edge["flowRoles"])


def _generate_flow(payload, folder, *, _candidate=None):
    from .._flow_layout import generate_flow
    options = {}
    if _candidate is not None:
        options = dict(store=_candidate.get("store"), branch_id=_candidate["branch"],
                       parent_version_id=_candidate["base"], _candidate=_candidate)
    report = generate_flow(payload["topology"], folder, intent=payload["intent"], desktop=False, **options)
    path = folder / "flow.vsdx"
    result = dict(file=str(path) if path.is_file() else None, offline="NOT_RUN",
                  timing=report["elapsed"], detail=report)
    if (folder / "offline.json").is_file():
        inspection = json.loads((folder / "offline.json").read_bytes())
        groups = inspection["deliveryGate"]["groups"]
        checks = {k: inspection[k]["status"] for k in ("structure", "scenecheck", "topologyConstraints", "flow")}
        checks.update({k: groups[k]["status"] for k in ("G1", "G2", "G3", "G4")})
        result["checks"] = checks
        result["offline"] = ("FAIL" if "FAIL" in checks.values() or report["status"] == "FAILED" else
                             "PASS" if set(checks.values()) == {"PASS"} else "UNKNOWN")
    return result


def dispatch(request, folder, *, request_id, allow_fixture=False, declared_node_count=None, _candidate=None):
    """One isolated candidate, always non-deliverable. Native evidence is a separate audit."""
    start = monotonic()
    a = analyze_request(request, declared_node_count=declared_node_count)
    receipt = deepcopy(a["receipt"])
    receipt.update(request_id=request_id, calls=0, offline="NOT_RUN", analysis=a,
                   seconds={"analysis": monotonic() - start}, mapping=a["mapping"], defaults=a["defaults"],
                   strategy=None, version_intent=(a["normalized"] or {}).get("version"))

    def finish():
        receipt["seconds"]["total"] = monotonic() - start
        return receipt

    def stop(code, reason, path="$", ids=()):
        receipt["action"] = "STOP"
        receipt["reasons"].append(dict(code=code, reason=reason, path=path, ids=list(ids)))
        receipt["affected"] = list(dict.fromkeys(receipt["affected"] + list(ids)))
        return finish()

    if receipt["action"] != "READY_FOR_COMPARE":
        return finish()
    q = a["normalized"]
    if q["delivery"]["purpose"] == "fixture" and allow_fixture is not True:
        return stop("FIXTURE_REQUIRES_ISOLATION", "测试来源仅限显式隔离对照", "$.delivery.purpose", a["facts"]["test"])
    target = Path(folder)
    if target.exists():
        return stop("OUTPUT_EXISTS", "必须使用新候选目录")
    engine = receipt["planned_engine"]
    tick = monotonic()
    try:
        if engine in ("F.flow", "F.lanes", "F.tree"):
            payload = _flow_input(a)
            generate = _generate_flow
            receipt["strategy"] = payload["intent"]
            receipt["field_map"] = dict(nodes="topology.nodes", edges="topology.connections",
                                        role="topology.backtracks / cross_connection_ids",
                                        basis="topology.connections.attributes.basis",
                                        layout_intent="intent", lane="attributes.lane",
                                        groups=None, version="logical context only")
            if "page_title" in payload["intent"]:
                receipt["field_map"]["content.title"] = "intent.page_title / page.title / diagram_title"
        elif engine == "P.layout":
            from . import p_adapter
            payload = p_adapter.prepare(a)
            generate = p_adapter.generate
            receipt["strategy"] = "P1-P5 logical dependency"
            receipt["field_map"] = dict(nodes="P.BasicElement", edges="P5 logical edges",
                                        version="logical context only")
        else:
            return stop("UNKNOWN_ENGINE", "无已验证的候选路径")
    except (ValueError, KeyError, TypeError, ImportError) as exc:
        path, reason = "$.content", str(exc)
        if reason == "F_TITLE_OR_VISUAL_INTENT_UNMAPPED":
            fields = {}
            if q["content"].get("title") and q["diagram_type"] != "swimlane":
                fields["$.content.title"] = f"标题「{q['content']['title']}」"
            for key, value in q.get("visual_intent", {}).items():
                fields["$.visual_intent." + key] = ("强调连线 " + "、".join(value) if key == "emphasize"
                                                     else "按连线角色区分样式 " + str(value).lower())
            path = next(iter(fields), path)
            reason += "。当前图类无法无损应用" + "、".join(f"{k}（{v}）" for k, v in fields.items())
        elif reason == "NO_RETURN_EDGE_FOR_PERIMETER":
            path = "$.layout_intent.return_route"
            reason += "。请求了外围回线，但未指定任何退回关系，无法应用此路由"
        return stop("UNSUPPORTED_ADAPTER", reason, path, tuple(a["mapping"]["records"]))
    finally:
        receipt["seconds"]["adapt"] = monotonic() - tick

    if _candidate is not None and "admit" in _candidate:
        _candidate["admit"]()
    receipt.update(engine=engine, calls=1, execution="STARTED", adapted=payload)
    tick = monotonic()
    try:
        if _candidate is None:
            outcome = generate(payload, target)
        elif engine == "P.layout":
            from . import p_revision
            outcome = p_revision.generate(payload, target, _candidate)
        else:
            outcome = generate(payload, target, _candidate=_candidate)
        receipt["result"] = outcome
        receipt["offline"] = outcome["offline"]
        path = Path(outcome["file"]) if outcome.get("file") else None
        if path is None or not path.is_file() or not path.resolve().is_relative_to(target.resolve()):
            receipt["execution"] = "FAILED"
            return stop("NO_CANDIDATE", "引擎未写出本次候选，请查看原始诊断")
        receipt["execution"] = "GENERATED"
        receipt["files"] = [dict(path=str(path.relative_to(target)), sha256=sha256(path.read_bytes()).hexdigest())]
        if q["layout_intent"].get("return_route") == "perimeter":
            scene = json.loads((target / "planned.json").read_bytes())
            evidence = [perimeter(scene, edge["id"], q["layout_intent"]["direction"])
                        for edge in q["content"]["edges"] if edge.get("role") == "return"]
            receipt["perimeter"] = evidence
            failed = [row["id"] for row in evidence if not row["passed"]]
            if failed:
                return stop("PERIMETER_NOT_MET", "候选未满足外围回退", "$.layout_intent.return_route", failed)
        receipt["quality"] = "UNKNOWN"
        if receipt["offline"] != "PASS":
            receipt["quality"] = receipt["offline"]
            return stop("OFFLINE_NOT_PASSED", "离线检查未通过，候选仅供诊断")
        receipt["action"] = "COMPARE_ONLY"
        return finish()
    except Exception as exc:
        receipt["execution"] = "FAILED"
        return stop("ENGINE_ERROR", f"{type(exc).__name__}: {exc}")
    finally:
        receipt["seconds"]["generate_and_check"] = monotonic() - tick
