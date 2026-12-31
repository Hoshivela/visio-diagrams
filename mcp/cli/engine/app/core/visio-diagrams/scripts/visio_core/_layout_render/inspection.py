"""Read-only P5 inspection using the unchanged production checks and gate."""
from copy import deepcopy
import json
from pathlib import Path
import re

from ..agent_receipt import inspect_objects
from ..contracts import normalize
from ..delivery_gate import _Checks, evaluate_delivery
from ..delivery_review import review_files
from ..errors import GenerationError
from ..package_check import NS, check_package, checked_xml
from ..scene import scene_checks


def _diagnostic(stage, exc):
    item = deepcopy(getattr(exc, "diagnostic", {}))
    item.setdefault("code", "P5_INSPECTION_ERROR")
    item.setdefault("message", str(exc))
    item.update(stage=stage, exception=type(exc).__name__)
    return item


def _failed_check(stage, exc, diagnostics):
    item = _diagnostic(stage, exc)
    diagnostics.append(item)
    return {"status": "FAIL" if isinstance(exc, (ValueError, OSError)) else "UNKNOWN",
            "diagnostics": [item]}


def _provenance_rows(provenance, scene):
    if isinstance(provenance, dict):
        rows = [dict(value, id=key) if isinstance(value, dict) else {"id": key, "renderIds": value}
                for key, value in provenance.items()]
    else:
        rows = [deepcopy(row) for row in provenance]
    if not rows:
        rows = [{"id": obj["id"], "renderIds": [obj["id"]], "kind": section[:-1]}
                for section in ("nodes", "edges", "groups") for obj in scene.get(section, [])]
    names = {node["id"]: ["node_" + node["id"]] for node in scene.get("nodes", [])}
    names.update({group["id"]: ["group_" + group["id"]] for group in scene.get("groups", [])})
    for index, edge in enumerate(scene.get("edges", []), 1):
        names[edge["id"]] = [f"edge_{index}"]
        if edge.get("text") and edge.get("label"):
            names[edge["id"]].append(f"edge_label_{index}")
    normalized = []
    for row in rows:
        row = deepcopy(row)
        original = row.get("id", row.get("originalId", row.get("original_id")))
        render_ids = row.get("renderIds")
        if render_ids is None:
            render_ids = [row.get("renderId", row.get("render_id", original))]
        elif isinstance(render_ids, str):
            render_ids = [render_ids]
        row.update(id=original, originalId=original, renderIds=[v for v in render_ids if v])
        if "shapeNames" not in row:
            row["shapeNames"] = [name for key in row["renderIds"] for name in names.get(key, [])]
        normalized.append(row)
    return normalized


def _mentions(value, aliases):
    if isinstance(value, dict):
        return any(_mentions(v, aliases) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_mentions(v, aliases) for v in value)
    if not isinstance(value, str):
        return False
    return any(re.search(r"(?<![\w-])" + re.escape(alias) + r"(?![\w-])", value)
               for alias in aliases if isinstance(alias, str) and alias)


def _related(issue, row, scene):
    aliases = set(row["renderIds"] + row["shapeNames"] + [row["id"]])
    # JSON-path diagnostics use array offsets instead of object identifiers.
    for section in ("nodes", "edges", "groups"):
        for index, obj in enumerate(scene.get(section, [])):
            if obj.get("id") in aliases:
                aliases.add(f"$.{section}[{index}]")
    fields = {k: v for k, v in issue.items() if k not in ("code", "message", "reason", "exception", "stage")}
    return _mentions(fields, aliases)


def _object_findings(rows, scene, gate, diagnostics, path):
    actual = {}
    links = []
    try:
        xml = checked_xml(path)
        page = xml["visio/pages/page1.xml"]
        for shape in page.findall("v:Shapes/v:Shape", NS):
            actual.setdefault(shape.get("NameU"), []).append(shape.get("ID"))
        links = [dict(link.attrib) for link in page.findall("v:Connects/v:Connect", NS)]
    except Exception as exc:
        # Structure and delivery checks already diagnose unreadable or invalid files.
        actual_error = _diagnostic("object-index", exc)
    else:
        actual_error = None
    issues = [dict(issue, stage="deliveryGate") for issue in gate.get("defects", [])] + diagnostics
    result = []
    for row in rows:
        shape_ids = [shape_id for name in row["shapeNames"] for shape_id in actual.get(name, [])]
        item = dict(row, shapeIds=shape_ids,
                    connections=[link for link in links if link.get("FromSheet") in shape_ids or link.get("ToSheet") in shape_ids],
                    findings=[deepcopy(issue) for issue in issues if _related(issue, row, scene)])
        if actual_error:
            item["indexDiagnostic"] = actual_error
        result.append(item)
    return result


def _topology_constraints(scene, diagnostics):
    """Keep valid internal semantics that the positioned public view cannot carry."""
    problems = []
    compared = 0
    for edge in scene.get("edges", []):
        metadata = edge.get("_p5Topology")
        if metadata is None:
            continue
        constraints = metadata.get("constraints")
        if not isinstance(constraints, dict):
            problems.append({"code": "P5_TOPOLOGY_CONSTRAINTS_MISSING", "stage": "topologyConstraints",
                             "message": "Normalized topology constraint values are missing",
                             "edgeId": edge["id"], "path": "edge " + edge["id"]})
            continue
        for key, expected in constraints.items():
            compared += 1
            actual = edge.get(key, .5 if key in ("fromFraction", "toFraction") else None)
            if key not in ("role", "fromFraction", "toFraction", "bold") or actual != expected:
                problems.append({"code": "P5_TOPOLOGY_CONSTRAINT_CHANGED", "stage": "topologyConstraints",
                                 "message": "A normalized topology constraint differs from the render edge",
                                 "edgeId": edge["id"], "path": "edge " + edge["id"] + "." + key,
                                 "field": key, "expected": expected, "actual": actual})
    diagnostics.extend(problems)
    return {"status": "FAIL" if problems else "PASS", "comparedConstraints": compared,
            "diagnostics": problems,
            "scope": "P5 normalized role, port fractions and bold; unchanged production gates remain separate"}


def inspect_render(vsdx_path, source, scene, *, planned_path, desktop=False,
                   evidence_dir=None, provenance=(), minimum_pt=None,
                   target_width_mm=None, target_height_mm=None, color_fill="spec", deadline=None):
    """Inspect retained bytes; this function neither writes nor deletes drawing artifacts.

    ``source`` must be a valid production input view containing the render objects.
    ``planned_path`` must contain exactly ``scene``. Native evidence is obtained only
    by ``review_files``; an omitted desktop run remains G5.2 UNKNOWN.
    """
    path, planned = Path(vsdx_path), Path(planned_path)
    source, scene = deepcopy(source), deepcopy(scene)
    diagnostics = []
    try:
        structure = check_package(path, deepcopy(scene))
    except Exception as exc:
        structure = _failed_check("structure", exc, diagnostics)
    try:
        original, _, compatible = normalize(deepcopy(source))
        scenecheck = scene_checks(deepcopy(scene), original, compatible=compatible)
    except Exception as exc:
        scenecheck = _failed_check("scenecheck", exc, diagnostics)
    topology_constraints = _topology_constraints(scene, diagnostics)

    planned_matches = False
    try:
        planned_bytes = planned.read_bytes()
        planned_matches = json.loads(planned_bytes.decode("utf-8-sig")) == scene
        if not planned_matches:
            raise GenerationError("P5_PLANNED_SCENE_MISMATCH", "Planned file differs from the supplied render scene", planned)
    except Exception as exc:
        diagnostics.append(_diagnostic("planned", exc))
    options = dict(minimum_pt=minimum_pt, target_width_mm=target_width_mm,
                   target_height_mm=target_height_mm, color_fill=color_fill)
    gate = None
    if planned_matches and path.is_file():
        try:
            gate = review_files(path, deepcopy(source), planned, desktop=desktop,
                                evidence_dir=evidence_dir, deadline=deadline, **options)
        except Exception as exc:
            diagnostics.append(_diagnostic("delivery-review", exc))
    if gate is None:
        # Still examine the real file and provided scene if desktop/planned input failed.
        try:
            gate = evaluate_delivery(path, deepcopy(source), deepcopy(scene), **options)
        except Exception as exc:
            diagnostics.append(_diagnostic("delivery-gate", exc))
            checks = _Checks()
            checks.issue("G5.1", "UNKNOWN", "P5_GATE_UNAVAILABLE", path, reason=str(exc))
            gate = checks.result(None, {})
        gate["constraints"] = {"min_font_pt": minimum_pt, "target_width_mm": target_width_mm,
                               "target_height_mm": target_height_mm, "color_fill": color_fill}
    native_evidence = deepcopy(gate.get("nativeEvidence", {}))
    native = {"requested": bool(desktop), "performed": bool(native_evidence),
              "status": native_evidence.get("status", "UNKNOWN" if desktop else "NOT_RUN"),
              "gateStatus": next((check["status"] for check in gate["groups"]["G5"]["checks"]
                                  if check["id"] == "G5.2"), "UNKNOWN")}
    if native_evidence:
        native["evidence"] = native_evidence
    rows = _provenance_rows(provenance, scene)
    object_findings = _object_findings(rows, scene, gate, diagnostics, path)
    states = [structure["status"], scenecheck["status"], topology_constraints["status"], gate["status"]]
    status = "FAIL" if "FAIL" in states else "UNKNOWN" if "UNKNOWN" in states or diagnostics else "PASS"
    return {"status": status, "structure": structure, "scenecheck": scenecheck,
            "topologyConstraints": topology_constraints,
            "deliveryGate": gate, "native": native, "diagnostics": diagnostics,
            "provenance": rows, "objectFindings": object_findings,
            "plannedMatchesScene": planned_matches, "artifactsRetained": path.is_file()}


def inspect_result(receipt_path, ids):
    """Resolve original IDs, then reuse the hash-verifying production Inspector."""
    path = Path(receipt_path)
    receipt = json.loads(path.read_text(encoding="utf-8-sig"))
    inspection = receipt.get("inspection", {})
    provenance = inspection.get("provenance", receipt.get("provenance", []))
    indexed = {row["id"]: row for row in provenance}
    requested = list(ids)
    render_ids = list(dict.fromkeys(render_id for object_id in requested
                                   for render_id in indexed.get(object_id, {}).get("renderIds", [object_id])))
    legacy = inspect_objects(path, render_ids)
    by_id = {row["id"]: row for row in legacy["objects"]}
    findings = inspection.get("objectFindings", [])
    rows = []
    for object_id in requested:
        provenance_row = indexed.get(object_id)
        matching = [row for row in findings if row.get("id") == object_id or object_id in row.get("renderIds", [])]
        related_ids = provenance_row["renderIds"] if provenance_row else [object_id]
        objects = [by_id[key] for key in related_ids if key in by_id]
        rows.append({"id": object_id, "found": any(obj["found"] for obj in objects) or bool(matching),
                     "provenance": deepcopy(provenance_row), "renderObjects": objects,
                     "objectFindings": deepcopy(matching)})
    return {"run_id": legacy["run_id"], "status": legacy["status"], "objects": rows,
            "deliveryGateStatus": inspection.get("deliveryGate", receipt.get("deliveryGate", {})).get("status", "UNKNOWN")}
