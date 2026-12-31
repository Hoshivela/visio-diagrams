"""Explicit experimental P5 integration. Never called by public generate.

Each invocation owns a fresh UUID directory. No persistent layout/version cache.
"""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

from .adapter import adapt_geometry, encoded, serialize
from .routing_adapter import route_render_scene
from .writer_adapter import write_render_vsdx, write_render_preview
from .inspection import inspect_render
from ..page_fit import PagePolicy, apply_page


def _hash(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def _save(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(serialize(value), stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def _label_backgrounds(scene):
    """Record only a uniform, actually rendered background under each label."""
    def contains(a, b):
        return a["x"] <= b["x"] and a["y"] <= b["y"] and a["x"]+a["w"] >= b["x"]+b["w"] and a["y"]+a["h"] >= b["y"]+b["h"]
    def overlaps(a, b):
        return a["x"] < b["x"]+b["w"] and b["x"] < a["x"]+a["w"] and a["y"] < b["y"]+b["h"] and b["y"] < a["y"]+a["h"]
    for edge in scene["edges"]:
        label = edge.get("label") or edge.get("_inlineLabel")
        if not label or not edge.get("text"):
            continue
        color, uniform = "#FFFFFF", True
        for group in scene.get("groups", ()):
            if overlaps(group, label):
                if contains(group, label):
                    color = group.get("fill", "#F3F6F8")
                else:
                    uniform = False
        for node in scene["nodes"]:
            fill = (node.get("_p5Block") or {}).get("fill")
            if fill and overlaps(node, label):
                if contains(node, label):
                    color = fill
                else:
                    uniform = False
        if uniform:
            edge["_p5Background"] = color


def generate_experimental(geometry, description, output_root, *,
                          font_family="Microsoft YaHei", canvas_padding=None,
                          fixed_page=None, desktop=False, stencil=None, deadline=None):
    """Consume completed/partial P4 geometry and explicit old-schema topology.

    Returned generation, structure, and quality states are independent. All
    available artifacts survive failures. Desktop evidence requires real COM.
    """
    run_id = uuid4().hex
    folder = Path(output_root).resolve() / ("p5-" + run_id)
    return _generate(geometry, description, folder, run_id, font_family=font_family,
                     canvas_padding=canvas_padding, fixed_page=fixed_page, desktop=desktop,
                     stencil=stencil, deadline=deadline, adapter=adapt_geometry)


def _generate(geometry, description, folder, run_id, *, font_family, canvas_padding, fixed_page,
              desktop, stencil, deadline, adapter, routing_options=None):
    folder.mkdir(parents=True, exist_ok=False)
    before = encoded(geometry)
    report = {"identity": {"runId": run_id, "experimental": True, "phase": "P5"},
              "status": "FAILED", "generation_status": "FAILED", "structure_status": "NOT_RUN",
              "quality_status": "NOT_RUN", "inspection_status": "NOT_RUN",
              "artifacts": {}, "hashes": {}, "stages": {},
              "diagnostics": [], "native": {"requested": desktop, "status": "NOT_RUN"}}
    started = monotonic()
    events = []

    def save(name, value, artifact=None):
        path = folder / name
        try:
            _save(path, value)
            if artifact:
                report["hashes"][artifact] = _hash(path)
                report["artifacts"][artifact] = str(path)
        except Exception as exc:
            failure("artifact:"+name, exc)
        # Return the intended location even on failure, allowing inspection to
        # diagnose missing/malformed planned bytes and still examine the VSDX.
        return path

    def failure(stage, exc):
        diagnostic = deepcopy(getattr(exc, "diagnostic", {}))
        diagnostic.update(stage=stage, exception=type(exc).__name__, message=str(exc))
        diagnostic.setdefault("code", "P5_STAGE_FAILED")
        report["diagnostics"].append(diagnostic)
        report["stages"][stage] = {"status": "FAILED", "diagnostic": diagnostic}

    def event(stage):
        events.append({"stage": stage, "elapsedSeconds": monotonic()-started})

    save("input.json", description, "input")
    save("geometry.json", geometry, "geometry")
    scene = None
    try:
        event("adapter")
        adapted = adapter(geometry, deepcopy(description), font_family=font_family,
                          canvas_padding=canvas_padding, fixed_page=fixed_page)
        scene = adapted.scene
        source = adapted.source
        report["provenance"] = adapted.provenance
        report["diagnostics"].extend(serialize(adapted.diagnostics))
        report["stages"]["adapter"] = {"status": "PASS" if adapted.complete else "FAILED",
                                       "model_revision": adapted.model_revision}
        save("adapted-scene.json", scene, "adaptedScene")
        save("source-view.json", source, "source")
        save("topology.json", adapted.topology, "topology")
        save("transform.json", {"transform": adapted.transform, "provenance": adapted.provenance}, "transform")
    except Exception as exc:
        scene = None
        failure("adapter", exc)
    else:
        event("routing")
        try:
            routed = route_render_scene(scene, font_family=font_family, **(routing_options or {}))
            scene = routed.scene
            report["stages"]["routing"] = {"status": routed.routing_status}
            report["stages"]["labels"] = {"status": routed.label_status}
            report["diagnostics"].extend(serialize(routed.diagnostics))
            save("routing.json", routed.evidence, "routing")
        except Exception as exc:
            failure("routing", exc)
        try:
            _label_backgrounds(scene)
        except Exception as exc:
            failure("label-background", exc)
        try:
            # The adapter has already finalized this drawing page. Reuse only
            # the old explicit-page branch for truthful 1:1 print metadata;
            # it neither translates nor resizes any geometry or page.
            config = SimpleNamespace(page_policy=PagePolicy("explicit_target", (), 0., 8.,
                                    ("P5.final_page_bounds",), True, True),
                                    target_width_mm=None, target_height_mm=None)
            scene["page_fit"] = apply_page(scene, source, {}, config, None)
            if routing_options is not None:
                scene["page_fit"].update(
                    canvas_source="P4.natural_canvas.bounds",
                    decision_reason="P5 preserves the complete P4 natural canvas at 1:1.")
            report["stages"]["page"] = {"status": "PASS", "scale": 1., "source": "P5.final_page_bounds"}
        except Exception as exc:
            failure("page", exc)
        planned = save("scene.json", scene, "scene")
        if routing_options is not None and any(
                report["stages"].get(name, {}).get("status") != "PASS" for name in ("routing", "labels")):
            # A partial 51-edge graph is a diagnostic artifact only. No
            # implicit second router in the Writer and no abridged drawing.
            report["quality_status"] = "UNKNOWN"
            report["inspection_status"] = "NOT_RUN"
            scene = None
    if scene is not None:
        event("writer")
        output = folder / "drawing.vsdx"
        try:
            written = write_render_vsdx(deepcopy(scene), output, stencil)
            report["stages"]["writer"] = written
        except Exception as exc:
            failure("writer", exc)
        if output.is_file():
            report["generation_status"] = "GENERATED"
            report["artifacts"]["vsdx"] = str(output)
            report["hashes"]["vsdx"] = _hash(output)
        event("preview")
        try:
            preview = write_render_preview(deepcopy(scene), folder / "preview.svg", report["hashes"]["scene"])
            report["stages"]["preview"] = preview
            report["artifacts"]["preview"] = preview["path"]
            report["hashes"]["preview"] = preview["sha256"]
        except Exception as exc:
            failure("preview", exc)
        event("inspection")
        try:
            inspection = inspect_render(output, source, scene, planned_path=planned, desktop=desktop,
                                        evidence_dir=folder/"native", provenance=adapted.provenance,
                                        minimum_pt=8, deadline=deadline)
            report["inspection"] = inspection
            report["inspection_status"] = inspection["status"]
            report["deliveryGate"] = inspection["deliveryGate"]
            report["native"] = inspection["native"]
            report["structure_status"] = inspection["structure"]["status"]
            report["quality_status"] = inspection["deliveryGate"]["status"]
            report["stages"]["inspection"] = {"status": inspection["status"]}
            report["diagnostics"].extend(inspection["diagnostics"])
            save("inspection.json", inspection, "inspection")
        except Exception as exc:
            failure("inspection", exc)
            report["quality_status"] = "UNKNOWN"
            report["inspection_status"] = "UNKNOWN"
    after = encoded(geometry)
    report["geometry_read_only"] = {"before_sha256": sha256(before.encode()).hexdigest(),
                                    "after_sha256": sha256(after.encode()).hexdigest(), "unchanged": before == after}
    if before != after:
        report["diagnostics"].append({"code": "GEOMETRY_MUTATED", "stage": "invariant"})
    if routing_options is not None:
        report["identity"]["profile"] = "ARCH34"
        marks = [*events, {"stage": "end", "elapsedSeconds": monotonic()-started}]
        report["timings"] = {
            ("router_labels" if a["stage"] == "routing" else a["stage"]):
            b["elapsedSeconds"] - a["elapsedSeconds"] for a,b in zip(marks,marks[1:])}
        report["timings"]["desktop_process"] = report["native"].get("evidence", {}).get(
            "process", {}).get("elapsedSeconds")
        report["timings"]["wall"] = marks[-1]["elapsedSeconds"]
    save("events.json", events, "events")
    if report["generation_status"] == "GENERATED":
        passed = before == after and all(value["status"] == "PASS" for value in report["stages"].values())
        report["status"] = "GENERATED" if passed else "DEGRADED"
    report["elapsed_seconds"] = monotonic()-started
    report["retained_files"] = sorted([str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()]+["receipt.json"])
    report["artifacts"]["report"] = str(folder/"receipt.json")
    try:
        _save(folder/"receipt.json", report)
    except Exception as exc:
        failure("receipt", exc)
        report["artifacts"].pop("report", None)
        report["retained_files"] = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())
        report["status"] = "DEGRADED" if report["generation_status"] == "GENERATED" else "FAILED"
    return report
