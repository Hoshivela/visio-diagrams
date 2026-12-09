"""Verify an independently extracted Python-migration skill on Windows.

Usage: python -B verify_python_migration.py --bundle skill.zip --output NEW_DIR

Requires the chosen Python's pywin32 and Pillow, installed desktop Visio and
its basic/cross-functional stencils. No historical drawings or external test
fixtures are used. Every input, subprocess log, native receipt and output is
retained. Non-Windows hosts produce BLOCKED evidence and never native PASS.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from time import perf_counter
import traceback
from xml.etree import ElementTree as ET
from zipfile import ZipFile


A4_IN = [210. / 25.4, 297. / 25.4]
CASE_NAMES = ("a4-core-native-pdf-style", "oversized-core-native-pdf", "legacy-com",
              "horizontal-swimlane", "vertical-swimlane")


class VerificationFailure(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise VerificationFailure(message)


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def extract_bundle(bundle, destination):
    destination.mkdir()
    with ZipFile(bundle) as archive:
        require(archive.testzip() is None, "The skill ZIP failed its CRC check.")
        for item in archive.infolist():
            target = (destination / item.filename).resolve()
            require(target.is_relative_to(destination.resolve()), f"Unsafe ZIP member: {item.filename}")
            require((item.external_attr >> 16) & 0o170000 != 0o120000,
                    f"Symbolic links are not accepted in the skill ZIP: {item.filename}")
        archive.extractall(destination)
    scripts = destination / "visio-diagrams" / "scripts"
    expected = ("run.py", "render_native.py", "render-visio.py", "validate-vsdx.py", "export-pdf.py",
                "style-workflow.py", "render-swimlane.py", "finalize-swimlane.py", "resolve-python.ps1")
    for name in expected:
        require((scripts / name).is_file(), f"Missing public entry in the independent ZIP: {name}")
    remaining = sorted(path.relative_to(destination).as_posix() for path in destination.rglob("*.ps1"))
    require(remaining == ["visio-diagrams/scripts/resolve-python.ps1"],
            f"Unexpected remaining PowerShell files: {remaining}")
    return scripts


def run_step(report, output, name, command, *, cwd, timeout=120):
    number = len(report["steps"]) + 1
    logs = output / "logs"
    logs.mkdir(exist_ok=True)
    stem = f"{number:02d}-{name}"
    entry = {"id": stem, "name": name, "command": [str(value) for value in command],
             "cwd": str(cwd), "timeoutSeconds": timeout,
             "startedUtc": datetime.now(timezone.utc).isoformat(), "status": "RUNNING"}
    report["steps"].append(entry)
    write_json(logs / (stem + ".command.json"), entry)
    started = perf_counter()
    stdout = stderr = b""
    print(f"[{stem}] starting", flush=True)
    try:
        process = subprocess.run(entry["command"], cwd=cwd, capture_output=True, timeout=timeout,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        stdout, stderr = process.stdout, process.stderr
        entry.update(exitCode=process.returncode, status="PASS" if process.returncode == 0 else "FAILED")
    except subprocess.TimeoutExpired as error:
        stdout, stderr = error.stdout or b"", error.stderr or b""
        entry.update(exitCode=None, status="TIMED_OUT", error=f"Exceeded {timeout} seconds.",
                     cleanup="The worker was stopped. Desktop Visio shutdown after this timeout is not independently confirmed.")
    except OSError as error:
        entry.update(exitCode=None, status="FAILED", error=str(error))
    finally:
        entry["wallSeconds"] = round(perf_counter() - started, 6)
        for key, content in (("stdout", stdout), ("stderr", stderr)):
            path = logs / (stem + f".{key}.txt")
            path.write_bytes(content)
            entry[key] = path.relative_to(output).as_posix()
            entry[key + "Sha256"] = digest(path)
        write_json(logs / (stem + ".command.json"), entry)
        write_json(output / "verification.json", report)
    print(f"[{stem}] {entry['status']} ({entry['wallSeconds']:.3f}s)", flush=True)
    require(entry["status"] == "PASS", f"{stem} {entry['status']}; see its stdout/stderr and command receipt.")
    return stdout


def python_command(script, *arguments):
    # Native subprocesses need site initialization for pywin32 and Pillow.
    return [sys.executable, "-E", "-B", "-X", "utf8", script, *arguments]


def generation_receipt(drawing, request, *, legacy=False):
    receipt = read_json(drawing.with_suffix(".validation.json"))
    require(receipt.get("status") == "GENERATED", f"Generation did not succeed: {receipt.get('diagnostics')}")
    require(receipt.get("identity", {}).get("inputSha256") == digest(request), "Input hash is not bound to generation.")
    for key, path in (("vsdx", drawing), ("scene", drawing.with_suffix(".planned.json")),
                      ("preview", drawing.with_suffix(".png" if legacy else ".svg"))):
        require(receipt.get("hashes", {}).get(key, "").lower() == digest(path), f"Generated {key} hash differs.")
    with ZipFile(drawing) as package:
        require(package.testzip() is None and "visio/pages/page1.xml" in package.namelist(), "VSDX package is unreadable.")
    if legacy:
        require(receipt.get("legacyCom", {}).get("nativeVerification") == "PASS",
                "The explicit COM backend did not return its actual native verification.")
    else:
        for check in ("scene", "vsdx", "svg"):
            require(receipt.get("checks", {}).get(check, {}).get("status") == "PASS", f"Missing successful {check} check.")
    return receipt


def native_receipt(drawing, receipt_file, saved, preview):
    receipt = read_json(receipt_file)
    require(receipt.get("status") == "PASS" and receipt.get("fontVerification") == "PASS",
            f"Native acceptance failed: {receipt.get('error')}")
    for phase in ("opened", "afterSave", "reopened"):
        require(phase in receipt and receipt[phase].get("routeVertices", 0) >= 2,
                f"Missing actual {phase} geometry evidence.")
    for field, artifact in (("sourceSha256", drawing), ("savedSha256", saved), ("previewSha256", preview)):
        require(receipt.get(field, "").lower() == digest(artifact), f"Native {field} no longer matches its artifact.")
    move = receipt.get("move", {})
    require(move.get("endpointStatus") == "PASS" and move.get("checkedEndpoints", 0) >= 1,
            "No actual moved endpoint was verified.")
    wanted = (.18, .12)
    require(len(move.get("actualNodeDeltaIn", ())) == 2 and
            all(math.isclose(a, b, abs_tol=.001) for a, b in zip(move["actualNodeDeltaIn"], wanted)),
            "The representative node did not move by the expected amount.")
    for endpoint in move["endpoints"]:
        require(len(endpoint.get("deltaIn", ())) == 2 and
                all(math.isclose(a, b, abs_tol=.001) for a, b in zip(endpoint["deltaIn"], wanted)),
                "A glued endpoint did not follow the real node movement.")
    require(preview.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), "Native preview is not a PNG.")
    return {"receipt": receipt_file.name, "sourceSha256": receipt["sourceSha256"],
            "fontVerification": receipt["fontVerification"], "checkedEndpoints": move["checkedEndpoints"],
            "visioVersion": receipt.get("visioVersion"), "visioBuild": receipt.get("visioBuild")}


def inspect_pdf(path, expected_size_in):
    """Read native PDF page dictionaries without adding a runtime dependency.

    Unsupported/compressed page dictionaries fail this inspection explicitly;
    that result does not diagnose the product's export as invalid.
    """
    data = path.read_bytes()
    require(data.startswith(b"%PDF-"), "The export is not a PDF file.")
    objects = {}
    for match in re.finditer(rb"(?ms)(\d+)\s+(\d+)\s+obj\b(.*?)\bendobj\b", data):
        # Do not mistake a content-stream token for a page dictionary property.
        objects[(int(match[1]), int(match[2]))] = re.split(rb"\bstream(?:\r\n|\r|\n)", match[3], maxsplit=1)[0]
    pages = [key for key, body in objects.items() if re.search(rb"/Type\s*/Page\b", body)]
    require(len(pages) == 1,
            "PDF_PAPER_SIZE_UNCONFIRMED: cannot identify exactly one uncompressed PDF page dictionary. "
            "The PDF is preserved; this parser limitation does not establish a faulty product export.")
    body, visited, box, rotate, user_unit = objects[pages[0]], set(), None, None, None
    while body is not None:
        if box is None:
            match = re.search(rb"/MediaBox\s*\[([^\]]+)\]", body)
            if match:
                box = [float(item) for item in match[1].split()]
            else:
                reference = re.search(rb"/MediaBox\s+(\d+)\s+(\d+)\s+R\b", body)
                if reference:
                    array = objects.get((int(reference[1]), int(reference[2])), b"")
                    match = re.search(rb"\[([^\]]+)\]", array)
                    if match:
                        box = [float(item) for item in match[1].split()]
        if rotate is None:
            match = re.search(rb"/Rotate\s+([-+]?\d+)\b", body)
            if match:
                rotate = int(match[1])
        if user_unit is None:
            match = re.search(rb"/UserUnit\s+([-+]?(?:\d+(?:\.\d*)?|\.\d+))", body)
            if match:
                user_unit = float(match[1])
        parent = re.search(rb"/Parent\s+(\d+)\s+(\d+)\s+R\b", body)
        if parent is None:
            break
        key = (int(parent[1]), int(parent[2]))
        require(key not in visited, "PDF_PAPER_SIZE_UNCONFIRMED: cyclic PDF page tree; output preserved.")
        visited.add(key)
        body = objects.get(key)
    require(box is not None and len(box) == 4,
            "PDF_PAPER_SIZE_UNCONFIRMED: MediaBox could not be read; the PDF is preserved for independent inspection.")
    scale = 1. if user_unit is None else user_unit
    size_in = [(box[2] - box[0]) * scale / 72., (box[3] - box[1]) * scale / 72.]
    if (rotate or 0) % 180 == 90:
        size_in.reverse()
    require(all(value > 0 and math.isfinite(value) for value in size_in), "Invalid PDF page dimensions.")
    require(all(abs(a - b) * 25.4 <= .5 for a, b in zip(size_in, expected_size_in)),
            f"PDF physical page size differs: actual={size_in} in, expected={expected_size_in} in.")
    return {"status": "PASS", "pages": 1, "mediaBoxPt": box, "rotate": rotate or 0,
            "actualPageSizeMm": [round(value * 25.4, 5) for value in size_in],
            "expectedPageSizeMm": [value * 25.4 for value in expected_size_in],
            "sha256": digest(path), "scope": "Actual PDF physical page dimensions; full visual/content review remains separate."}


def basic_input():
    return {"schema": "visio.diagram/1.0", "layout": {"mode": "positioned"},
            "page": {"width": A4_IN[0], "height": A4_IN[1]},
            "nodes": [
                {"id": "start", "kind": "terminator", "text": "开始", "fontSize": 11,
                 "position": {"x": 2.4, "y": 1.2}, "size": {"width": 2., "height": .7}},
                {"id": "note", "kind": "box", "text": "登记事项", "fontSize": 11,
                 "position": {"x": 2.4, "y": 3.}, "size": {"width": 2., "height": .7}},
                {"id": "review", "kind": "box", "text": "核对结果", "fontSize": 11,
                 "position": {"x": 2.4, "y": 4.8}, "size": {"width": 2., "height": .7}},
                {"id": "done", "kind": "ellipse", "text": "", "fontSize": 11,
                 "position": {"x": 3.15, "y": 6.6}, "size": {"width": .5, "height": .5}},
            ], "edges": [
                {"id": "begin", "from": "start", "to": "note", "fromPort": "bottom", "toPort": "top",
                 "text": "提交", "fontSize": 9, "lineColor": "#2E8B57"},
                {"id": "check", "from": "note", "to": "review", "fromPort": "bottom", "toPort": "top",
                 "dashed": True, "lineColor": "#E8821C"},
                {"id": "finish", "from": "review", "to": "done", "fromPort": "bottom", "toPort": "top"},
            ]}


def wide_input():
    return {"schema": "visio.diagram/1.0", "layout": {"mode": "positioned"}, "page": {},
            "nodes": [{"id": key, "kind": "box", "text": text, "fontSize": 16,
                       "position": {"x": x, "y": 1.2}, "size": {"width": 2., "height": .9}}
                      for key, text, x in (("start", "起点", .9), ("finish", "终点", 14.))],
            "edges": [{"id": "wide", "from": "start", "to": "finish", "fromPort": "right", "toPort": "left"}]}


def legacy_input():
    return {"page": {"width": A4_IN[0], "height": A4_IN[1], "diagramType": "flowchart"},
            "nodes": [{"id": key, "kind": "box", "text": text, "fontSize": 11,
                       "x": 2., "y": y, "w": 2., "h": .8}
                      for key, text, y in (("a", "旧接口开始", 2.), ("b", "旧接口结束", 4.))],
            "edges": [{"id": "ab", "from": "a", "to": "b", "fromPort": "bottom", "toPort": "top"}]}


def lane_input(vertical):
    page = {"width": A4_IN[0], "height": A4_IN[1]}
    positions = ((1.4, 2.7), (4.8, 4.4)) if vertical else ((2.6, 1.45), (4.8, 3.65))
    flow = {"schema": "visio.diagram/1.0", "layout": {"mode": "positioned"}, "page": page,
            "nodes": [{"id": key, "text": text, "position": {"x": xy[0], "y": xy[1]},
                       "size": {"width": 1.8 if vertical else 1.4, "height": .7}}
                      for key, text, xy in zip(("receive", "review"), ("接收", "核对"), positions)],
            "edges": [{"id": "handoff", "from": "receive", "to": "review", "fromPort": "right",
                       "toPort": "left" if vertical else "top"}]}
    if vertical:
        lanes = {"orientation": "vertical", "page": dict(page), "top": 1., "headerBottom": 2., "bottom": 6.,
                 "lanes": [{"id": "first", "title": "接收岗", "left": .8, "right": 4., "members": ["receive"]},
                           {"id": "second", "title": "审核岗", "left": 4., "right": 7.5, "members": ["review"]}]}
    else:
        lanes = {"orientation": "horizontal", "page": dict(page), "left": .8, "right": 7.3, "headerRight": 2.3,
                 "lanes": [{"id": "first", "title": "接收岗", "top": 1., "bottom": 3., "members": ["receive"]},
                           {"id": "second", "title": "审核岗", "top": 3., "bottom": 5.5, "members": ["review"]}]}
    return flow, lanes


def verify(bundle, output):
    output.mkdir(parents=True, exist_ok=False)
    started = perf_counter()
    report = {"schema": "visio.python-migration-verification/1", "status": "RUNNING",
              "bundle": str(bundle), "bundleSha256": digest(bundle) if bundle.is_file() else None,
              "startedUtc": datetime.now(timezone.utc).isoformat(), "python": sys.version,
              "executable": sys.executable, "platform": platform.platform(), "steps": [],
              "cases": {name: {"status": "NOT_RUN"} for name in CASE_NAMES},
              "scope": "Independent ZIP, real Windows generation/COM/roundtrip/movement/PNG/PDF/style/swimlanes. No mocked native acceptance."}
    try:
        if sys.platform != "win32":
            report.update(status="BLOCKED", errorCode="WINDOWS_REQUIRED",
                          error="Native migration acceptance requires Windows and desktop Visio; no native stage was run.")
            return report
        require((3, 11) <= sys.version_info[:2] < (4, 0), "Use Python 3.11 or later in the 3.x series.")
        require(bundle.is_file(), f"Skill ZIP does not exist: {bundle}")
        scripts = extract_bundle(bundle, output / "installed-skill")
        try:
            environment = run_step(report, output, "environment", python_command(scripts / "run.py", "check", "swimlane"),
                                   cwd=output, timeout=120)
            environment = json.loads(environment.decode("utf-8-sig"))
            require(environment.get("status") == "READY", "Windows runtime/stencil/native dependencies are unavailable.")
            report["environment"] = environment
        except (VerificationFailure, ValueError) as error:
            report.update(status="BLOCKED", errorCode="ENVIRONMENT_NOT_READY", error=str(error))
            return report

        def step(name, script, *args, folder, timeout=120):
            return run_step(report, output, name, python_command(scripts / script, *args), cwd=folder, timeout=timeout)

        def native(name, drawing, planned, folder, move_node):
            saved, png, receipt = (folder / (name + suffix) for suffix in (".saved.vsdx", ".png", ".native.json"))
            step(name, "validate-vsdx.py", "--vsdx", drawing, "--planned", planned,
                 "--report", receipt, "--roundtrip-path", saved, "--preview-path", png,
                 "--export-dpi", "150", "--move-node", move_node, folder=folder)
            return native_receipt(drawing, receipt, saved, png)

        for case in CASE_NAMES:
            folder = output / case
            folder.mkdir()
            entry = report["cases"][case] = {"status": "RUNNING", "steps": []}
            first_step = len(report["steps"])
            try:
                if case in ("a4-core-native-pdf-style", "oversized-core-native-pdf"):
                    wide = case.startswith("oversized")
                    request, drawing = folder / "绘图 输入.json", folder / "绘图 输出.vsdx"
                    write_json(request, wide_input() if wide else basic_input())
                    extra = ["--paper-orientation", "landscape"] if wide else []
                    step(case + "-generate", "run.py", "core", request, drawing,
                         "--time-budget-seconds", "30", *extra, folder=folder, timeout=60)
                    receipt = generation_receipt(drawing, request)
                    planned = drawing.with_suffix(".planned.json")
                    plan = read_json(planned)
                    fit = plan["page_fit"]
                    wanted_tier = "OVERSIZED_SCALED" if wide else "A4_PORTRAIT"
                    require(fit.get("tier") == wanted_tier, f"Expected {wanted_tier}, found {fit.get('tier')}.")
                    if wide:
                        require(0 < fit["a4_scale_ratio"] < 1, "Oversized fixture did not use actual single-sheet scaling.")
                    else:
                        with ZipFile(drawing) as archive:
                            page = ET.fromstring(archive.read("visio/pages/page1.xml"))
                        for index, color in enumerate(("#2E8B57", "#E8821C", "#404040"), 1):
                            shape = page.find(f"{{*}}Shapes/{{*}}Shape[@NameU='edge_{index}']")
                            require(shape is not None, f"Missing edge_{index}.")
                            require(shape.find("{*}Cell[@N='LineColor']").get("V") == color, "Connector color changed.")
                            require(shape.find("{*}Cell[@N='LinePattern']").get("V") == ("2" if index == 2 else "1"),
                                    "Dashed connector style changed.")
                    entry["native"] = native(case + "-native", drawing, planned, folder, "start" if wide else "note")
                    pdf = drawing.with_suffix(".pdf")
                    step(case + "-pdf", "export-pdf.py", "--vsdx", drawing, "--planned", planned,
                         "--output", pdf, folder=folder)
                    entry["pdf"] = inspect_pdf(pdf, fit["paper_size_in"])
                    entry["tier"], entry["a4ScaleRatio"] = fit["tier"], fit["a4_scale_ratio"]
                    entry["pdf"]["scaleEvidence"] = "Generation plan and selected native export branch; actual PDF page size independently read."
                    if not wide:
                        styled = folder / "styled.vsdx"
                        step("style-workflow", "style-workflow.py", "--vsdx", drawing, "--planned", planned,
                             "--output", styled, "--note-node", "note", "--end-node", "done", "--preserve-colors",
                             folder=folder)
                        style = read_json(styled.with_suffix(".style.json"))
                        require(style.get("status") == "STYLED" and style["sourceSha256"] == digest(drawing)
                                and style["outputSha256"] == digest(styled) and style["plannedSha256"] == digest(planned),
                                "Styled copy or original source differs from its style receipt.")
                        entry["styledNative"] = native("styled-native", styled, planned, folder, "note")
                        with ZipFile(styled) as archive:
                            styled_page = ET.fromstring(archive.read("visio/pages/page1.xml"))
                        for node_id in ("note", "done"):
                            require(styled_page.find(f"{{*}}Shapes/{{*}}Shape[@NameU='node_{node_id}']/{{*}}Section[@N='Geometry'][@IX='1']")
                                    is not None, f"Missing styled extra outline on {node_id}.")
                    require(receipt["hashes"]["vsdx"] == digest(drawing), "Original drawing changed during subsequent acceptance.")
                elif case == "legacy-com":
                    request, drawing = folder / "legacy-input.json", folder / "legacy-output.vsdx"
                    write_json(request, legacy_input())
                    step("legacy-com-render", "render-visio.py", "--spec-path", request, "--output-path", drawing,
                         "--backend", "com", folder=folder, timeout=150)
                    receipt = generation_receipt(drawing, request, legacy=True)
                    entry["legacyCom"] = {key: receipt["legacyCom"].get(key) for key in
                                          ("nativeVerification", "visioVersion", "reopenedShapes", "gluedEndpoints", "scope")}
                    require(entry["legacyCom"]["gluedEndpoints"] == 2, "Legacy COM lost an endpoint glue.")
                else:
                    vertical = case.startswith("vertical")
                    flow, lanes = lane_input(vertical)
                    request, lane_file, drawing = folder / "flow.json", folder / "lanes.json", folder / "lanes.vsdx"
                    write_json(request, flow)
                    write_json(lane_file, lanes)
                    step(case, "run.py", "swimlane", request, lane_file, drawing, folder=folder, timeout=180)
                    receipt = read_json(drawing.with_suffix(".swimlane.json"))
                    require(receipt.get("status") == "GENERATED" and receipt.get("orientation") == lanes["orientation"],
                            "Native swimlane generation or orientation failed.")
                    for key, path in (("vsdx", drawing), ("preview", drawing.with_suffix(".png")),
                                      ("scene", drawing.with_suffix(".planned.json"))):
                        require(receipt["hashes"].get(key) == digest(path), f"Swimlane {key} hash differs.")
                    actual = receipt.get("native", {})
                    require(actual.get("status") == "PASS" and actual.get("fontVerification") == "PASS",
                            "Swimlane native/font verification did not pass.")
                    require(actual.get("previewVisibility", {}).get("status") == "PASS",
                            "Swimlane native PNG pixel evidence did not pass.")
                    require(actual.get("move", {}).get("checkedEndpoints", 0) >= 1
                            and actual["move"].get("endpointStatus") == "PASS", "Swimlane actual endpoint movement was not checked.")
                    require(len(actual.get("reopened", {}).get("swimlanes", ())) == 2, "Native swimlane ownership was not verified.")
                    entry.update(orientation=lanes["orientation"], nativeStatus=actual["status"],
                                 checkedEndpoints=actual["move"]["checkedEndpoints"],
                                 previewVisibility=actual["previewVisibility"],
                                 phaseSeconds=receipt.get("timingsSeconds", {}).get("desktopPhases"))
                entry["status"] = "PASS"
            except Exception as error:
                entry.update(status="FAILED", error=str(error), errorType=type(error).__name__,
                             traceback=traceback.format_exc())
                print(f"[{case}] FAILED: {error}", flush=True)
            finally:
                entry["steps"] = [item["id"] for item in report["steps"][first_step:]]
                write_json(output / "verification.json", report)
            if any(item["status"] == "TIMED_OUT" for item in report["steps"][first_step:]):
                report["stoppedAfterTimeout"] = case
                break
        report["status"] = "PASS" if all(item["status"] == "PASS" for item in report["cases"].values()) else "FAILED"
    except Exception as error:
        report.update(status="FAILED", error=str(error), errorType=type(error).__name__, traceback=traceback.format_exc())
    finally:
        report["wallSeconds"] = round(perf_counter() - started, 6)
        # Retain all case inputs/logs/receipts/artifacts. The independent install
        # is already bound by bundleSha256; generated bytecode is never needed.
        report["files"] = [{"path": path.relative_to(output).as_posix(), "bytes": path.stat().st_size,
                             "sha256": digest(path)} for path in sorted(output.rglob("*"))
                            if path.is_file() and path.name != "verification.json"
                            and "installed-skill" not in path.relative_to(output).parts]
        write_json(output / "verification.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path, help="Independent skill ZIP from this candidate")
    parser.add_argument("--output", required=True, type=Path, help="New directory; existing directories are refused")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        report = verify(args.bundle.resolve(), args.output.resolve())
    except Exception as error:
        print(json.dumps({"status": "FAILED", "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"status": report["status"], "report": str(args.output.resolve() / "verification.json"),
                      "cases": {key: item["status"] for key, item in report["cases"].items()}}, ensure_ascii=False))
    return {"PASS": 0, "BLOCKED": 2}.get(report["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
