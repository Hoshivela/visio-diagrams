"""Bounded output for Agent calls; complete evidence stays beside the drawing."""
import hashlib
import json
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile

from .quality import diagnostic_objects
from .service import json_bytes, publish


MAX_STDOUT_BYTES = 2048


def short_json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def clipped(value, limit=140):
    return value if len(value) <= limit else value[:limit - 1] + "…"


def save_failure(report, output):
    """Failure diagnostics have a separate identity and never become drawing artifacts."""
    folder = Path(output).parent
    target = folder / ("visio-failure-" + report["identity"]["runId"] + ".json")
    staged = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=folder, prefix=".visio-report-", delete=False) as stream:
            staged = Path(stream.name)
            stream.write(json_bytes(report))
        publish([(staged, target)])
        return target.name, None
    except (OSError, ValueError) as exc:
        return None, clipped(str(exc))
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                # An inaccessible staging path must not hide the original generation failure.
                pass


def findings(report):
    if report.get("parts"):
        diagnostics = [dict(i, objectIds=diagnostic_objects(i, {}))
                       for i in reversed(report.get("diagnostics", [])) if i.get("severity") != "info"]
        if report["status"] == "FAILED" and diagnostics:
            yield diagnostics.pop(0)
        for part in report["parts"]:
            part_scene = part.get("checks", {}).get("scene", {})
            for item in part_scene.get("routeQuality", {}).get("severeDetours", []):
                yield {**item, "partIndex": part.get("partIndex")}
        fit = report.get("page_fit", {})
        if fit.get("readability_status") == "BELOW_TARGET":
            yield {"type": "EFFECTIVE_FONT_BELOW_TARGET", "measured": fit.get("minimum_effective_pt"),
                   "required": fit.get("target_font_pt")}
        yield from diagnostics
        for part in report["parts"]:
            part_scene = part.get("checks", {}).get("scene", {})
            for item in part_scene.get("visualSpacing", {}).get("issues", []):
                yield {**item, "partIndex": part.get("partIndex")}
            for item in part_scene.get("routeQuality", {}).get("constrainedDetours", []):
                yield {**item, "partIndex": part.get("partIndex")}
        return

    scene = report.get("checks", {}).get("scene", {})
    routes = scene.get("routeQuality", {})
    # Keep the terminal error or blocking quality findings ahead of warnings.
    diagnostics = [dict(i, objectIds=diagnostic_objects(i, {}))
                   for i in reversed(report.get("diagnostics", [])) if i.get("severity") != "info"]
    if report["status"] == "FAILED" and diagnostics:
        yield diagnostics.pop(0)
    yield from routes.get("severeDetours", [])
    fit = report.get("page_fit", {})
    if fit.get("readability_status") == "BELOW_TARGET":
        yield {"type": "EFFECTIVE_FONT_BELOW_TARGET", "measured": fit.get("minimum_effective_pt"),
               "required": fit.get("target_font_pt")}
    yield from diagnostics
    yield from scene.get("visualSpacing", {}).get("issues", [])
    yield from routes.get("constrainedDetours", [])


def brief_finding(item):
    keys = ("type", "code", "check", "location", "id", "edgeId", "nodeId", "partIndex", "lengthIn", "directIn", "ratio",
            "measured", "required", "unit", "reason", "stage", "path", "message")
    row = {k: clipped(item[k]) if isinstance(item[k], str) else item[k]
           for k in keys if k in item}
    if item.get("objectIds"):
        row["objectIds"] = [clipped(s, 80) for s in item["objectIds"][:4]]
    return row


def _single_svg_digest(preview_path, expected_preview_hash, expected_scene_hash, fit):
    try:
        preview = Path(preview_path).read_bytes()
    except OSError:
        return None
    if hashlib.sha256(preview).hexdigest() != expected_preview_hash:
        return None
    provenance = f"<desc>Geometry preview. Scene SHA-256 {expected_scene_hash}</desc>".encode("ascii")
    if provenance not in preview:
        return None
    display = [fit.get(key) for key in ("tier", "orientation", "page_size_in", "display_target_mm",
                                         "a4_scale_ratio", "output_scale_ratio", "print_scale_ratio")]
    geometry = preview.replace(provenance, b"", 1).replace(b"\r\n", b"\n")
    return geometry + b"\0" + short_json(display).encode("utf-8")


def layout_fingerprint(report):
    """Compare the measured SVG(s) and delivery scale; exclude per-run trace identity."""
    if report.get("parts"):
        chunks = []
        for part in report["parts"]:
            if (part.get("preview") or {}).get("kind") != "GEOMETRY_SVG" or not part.get("artifacts"):
                return None
            hashes = part.get("hashes") or {}
            chunk = _single_svg_digest(part["artifacts"]["preview"], hashes.get("preview"),
                                       hashes.get("scene"), part.get("page_fit") or {})
            if chunk is None:
                return None
            chunks.append(chunk)
        return hashlib.sha256(b"\n--PART--\n".join(chunks)).hexdigest() if chunks else None

    if (report.get("preview") or {}).get("kind") != "GEOMETRY_SVG" or not report.get("artifacts"):
        return None
    hashes = report["hashes"]
    chunk = _single_svg_digest(report["artifacts"]["preview"], hashes["preview"],
                               hashes["scene"], report.get("page_fit", {}))
    return hashlib.sha256(chunk).hexdigest() if chunk is not None else None


def compact(report, output, wall_seconds):
    status = report["status"]
    fit = report.get("page_fit", {})
    timing = fit.get("search", {}).get("execution", {})
    scene = report.get("checks", {}).get("scene", {})
    routes = scene.get("routeQuality", {})
    spacing = scene.get("visualSpacing", {})
    routing = report.get("routing") or {}
    layout = report.get("deliveryLayout") or {}
    split_count = int((report.get("pagination") or {}).get("splitCount", 1) or 1)

    if split_count > 1 and report.get("artifacts"):
        raw_art = report["artifacts"]
        artifacts = {
            "parts": [Path(p).name for p in raw_art.get("parts", [])],
            "previews": [Path(p).name for p in raw_art.get("previews", [])],
        }
    else:
        artifacts = {k: Path(p).name for k, p in report.get("artifacts", {}).items()
                     if k in ("vsdx", "preview", "report")}
    error = None
    if status == "FAILED":
        artifacts["full_report_path"], error = save_failure(report, output)
    else:
        if "report" in report.get("artifacts", {}):
            artifacts["full_report_path"] = Path(report["artifacts"]["report"]).name
        else:
            artifacts["full_report_path"] = artifacts.pop("report", None)

    defects = list(findings(report))
    readability = layout.get("readabilityStatus", fit.get("readability_status", "NOT_ASSESSED"))
    if status == "FAILED":
        quality = "NOT_ASSESSED"
    elif routes.get("status") == "NEEDS_FIX" or readability == "BELOW_TARGET":
        quality = "NEEDS_FIX"
    elif defects or status == "DEGRADED":
        quality = "REVIEW"
    elif routes.get("status") == "PASS" and readability == "MEETS_TARGET" and spacing.get("status") == "PASS":
        quality = "PASS"
    else:
        quality = "NOT_ASSESSED"

    crossings = routing.get("crossings")
    gate = report.get("deliveryGate") or {}
    gate_status = gate.get("status", "UNKNOWN")
    directive = "DELIVER" if gate_status == "PASS" and gate.get("deliverable") and status != "FAILED" else "BLOCKED"
    retry_allowed = status == "FAILED" or gate_status == "FAIL"
    if gate_status == "FAIL":
        quality = "NEEDS_FIX"
    elif directive == "DELIVER" and quality == "NEEDS_FIX" and routes.get("severeDetours"):
        quality = "REVIEW"
    if status != "FAILED":
        defects = list(gate.get("defects", [])) + defects

    result = {
        "run_id": report["identity"]["runId"], "status": status,
        "automated_quality": quality, "action_directive": directive, "retry_allowed": retry_allowed,
        "gate_status": gate_status,
        "split_count": split_count,
        "page_tier": fit.get("tier"), "a4_scale_ratio": fit.get("a4_scale_ratio"),
        "readability_status": readability, "target_source": layout.get("targetSource"),
        "evaluation_scale": (layout.get("page") or {}).get("scale"),
        "visual_spacing": spacing.get("status", "NOT_ASSESSED"),
        "native": report.get("visioAcceptance", "NOT_RUN"), "visual_review": report.get("visualReview", "NOT_RUN"),
        "kernel_ms": round(timing["elapsedSeconds"] * 1000) if "elapsedSeconds" in timing else None,
        "call_ms": round(wall_seconds * 1000),
        "stop_reason": timing.get("stopReason"), "layout_fingerprint": layout_fingerprint(report),
        "metrics": {"minimum_effective_pt": layout.get("minimumEffectivePt", fit.get("minimum_effective_pt")),
                    "minimum_source_pt": min((r["originalPt"] for r in layout.get("textRuns", [])
                                              if r.get("originalPt") is not None), default=None),
                    "target_pt": (layout.get("target") or {}).get("minimumPt", fit.get("target_font_pt")),
                    "severe_detours": len(routes["severeDetours"]) if "severeDetours" in routes else None,
                    "bends": routing.get("totalBends"), "crossings": crossings},
        "defect_count": len(defects), "top_defects": [brief_finding(i) for i in defects[:5]],
        "artifacts": artifacts,
    }
    if split_count > 1:
        pins = (report.get("pagination") or {}).get("crossPagePins") or []
        result["pin_count"] = len(pins)

    # The search stores a 1-based index into the published attempts. This bound
    # applies only to rerouting this geometry within its allowed A4 orientations.
    attempts = (report.get("placement") or {}).get("attempts", [])
    selected = fit.get("selected_attempt")
    if (status != "FAILED" and readability == "BELOW_TARGET" and
            layout.get("targetSource") in ("default-a4", "explicit-a4") and
            type(selected) is int and 1 <= selected <= len(attempts)):
        ceiling = attempts[selected - 1].get("a4RouteBounds", {}).get("maxEffectivePt")
        effective = result["metrics"]["minimum_effective_pt"]
        target = result["metrics"]["target_pt"]
        if (ceiling is not None and effective is not None and target is not None
                and effective <= ceiling + 1e-8 < target):
            result["reroute_ceiling_pt"] = ceiling
    if error:
        result["report_write_error"] = error

    return fit_wire_limit(result)


def fit_wire_limit(result):
    """Ensure short_json(result) stays within MAX_STDOUT_BYTES."""
    status = result.get("status")
    split_count = int(result.get("split_count") or 1)
    artifacts = result.get("artifacts") or {}

    def fits():
        return len(short_json(result).encode("utf-8", errors="backslashreplace")) + 2 <= MAX_STDOUT_BYTES

    if not fits() and status not in ("FAILED", "QUOTA_LOCKED"):
        result["artifact_base"] = "requested_output_without_suffix"
        if split_count > 1:
            result["artifacts"] = {"parts": [f"-p{i}.vsdx" for i in range(1, split_count + 1)],
                                   "previews": [f"-p{i}.svg" for i in range(1, split_count + 1)],
                                   "full_report_path": ".validation.json"}
        else:
            preview_suffix = Path(artifacts.get("preview", ".svg")).suffix or ".svg"
            result["artifacts"] = {"vsdx": ".vsdx", "preview": preview_suffix,
                                   "full_report_path": ".validation.json"}
    if not fits() and "best_artifacts" in result and isinstance(result["best_artifacts"], dict):
        best_parts = result["best_artifacts"].get("parts")
        if isinstance(best_parts, list) and len(best_parts) > 2:
            result["best_artifacts"] = {
                "parts": [best_parts[0], f"...({len(best_parts)} parts)...", best_parts[-1]],
                "full_report_path": result["best_artifacts"].get("full_report_path"),
            }
    while len(result.get("top_defects", ())) > 1 and not fits():
        result["top_defects"].pop()
    if not fits() and result.get("top_defects"):
        first = result["top_defects"][0]
        result["top_defects"] = [{k: clipped(v, 64) for k, v in first.items()
                                  if k in ("code", "type", "message", "id", "edgeId", "nodeId") and isinstance(v, str)}]
        if not fits():
            result["top_defects"] = [{"type": clipped(first.get("code") or first.get("type", "DIAGNOSTIC"), 48)}]
    return result


def _load_verified_scenes(path, report):
    if report["status"] == "FAILED":
        return []
    if report.get("parts"):
        scenes = []
        for part in report["parts"]:
            member = PureWindowsPath(part["artifacts"]["scene"]).name
            payload = (path.parent / member).read_bytes()
            if hashlib.sha256(payload).hexdigest() != part["hashes"]["scene"]:
                raise ValueError("Planned scene differs from the receipt.")
            scenes.append((part.get("partIndex"), json.loads(payload)))
        return scenes
    member = PureWindowsPath(report["artifacts"]["scene"]).name
    payload = (path.parent / member).read_bytes()
    if hashlib.sha256(payload).hexdigest() != report["hashes"]["scene"]:
        raise ValueError("Planned scene differs from the receipt.")
    return [(None, json.loads(payload))]


def inspect_objects(report_path, ids):
    path = Path(report_path)
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    run_id = report.get("identity", {}).get("runId")
    if not run_id or report.get("status") not in {"GENERATED", "DEGRADED", "FAILED"}:
        raise ValueError("Expected a complete Visio generation receipt.")
    scenes = _load_verified_scenes(path, report)
    issues = list(findings(report))
    pins = {pin["pinId"]: pin for pin in ((report.get("pagination") or {}).get("crossPagePins") or [])}
    rows = []
    for object_id in ids:
        row = {"id": object_id}
        if object_id in pins:
            row["pin"] = pins[object_id]
        for part_index, scene in scenes:
            for section in ("nodes", "edges", "groups"):
                for obj in scene.get(section, []):
                    if obj["id"] != object_id and obj.get("pinId") != object_id:
                        continue
                    summary = {k: clipped(obj[k], 256) if isinstance(obj[k], str) else obj[k]
                               for k in ("kind", "text", "x", "y", "w", "h", "from", "to", "fromPort", "toPort", "pinId")
                               if k in obj}
                    if part_index is not None:
                        summary["partIndex"] = part_index
                    if "routePoints" in obj:
                        points = obj["routePoints"]
                        summary.update(routePoints=points[:20], routeVertexCount=len(points))
                    if obj.get("label"):
                        summary["label"] = {k: obj["label"][k] for k in ("x", "y", "w", "h") if k in obj["label"]}
                    if section in row and part_index is not None:
                        existing = row[section]
                        row[section] = [*existing, summary] if isinstance(existing, list) else [existing, summary]
                    else:
                        row[section] = summary
        related = [i for i in issues if object_id in (i.get("id"), i.get("nodeId"), i.get("edgeId"), i.get("code"),
                                                       i.get("path")) or object_id in i.get("objectIds", [])]
        row["found"] = bool(len(row) > 1 or related)
        row["findings"] = []
        for issue in related[:5]:
            finding = brief_finding(issue)
            details = issue.get("details", {})
            # Include compact scalar measurements, never the nested candidate/attempt history.
            finding.update({key: clipped(val) if isinstance(val, str) else val
                            for key, val in list(details.items())[:12]
                            if key not in finding and isinstance(val, (str, int, float, bool))})
            row["findings"].append(finding)
        row["finding_count"] = len(related)
        rows.append(row)
    return {"run_id": run_id, "status": report["status"], "objects": rows}
