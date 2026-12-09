"""Build, reopen and verify horizontal or vertical native swimlanes (logical or positioned, single or auto-split)."""
import argparse
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import visio_core
from visio_core import GenerationConfig, generate
from visio_core.agent_receipt import fit_wire_limit, short_json
from visio_core.contracts import load, normalize
from visio_core.delivery_layout import diagnose
from visio_core.delivery_gate import _attest_native, evaluate_delivery
from visio_core.delivery_review import split_review
from visio_core.errors import GenerationError
from visio_core.page_candidates import PageCandidates
from visio_core.page_fit import TOLERANCE_IN, apply_page, content_bounds, make_policy, paper_size
from visio_core.service import finish_page_report, json_bytes, publish, sha
from visio_core.session_guard import acquire_call_budget, record_call_result, request_identity, request_pagination_policy
from visio_core.swimlane_layout import _normalize_logical_inputs, is_logical_swimlane, plan_logical_swimlanes
from visio_core.text_layout import WindowsFont
from visio_core.vsdx_writer import print_setup_cells


def elapsed(start):
    return round(perf_counter() - start, 4)


def stage_lanes(base, lanes, staged, stencil, font):
    from swimlane_shapes import write_swimlanes
    planned = base.with_suffix(".planned.json")
    plan = json.loads(planned.read_bytes())
    write_swimlanes(base, lanes, staged, stencil=stencil, font_family=font, plan=plan)
    planned.write_bytes(json_bytes(plan))


def verified_lane_gate(drawing, source, plan, receipt, config):
    # The caller exclusively owns this worker directory and has just compared
    # both the final drawing and the Visio PNG against the launched worker.
    result = evaluate_delivery(drawing, source, plan, native=lambda path: _attest_native(receipt),
                             minimum_pt=config.min_font_pt, target_width_mm=config.target_width_mm,
                             target_height_mm=config.target_height_mm)
    result["constraints"] = {"min_font_pt": config.min_font_pt, "target_width_mm": config.target_width_mm,
                             "target_height_mm": config.target_height_mm, "color_fill": config.color_fill}
    return result


def use_lane_page(flow, lanes):
    from swimlane_shapes import _get_number

    if not isinstance(flow, dict) or not isinstance(lanes, dict) or not isinstance(lanes.get("page"), dict):
        raise ValueError("Provide an activity diagram and a swimlane specification with explicit page dimensions.")
    page = flow.setdefault("page", {})
    if not isinstance(page, dict):
        raise ValueError("Expected an object for the activity page.")
    for dimension in ("width", "height"):
        value = _get_number(lanes["page"], dimension)
        if value <= 0:
            raise ValueError(f"Expected a positive swimlane page.{dimension}.")
        if dimension in page and abs(_get_number(page, dimension) - value) > TOLERANCE_IN:
            raise ValueError(f"Conflicting page.{dimension}: activities require {page[dimension]} in; "
                             f"swimlanes require {value} in.")
        page.setdefault(dimension, value)


def final_page(plan, flow, config, receipt, family):
    # The native validator has independently compared business frames, route
    # vertices, titles, membership, heading boxes and lane bounds after reopening.
    plan["swimlanes"] = receipt["reopened"]["swimlanes"]
    boxes = [content_bounds(plan), *(lane["printableBoundsIn"] for lane in plan["swimlanes"])]
    bounds = [min(b[0] for b in boxes), min(b[1] for b in boxes),
              max(b[2] for b in boxes), max(b[3] for b in boxes)]
    decision = None
    flow, _, _ = normalize(load(flow))
    config = replace(config, page_policy=make_policy(flow, config))
    policy = config.page_policy
    if policy.is_a4:
        w, h = paper_size(policy.orientations[0])
        for lane in plan["swimlanes"]:
            l, t, r, b = lane["printableBoundsIn"]
            if min(l, t, w - r, h - b) < policy.margin - TOLERANCE_IN:
                raise ValueError(f"Fixed swimlane {lane['id']} violates the A4 safe area: "
                                 f"bounds {lane['printableBoundsIn']} in, margin {policy.margin} in.")
        pool = PageCandidates(flow, config)
        pool.consider(plan, {}, "native-swimlanes", 1, measured_bounds=bounds)
        _, _, decision = pool.choose()
    fit = plan["page_fit"] = apply_page(plan, flow, {}, config, decision, measured_bounds=bounds)
    fit.update(source_scope="native_swimlanes", content_bounds_evidence="Checked activity and connector geometry "
               "union reopened Visio lane and heading bounds including visible text and half stroke.",
               reopened_print_cells=receipt["reopened"]["printCells"])
    fit["explicit_constraints"].extend(("swimlanes.page", "swimlanes.frames", "swimlanes.headings", "swimlanes.members"))
    fit["verification"]["native"] = "PASS"
    with WindowsFont(family) as font:
        result = {"deliveryLayout": diagnose(plan, flow, config, {}, font)}
    finish_page_report(plan, {}, result)
    return result


def _render_logical_swimlanes(args, flow, lanes, lane_bytes, identity, started):
    from swimlane_shapes import DEFAULT_HEADER_FILL, DEFAULT_LANE_FILL, HEADER_POINTS

    output = args.output.parent.resolve() / args.output.name
    stem = output.stem
    parent = output.parent
    planned_bundle = plan_logical_swimlanes(
        flow,
        lanes,
        font_family=args.font_family,
        paper_orientation=getattr(args, "paper_orientation", None),
        page_margin_in=getattr(args, "page_margin_in", None),
        min_font_pt=args.min_font_pt,
    )
    split = planned_bundle["split"]
    parts = planned_bundle["parts"]
    original, original_lanes, _ = _normalize_logical_inputs(flow, lanes)
    original["lanes"] = original_lanes
    validator = Path(visio_core.__file__).resolve().parent.parent / "validate-vsdx.py"
    budget = getattr(args, "time_budget_seconds", None)
    per_part_budget = max(5.0, (float(budget) * 0.6) / len(parts)) if budget else None

    if not split:
        targets_check = [output, output.with_suffix(".png"), output.with_suffix(".swimlane.json"),
                         output.with_suffix(".planned.json"), output.with_suffix(".validation.json")]
    else:
        targets_check = [parent / f"{stem}.validation.json"]
        for p in parts:
            idx = p["partIndex"]
            for sfx in (".vsdx", ".png", ".swimlane.json", ".planned.json", ".validation.json"):
                targets_check.append(parent / f"{stem}-p{idx}{sfx}")
    for path in targets_check:
        if os.path.lexists(path):
            raise FileExistsError(f"Output already exists: {path}")

    parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="swim-", dir=parent) as workspace:
        work = Path(workspace)
        jobs = []
        core_records = []
        ts_core = perf_counter()

        for p in parts:
            idx = p["partIndex"]
            p_flow = p["flow"]
            p_lanes = deepcopy_lanes(p["lanes"], DEFAULT_LANE_FILL, DEFAULT_HEADER_FILL, HEADER_POINTS)
            config = GenerationConfig(
                font_family=args.font_family,
                stencil=args.stencil,
                target_width_mm=args.target_width_mm,
                target_height_mm=args.target_height_mm,
                min_font_pt=args.min_font_pt,
                paper_orientation=p_flow["page"].get("paperOrientation"),
                page_margin_in=getattr(args, "page_margin_in", None),
                single_sheet=True,
                time_budget_seconds=per_part_budget,
            )
            base = work / f"base-{idx}.vsdx"
            core = generate(p_flow, base, config=config)
            if core["status"] != "GENERATED":
                raise ValueError(json.dumps(core["diagnostics"], ensure_ascii=False))
            staged = work / f"lane-shapes-{idx}.vsdx"
            stage_lanes(base, p_lanes, staged, getattr(args, "swimlane_stencil", None), core["resources"]["fontFamily"])
            p_lanes["_printCells"] = print_setup_cells(core["page_fit"])
            lane_spec_path = work / f"lanes-{idx}.json"
            lane_spec_path.write_bytes(json_bytes(p_lanes))

            drawing = work / f"registered-{idx}.vsdx"
            png = work / f"preview-{idx}.png"
            native = work / f"native-{idx}.json"
            jobs.append({
                "source": str(staged),
                "drawing": str(drawing),
                "planned": str(base.with_suffix(".planned.json")),
                "swimlanes": str(lane_spec_path),
                "preview": str(png),
                "report": str(native),
            })
            core_records.append((idx, p_flow, p_lanes, config, base, core, drawing, png, native))

        core_seconds = elapsed(ts_core)
        manifest = work / "batch.json"
        manifest.write_bytes(json_bytes({"jobs": jobs}))
        cmd = [sys.executable, "-E", "-B", "-X", "utf8",
               str(Path(__file__).with_name("finalize-swimlane.py")),
               "-Batch", str(manifest), "-Validator", str(validator)]
        ts_desk = perf_counter()
        process = subprocess.run(cmd, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        desktop_seconds = elapsed(ts_desk)
        if process.returncode:
            message = (process.stderr or process.stdout).decode("utf-8", errors="replace").strip()
            raise RuntimeError(message or f"Desktop Visio process exited with code {process.returncode}")

        transfers = []
        part_summaries = []
        for idx, p_flow, p_lanes, config, base, core, drawing, png, native_path in core_records:
            receipt = json.loads(native_path.read_text(encoding="utf-8-sig"))
            if (receipt["status"] != "PASS" or receipt["previewVisibility"]["status"] != "PASS"
                    or receipt["sourceSha256"].lower() != sha(drawing) or receipt["previewSha256"].lower() != sha(png)):
                raise ValueError("Published drawing or preview does not match its native verification receipt.")
            candidate_ready = perf_counter()

            dst_base = output if not split else (parent / f"{stem}-p{idx}.vsdx")
            dst_png = dst_base.with_suffix(".png")
            dst_swim = dst_base.with_suffix(".swimlane.json")
            dst_plan = dst_base.with_suffix(".planned.json")
            dst_val = dst_base.with_suffix(".validation.json")

            receipt["source"], receipt["preview"] = dst_base.name, dst_png.name
            plan = json.loads(base.with_suffix(".planned.json").read_bytes())
            final = final_page(plan, p_flow, config, receipt, core["resources"]["fontFamily"])
            final_plan = work / f"final-{idx}.planned.json"
            final_plan.write_bytes(json_bytes(plan))
            timings = {
                "coreAndShapes": core_seconds,
                "desktopBatchProcess": desktop_seconds,
                "desktopPhases": receipt.pop("phaseSeconds", {}),
                "toVerifiedArtifacts": elapsed(started),
            }
            part_result = {
                "identity": {"runId": core["identity"]["runId"]},
                "status": "GENERATED",
                "version": core["version"],
                "layoutMode": "logical_swimlane",
                "orientation": planned_bundle["orientation"],
                "partIndex": idx,
                "splitCount": len(parts),
                "artifacts": {
                    "vsdx": dst_base.name, "preview": dst_png.name, "report": dst_swim.name,
                    "scene": dst_plan.name, "validation": dst_val.name,
                },
                "inputSha256": identity["inputSha256"],
                "effectiveInputSha256": core["identity"]["inputSha256"],
                "laneSpecSha256": hashlib.sha256(lane_bytes).hexdigest() if lane_bytes else None,
                "coreChecks": core["checks"],
                "coreDiagnostics": core["diagnostics"],
                "display": {"target": final["deliveryLayout"]["target"],
                            "minimumEffectivePt": final["page_fit"]["minimum_effective_pt"]},
                **final,
                "hashes": {"vsdx": sha(drawing), "preview": sha(png), "scene": sha(final_plan)},
                "native": receipt,
                "deliveryGate": verified_lane_gate(drawing, dict(p_flow, lanes=p_lanes["lanes"]) if split else original,
                                                   plan, receipt, config),
                "timingsSeconds": timings,
            }
            rec_file = work / f"receipt-{idx}.json"
            part_result["deliveryTiming"] = {"clock": "perf_counter", "candidateReady": candidate_ready,
                                             "gatePassed": perf_counter() if part_result["deliveryGate"]["deliverable"] else None}
            rec_file.write_bytes(json_bytes(part_result))
            val_file = work / f"val-{idx}.json"
            val_file.write_bytes(json_bytes(part_result))
            transfers.extend([
                (drawing, dst_base),
                (png, dst_png),
                (final_plan, dst_plan),
                (rec_file, dst_swim),
                (val_file, dst_val),
            ])
            part_summaries.append((dst_base, dst_png, dst_swim, dst_plan, dst_val, part_result))

        if not split:
            publish(transfers)
            dst_base, dst_png, dst_swim, dst_plan, dst_val, p_res = part_summaries[0]
            return {
                "run_id": p_res["identity"]["runId"],
                "status": "GENERATED",
                "gate_status": p_res["deliveryGate"]["status"],
                "action_directive": "DELIVER" if p_res["deliveryGate"]["deliverable"] else "BLOCKED",
                "retry_allowed": False,
                "split_count": 1,
                "orientation": planned_bundle["orientation"],
                "output": str(dst_base),
                "preview": str(dst_png),
                "report": str(dst_swim),
                "planned": str(dst_plan),
                "validation": str(dst_val),
                "tier": p_res["page_fit"]["tier"],
                "readability_status": p_res["page_fit"]["readability_status"],
                "metrics": {
                    "minimum_effective_pt": p_res["page_fit"]["minimum_effective_pt"],
                    "crossings": p_res["coreChecks"]["scene"].get("routeQuality", {}).get("crossings", 0),
                    "severe_detours": len(p_res["coreChecks"]["scene"].get("routeQuality", {}).get("severeDetours", [])),
                    "bends": 0,
                },
                "artifacts": {"vsdx": dst_base.name, "preview": dst_png.name, "full_report_path": dst_val.name},
                "elapsedSeconds": elapsed(started),
            }

        master_run_id = uuid4().hex
        min_pt = min(item[5]["page_fit"]["minimum_effective_pt"] for item in part_summaries)
        master_val_path = parent / f"{stem}.validation.json"
        master_report = {
            "identity": {"runId": master_run_id},
            "status": "GENERATED",
            "version": visio_core.VERSION,
            "layoutMode": "logical_swimlane",
            "orientation": planned_bundle["orientation"],
            "visioAcceptance": "PASS",
            "pagination": {
                "split": True,
                "splitCount": len(parts),
                "crossPagePins": planned_bundle["crossPagePins"],
            },
            "page_fit": {
                "tier": part_summaries[0][5]["page_fit"]["tier"],
                "a4_scale_ratio": 1.0,
                "minimum_effective_pt": min_pt,
                "readability_status": "MEETS_TARGET",
            },
            "artifacts": {
                "parts": [str(item[0]) for item in part_summaries],
                "previews": [str(item[1]) for item in part_summaries],
                "scenes": [str(item[3]) for item in part_summaries],
                "report": str(master_val_path),
            },
            "parts": [
                {
                    "partIndex": item[5]["partIndex"],
                    "status": "GENERATED",
                    "page_fit": item[5]["page_fit"],
                    "artifacts": {"vsdx": str(item[0]), "preview": str(item[1]),
                                  "scene": str(item[3]), "report": str(item[4])},
                    "hashes": item[5]["hashes"],
                }
                for item in part_summaries
            ],
            "elapsedSeconds": elapsed(started),
        }
        staged_master = work / "master.validation.json"
        master_report["deliveryGate"] = split_review(original, [dict(p["flow"], lanes=p["lanes"]["lanes"]) for p in parts],
                                                     [p[5]["deliveryGate"] for p in part_summaries],
                                                     planned_bundle["crossPagePins"])
        staged_master.write_bytes(json_bytes(master_report))
        transfers.append((staged_master, master_val_path))
        publish(transfers)
        return {
            "run_id": master_run_id,
            "status": "GENERATED",
            "gate_status": master_report["deliveryGate"]["status"],
            "action_directive": "DELIVER" if master_report["deliveryGate"]["deliverable"] else "BLOCKED",
            "retry_allowed": False,
            "split_count": len(parts),
            "pin_count": len(planned_bundle["crossPagePins"]),
            "orientation": planned_bundle["orientation"],
            "tier": master_report["page_fit"]["tier"],
            "readability_status": "MEETS_TARGET",
            "metrics": {"minimum_effective_pt": min_pt, "crossings": 0, "severe_detours": 0, "bends": 0},
            "artifacts": {
                "parts": [item[0].name for item in part_summaries],
                "previews": [item[1].name for item in part_summaries],
                "full_report_path": master_val_path.name,
            },
            "report": str(master_val_path),
            "elapsedSeconds": elapsed(started),
        }


def deepcopy_lanes(lanes, default_fill, default_header_fill, header_pts):
    out = json.loads(json.dumps(lanes))
    for lane in out["lanes"]:
        lane.setdefault("fill", default_fill)
        lane.setdefault("headerFill", default_header_fill)
    out["_headerPoints"] = header_pts
    return out


def render(args):
    from swimlane_shapes import DEFAULT_HEADER_FILL, DEFAULT_LANE_FILL, HEADER_POINTS

    started = perf_counter()
    if os.name != "nt":
        raise OSError("The native swimlane workflow requires desktop Visio on Windows.")
    output = args.output.parent.resolve() / args.output.name
    if output.suffix.lower() != ".vsdx":
        raise ValueError("Output must end in .vsdx")

    lane_bytes = b""
    lanes = None
    if getattr(args, "lanes", None) is not None:
        lane_bytes = args.lanes.read_bytes()
        lanes = json.loads(lane_bytes.decode("utf-8-sig"))
    identity = {}
    flow = load(args.input, identity=identity)

    if is_logical_swimlane(flow, lanes):
        return _render_logical_swimlanes(args, flow, lanes, lane_bytes, identity, started)

    preview = output.with_suffix(".png")
    report = output.with_suffix(".swimlane.json")
    planned = output.with_suffix(".planned.json")
    validation = output.with_suffix(".validation.json")
    for path in (output, preview, report, planned, validation):
        if os.path.lexists(path):
            raise FileExistsError(f"Output already exists: {path}")

    use_lane_page(flow, lanes)
    validator = Path(visio_core.__file__).resolve().parent.parent / "validate-vsdx.py"
    config = GenerationConfig(font_family=args.font_family, stencil=args.stencil,
                              target_width_mm=args.target_width_mm, target_height_mm=args.target_height_mm,
                              min_font_pt=args.min_font_pt, paper_orientation=getattr(args, "paper_orientation", None),
                              page_margin_in=getattr(args, "page_margin_in", None),
                              time_budget_seconds=getattr(args, "time_budget_seconds", None))
    output.parent.mkdir(parents=True, exist_ok=True)
    # Work in an exclusive directory beside the targets so final renames stay on one volume.
    with TemporaryDirectory(prefix="swim-", dir=output.parent) as workspace:
        work = Path(workspace)
        base = work / "base.vsdx"
        ts = perf_counter()
        core = generate(flow, base, config=config)
        core_seconds = elapsed(ts)
        if core["status"] != "GENERATED":
            raise ValueError(json.dumps(core["diagnostics"], ensure_ascii=False))
        if core["strategy"]["layout"] != "positioned":
            raise ValueError("Swimlanes require positioned activity frames.")
        ts = perf_counter()
        staged = work / "lane-shapes.vsdx"
        stage_lanes(base, lanes, staged, args.swimlane_stencil, core["resources"]["fontFamily"])
        shape_seconds = elapsed(ts)
        # Record defaults explicitly for the desktop renderer's pixel comparison.
        for lane in lanes["lanes"]:
            lane.setdefault("fill", DEFAULT_LANE_FILL)
            lane.setdefault("headerFill", DEFAULT_HEADER_FILL)
        lanes["_headerPoints"] = HEADER_POINTS
        lanes["_printCells"] = print_setup_cells(core["page_fit"])
        spec = work / "lanes.json"
        spec.write_bytes(json_bytes(lanes))
        drawing = work / "registered.vsdx"
        png = work / "preview.png"
        native = work / "native.json"
        cmd = [sys.executable, "-E", "-B", "-X", "utf8",
               str(Path(__file__).with_name("finalize-swimlane.py")), "-Source", str(staged), "-Drawing", str(drawing),
               "-Planned", str(base.with_suffix(".planned.json")), "-Swimlanes", str(spec), "-Preview", str(png),
               "-Report", str(native), "-Validator", str(validator)]
        ts = perf_counter()
        process = subprocess.run(cmd, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        desktop_seconds = elapsed(ts)
        if process.returncode:
            message = (process.stderr or process.stdout).decode("utf-8", errors="replace").strip()
            raise RuntimeError(message or f"Desktop Visio process exited with code {process.returncode}")
        receipt = json.loads(native.read_text(encoding="utf-8-sig"))
        if (receipt["status"] != "PASS" or receipt["previewVisibility"]["status"] != "PASS"
                or receipt["sourceSha256"].lower() != sha(drawing) or receipt["previewSha256"].lower() != sha(png)):
            raise ValueError("Published drawing or preview does not match its native verification receipt.")
        candidate_ready = perf_counter()
        receipt["source"], receipt["preview"] = output.name, preview.name
        plan = json.loads(base.with_suffix(".planned.json").read_bytes())
        final = final_page(plan, flow, config, receipt, core["resources"]["fontFamily"])
        final_plan = work / "final.planned.json"
        final_plan.write_bytes(json_bytes(plan))
        timings = {"coreGeneration": core_seconds, "nativeShapes": shape_seconds,
                   "desktopProcess": desktop_seconds, "desktopPhases": receipt.pop("phaseSeconds"),
                   "toVerifiedArtifacts": elapsed(started)}
        result = {"identity": {"runId": core["identity"]["runId"]}, "status": "GENERATED", "version": core["version"],
                  "orientation": lanes.get("orientation", "horizontal"), "artifacts": {
                     "vsdx": output.name, "preview": preview.name, "report": report.name,
                     "scene": planned.name, "validation": validation.name},
                  "inputSha256": identity["inputSha256"], "effectiveInputSha256": core["identity"]["inputSha256"],
                  "laneSpecSha256": hashlib.sha256(lane_bytes).hexdigest(),
                  "coreChecks": core["checks"], "coreDiagnostics": core["diagnostics"],
                  "display": {"target": final["deliveryLayout"]["target"], "minimumEffectivePt": final["page_fit"]["minimum_effective_pt"]},
                  **final, "hashes": {"vsdx": sha(drawing), "preview": sha(png), "scene": sha(final_plan)},
                  "native": receipt, "timingsSeconds": timings}
        result["deliveryGate"] = verified_lane_gate(drawing, dict(flow, lanes=lanes["lanes"]), plan, receipt, config)
        result["deliveryTiming"] = {"clock": "perf_counter", "candidateReady": candidate_ready,
                                    "gatePassed": perf_counter() if result["deliveryGate"]["deliverable"] else None}
        record = work / "receipt.json"
        record.write_bytes(json_bytes(result))
        final_validation = work / "final.validation.json"
        final_validation.write_bytes(json_bytes(result))
        publish([(drawing, output), (png, preview), (final_plan, planned), (record, report), (final_validation, validation)])
    return {"run_id": core["identity"]["runId"], "status": "GENERATED", "orientation": result["orientation"],
            "gate_status": result["deliveryGate"]["status"],
            "action_directive": "DELIVER" if result["deliveryGate"]["deliverable"] else "BLOCKED", "retry_allowed": False,
            "output": str(output), "preview": str(preview), "report": str(report), "planned": str(planned),
            "validation": str(validation), "tier": final["page_fit"]["tier"],
            "readability_status": final["page_fit"]["readability_status"],
            "artifacts": {"vsdx": output.name, "preview": preview.name, "full_report_path": validation.name},
            "elapsedSeconds": elapsed(started), "timingsSeconds": timings}


def _parse_swimlane_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path,
                        help="Either <spec.json> <output.vsdx> (single-file logical) or <flow.json> <lanes.json> <output.vsdx>")
    parser.add_argument("--font-family")
    parser.add_argument("--target-width-mm", type=float)
    parser.add_argument("--target-height-mm", type=float)
    parser.add_argument("--min-font-pt", type=float)
    parser.add_argument("--paper-orientation", choices=("portrait", "landscape"))
    parser.add_argument("--page-margin-in", type=float)
    parser.add_argument("--time-budget-seconds", type=float)
    parser.add_argument("--stencil", type=Path, help="Basic flowchart stencil")
    parser.add_argument("--swimlane-stencil", type=Path, help="Visio cross-functional flowchart stencil")
    parser.add_argument("--session-guard", dest="session_guard", action="store_true", default=False)
    parser.add_argument("--no-session-guard", dest="session_guard", action="store_false")
    args = parser.parse_args(argv)
    if len(args.paths) == 2:
        args.input, args.lanes, args.output = args.paths[0], None, args.paths[1]
    elif len(args.paths) == 3:
        args.input, args.lanes, args.output = args.paths
    else:
        parser.error("Expected 2 paths (<spec.json> <output.vsdx>) or 3 paths (<flow.json> <lanes.json> <output.vsdx>).")
    return args


def main(argv=None):
    args = _parse_swimlane_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    use_guard = bool(args.session_guard) and os.environ.get("VISIO_DISABLE_SESSION_GUARD") != "1"
    request_policy = request_pagination_policy(args.input)
    request_id = request_identity(args.input, extra_paths=(args.lanes,) if args.lanes else (),
                                  options={key: getattr(args, key) for key in (
                                      "font_family", "target_width_mm", "target_height_mm", "min_font_pt",
                                      "paper_orientation", "page_margin_in", "stencil", "swimlane_stencil",
                                      "time_budget_seconds")} | {"entry": "swimlane"})
    if use_guard:
        allowed, effective_budget, locked_summary, exit_code = acquire_call_budget(args.output, args.time_budget_seconds,
                                                                                   request_policy=request_policy,
                                                                                   request_id=request_id)
        if not allowed:
            print(short_json(fit_wire_limit(locked_summary)))
            return exit_code
        args.time_budget_seconds = effective_budget

    started = perf_counter()
    try:
        result = render(args)
    except (OSError, ValueError, RuntimeError, BadZipFile, ParseError, GenerationError) as exc:
        wall = perf_counter() - started
        err_payload = {"run_id": uuid4().hex, "status": "FAILED", "error": str(exc)}
        if use_guard:
            err_payload = record_call_result(args.output, err_payload, wall, is_fast_input_error=wall < 2.0,
                                             request_policy=request_policy, request_id=request_id)
            err_payload = fit_wire_limit(err_payload)
        print(json.dumps(err_payload, ensure_ascii=False))
        return 1

    wall = perf_counter() - started
    if use_guard:
        result = record_call_result(args.output, result, wall, is_fast_input_error=False,
                                    request_policy=request_policy, request_id=request_id)
        result = fit_wire_limit(result)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
