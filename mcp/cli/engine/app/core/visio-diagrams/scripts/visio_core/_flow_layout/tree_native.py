"""Native parent-child connectors for F5.3. The shared flow Writer expects arrows."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from .. import delivery_gate as gate
from ..contracts import DEFAULT_LINE_COLOR, normalize
from ..delivery_review import _native_process
from ..geometry import STROKE_WIDTH
from ..package_check import NS, cells, checked_xml, check_package, expect, value
from ..preview import EDGE_DASH, SVG, marker_id, n, polyline, check_preview
from ..scene import scene_checks
from . import tree_bus, tree_routes
from .._layout_render.inspection import (_failed_check, _object_findings,
                                         _provenance_rows, _topology_constraints)
from .._layout_render.writer_adapter import _publish, check_render_styles, write_render_preview
from .connector_bounds import write_flow_vsdx

_PAGE = "visio/pages/page1.xml"
_ERRORS = (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError, ET.ParseError, BadZipFile)


def _arrows(page, scene, end):
    """Require exactly one explicit, literal value per arrow before conversion."""
    expect("hierarchy" in scene and not scene.get("swimlanes"), "Expected a tree scene", _PAGE)
    shapes = {s.get("NameU"): s for s in page.findall("v:Shapes/v:Shape", NS)}
    result = []
    for index, edge in enumerate(scene["edges"], 1):
        key = edge["id"]
        expect(edge.get("flowRoles") == ["PARENT_CHILD"], "Non-hierarchy connection", key)
        shape = shapes.get(f"edge_{index}")
        expect(shape is not None, "Hierarchy connector missing", key)
        for name, expected in (("BeginArrow", "0"), ("EndArrow", end)):
            items = shape.findall(f"v:Cell[@N='{name}']", NS)
            expect(len(items) == 1 and items[0].get("V") == expected and items[0].get("F") is None,
                   f"Unexpected {name} on hierarchy connector", key)
            if name == "EndArrow":
                result.append(items[0])
    return result


def _replace_page(original, page, output):
    with ZipFile(original) as src, ZipFile(output, "w", ZIP_DEFLATED) as dst:
        for name in src.namelist():
            dst.writestr(name, ET.tostring(page, encoding="utf-8") if name == _PAGE else src.read(name))


def inspect_package(path, scene):
    """Check actual arrow cells first, then project only their verified EndArrow
    value for the frozen package checker. All glue, routes and identities survive.
    """
    page = checked_xml(path)[_PAGE]
    shapes = {s.get("NameU"): s for s in page.findall("v:Shapes/v:Shape", NS)}
    for node in scene["nodes"]:
        shape = shapes.get("node_" + node["id"])
        expect(shape is not None, "Missing tree node", node["id"])
        direction = shape.findall("v:Cell[@N='TextDirection']", NS)
        expected = ["1"] if node.get("_verticalText") else []
        expect([cell.get("V") for cell in direction] == expected and
               all(cell.get("F") is None for cell in direction),
               "Unexpected native writing direction", node["id"])
        if node.get("_letterSpacePt"):
            cells = shape.findall("v:Section[@N='Character']/v:Row/v:Cell[@N='Letterspace']", NS)
            expect(len(cells) == 1 and cells[0].get("F") is None and
                   abs(float(cells[0].get("V", "nan")) * 72 - node["_letterSpacePt"]) < 1e-6,
                   "Unexpected native character spacing", node["id"])
    if scene["hierarchy"].get("arrows"):
        _arrows(page, scene, "4")
        result = check_package(path, scene)
        result.update(arrowlessConnections=0, styles=check_render_styles(path, scene),
                      connectorMap=tree_bus.mapping(page, scene))
        return result
    endings = _arrows(page, scene, "0")
    for item in endings:
        item.set("V", "4")
    projection = BytesIO()
    _replace_page(path, page, projection)
    result = check_package(projection, scene)
    result.update(arrowlessConnections=len(endings), styles=check_render_styles(path, scene),
                  connectorMap=tree_bus.mapping(page, scene),
                  arrowCheck="Both literal arrow cells checked on the final VSDX; EndArrow projected only for legacy style validation")
    return result


def _preview_parts(scene):
    parts = {edge["id"]: [] for edge in scene["edges"]}
    for stroke in tree_routes.strokes(scene):
        parts[stroke["id"]].append(stroke)
    return parts


def _check_preview(path, scene):
    arrows = scene["hierarchy"].get("arrows")
    root = ET.parse(path).getroot()
    groups = root.findall(SVG + "g[@data-edge]")
    paths = {g.get("data-edge"): g.findall(SVG + "polyline") for g in groups}
    parts = _preview_parts(scene)
    expect(root.tag == SVG + "svg" and (arrows or (not root.findall(".//" + SVG + "marker")
           and not any(k.startswith("marker") for el in root.iter() for k in el.attrib))),
           "Unexpected arrow on tree preview", path)
    expect(len(paths) == len(groups) == len(scene["edges"])
           and set(paths) == {e["id"] for e in scene["edges"]}, "Tree preview connection set", path)
    by_id = {e["id"]: e for e in scene["edges"]}
    for g in groups:
        key = g.get("data-edge")
        lines = paths[key]
        expect(len(lines) == len(parts[key]), "Tree preview segment count", key)
        for line, piece in zip(lines, parts[key]):
            color = piece.get("lineColor", DEFAULT_LINE_COLOR)
            arrow = arrows and piece["part"] in ("branch", "direct")
            expect(line.get("data-part") == piece["part"] and line.get("points") == polyline(piece["routePoints"])
                   and line.get("stroke") == color and line.get("stroke-width") == n(STROKE_WIDTH)
                   and line.get("stroke-dasharray") == (EDGE_DASH if piece.get("dashed") else None)
                   and line.get("marker-end") == (f"url(#{marker_id(color)})" if arrow else None),
                   "Tree preview route or style mismatch", key)
        if arrows:
            # The shared checker validates the marker definitions on one path per edge.
            for line in lines[:-1]:
                g.remove(line)
            lines[-1].set("points", polyline(by_id[key]["routePoints"]))
    if arrows:
        check_preview(BytesIO(ET.tostring(root)), scene)
    return dict(status="PASS", edges=len(paths), scope="Physical paths, styles and requested arrows")


def write(folder, scene, digest):
    output, preview = folder/"flow.vsdx", folder/"preview.svg"
    arrows = scene["hierarchy"].get("arrows")
    with TemporaryDirectory(dir=folder) as tmp:
        base, final, svg = (Path(tmp)/name for name in ("base.vsdx", "tree.vsdx", "tree.svg"))
        writer = write_flow_vsdx(deepcopy(scene), base)
        expect(writer["status"] == "PASS", "Hierarchy carrier failed Writer checks", base)
        page = checked_xml(base)[_PAGE]
        if not arrows:
            for item in _arrows(page, scene, "4"):
                item.set("V", "0")
        _replace_page(base, page, final)
        package = inspect_package(final, scene)
        writer.update(path=str(output), sha256=sha256(final.read_bytes()).hexdigest(),
                      package=package, styles=package["styles"])
        image = write_render_preview(scene, svg, digest)
        root = ET.parse(svg).getroot()
        if not arrows:
            root.remove(root.find(SVG + "defs"))
        parts = _preview_parts(scene)
        for group in root.findall(SVG + "g[@data-edge]"):
            template = group.find(SVG + "polyline")
            group.remove(template)
            for i, piece in enumerate(parts[group.get("data-edge")]):
                line = deepcopy(template)
                line.set("data-part", piece["part"])
                line.set("points", polyline(piece["routePoints"]))
                if not arrows or piece["part"] in ("stem", "bus"):
                    del line.attrib["marker-end"]
                group.insert(i, line)
        ET.ElementTree(root).write(svg, encoding="utf-8", xml_declaration=True)
        image.update(path=str(preview), sha256=sha256(svg.read_bytes()).hexdigest(),
                     check=_check_preview(svg, scene))
        writer["preview"] = image
        _publish(svg, preview)
        _publish(final, output)
    return writer


def _desktop(path, planned, scene, deadline, evidence):
    """The standard worker runs against the actual arrowless file."""
    folder = (path.parent/"desktop").resolve()
    folder.mkdir(exist_ok=False)
    program = Path(__file__).resolve().parents[2]/"validate-vsdx.py"
    cmd = [sys.executable, "-E", "-B", "-X", "utf8", str(program),
           "--vsdx", str(path.resolve()), "--planned", str(planned.resolve())]
    if not scene["edges"]:
        cmd.extend(["--move-node", scene["nodes"][0]["id"]])
    evidence.update(_native_process(cmd, folder, deadline=deadline))
    return gate._attest_native(dict(evidence))


def _review(path, scene, original, deadline, checks, digest):
    """Same G1–G5 rule functions as evaluate_delivery. The frozen dispatcher
    hardcodes the arrowed package validator, so only G5.1 needs a tree profile.
    """
    metrics, evidence = {}, {}
    planned = path.parent/"planned.json"

    def validate(file):
        return _desktop(file, planned, scene, deadline, evidence)

    run = deadline is not None and checks.rows["G5.1"]["status"] != "FAIL"
    native, error = gate._native_record(validate if run else None, path, digest, scene)
    if error:
        status, code, reason = error
        checks.issue("G5.2", status, code, path, reason=reason)
    else:
        checks.done("G5.2")
    try:
        xml = checked_xml(path)
        expect(any(t.get("PartName") == "/visio/document.xml" and
                   t.get("ContentType") == "application/vnd.ms-visio.drawing.main+xml"
                   for t in xml["[Content_Types].xml"]), "Missing Visio drawing content type", path)
        expect(any(r.get("Target", "").lstrip("/") == "visio/document.xml"
                   and r.get("Type", "").endswith("/document") for r in xml["_rels/.rels"]),
               "Missing Visio document relationship", path)
        pages = xml["visio/pages/pages.xml"].findall("v:Page", NS)
        expect(len(pages) == 1, "Expected a single tree canvas", path)
        sheet = cells(pages[0].find("v:PageSheet", NS))
        page = xml[_PAGE]
        shapes = {s.get("NameU"): s for s in page.findall("v:Shapes/v:Shape", NS)}
        # inspect_package has already checked exact shape and glue sets, native
        # masters, unique IDs, route geometry, labels and page properties.
        metrics.update(nodeCount=sum(k.startswith("node_") for k in shapes),
                       connectorCount=sum(k.startswith("edge_") and k[5:].isdigit() for k in shapes),
                       canvasIn=[value(sheet, "PageWidth"), value(sheet, "PageHeight")])
        gate._structure(checks, original, [], scene, page, shapes, native, "spec", metrics)
        checks.done("G5.1")
    except _ERRORS as exc:
        checks.issue("G5.1", "FAIL", "FINAL_FILE_PLAN_MISMATCH", path, reason=str(exc))
    if checks.rows["G5.1"]["status"] == "PASS":
        try:
            widths = {e["id"]: value(cells(shapes[f"edge_{i}"]), "LineWeight")
                      for i, e in enumerate(scene["edges"], 1)}
            expect(all(math.isfinite(w) and w > 0 for w in widths.values()), "Invalid stroke", path)
            gate._geometry(checks, original, scene, metrics, False, native, widths)
            palette = {0:"#000000", 1:"#FFFFFF"}
            palette.update({int(x.get("IX")): x.get("RGB") for x in
                            xml["visio/document.xml"].findall("v:Colors/v:ColorEntry", NS)})
            gate._readability(checks, scene, shapes, native, metrics, 8., None, None, palette)
        except _ERRORS as exc:
            checks.issue("G5.1", "UNKNOWN", "INCOMPLETE_ANALYSIS", path, reason=str(exc))
    try:
        if sha256(path.read_bytes()).hexdigest() != digest or json.loads(planned.read_bytes()) != scene:
            checks.issue("G5.1", "FAIL", "FINAL_BYTES_CHANGED", path)
    except (OSError, ValueError) as exc:
        checks.issue("G5.1", "FAIL", "FINAL_FILE_LOST", path, reason=str(exc))
    result = checks.result(digest, metrics)
    result["constraints"] = dict(min_font_pt=8., target_width_mm=None, target_height_mm=None, color_fill="spec")
    if evidence:
        result["nativeEvidence"] = evidence
    return result


def quality(folder, plan, scene, source, writer, deadline):
    path, planned, preview = folder/"flow.vsdx", folder/"planned.json", folder/"preview.svg"
    checks, diagnostics = gate._Checks(), []
    digest = sha256(path.read_bytes()).hexdigest()
    matches = False
    try:
        matches = json.loads(planned.read_bytes()) == scene
        expect(matches, "Stored scene differs from tree scene", planned)
        expect(digest == writer["sha256"], "Final tree file replaced", path)
        expect(sha256(preview.read_bytes()).hexdigest() == writer["preview"]["sha256"],
               "Tree preview replaced", preview)
        structure = inspect_package(path, scene)
        structure["routing"] = tree_routes.verify(scene)
        structure["preview"] = _check_preview(preview, scene)
    except _ERRORS as exc:
        structure = _failed_check("tree-package", exc, diagnostics)
        checks.issue("G5.1", "FAIL", "TREE_PACKAGE_MISMATCH", path, reason=str(exc))
    try:
        model = plan["hierarchy_plan"]
        vertical = {n["id"] for n in scene["nodes"] if n.get("_verticalText")}
        expect(vertical == set(plan.get("vertical_leaves", ())),
               "Vertical labels differ from the layout plan", planned)
        expect(scene["hierarchy"] == dict(model, direction=plan["layout_direction"]),
               "Stored hierarchy differs from the layout plan", planned)
        actual = {edge["id"]: (edge["from"], edge["to"]) for edge in scene["edges"]}
        expected = {key: (model["parent"][node], node) for node, key in model["incoming"].items()}
        expect(len(actual) == len(scene["edges"]) and actual == expected,
               "Parent-child identity differs from the layout plan", planned)
    except _ERRORS as exc:
        checks.issue("G1.2", "FAIL", "TREE_RELATION_MISMATCH", planned, reason=str(exc))
    original = {}
    try:
        original, _, compatible = normalize(deepcopy(source))
        scenecheck = scene_checks(deepcopy(scene), original, compatible=compatible)
    except _ERRORS as exc:
        scenecheck = _failed_check("tree-scene", exc, diagnostics)
        checks.issue("G5.1", "FAIL", "TREE_SCENE_MISMATCH", planned, reason=str(exc))
    constraints = _topology_constraints(scene, diagnostics)
    delivery = _review(path, scene, original, deadline, checks, digest)
    evidence = delivery.get("nativeEvidence")
    native = dict(requested=deadline is not None, performed=bool(evidence),
                  status=evidence["status"] if evidence else ("NOT_RUN" if deadline is None else "UNKNOWN"),
                  gateStatus=checks.rows["G5.2"]["status"])
    if evidence:
        native["evidence"] = evidence
    rows = _provenance_rows([], scene)
    statuses = {v["status"] for v in (structure, scenecheck, constraints, delivery)}
    status = "FAIL" if "FAIL" in statuses else "UNKNOWN" if "UNKNOWN" in statuses or diagnostics else "PASS"
    return dict(status=status, structure=structure, scenecheck=scenecheck, topologyConstraints=constraints,
                deliveryGate=delivery, native=native, diagnostics=diagnostics, provenance=rows,
                objectFindings=_object_findings(rows, scene, delivery, diagnostics, path),
                plannedMatchesScene=matches, artifactsRetained=path.is_file())
