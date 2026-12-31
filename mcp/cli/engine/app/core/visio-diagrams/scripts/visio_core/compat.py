"""Explicit legacy COM renderer for visual-only boundaries and dynamic routing."""
import json
import os
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import tempfile

from .contracts import reject
from .delivery_layout import diagnose
from .edge_labels import fit_fixed_label, measure_labels, place_labels
from .errors import GenerationError
from .page_candidates import PageCandidates
from .page_fit import TOLERANCE_IN, apply_page, paper_size
from .resources import discover_stencil, resolve_stencil
from .scene import route_legacy
from .service import finish_page_report, json_bytes, publish, set_fill, sha
from .text_layout import fit_text, wrap_text
from .vsdx_writer import print_setup_cells


def prepare_com_text(source, font, title_margin=None):
    """Measure authored frames. Visio lays out text on its dynamic connectors."""
    page = source["page"]
    blockers = list(source["nodes"])
    for node in blockers:
        frame = dict(node, h=node["h"] - (.055 if node["kind"] == "container" else 0))
        fit_text(font, node, frame, f"node {node['id']}.text")
    if page.get("title"):
        title = {"text": page["title"], "fontSize": page.get("titleFontSize", 16), "bold": True}
        x = .3 if title_margin is None else title_margin
        y = .1 if title_margin is None else title_margin
        frame = {"x": x, "y": y, "w": page["width"] - 2*x, "h": .45}
        fit_text(font, title, frame, "$.page.title")
        if "sourceText" in title:
            page["sourceTitle"] = title["sourceText"]
        page["title"] = title["text"]
        page["_title"] = {**frame, **title}
        blockers.append(frame)
    if all(edge.get("routePoints") for edge in source["edges"]) and source.get("localLayout"):
        measured = measure_labels(source["edges"], font)
        source["_labelOwnership"] = place_labels(source, font, blockers, measured, compatible=False)
        return
    for edge in source["edges"]:
        if not edge.get("text"):
            continue
        path = f"edge {edge['id']}.text"
        if edge.get("label"):
            fit_fixed_label(font, edge)
        else:
            wrap_text(font, edge["text"], edge.get("fontSize", 10), edge.get("bold", False), float("inf"), path)


def apply_reopened_geometry(source, authored, config, report, font, result):
    geometry = report["reopenedGeometry"]
    boxes = geometry["bounds_by_shape_in"]
    bounds = ([min(b[0] for b in boxes.values()), min(b[1] for b in boxes.values()),
               max(b[2] for b in boxes.values()), max(b[3] for b in boxes.values())] if boxes else [0.] * 4)
    for edge in source["edges"]:
        edge["routePoints"] = geometry["route_points_in"][edge["id"]]
    decision = None
    policy = config.page_policy
    if policy.is_a4:
        if report["status"] == "DEGRADED":
            raise GenerationError("LEGACY_COM_LAYOUT_DEGRADED", "A degraded source cannot qualify for A4 selection.",
                                  "$.layout", issues=report["unresolvedIssues"])
        # Legacy Geometry always supplies a fixed sheet and fixed shape positions.
        # No other candidate or translation can repair an outside object here.
        orientation = policy.orientations[0]
        w, h = paper_size(orientation)
        m = policy.margin
        outside = {k: b for k,b in boxes.items() if min(b[0]-m, b[1]-m, w-m-b[2], h-m-b[3]) < -TOLERANCE_IN}
        if outside:
            raise GenerationError("PAGE_FIT_CONSTRAINT", "Reopened Visio geometry exceeds the fixed A4 safe area.",
                                  "$.page", boundsByShapeIn=outside, marginIn=m, paperSizeIn=[w,h])
        pool = PageCandidates(authored, config)
        pool.consider(source, {}, result["strategy"]["routing"], 1, measured_bounds=bounds)
        _, _, decision = pool.choose()
    fit = source["page_fit"] = apply_page(source, authored, {}, config, decision, measured_bounds=bounds)
    if report["status"] == "DEGRADED":
        fit["source_status"] = "DEGRADED"
    fit["content_bounds_evidence"] = geometry["source"]
    fit["verification"]["native"] = "PASS"
    fit["native_scope"] = report["scope"]
    fit["reopened_print_cells"] = geometry["print_cells"]
    result["deliveryLayout"] = diagnose(source, authored, config, {}, font)
    finish_page_report(source, {}, result)


def generate_com(source, config, font, targets, result):
    result["_stage"] = "resources"
    explicit = config.stencil or source["page"].get("stencilPath") or os.environ.get("VISIO_CORE_STENCIL")
    stencil = resolve_stencil(explicit) if explicit else discover_stencil()
    result["resources"]["stencil"] = str(stencil) if stencil else None
    result["_stage"] = "routing"
    authored = source
    source = deepcopy(authored)
    set_fill(source, config.color_fill)
    source, router = route_legacy(source)
    result["_stage"] = "text"
    source.update(fontFamily=font.family, fontAliases=font.aliases)
    policy = config.page_policy
    prepare_com_text(source, font, policy.margin if policy.is_a4 else None)
    paper = ({"tier": "A4_" + policy.orientations[0].upper(), "orientation": policy.orientations[0],
              "margin_in": policy.margin} if policy.is_a4 else None)
    result["strategy"]["routing"] = "visio-dynamic" if router == "legacy-ports" else router + "+visio-dynamic"
    result["_stage"] = "legacy-com"
    output = targets["vsdx"]
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="visio-com-", dir=output.parent) as directory:
        staged = {key: Path(directory) / path.name for key, path in targets.items()}
        staged["scene"].write_bytes(json_bytes(dict(source, _printCells=print_setup_cells(paper))))
        # Native dependencies belong to the selected interpreter. Do not carry
        # the standard-library core's -S/-s flags into the COM worker.
        command = [sys.executable, "-E", "-B", "-X", "utf8",
                   str(Path(__file__).with_name("compat_com.py")), "--spec-path", str(staged["scene"]),
                   "--output-path", str(staged["vsdx"])]
        if stencil:
            command.extend(["--stencil", str(stencil)])
        try:
            run = subprocess.run(command, capture_output=True, timeout=120, check=False)
        except subprocess.TimeoutExpired:
            reject("LEGACY_COM_TIMEOUT", "Visio COM did not finish before the 120 second limit", "$.config.backend")
        if run.returncode != 0:
            message = (run.stderr or run.stdout).decode("utf-8", errors="replace").strip()
            reject("LEGACY_COM_FAILED", message or f"Visio COM process exited {run.returncode}", "$.config.backend")
        report = json.loads(staged["report"].read_text(encoding="utf-8-sig"))
        if report["status"] not in ("PASS", "DEGRADED") or not all(path.is_file() for path in staged.values()):
            reject("LEGACY_COM_INCOMPLETE", "Visio COM did not produce a successful drawing and preview", "$.config.backend")
        status = "DEGRADED" if report["status"] == "DEGRADED" else "GENERATED"
        result["_stage"] = "page_fit"
        apply_reopened_geometry(source, authored, config, report, font, result)
        staged["scene"].write_bytes(json_bytes(source))
        from .delivery_review import review_files
        result["deliveryGate"] = review_files(staged["vsdx"], authored, staged["scene"],
            minimum_pt=config.min_font_pt, target_width_mm=config.target_width_mm,
            target_height_mm=config.target_height_mm, desktop=config.verify_delivery, color_fill=config.color_fill,
            legacy_com=True)
        artifacts = {key: str(path) for key, path in targets.items()}
        result.update(legacyCom=report, preview={"kind": "VISIO_PNG"}, png=artifacts["preview"],
                      hashes={key: sha(staged[key]) for key in ("vsdx", "scene", "preview")})
        result["checks"]["legacyCom"] = {"status": report["nativeVerification"], "scope": report["scope"]}
        result["_stage"] = "publish"
        staged["report"].write_bytes(json_bytes({key: value for key, value in result.items() if key != "_stage"}
                                                 | {"status": status, "artifacts": artifacts}))
        publish((staged[key], path) for key, path in targets.items())
        result.update(status=status, artifacts=artifacts)
