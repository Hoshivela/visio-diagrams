"""Explicit legacy COM renderer; the Python service owns layout and publication.

This module replaces the former PowerShell COM worker. It uses generated
pywin32 wrappers for output parameters and keeps the existing worker receipt.
"""
import argparse
import json
import math
from pathlib import Path
import re
import sys
import tempfile

if __package__ in (None, ""):
    # The compatibility service launches this exact file in the same Python
    # environment. Resolve imports independently of its current directory.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "visio_core"

from .desktop import double_array, visio_session
from .service import json_bytes, publish


def set_cell(shape, name, formula):
    shape.CellsU(name).FormulaU = str(formula)


def number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Invalid numeric value: {name}")
    return float(value)


def validate_spec(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("page"), dict):
        raise ValueError("Expected a planned scene with a page")
    width = number(spec["page"].get("width"), "page.width")
    height = number(spec["page"].get("height"), "page.height")
    if width <= 0 or height <= 0:
        raise ValueError("Invalid page size")
    if not isinstance(spec.get("nodes"), list) or not isinstance(spec.get("edges"), list):
        raise ValueError("Expected nodes and edges arrays")
    ids, insensitive_ids = set(), set()
    for node in spec["nodes"]:
        key = node.get("id") if isinstance(node, dict) else None
        if not isinstance(key, str) or not key or key.casefold() in insensitive_ids:
            raise ValueError("Empty or duplicate node id")
        ids.add(key)
        # The former PowerShell Hashtable rejected IDs differing only in case.
        # Preserve that legacy worker boundary without changing core contracts.
        insensitive_ids.add(key.casefold())
        x, y, w, h = (number(node.get(k), f"{key}.{k}") for k in ("x", "y", "w", "h"))
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > width or y + h > height:
            raise ValueError(f"Node outside page: {key}")
        if node.get("kind") and node["kind"] not in ("box", "container", "text", "ellipse", "diamond", "terminator"):
            raise ValueError(f"Unsupported kind: {node['kind']}")
        if node.get("fill") and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(node["fill"])):
            raise ValueError(f"Invalid fill: {key}")
        if node.get("fontSize") is not None and number(node["fontSize"], f"{key}.fontSize") <= 0:
            raise ValueError("Invalid fontSize")
    for edge in spec["edges"]:
        if not isinstance(edge, dict):
            raise ValueError("Expected edge objects")
        for key in ("fromPort", "toPort"):
            if edge.get(key) and edge[key] not in ("top", "bottom", "left", "right"):
                raise ValueError(f"Invalid port: {edge[key]}")
        if edge.get("from") not in ids or edge.get("to") not in ids:
            raise ValueError("Unknown edge endpoint")
        if edge.get("label"):
            label = edge["label"]
            x, y, w, h = (number(label.get(k), f"label.{k}") for k in ("x", "y", "w", "h"))
            if min(x, y) < 0 or min(w, h) <= 0 or x + w > width or y + h > height:
                raise ValueError("Invalid edge label geometry")
    return width, height


def reopened_extent(shape, page_height):
    stroke = shape.CellsU("LinePattern").ResultIU != 0
    flags = 0x6002
    if stroke or shape.CellsU("FillPattern").ResultIU != 0:
        flags |= 4
    if flags == 0x6002 and not str(shape.Text or ""):
        return None
    left, bottom, right, top = (float(v) for v in shape.BoundingBox(flags))
    if stroke:
        half = float(shape.CellsU("LineWeight").ResultIU) / 2
        left, bottom, right, top = left - half, bottom - half, right + half, top + half
    if shape.OneD and shape.CellsU("EndArrow").ResultIU != 0:
        x, y = (float(shape.CellsU(k).ResultIU) for k in ("EndX", "EndY"))
        left, right = min(left, x - .25), max(right, x + .25)
        bottom, top = min(bottom, y - .25), max(top, y + .25)
    return [left, page_height - top, right, page_height - bottom]


def reopened_route(shape, page_height):
    if shape.Paths.Count != 1:
        raise ValueError(f"Unexpected path count for connector {shape.NameU}")
    xy = shape.Paths.Item(1).Points(.001)
    if len(xy) < 4 or len(xy) % 2:
        raise ValueError(f"No readable connector path on {shape.NameU}")
    return [[float(xy[index]), page_height - float(xy[index + 1])]
            for index in range(0, len(xy), 2)]


def style_font(shape, points, bold, font_id):
    set_cell(shape, "Char.Font", font_id)
    set_cell(shape, "Char.AsianFont", font_id)
    set_cell(shape, "Char.Size", f"{float(points):.15g} pt")
    set_cell(shape, "Char.Style", "1" if bold else "0")
    for side in ("Left", "Right"):
        set_cell(shape, side + "Margin", "0.045 in")
    for side in ("Top", "Bottom"):
        set_cell(shape, side + "Margin", "0.025 in")


def glue_port(cell, shape, port, fraction=None):
    fraction = .5 if fraction is None else float(fraction)
    if not port:
        cell.GlueTo(shape.CellsU("PinX"))
        return
    point = {"top": (fraction, 1.), "bottom": (fraction, 0.),
             "left": (0., 1 - fraction), "right": (1., 1 - fraction)}[port]
    cell.GlueToPos(shape, *point)


def style_shape(shape, node, font_id):
    shape.Text = str(node.get("text") or "")
    fill = node.get("fill") or "#FFFFFF"
    rgb = ",".join(str(int(fill[index:index + 2], 16)) for index in (1, 3, 5))
    for name, formula in {"FillForegnd": f"RGB({rgb})", "FillPattern": "1",
                          "LineColor": "RGB(64,64,64)", "LineWeight": "0.75 pt",
                          "Rounding": "0 in", "ShdwPattern": "0"}.items():
        set_cell(shape, name, formula)
    if node.get("kind") == "terminator":
        set_cell(shape, "Rounding", f"{min(node['w'], node['h']) / 2:.15g} in")
    style_font(shape, node.get("fontSize") or 11, node.get("bold") or node.get("kind") == "container", font_id)
    set_cell(shape, "Char.Color", "RGB(0,0,0)")
    set_cell(shape, "Para.HorzAlign", "1")
    set_cell(shape, "VerticalAlign", "1")
    if node.get("kind") == "container":
        set_cell(shape, "VerticalAlign", "0")
        set_cell(shape, "TopMargin", "0.08 in")
    if node.get("kind") == "text":
        set_cell(shape, "FillPattern", "0")
        set_cell(shape, "LinePattern", "0")
    elif node.get("dashed"):
        set_cell(shape, "LinePattern", "2")


def _draw(app, doc, stencil, stencil_path, spec, width, height, font_id, warnings):
    page = doc.Pages.Item(1)
    page.PageSheet.CellsU("DrawingResizeType").ResultIU = 0.
    for key, value in spec.get("_printCells", {}).items():
        page.PageSheet.CellsU(key).ResultIU = float(value)
    set_cell(page.PageSheet, "PageWidth", f"{width:.15g} in")
    set_cell(page.PageSheet, "PageHeight", f"{height:.15g} in")
    nodes, expected, sources = {}, {}, {}
    for node in spec["nodes"]:
        x, y, w, h = float(node["x"]), height - float(node["y"]), float(node["w"]), float(node["h"])
        master_name = node.get("master")
        if not master_name and spec["page"].get("diagramType") == "flowchart":
            master_name = {"diamond": "Decision", "terminator": "Start/End", "box": "Process", None: "Process"}.get(node.get("kind"))
        master = None
        if master_name and stencil is not None:
            try:
                master = stencil.Masters.ItemU(master_name)
            except Exception:
                warnings.append(f"Master unavailable: {master_name}; fallback")
        if master is not None:
            shape = page.Drop(master, x + w / 2, y - h / 2)
            set_cell(shape, "Width", f"{w:.15g} in")
            set_cell(shape, "Height", f"{h:.15g} in")
            sources[node["id"]] = {"type": "stencil", "path": str(stencil_path), "master": str(master.NameU)}
        elif node.get("kind") == "ellipse":
            shape = page.DrawOval(x, y - h, x + w, y)
        elif node.get("kind") == "diamond":
            shape = page.DrawPolyline(double_array((x+w/2, y, x+w, y-h/2, x+w/2, y-h, x, y-h/2, x+w/2, y)), 0)
        else:
            shape = page.DrawRectangle(x, y - h, x + w, y)
        if master is None:
            sources[node["id"]] = {"type": "self-drawn"}
        style_shape(shape, node, font_id)
        shape.NameU = "node_" + node["id"]
        nodes[node["id"]] = shape
        expected[str(shape.NameU)] = str(node.get("text") or "")
    if spec["page"].get("title"):
        frame = spec["page"]["_title"]
        shape = page.DrawRectangle(frame["x"], height-frame["y"]-frame["h"], frame["x"]+frame["w"], height-frame["y"])
        style_shape(shape, {"kind": "text", "text": spec["page"]["title"],
                            "fontSize": spec["page"].get("titleFontSize") or 16, "bold": True}, font_id)
        shape.NameU = "diagram_title"
        expected["diagram_title"] = str(spec["page"]["title"])
    for index, edge in enumerate(spec["edges"], 1):
        route = edge.get("routePoints")
        if route:
            coords = [value for point in route for value in (float(point[0]), height - float(point[1]))]
            shape = page.DrawPolyline(double_array(coords), 8)
            if not shape.OneD:
                raise ValueError("Routed polyline is not a 1D connector")
            shape.DeleteSection(10)
            shape.AddSection(10)
            shape.AddRow(10, 0, 137)
            for vertex, point in enumerate(route):
                x, y = shape.XYFromPage(float(point[0]), height - float(point[1]))
                row = shape.AddRow(10, -1, 138 if vertex == 0 else 139)
                shape.CellsSRC(10, row, 0).ResultIU = float(x)
                shape.CellsSRC(10, row, 1).ResultIU = float(y)
            set_cell(shape, "Geometry1.NoFill", "TRUE")
        else:
            shape = page.Drop(app.ConnectorToolDataObject, 0, 0)
        shape.NameU = f"edge_{index}"
        glue_port(shape.CellsU("BeginX"), nodes[edge["from"]], edge.get("fromPort"), edge.get("fromFraction"))
        glue_port(shape.CellsU("EndX"), nodes[edge["to"]], edge.get("toPort"), edge.get("toFraction"))
        for key, value in {"EndArrow": "4", "BeginArrow": "0", "LineColor": "RGB(64,64,64)", "LineWeight": "0.75 pt"}.items():
            set_cell(shape, key, value)
        font_size = edge.get("fontSize") or 10
        style_font(shape, font_size, bool(edge.get("bold")), font_id)
        if route:
            set_cell(shape, "TxtAngle", "-Angle")
        if edge.get("dashed"):
            set_cell(shape, "LinePattern", "2")
        if edge.get("label"):
            expected[str(shape.NameU)] = ""
            label = edge["label"]
            text_shape = page.DrawRectangle(label["x"], height-label["y"]-label["h"], label["x"]+label["w"], height-label["y"])
            style_shape(text_shape, {"kind": "text", "text": edge.get("text"),
                                     "fontSize": font_size, "bold": edge.get("bold")}, font_id)
            text_shape.NameU = f"edge_label_{index}"
            expected[str(text_shape.NameU)] = str(edge.get("text") or "")
        else:
            shape.Text = str(edge.get("text") or "")
            expected[str(shape.NameU)] = str(edge.get("text") or "")
    return page, expected, sources


def _verify(app, verified, spec, width, height, expected, sources, warnings):
    page = verified.Pages.Item(1)
    page_width = float(page.PageSheet.CellsU("PageWidth").ResultIU)
    page_height = float(page.PageSheet.CellsU("PageHeight").ResultIU)
    if abs(width-page_width) > .000001 or abs(height-page_height) > .000001:
        raise ValueError("Reopened drawing page dimensions differ from the authored sheet")
    print_cells = {}
    for key, expected_value in spec.get("_printCells", {}).items():
        value = float(page.PageSheet.CellsU(key).ResultIU)
        if abs(value-float(expected_value)) > .000001:
            raise ValueError(f"Reopened print setting mismatch: {key}")
        print_cells[key] = value
    if page.Shapes.Count != len(expected):
        raise ValueError("Reopened shape count mismatch")
    boxes, routes, fonts = {}, {}, {}
    for key, expected_text in expected.items():
        shape = page.Shapes.ItemU(key)
        box = reopened_extent(shape, page_height)
        if box is not None:
            boxes[key] = box
        if expected_text:
            resolved = {}
            for name in ("Font", "AsianFont"):
                ident = int(shape.CellsU("Char." + name).ResultIU)
                actual = str(verified.Fonts.ItemFromID(ident).Name) if ident > 0 else ""
                if actual not in spec.get("fontAliases", ()):
                    raise ValueError(f"Font mismatch on {key} ({name}): {actual}")
                resolved[name] = actual
            fonts[key] = resolved
        actual_text = str(shape.Text or "").replace("\r\n", "\n").rstrip("\r\n")
        if actual_text != expected_text.replace("\r\n", "\n").rstrip("\r\n"):
            raise ValueError(f"Reopened text mismatch: {key}")
    if page.Connects.Count != 2 * len(spec["edges"]):
        raise ValueError(f"Expected {2 * len(spec['edges'])} glued endpoints, found {page.Connects.Count}")
    for ident, source in sources.items():
        if source["type"] == "stencil" and page.Shapes.ItemU("node_" + ident).Master.NameU != source["master"]:
            raise ValueError("Reopened master mismatch")
    checked = 0
    for index, edge in enumerate(spec["edges"], 1):
        shape = page.Shapes.ItemU(f"edge_{index}")
        routes[str(edge["id"])] = reopened_route(shape, page_height)
        if not edge.get("routePoints"):
            continue
        if shape.RowCount(10) != len(edge["routePoints"]) + 1:
            raise ValueError("Saved route vertex count mismatch")
        for vertex, point in enumerate(edge["routePoints"], 1):
            x = float(shape.CellsSRC(10, vertex, 0).ResultIU)
            y = float(shape.CellsSRC(10, vertex, 1).ResultIU)
            px, py = shape.XYToPage(x, y)
            if abs(px-point[0]) > .001 or abs(py-(height-point[1])) > .001:
                raise ValueError("Saved route position mismatch")
            checked += 1
    local = spec.get("_localLayout") or {}
    degraded = local.get("status") == "DEGRADED"
    issues = list(warnings)
    if degraded:
        issues.append(local.get("reason"))
    measured = {"page_size_in": [page_width, page_height], "bounds_by_shape_in": boxes,
                "route_points_in": routes, "print_cells": print_cells,
                "source": "Visio reopen, printable BoundingBox geometry and upright text, half actual stroke, plus 0.25 in envelope about connector arrow tips. Paths are flattened within 0.001 in."}
    return {"status": "DEGRADED" if degraded else "PASS", "nativeVerification": "PASS",
            "visualReview": "REQUIRED", "unresolvedIssues": issues, "visioVersion": str(app.Version),
            "fontFamily": spec.get("fontFamily"), "reopenedFonts": fonts,
            "nodes": len(spec["nodes"]), "edges": len(spec["edges"]),
            "reopenedShapes": int(page.Shapes.Count), "gluedEndpoints": int(page.Connects.Count),
            "shapeSources": sources, "routing": spec.get("_routingValidation"),
            "layoutOptimization": spec.get("_layoutOptimization"), "localLayout": spec.get("_localLayout"),
            "savedRoutePointsChecked": checked, "reopenedGeometry": measured, "warnings": warnings,
            "scope": "Reopen, drawing and print cells, visible bounds, connector paths, shape count, text, masters and saved planned vertices."}


def render(spec_path, output_path, stencil_path=None, *, application=None):
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8-sig"))
    out = Path(output_path).resolve()
    if out.suffix.lower() != ".vsdx":
        raise ValueError("OutputPath must end in .vsdx")
    png, report_path = out.with_suffix(".png"), out.with_suffix(".validation.json")
    for path in (out, png, report_path):
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite: {path}")
    width, height = validate_spec(spec)
    out.parent.mkdir(parents=True, exist_ok=True)
    warnings = []
    with tempfile.TemporaryDirectory(prefix=".visio-compat-", dir=out.parent) as working:
        staged_out = Path(working) / out.name
        staged_png = Path(working) / png.name
        staged_report = Path(working) / report_path.name
        with visio_session(application) as app:
            doc = verified = stencil = page = family = None
            try:
                doc = app.Documents.Add("")
                family = next((font for font in doc.Fonts
                               if str(font.Name) in spec.get("fontAliases", ()) and font.ID > 0), None)
                if family is None:
                    raise ValueError(f"Visio cannot select font {spec.get('fontFamily')}")
                font_id = int(family.ID)
                template = Path(stencil_path) if stencil_path else Path(app.Path) / "Visio Content" / "2052" / "BASFLO_M.VSSX"
                if template.is_file():
                    stencil = app.Documents.OpenEx(str(template), 64)
                else:
                    warnings.append("Stencil unavailable; using self-drawn fallback")
                page, expected, sources = _draw(app, doc, stencil, template, spec, width, height, font_id, warnings)
                doc.SaveAs(str(staged_out))
                page.Export(str(staged_png))
                doc.Close()
                doc = None
                verified = app.Documents.OpenEx(str(staged_out), 2)
                report = _verify(app, verified, spec, width, height, expected, sources, warnings)
            finally:
                # Attempt every close even if another close raises.
                try:
                    try:
                        if verified is not None:
                            verified.Close()
                    finally:
                        try:
                            if doc is not None:
                                doc.Saved = True
                                doc.Close()
                        finally:
                            if stencil is not None:
                                stencil.Close()
                finally:
                    # Release local child proxies before visio_session closes
                    # the owned application and balances its COM apartment.
                    page = family = verified = doc = stencil = app = None
        staged_report.write_bytes(json_bytes(report))
        publish(((staged_out, out), (staged_png, png), (staged_report, report_path)))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec-path", "-SpecPath", required=True)
    parser.add_argument("--output-path", "-OutputPath", required=True)
    parser.add_argument("--stencil-path", "--stencil", "-StencilPath")
    args = parser.parse_args(argv)
    try:
        render(args.spec_path, args.output_path, args.stencil_path)
    except Exception as error:
        parser.exit(1, f"legacy COM: {error}\n")
    output = Path(args.output_path).resolve()
    print(f"Created: {output}")
    print(f"Preview: {output.with_suffix('.png')}")
    print(f"Validation: {output.with_suffix('.validation.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
