#!/usr/bin/env python3
"""Verify diamond-clearance diagnostics through an extracted skill's Windows CLI.

Usage: python -B verify_diamond_clearance.py --bundle skill.zip --output NEW_DIR

Requires Windows, Python 3.11+, the selected Windows font and Visio's basic
flowchart stencil. Uses only Python's standard library. This checks actual
generation, diagnostics and artifact hashes; it does not open desktop Visio,
run COM acceptance, or inherit a previous revision's native verification.
"""
from datetime import datetime, timezone
from hashlib import sha256
import argparse
import json
import math
from pathlib import Path
import platform
import subprocess
import sys
from time import perf_counter
import traceback
from zipfile import ZipFile


CASE_NAMES = ("near-diamond", "clear-diamond")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def fixture(clear=False):
    height = 2.2 if clear else 2.02
    return {
        "schema": "visio.diagram/1.0", "layout": {"mode": "positioned"},
        "page": {"width": 6., "height": 5.},
        "nodes": [
            {"id": "a", "kind": "diamond", "text": "",
             "position": {"x": 1., "y": 1.}, "size": {"width": 2., "height": 1.}},
            {"id": "b", "kind": "box", "text": "",
             "position": {"x": 4., "y": 2.5}, "size": {"width": 1., "height": 1.}},
        ],
        "edges": [{"id": "ab", "from": "a", "to": "b", "fromPort": "left", "toPort": "left",
                   "route": [[1., 1.5], [.7, 1.5], [.7, height],
                             [1.89, height], [1.89, 3.], [4., 3.]]}],
    }


def extract_bundle(bundle, destination):
    destination.mkdir()
    with ZipFile(bundle) as archive:
        require(archive.testzip() is None, "The independent skill ZIP failed its CRC check.")
        for item in archive.infolist():
            path = (destination / item.filename).resolve()
            require(path.is_relative_to(destination.resolve()), f"Unsafe ZIP path: {item.filename}")
            require((item.external_attr >> 16) & 0o170000 != 0o120000,
                    f"Symbolic links are not accepted in the skill ZIP: {item.filename}")
        archive.extractall(destination)
    scripts = destination / "visio-diagrams" / "scripts"
    for name in ("render_native.py", "check_environment.py", "visio_core/geometry.py"):
        require((scripts / name).is_file(), f"Missing installed skill file: {name}")
    return scripts


def command(script, *arguments):
    return [sys.executable, "-E", "-B", "-s", "-S", "-X", "utf8", str(script), *map(str, arguments)]


def run_step(report, output, name, argv, *, cwd, timeout=75):
    logs = output / "logs"
    logs.mkdir(exist_ok=True)
    entry = {"name": name, "command": argv, "cwd": str(cwd), "timeoutSeconds": timeout,
             "startedUtc": datetime.now(timezone.utc).isoformat(), "status": "RUNNING"}
    report["steps"].append(entry)
    stdout = stderr = b""
    start = perf_counter()
    print(f"[{name}] starting", flush=True)
    try:
        process = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=timeout,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        stdout, stderr = process.stdout, process.stderr
        entry.update(exitCode=process.returncode, status="PASS" if process.returncode == 0 else "FAILED")
    except subprocess.TimeoutExpired as error:
        stdout, stderr = error.stdout or b"", error.stderr or b""
        entry.update(exitCode=None, status="TIMED_OUT", error=f"Exceeded {timeout} seconds.")
    except OSError as error:
        entry.update(exitCode=None, status="FAILED", error=str(error))
    finally:
        entry["wallSeconds"] = round(perf_counter() - start, 6)
        for key, content in (("stdout", stdout), ("stderr", stderr)):
            path = logs / (name + "." + key + ".txt")
            path.write_bytes(content)
            entry[key] = path.relative_to(output).as_posix()
            entry[key + "Sha256"] = digest(path)
        write_json(logs / (name + ".command.json"), entry)
        write_json(output / "verification.json", report)
    print(f"[{name}] {entry['status']} ({entry['wallSeconds']:.3f}s)", flush=True)
    require(entry["status"] == "PASS", f"{name} {entry['status']}; inspect the retained command/stdout/stderr.")
    return stdout


def inspect_result(folder, spec, *, clear):
    request, drawing = folder / "input.json", folder / "output.vsdx"
    receipt = read_json(drawing.with_suffix(".validation.json"))
    plan = read_json(drawing.with_suffix(".planned.json"))
    require(receipt.get("status") == "GENERATED", "The formal generator did not return GENERATED.")
    require(receipt.get("identity", {}).get("inputSha256") == digest(request), "Generation input hash differs.")
    for key, path in (("vsdx", drawing), ("scene", drawing.with_suffix(".planned.json")),
                      ("preview", drawing.with_suffix(".svg"))):
        require(receipt.get("hashes", {}).get(key, "").lower() == digest(path), f"Generated {key} hash differs.")
    with ZipFile(drawing) as archive:
        require(archive.testzip() is None and "visio/pages/page1.xml" in archive.namelist(),
                "Generated VSDX package is unreadable.")
    checks = receipt.get("checks", {})
    for key in ("scene", "vsdx", "svg"):
        require(checks.get(key, {}).get("status") == "PASS", f"Missing successful {key} check.")
    for dimension in ("width", "height"):
        require(plan["page"][dimension] == spec["page"][dimension], "Authored page dimensions changed.")
    nodes = {node["id"]: node for node in plan["nodes"]}
    require(set(nodes) == {node["id"] for node in spec["nodes"]}, "Node identities changed.")
    for node in spec["nodes"]:
        actual = nodes[node["id"]]
        wanted = (node["position"]["x"], node["position"]["y"], node["size"]["width"], node["size"]["height"])
        require(tuple(actual[key] for key in ("x", "y", "w", "h")) == wanted,
                f"Fixed coordinates or dimensions changed for node {node['id']}.")
    require(len(plan["edges"]) == 1, "Edge identities changed.")
    authored, edge = spec["edges"][0], plan["edges"][0]
    for field in ("id", "from", "to", "fromPort", "toPort"):
        require(edge[field] == authored[field], f"Authored edge {field} changed.")
    require(edge["routePoints"] == authored["route"], "The explicit route was changed.")
    spacing = checks["scene"].get("visualSpacing", {})
    require(math.isclose(spacing.get("outputScaleRatio", 0.), 1., abs_tol=1e-12), "Unexpected output scale.")
    require(spacing.get("status") == ("PASS" if clear else "WARN"),
            "The clear/near fixture did not produce the expected visualSpacing status.")
    if clear:
        require(spacing.get("issues") == [], "The sufficient-clearance fixture contains a visual warning.")
        issue = None
    else:
        matches = [item for item in spacing.get("issues", []) if item.get("edgeId") == "ab"
                   and item.get("nodeId") == "a" and item.get("segmentIndex") == 2
                   and item.get("type") == "NEAR_PARALLEL_OUTLINE"]
        require(len(matches) == 1, "Missing the diagonal-contour clearance warning for ab segment 2 / node a.")
        issue = matches[0]
        require(issue.get("unit") == "mm" and math.isclose(issue.get("measured", -1.), 1.4393004655215078,
                                                           rel_tol=0., abs_tol=1e-7)
                and math.isclose(issue.get("required", -1.), 1.5, rel_tol=0., abs_tol=1e-10),
                "The warning does not report the expected 1.4393005 mm visible gap against 1.5 mm.")
        require(issue.get("automaticRoute") is False and issue.get("result") == "CONSTRAINED"
                and issue.get("reason") == "EXPLICIT_ROUTE_LOCK", "The fixed route was not reported as constrained.")
        locked = issue.get("lockedGeometry", {})
        require(locked.get("edgeId") == "ab" and locked.get("field") == "route"
                and locked.get("allowedRouteIn") == authored["route"]
                and locked.get("fromPort") == "left" and locked.get("toPort") == "left",
                "The warning lost its explicit-route lock evidence.")
    return {"status": "PASS", "generation": receipt["status"], "scene": checks["scene"]["status"],
            "visualSpacing": spacing["status"], "issue": issue, "fixedGeometryPreserved": True,
            "hashes": receipt["hashes"], "version": receipt.get("version"),
            "report": "output.validation.json", "nativeVisio": "NOT_RUN"}


def verify(bundle, output):
    output.mkdir(parents=True, exist_ok=False)
    start = perf_counter()
    report = {"schema": "visio.diamond-clearance-verification/1", "status": "RUNNING",
              "driverSha256": digest(__file__),
              "bundle": str(bundle), "bundleSha256": digest(bundle) if bundle.is_file() else None,
              "startedUtc": datetime.now(timezone.utc).isoformat(), "python": sys.version,
              "executable": sys.executable, "platform": platform.platform(),
              "scope": "Actual Windows CLI generation and checks.scene.visualSpacing. No desktop Visio/COM acceptance.",
              "nativeVisio": "NOT_RUN", "steps": [],
              "cases": {name: {"status": "NOT_RUN"} for name in CASE_NAMES}}
    try:
        if sys.platform != "win32":
            report.update(status="BLOCKED", errorCode="WINDOWS_REQUIRED",
                          error="Windows font/stencil generation is unavailable on this host; no generation was executed.")
            return report
        require((3, 11) <= sys.version_info[:2] < (4, 0), "Use Python 3.11 or later in the 3.x series.")
        require(bundle.is_file(), f"The skill ZIP does not exist: {bundle}")
        scripts = extract_bundle(bundle, output / "installed-skill")
        report["installedGeometrySha256"] = digest(scripts / "visio_core" / "geometry.py")
        try:
            raw = run_step(report, output, "environment", command(scripts / "check_environment.py", "core"), cwd=output)
            environment = json.loads(raw.decode("utf-8-sig"))
            require(environment.get("status") == "READY", "Windows font or stencil requirements are unavailable.")
            report["environment"] = environment
        except (OSError, ValueError) as error:
            report.update(status="BLOCKED", errorCode="ENVIRONMENT_NOT_READY", error=str(error))
            return report
        for name in CASE_NAMES:
            folder = output / name
            folder.mkdir()
            clear = name == "clear-diamond"
            spec = fixture(clear)
            write_json(folder / "input.json", spec)
            try:
                run_step(report, output, name, command(scripts / "render_native.py", folder / "input.json",
                         folder / "output.vsdx", "--time-budget-seconds", "30"), cwd=folder)
                report["cases"][name] = inspect_result(folder, spec, clear=clear)
            except Exception as error:
                report["cases"][name] = {"status": "FAILED", "error": str(error),
                                         "errorType": type(error).__name__, "traceback": traceback.format_exc()}
            write_json(output / "verification.json", report)
            if report["steps"][-1]["status"] == "TIMED_OUT":
                report["stoppedAfterTimeout"] = name
                break
        report["status"] = "PASS" if all(item["status"] == "PASS" for item in report["cases"].values()) else "FAILED"
    except Exception as error:
        report.update(status="FAILED", error=str(error), errorType=type(error).__name__, traceback=traceback.format_exc())
    finally:
        report["wallSeconds"] = round(perf_counter() - start, 6)
        report["files"] = [{"path": path.relative_to(output).as_posix(), "bytes": path.stat().st_size,
                            "sha256": digest(path)} for path in sorted(output.rglob("*"))
                           if path.is_file() and path.name != "verification.json"
                           and "installed-skill" not in path.relative_to(output).parts]
        write_json(output / "verification.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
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
                      "cases": {name: item["status"] for name, item in report["cases"].items()}}, ensure_ascii=False))
    return {"PASS": 0, "BLOCKED": 2}.get(report["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
