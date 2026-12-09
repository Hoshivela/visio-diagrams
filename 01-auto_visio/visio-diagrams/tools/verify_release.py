"""Exercise A–E from a clean extracted release, outside the source checkout."""
import argparse
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree as ET
import zipfile

AUDITED_CLI = """
import json
import os
from pathlib import Path
import runpy
import sys

deny_roots = [os.path.normcase(os.path.abspath(path)) for path in json.loads(sys.argv[1])]
command, target, log = sys.argv[2:5]
seen = set()
violations = []

def audit(event, args):
    if event not in ("open", "os.listdir", "os.scandir", "os.chdir") or not args or not isinstance(args[0], (str, bytes)):
        return
    path = os.path.normcase(os.path.abspath(os.fsdecode(args[0])))
    if any(path == root or path.startswith(root + os.sep) for root in deny_roots):
        violations.append(path)
        raise PermissionError("Source checkout access forbidden: " + path)
    seen.add(path)

sys.addaudithook(audit)
sys.argv = [target, *sys.argv[5:]]
try:
    if command == "module":
        runpy.run_module("visio_core", run_name="__main__", alter_sys=True)
    elif command == "api":
        from visio_core import GenerationConfig, generate
        family = sys.argv[3] if len(sys.argv) > 3 else None
        result = generate(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), sys.argv[2],
                          config=GenerationConfig(font_family=family))
        print(json.dumps(result, ensure_ascii=True))
        raise SystemExit(result["status"] != "GENERATED")
    else:
        runpy.run_path(target, run_name="__main__")
finally:
    kernel = sys.modules.get("visio_core")
    Path(log).write_text(json.dumps({"cwd": os.getcwd(), "python": sys.executable,
        "module": getattr(kernel, "__file__", None), "paths": sorted(seen),
        "forbiddenAttempts": violations}, ensure_ascii=False, indent=2), encoding="utf-8")
"""


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_case(result, input_path, output):
    for key, value in result["artifacts"].items():
        path = Path(value)
        require(path.is_file(), f"Missing reported artifact {path}")
        if key in result["hashes"]:
            require(result["hashes"][key] == sha(path), f"Hash mismatch for {path}")
    require(read_json(output.with_suffix(".validation.json")) == result, "Result differs from receipt")
    scene = read_json(output.with_suffix(".planned.json"))
    wanted = read_json(input_path)
    by_name = {node["id"]: node for node in scene["nodes"]}
    require(set(by_name) == {node["id"] for node in wanted["nodes"]}, "Node IDs changed")
    for node in wanted["nodes"]:
        final = by_name[node["id"]]
        require(all(final.get(k, default) == node.get(k, default) for k, default in
                    (("kind", "box"), ("parent", None), ("fontSize", 11))), f"Node type, ownership or size changed: {node['id']}")
        require(final.get("sourceText", final.get("text", "")) == node.get("text", ""), "Node text changed")
    require(len(scene["edges"]) == len(wanted["edges"]), "Edge count changed")
    for request, actual in zip(wanted["edges"], scene["edges"]):
        require((request["from"], request["to"]) == (actual["from"], actual["to"]), "Endpoint pair changed")
        if "id" in request:
            require(actual["id"] == request["id"], "Edge ID changed")
        require(actual.get("sourceText", actual.get("text", "")) == request.get("text", ""), "Label text changed")
        require(actual.get("fontSize", 10) == request.get("fontSize", 10), "Label size changed")
    require(result["checks"]["scene"]["status"] == result["checks"]["vsdx"]["status"] == "PASS", "Checks incomplete")

    svg = ET.parse(output.with_suffix(".svg"))
    ns = {"s": "http://www.w3.org/2000/svg"}
    require(result["resources"]["fontFamily"] == scene["fontFamily"] and
            all(text.get("font-family") == scene["fontFamily"] for text in svg.findall(".//s:text", ns)),
            "GDI, scene and SVG disagree on the resolved font")
    shown = {g.get("data-edge"): g.find("s:polyline", ns) for g in svg.findall("s:g[@data-edge]", ns)}
    require(shown.keys() == {edge["id"] for edge in scene["edges"]}, "SVG edges differ")
    for edge in scene["edges"]:
        route = [tuple(map(float, p.split(","))) for p in shown[edge["id"]].get("points").split()]
        require(len(route) == len(edge["routePoints"]) and
                all(math.dist(a, b) < 2e-8 for a, b in zip(route, edge["routePoints"])), "SVG route differs")
    require(result["structure"]["gluedEndpoints"] == 2 * len(scene["edges"]), "Native glue incomplete")
    return scene


def edge_map(scene):
    return {edge["id"]: edge for edge in scene["edges"]}


def check_labels(result, edge_ids=None):
    labels = result["checks"]["scene"]["labelOwnership"]
    for edge_id in labels if edge_ids is None else edge_ids:
        quality = labels[edge_id]
        require(quality["supportSegment"] is not None and not quality["otherCloser"],
                f"Unclear label association for {edge_id}: {quality}")


def reordered(request):
    changed = deepcopy(request)
    rename = {node["id"]: f"opaque-{len(changed['nodes']) - index}" for index, node in enumerate(changed["nodes"])}
    for node in changed["nodes"]:
        node["id"] = rename[node["id"]]
    for edge in changed["edges"]:
        for end in ("from", "to"):
            edge[end] = rename[edge[end]]
    changed["nodes"].reverse()
    changed["edges"].reverse()
    return changed


def fixed_constraints():
    # A mixed-side edge needs to navigate an obstacle that blocks its direct elbow.
    positions = [("source", 1, 1), ("target", 8, 5), ("other", 1, 5), ("obstacle", 3, .6)]
    nodes = [{"id": node_id, "position": {"x": x, "y": y}, "size": {"width": 1, "height": .8}}
             for node_id, x, y in positions]
    nodes[-1]["size"] = {"width": 2, "height": 1.7}
    return {"schema": "visio.diagram/1.0", "page": {"width": 11, "height": 7}, "layout": {"mode": "positioned"},
            "nodes": nodes, "edges": [
                {"id": "fixed", "from": "source", "to": "other", "fromPort": "bottom", "toPort": "top",
                 "route": [[1.5, 1.8], [1.5, 5]], "text": "确认", "label": {"x": .35, "y": 2.6, "w": .9, "h": .35}},
                {"id": "detour", "from": "source", "to": "target", "fromPort": "right", "toPort": "top"},
                {"id": "shared-side", "from": "source", "to": "other", "fromPort": "bottom"},
            ]}


def run(args):
    repo = Path(__file__).resolve().parents[3]
    work = args.work.resolve()
    require(not (work == repo or work.is_relative_to(repo)), "Work directory must be outside the source repository")
    work.mkdir(parents=True)
    extracted = work / "extracted"
    with zipfile.ZipFile(args.bundle) as bundle:
        require(bundle.testzip() is None, "Release ZIP failed integrity check")
        bundle.extractall(extracted)
    root = extracted / "visio-diagrams"
    scripts = root / "scripts"
    case_root = args.case_inputs.resolve() if args.case_inputs else root
    require(not case_root.is_relative_to(repo), "Case input directory must be outside the source repository")
    cases = case_root / "examples"
    flow_input = cases / "flowchart.json"
    out = work / "evidence"
    out.mkdir()
    audit_dir = out / "audit"
    audit_dir.mkdir()
    input_dir = out / "inputs"
    input_dir.mkdir()
    env = dict(os.environ, PYTHONIOENCODING="utf-8", VISIO_CORE_FONT="SimSun")
    forbidden = [str(repo), *args.forbid]
    results = {}

    def cli(name, input_path, *flags, mode="module", expected="GENERATED", code=None, same_output=None):
        output = out / (name + ".vsdx") if same_output is None else same_output
        target = "visio_core" if mode != "script" else str(scripts / "render_native.py")
        log = audit_dir / (name + ".json")
        command = [sys.executable, "-E", "-s", "-B", "-X", "utf8", "-c", AUDITED_CLI,
                   json.dumps(forbidden), mode, target, str(log), str(input_path), str(output), *flags]
        proc = subprocess.run(command, cwd=scripts, env=env, encoding="utf-8", capture_output=True, timeout=150)
        try:
            result = json.loads(proc.stdout)
        except ValueError as error:
            raise ValueError(f"{name} emitted invalid JSON:\n{proc.stdout}\n{proc.stderr}") from error
        audit = read_json(log)
        require(not audit["forbiddenAttempts"] and Path(audit["module"]).is_relative_to(scripts),
                f"{name} accessed the original repository or loaded a foreign kernel")
        save(audit_dir / (name + ".result.json"), result)
        require(result["status"] == expected and proc.returncode == (1 if expected == "FAILED" else 0),
                f"{name} result unexpected: {result['diagnostics']}")
        if expected == "FAILED":
            require(not result["artifacts"] and result["diagnostics"][-1]["code"] == code, f"{name} failed incorrectly")
            if same_output is None:
                require(not list(out.glob(name + ".*")), f"{name} left output artifacts")
            results[name] = {"status": "FAILED_AS_EXPECTED", "diagnostic": result["diagnostics"][-1],
                             "exit": proc.returncode}
            return None, result
        scene = check_case(result, input_path, output)
        (input_dir / (name + ".json")).write_bytes(input_path.read_bytes())
        results[name] = {"status": "PASS", "layout": result["strategy"]["layout"], "routing": result["strategy"]["routing"],
                         "font": result["resources"]["fontFamily"],
                         "scene": result["checks"]["scene"], "vsdx": result["checks"]["vsdx"]}
        if result["routing"] and "totalBends" in result["routing"]:
            results[name]["routeQuality"] = {key: result["routing"][key] for key in ("totalBends", "crossings")}
        return scene, result

    for name, strategy in (("flowchart", "layered"), ("architecture", "positioned"), ("interfaces", "g4-grid"),
                           ("interfaces-extended", "g4-grid"), ("incident-response", "layered")):
        case_input = cases / (name + ".json")
        scene, result = cli(name, case_input)
        require(scene["fontFamily"] == "Microsoft YaHei", "Old environment font changed the default")
        require(result["strategy"]["layout"] == strategy, f"{name} used unexpected layout")
        if strategy == "g4-grid":
            require(len(set(result["placement"]["layers"].values())) >= 3, "Expected a multi-layer G4 scene")
        edges = edge_map(scene)
        if name == "interfaces":
            for edge_id in ("auth-request", "identity-result", "send"):
                points = edges[edge_id]["routePoints"]
                require(len(points) == 2 and points[0][1] == points[1][1], f"{edge_id} lost its straight horizontal route")
            require(edges["quota-request"]["fromPort"] == "bottom" and edges["quota-result"]["toPort"] == "bottom",
                    "Quota branch lost its lower exit or entrance")
            require(result["routing"]["crossings"] == 0 and result["routing"]["totalBends"] < 8,
                    "Interfaces route quality regressed")
            check_labels(result, ("identity-result",))
        if name == "interfaces-extended":
            require("\n" in edges["normalize-quota"]["text"] and edges["normalize-quota"]["fontSize"] == 12,
                    "Long label was not wrapped at its original size")
            require(result["routing"]["crossings"] == 0 and result["routing"]["totalBends"] < 14,
                    "Extended interfaces still have avoidable crossings or bends")
            require((edges["identity-reply"]["fromPort"], edges["identity-reply"]["toPort"]) == ("top", "top"),
                    "The cross-layer bypass did not take the clear top channel")
            require(edges["snapshot-reply"]["toPort"] == "bottom", "The lower branch lost its bottom approach")
            check_labels(result, ("quota-reply",))
        if name == "incident-response":
            require("\n" in edges["correlate"]["text"] and edges["correlate"]["fontSize"] == 12,
                    "The additional topology lost the long label or its size")
            require(result["routing"]["crossings"] == 0 and edges["correlate"]["text"].count("\n") < 4,
                    "Incident example has a crossing or still uses at least five lines for its long label")
            check_labels(result)
        if name in {"interfaces-extended", "incident-response"}:
            changed = reordered(read_json(case_input))
            changed_input = work / f"{name}-reordered.json"
            save(changed_input, changed)
            _, changed_result = cli(name + "-reordered", changed_input)
            check_labels(changed_result)
            require(changed_result["routing"]["crossings"] <= result["routing"]["crossings"]
                    and changed_result["routing"]["totalBends"] <= result["routing"]["totalBends"] + 3,
                    "Renaming and reordering produced a marked loss in route quality")

    constrained = fixed_constraints()
    constrained_input = work / "fixed-constraints.json"
    save(constrained_input, constrained)
    fixed_scene, fixed_result = cli("fixed-constraints", constrained_input)
    actual = edge_map(fixed_scene)
    authored = edge_map(constrained)
    require(actual["fixed"]["routePoints"] == authored["fixed"]["route"] and
            actual["fixed"]["label"] == authored["fixed"]["label"], "Fixed route or label moved")
    require((actual["detour"]["fromPort"], actual["detour"]["toPort"]) == ("right", "top")
            and fixed_result["routing"]["searchStates"] > 0, "Fixed-side obstacle detour was not exercised")
    require(actual["shared-side"]["fromPort"] == "bottom" and actual["shared-side"]["routePoints"][0] != [1.5, 1.8],
            "The reserved fixed connection point was reused")

    constrained["edges"][1]["route"] = [[2, 1.4], [8.5, 1.4], [8.5, 5]]
    blocked_input = input_dir / "blocked-fixed-route.json"
    save(blocked_input, constrained)
    cli("blocked-fixed-route", blocked_input, expected="FAILED", code="ROUTE_NODE_CROSSING")

    compat = case_root / "assets/grouped-example.json"
    explicit_stencil = Path(read_json(audit_dir / "flowchart.result.json")["resources"]["stencil"])
    old, old_result = cli("grouped-legacy", compat, "--stencil", str(explicit_stencil), mode="script")
    new, new_result = cli("grouped-core", compat, "--stencil", str(explicit_stencil))
    require(old == new, "Compatibility scene differs from the new entry point")
    require(old_result["strategy"]["routing"] == new_result["strategy"]["routing"] == "legacy-groups", "Legacy groups lost")
    for edge in old["edges"]:
        require("fromFraction" in edge and "toFraction" in edge and len(edge["routePoints"]) == 4,
                "Legacy group correspondence or port spacing lost")
    api, _ = cli("python-api", flow_input, mode="api")
    require(api["fontFamily"] == old["fontFamily"] == "Microsoft YaHei",
            "API or Geometry compatibility command picked up the old environment font")

    example = read_json(flow_input)
    bad = deepcopy(example)
    bad["edges"][0]["to"] = "missing-target"
    save(input_dir / "bad-endpoint.json", bad)
    cli("bad-endpoint", input_dir / "bad-endpoint.json", expected="FAILED", code="UNKNOWN_ENDPOINT")
    cli("no-stencil", flow_input, "--stencil", str(work / "missing.vssx"),
        expected="FAILED", code="STENCIL_MISSING")
    missing = "Missing Visio Core Test Font"
    _, failure = cli("no-font", flow_input, "--font-family", missing,
                     expected="FAILED", code="FONT_MISSING")
    require(missing in failure["diagnostics"][-1]["message"], "Missing font name was omitted")
    bad = deepcopy(example)
    bad["layout"]["strategy"] = "g4-grid"
    save(input_dir / "forced-strategy.json", bad)
    cli("forced-strategy", input_dir / "forced-strategy.json", expected="FAILED", code="STRATEGY_UNSUPPORTED")
    bad = deepcopy(example)
    bad["nodes"][1]["size"] = {"width": 1.0, "height": .22}
    save(input_dir / "fixed-text.json", bad)
    cli("fixed-text", input_dir / "fixed-text.json", expected="FAILED", code="TEXT_TOO_TALL")
    bad = {"page": {"width": 8, "height": 6}, "nodes": [
        {"id": "a", "x": 1, "y": 1, "w": 1, "h": .7}, {"id": "b", "x": 5, "y": 1, "w": 1, "h": .7},
        {"id": "c", "x": 3, "y": 1, "w": 1, "h": .7}], "edges": [{"from": "a", "to": "b", "fromPort": "right", "toPort": "left"}]}
    save(input_dir / "blocked-segment.json", bad)
    cli("blocked-segment", input_dir / "blocked-segment.json", expected="FAILED", code="ROUTE_NODE_CROSSING")
    original = out / "flowchart.vsdx"
    original_group = {path.name: sha(path) for path in out.glob("flowchart.*")}
    cli("existing-output", flow_input, expected="FAILED", code="OUTPUT_EXISTS", same_output=original)
    require(original_group == {path.name: sha(path) for path in out.glob("flowchart.*")}, "Failed request modified existing artifacts")

    if args.fixtures:
        fixture_root = args.fixtures.resolve()
        default, _ = cli("bilingual-default", fixture_root / "bilingual.json")
        explicit, _ = cli("bilingual-explicit", fixture_root / "bilingual.json", "--font-family", "SimHei")
        alias, _ = cli("bilingual-explicit-api", fixture_root / "bilingual.json", "黑体", mode="api")
        require(default["fontFamily"] == "Microsoft YaHei" and explicit["fontFamily"] == alias["fontFamily"] == "SimHei",
                "Explicit or default family selection failed")
        require(any(a["label"] != b["label"] for a, b in zip(default["edges"], explicit["edges"])),
                "Changed font did not change any measured relationship label frame")
        require(explicit == alias, "API and CLI constructed different scenes for equivalent names")
        legacy = read_json(compat)
        legacy["page"]["fontFamily"] = "SimSun"
        old_config = input_dir / "legacy-font-config.json"
        save(old_config, legacy)
        configured, _ = cli("legacy-font-config", old_config)
        require(configured["fontFamily"] == "Microsoft YaHei", "Old Geometry font setting overrode the default")

        mixed, mr = cli("mixed-size", fixture_root / "mixed-size.json")
        _, sr = cli("mixed-size-shuffled", fixture_root / "mixed-size-shuffled.json")
        _, ir = cli("incident-response-shuffled", fixture_root / "incident-response-shuffled.json")
        require(len({(node["w"], node["h"]) for node in mixed["nodes"]}) > 1, "Grid made all node shapes identical")
        for report in (mr, sr, ir):
            check_labels(report)
            require(report["routing"]["crossings"] == 0, "Shuffled or mixed-size case introduces crossings")
        require(sr["routing"]["totalBends"] <= mr["routing"]["totalBends"] + 3,
                "Mixed-size permutation regressed its routing quality")
        require(ir["routing"]["totalBends"] <= results["incident-response"]["routeQuality"]["totalBends"] + 3,
                "Incident permutation regressed its routing quality")

        bad = fixed_constraints()
        bad["edges"][0]["label"]["x"] = 1.3
        conflict = input_dir / "fixed-label-collision.json"
        save(conflict, bad)
        cli("fixed-label-collision", conflict, expected="FAILED", code="LABEL_COLLISION")

    formal = subprocess.run([sys.executable, "-E", "-s", "-B", "-m", "visio_core", "--version"], cwd=scripts,
                            text=True, capture_output=True, timeout=30, check=True)
    summary = {"status": "PASS", "bundleSha256": sha(args.bundle), "expandedAt": str(extracted),
               "python": sys.version, "normalEntry": formal.stdout.strip(), "checkoutAccess": "DENIED_BY_AUDIT_HOOK",
               "environmentFont": env["VISIO_CORE_FONT"], "caseInputs": str(case_root),
               "cases": results}
    save(out / "a-e-results.json", summary)
    print(json.dumps({"status": "PASS", "cases": len(results), "evidence": str(out)}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--forbid", action="append", default=[])
    parser.add_argument("--case-inputs", type=Path, help="External A–E input directory containing examples/ and assets/; defaults to the extracted bundle")
    parser.add_argument("--fixtures", type=Path, help="Optional external CORE-03 mixed-size and font fixture directory")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
