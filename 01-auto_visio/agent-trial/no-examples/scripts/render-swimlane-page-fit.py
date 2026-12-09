"""Build, reopen and verify horizontal or vertical native swimlanes in a single run."""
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
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import visio_core
from visio_core import GenerationConfig, generate
from visio_core.contracts import load, normalize
from visio_core.delivery_layout import diagnose
from visio_core.page_candidates import PageCandidates
from visio_core.page_fit import TOLERANCE_IN, apply_page, content_bounds, make_policy, paper_size
from visio_core.service import finish_page_report, json_bytes, publish, sha
from visio_core.text_layout import WindowsFont
from visio_core.vsdx_writer import print_setup_cells


def elapsed(start):
    return round(perf_counter() - start, 4)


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
            if min(l, t, w-r, h-b) < policy.margin - TOLERANCE_IN:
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


def render(args):
    from swimlane_shapes import DEFAULT_HEADER_FILL, DEFAULT_LANE_FILL, HEADER_POINTS, write_swimlanes

    started = perf_counter()
    if os.name != "nt":
        raise OSError("The native swimlane workflow requires desktop Visio on Windows.")
    output = args.output.parent.resolve() / args.output.name
    if output.suffix.lower() != ".vsdx":
        raise ValueError("Output must end in .vsdx")
    preview = output.with_suffix(".png")
    report = output.with_suffix(".swimlane.json")
    planned = output.with_suffix(".planned.json")
    validation = output.with_suffix(".validation.json")
    for path in (output, preview, report, planned, validation):
        if os.path.lexists(path):
            raise FileExistsError(f"Output already exists: {path}")
    lane_bytes = args.lanes.read_bytes()
    lanes = json.loads(lane_bytes.decode("utf-8-sig"))
    identity = {}
    flow = load(args.input, identity=identity)
    use_lane_page(flow, lanes)
    validator = Path(visio_core.__file__).resolve().parent.parent / "validate-vsdx.ps1"
    config = GenerationConfig(font_family=args.font_family, stencil=args.stencil,
                              target_width_mm=args.target_width_mm, target_height_mm=args.target_height_mm,
                              min_font_pt=args.min_font_pt, paper_orientation=getattr(args, "paper_orientation", None),
                              page_margin_in=getattr(args, "page_margin_in", None))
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
        write_swimlanes(base, lanes, staged, stencil=args.swimlane_stencil,
                        font_family=core["resources"]["fontFamily"])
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
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        cmd = [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
               Path(__file__).with_name("finalize-swimlane.ps1"), "-Source", staged, "-Drawing", drawing,
               "-Planned", base.with_suffix(".planned.json"), "-Swimlanes", spec, "-Preview", png,
               "-Report", native, "-Validator", validator]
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
        receipt["source"], receipt["preview"] = output.name, preview.name
        plan = json.loads(base.with_suffix(".planned.json").read_bytes())
        final = final_page(plan, flow, config, receipt, core["resources"]["fontFamily"])
        final_plan = work / "final.planned.json"
        final_plan.write_bytes(json_bytes(plan))
        timings = {"coreGeneration": core_seconds, "nativeShapes": shape_seconds,
                   "desktopProcess": desktop_seconds, "desktopPhases": receipt.pop("phaseSeconds"),
                   "toVerifiedArtifacts": elapsed(started)}
        result = {"status": "GENERATED", "version": core["version"],
                  "orientation": lanes.get("orientation", "horizontal"), "artifacts": {
                     "vsdx": output.name, "preview": preview.name, "report": report.name,
                     "scene": planned.name, "validation": validation.name},
                  "inputSha256": identity["inputSha256"], "effectiveInputSha256": core["identity"]["inputSha256"],
                  "laneSpecSha256": hashlib.sha256(lane_bytes).hexdigest(),
                  "coreChecks": core["checks"], "coreDiagnostics": core["diagnostics"],
                  "display": {"target": final["deliveryLayout"]["target"], "minimumEffectivePt": final["page_fit"]["minimum_effective_pt"]},
                  **final, "hashes": {"vsdx": sha(drawing), "preview": sha(png), "scene": sha(final_plan)},
                  "native": receipt, "timingsSeconds": timings}
        record = work / "receipt.json"
        record.write_bytes(json_bytes(result))
        final_validation = work / "final.validation.json"
        final_validation.write_bytes(json_bytes(result))
        publish([(drawing, output), (png, preview), (final_plan, planned), (record, report), (final_validation, validation)])
    return {"status": "GENERATED", "orientation": result["orientation"],
            "output": str(output), "preview": str(preview), "report": str(report), "planned": str(planned),
            "validation": str(validation), "tier": final["page_fit"]["tier"],
            "elapsedSeconds": elapsed(started), "timingsSeconds": timings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Positioned Visio Core JSON")
    parser.add_argument("lanes", type=Path, help="Lane bounds, member IDs and orientation (horizontal or vertical)")
    parser.add_argument("output", type=Path, help="New .vsdx output")
    parser.add_argument("--font-family")
    parser.add_argument("--target-width-mm", type=float)
    parser.add_argument("--target-height-mm", type=float)
    parser.add_argument("--min-font-pt", type=float)
    parser.add_argument("--paper-orientation", choices=("portrait", "landscape"))
    parser.add_argument("--page-margin-in", type=float)
    parser.add_argument("--stencil", type=Path, help="Basic flowchart stencil")
    parser.add_argument("--swimlane-stencil", type=Path, help="Visio cross-functional flowchart stencil")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        result = render(args)
    except (OSError, ValueError, RuntimeError, BadZipFile, ParseError) as exc:
        print(json.dumps({"status": "FAILED", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
