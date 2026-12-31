"""Desktop Visio open/save/reopen, font, geometry and actual-edit evidence.

The ordinary generator remains independent of COM.  This module imports the
desktop session helper only when a native run is requested.  Its Visio objects
use pywin32's generated type-library wrappers: methods with output parameters
(``XYToPage``, ``BoundingBox`` and raster settings) return their output tuples.
All geometric values exchanged with Visio are internal drawing inches.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import locale
import math
import os
from pathlib import Path
import platform
import re
import sys
import tempfile
from time import monotonic
import traceback
from uuid import uuid4
from .line_jumps import logical_vertices, intersections
from .native_jumps import inspect_page


# ShapeSheet section, row and column triples for Shape.GetResults.
_SHAPE_FRAME_CELLS = (1, 1, 0, 1, 1, 1, 1, 1, 2, 1, 1, 3)  # PinX, PinY, Width, Height
_TEXT_FRAME_CELLS = (1, 12, 2, 1, 12, 3)  # TxtWidth, TxtHeight
_INCHES = (65,)


def _hash(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _text(value):
    return "" if value is None else str(value)


def _utf16_length(value):
    # Visio's Characters offsets and PowerShell/.NET String.Length count UTF-16
    # code units.  Python len() would address the wrong run after an astral glyph.
    return len(_text(value).encode("utf-16-le")) // 2


def _assert_near(actual, expected, context, tolerance=.001):
    actual, expected = float(actual), float(expected)
    if not math.isfinite(actual) or not math.isfinite(expected) or abs(actual - expected) > tolerance:
        raise ValueError(f"{context} actual={actual} expected={expected}")


def _shape_value(shape, cell):
    return float(shape.CellsU(cell).ResultIU)


def _page_vertex(line, row):
    # Read both coordinates from the same Geometry1 row before Visio's page transform.
    local_x, local_y = line.GetResults((10, row, 0, 10, row, 1), 0, _INCHES)
    return tuple(float(value) for value in line.XYToPage(float(local_x), float(local_y)))


def _read_font(fonts, cell, names=None):
    identity = int(cell.ResultIU)
    if names is None:
        names = {}
    if identity > 0 and identity not in names:
        names[identity] = str(fonts.ItemFromID(identity).Name)
    return {"id": identity, "name": names.get(identity, ""), "formula": str(cell.FormulaU)}


def _sequence(value):
    return () if value is None else tuple(value)


def _font_aliases(plan):
    family = _text(plan.get("fontFamily")) or "Microsoft YaHei"
    aliases = [family, *(str(alias) for alias in (plan.get("fontAliases") or ()) if alias)]
    if family.casefold() in ("microsoft yahei", "微软雅黑"):
        aliases.extend(("Microsoft YaHei", "微软雅黑"))
    # Match the previous case-insensitive, unique font-family comparison.
    unique = {alias.casefold(): alias for alias in aliases}
    return family, sorted(unique.values(), key=str.casefold)


def _read_glue_index(page):
    # Snapshot each connection once.  Save/reopen and move require fresh data.
    index = {}
    for link in page.Connects:
        key = (int(link.FromSheet.ID), int(link.FromPart))
        if key in index:
            raise ValueError(f"Multiple connections on endpoint {key[0]}/{key[1]}")
        index[key] = (int(link.ToSheet.ID), str(link.ToCell.Name))
    return index


def _endpoint_glue(index, line, cell, node):
    part = 9 if cell == "BeginX" else 12
    link = index.get((int(line.ID), part))
    if link is None or link[0] != int(node.ID):
        raise ValueError(f"Missing or incorrect {cell} glue: {line.NameU} -> {node.NameU}")
    target_cell = link[1]
    if re.fullmatch(r"Connections\.X[0-9]+", target_cell) is None:
        raise ValueError(f"Not a connection-point glue: {target_cell}")
    return target_cell


def _check_frame(shape, frame, page_height):
    pin_x, pin_y, width, height = shape.GetResults(_SHAPE_FRAME_CELLS, 0, _INCHES)
    name = shape.NameU
    _assert_near(pin_x, frame["x"] + frame["w"] / 2, f"{name} PinX")
    _assert_near(pin_y, page_height - frame["y"] - frame["h"] / 2, f"{name} PinY")
    _assert_near(width, frame["w"], f"{name} Width")
    _assert_near(height, frame["h"], f"{name} Height")


def _check_text_frame(shape, frame):
    if frame:
        width, height = shape.GetResults(_TEXT_FRAME_CELLS, 0, _INCHES)
        name = shape.NameU
        _assert_near(width, frame["w"], f"{name} TxtWidth")
        _assert_near(height, frame["h"], f"{name} TxtHeight")


def _swimlane_frame(shape):
    # The horizontal lane master rotates its heading subshape.  Return page
    # bounds for either native master orientation, in left/bottom/right/top order.
    x1, y1 = shape.XYToPage(0., 0.)
    x2, y2 = shape.XYToPage(_shape_value(shape, "Width"), _shape_value(shape, "Height"))
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


class _Validator:
    def __init__(self, plan, lane_spec, aliases, record_baseline_fonts=False):
        self.plan = plan
        self.lane_spec = lane_spec
        self.aliases = aliases
        self.alias_keys = {alias.casefold() for alias in aliases}
        self.record_baseline_fonts = record_baseline_fonts

    def check_text(self, shape, expected, points, fonts, role, detail_node=None, font_names=None):
        expected = _text(expected)
        actual = _text(shape.Text).replace("\r\n", "\n").replace("\r", "\n")
        if actual != expected and actual != expected + "\n":
            raise ValueError(f"Text mismatch: {shape.NameU} actual=[{actual}] expected=[{expected}]")
        size = _shape_value(shape, "Char.Size") * 72
        _assert_near(size, points, f"{shape.NameU} font pt", .01)
        runs = []
        if expected:
            characters = shape.Characters
            count = int(characters.End)
            if count <= 0:
                raise ValueError(f"No text runs on {shape.NameU}")
            rows = [int(characters.CharPropsRow(0))]
            expected_styles = {}
            if detail_node:
                title_end = _utf16_length(detail_node.get("text"))
                rows = []
                for is_detail in (False, True):
                    start = title_end + 1 if is_detail else 0
                    end = _utf16_length(expected) if is_detail else title_end
                    characters.End, characters.Begin = end, start
                    one_row = int(characters.CharPropsRow(0))
                    section_rows = [one_row]
                    if one_row < 0:
                        section_rows = []
                        for offset in range(start, end):
                            characters.End, characters.Begin = offset + 1, offset
                            section_rows.append(int(characters.CharPropsRow(0)))
                    for row in set(section_rows):
                        if row in expected_styles and expected_styles[row] != is_detail:
                            raise ValueError(f"Title and detail unexpectedly share a character row on {shape.NameU}")
                        expected_styles[row] = is_detail
                        rows.append(row)
            elif rows[0] < 0:
                rows = []
                for offset in range(count):
                    characters.End, characters.Begin = offset + 1, offset
                    rows.append(int(characters.CharPropsRow(0)))
            for row in sorted(set(rows)):
                if row < 0:
                    raise ValueError(f"Unresolved character formatting on {shape.NameU}")
                latin = _read_font(fonts, shape.CellsSRC(3, row, 0), font_names)
                asian = _read_font(fonts, shape.CellsSRC(3, row, 51), font_names)
                run_size = float(shape.CellsSRC(3, row, 7).ResultIU) * 72
                font_scale = float(shape.CellsSRC(3, row, 5).ResultIU)
                if detail_node:
                    _assert_near(font_scale, 1, f"{shape.NameU} run {row} horizontal font scale")
                run_points = points
                style = int(shape.CellsSRC(3, row, 2).ResultIU)
                if detail_node and row in expected_styles:
                    is_detail = expected_styles[row]
                    if is_detail:
                        run_points = detail_node.get("detailFontSize") or 10.
                    bold = not is_detail and bool(detail_node.get("bold"))
                    if (style & 1) != int(bold):
                        raise ValueError(f"Unexpected text weight on {shape.NameU}, row {row}")
                _assert_near(run_size, run_points, f"{shape.NameU} run {row} at pt", .01)
                family_matches = (latin["name"].casefold() in self.alias_keys
                                  and asian["name"].casefold() in self.alias_keys)
                if not family_matches and not self.record_baseline_fonts:
                    raise ValueError(
                        f"Font mismatch on {shape.NameU} row {row}. Latin={latin['name']} ({latin['id']}), "
                        f"Asian={asian['name']} ({asian['id']}), expected {' / '.join(self.aliases)}")
                runs.append({"row": row, "latin": latin, "asian": asian, "actualPt": run_size,
                             "fontScale": font_scale, "bold": bool(style & 1), "familyMatches": family_matches})
        return {"shape": str(shape.NameU), "role": role, "text": expected,
                "expectedPt": points, "actualPt": size, "runs": runs}

    def check_swimlanes(self, page):
        spec, plan = self.lane_spec, self.plan
        orientation = spec.get("orientation")
        if orientation is None:
            orientation = "horizontal"
        if orientation not in ("horizontal", "vertical"):
            raise ValueError(f"Invalid swimlane orientation: {orientation}")
        vertical = orientation == "vertical"
        expected_direction = 0 if vertical else 2
        expected_master = "Swimlane (vertical)" if vertical else "Swimlane"
        native_list = page.Shapes.ItemU("native_swimlane_list")
        if str(native_list.Master.NameU) != "Swimlane List":
            raise ValueError("Expected a native Swimlane List master")
        direction = _shape_value(native_list, "User.msvSDListDirection")
        if direction != expected_direction:
            raise ValueError(f"Native swimlane list direction differs for {orientation}")
        identities = _sequence(native_list.ContainerProperties.GetListMembers())
        if len(identities) != len(spec["lanes"]):
            raise ValueError("Incorrect number of native swimlanes in list")
        containers = set(_sequence(page.GetContainers(0)))
        owners, readings = set(), []
        for index, lane in enumerate(spec["lanes"]):
            lane_id = lane["id"]
            shape = page.Shapes.ItemU("lane_" + lane_id)
            if (identities[index] != int(shape.ID) or int(shape.ID) not in containers
                    or str(shape.Master.NameU) != expected_master):
                raise ValueError(f"Incorrect native swimlane master, order or container for {lane_id}")
            title = re.sub(r"[\r\n]+", "", lane["title"].strip())
            headers = [child for child in shape.Shapes
                       if re.sub(r"[\r\n]+", "", _text(child.Text).strip()) == title]
            if len(headers) != 1:
                raise ValueError(f"Swimlane title differs for {lane_id}")
            heading = headers[0]
            height = float(plan["page"]["height"])
            if vertical:
                expected_left, expected_right = lane["left"], lane["right"]
                expected_top, expected_bottom = height - spec["top"], height - spec["bottom"]
                body_left, body_top = expected_left, height - spec["headerBottom"]
                header_right, header_bottom = expected_right, body_top
            else:
                expected_left, expected_right = spec["left"], spec["right"]
                expected_top, expected_bottom = height - lane["top"], height - lane["bottom"]
                body_left, body_top = spec["headerRight"], expected_top
                header_right, header_bottom = body_left, expected_bottom
            left, bottom, right, top = _swimlane_frame(shape)
            for name, actual, expected in (("left", left, expected_left), ("right", right, expected_right),
                                           ("top", top, expected_top), ("bottom", bottom, expected_bottom)):
                _assert_near(actual, expected, f"Lane {lane_id} {name}")
            hl, hb, hr, ht = _swimlane_frame(heading)
            for name, actual, expected in (("left", hl, expected_left), ("right", hr, header_right),
                                           ("top", ht, expected_top), ("bottom", hb, header_bottom)):
                _assert_near(actual, expected, f"Lane {lane_id} heading {name}")
            angle = _shape_value(heading, "TxtAngle")
            x1, y1 = heading.XYToPage(0., 0.)
            x2, y2 = heading.XYToPage(math.cos(angle), math.sin(angle))
            page_text_angle = math.atan2(y2 - y1, x2 - x1)
            _assert_near(page_text_angle, 0, f"Lane {lane_id} heading text angle")
            members = set()
            for member_id in _sequence(shape.ContainerProperties.GetMemberShapes(0)):
                member = page.Shapes.ItemFromID(int(member_id))
                name = str(member.NameU)
                if not name.startswith("node_"):
                    continue
                identity = name[5:]
                if identity in owners:
                    raise ValueError(f"Multiple swimlanes own node {identity}")
                owners.add(identity)
                members.add(identity)
                x1, y1, x2, y2 = _swimlane_frame(member)
                if x1 < body_left - .001 or x2 > right + .001 or y1 < bottom - .001 or y2 > body_top + .001:
                    raise ValueError(f"Node {identity} extends outside the body of lane {lane_id}")
            if members != set(lane["members"]):
                raise ValueError(f"Swimlane membership differs for {lane_id}")
            header_pt = 72 * _shape_value(heading, "Char.Size")
            if spec.get("_headerPoints") is not None:
                _assert_near(header_pt, spec["_headerPoints"], f"Lane {lane_id} title font size")
            il, ib, ir, it = shape.BoundingBox(0x6006)
            half_stroke = max((.5 * _shape_value(part, "LineWeight")
                               for part in [shape, *shape.Shapes] if _shape_value(part, "LinePattern") != 0),
                              default=0.)
            readings.append({
                "id": lane_id, "title": lane["title"], "master": str(shape.Master.NameU),
                "nativeId": int(shape.ID), "orientation": orientation, "listDirection": direction,
                "headingTextAngleRad": page_text_angle, "headerFontSizePt": header_pt,
                "printableBoundsIn": [il - half_stroke, height - it - half_stroke,
                                      ir + half_stroke, height - ib + half_stroke],
                "members": list(lane["members"]), "frameIn": [left, bottom, right, top],
                "headingFrameIn": [hl, hb, hr, ht],
            })
        if len(owners) != len(plan["nodes"]):
            raise ValueError("Missing swimlane ownership for one or more nodes")
        return readings

    def check_drawing(self, document):
        plan, lanes = self.plan, self.lane_spec
        page, fonts = document.Pages.Item(1), document.Fonts
        # SaveAs can change the document's font table, even on the same COM object.
        font_names = {}
        texts, memberships = [], []
        height = _shape_value(page.PageSheet, "PageHeight")
        _assert_near(height, plan["page"]["height"], "PageHeight")
        _assert_near(_shape_value(page.PageSheet, "PageWidth"), plan["page"]["width"], "PageWidth")
        expected_shapes = (len(plan["nodes"]) + len(plan["edges"])
                           + sum(bool(edge.get("label") and edge.get("text")) for edge in plan["edges"])
                           + bool(plan["page"].get("title")) + len(plan.get("groups", ())))
        if lanes:
            expected_shapes += len(lanes["lanes"]) + 1
        if page.Shapes.Count != expected_shapes or page.Connects.Count != 2 * len(plan["edges"]):
            raise ValueError("Shape or native glue counts differ")
        for node in plan["nodes"]:
            shape = page.Shapes.ItemU("node_" + node["id"])
            points = node.get("fontSize") or 11.
            role = "container" if node.get("kind") == "container" else "node"
            text = (_text(node.get("text")) + "\n" + node["detail"]
                    if node.get("detail") else node.get("text"))
            texts.append(self.check_text(shape, text, points, fonts, role, node if node.get("detail") else None,
                                         font_names=font_names))
            _check_frame(shape, node, height)
            _check_text_frame(shape, node.get("_textFrame"))
            if node.get("_verticalText"):
                _assert_near(_shape_value(shape, "TextDirection"), 1, f"{shape.NameU} vertical text")
                _assert_near(_shape_value(shape, "TxtAngle"), 0, f"{shape.NameU} unrotated text")
                texts[-1]["textDirection"] = 1
            master = node.get("master") or {"box": "Process", "diamond": "Decision",
                                             "terminator": "Start/End", "pin": "On-page reference"}.get(node.get("kind"))
            if master and str(shape.Master.NameU) != master:
                raise ValueError(f"Master mismatch for {node['id']}")
            if node.get("kind") == "container":
                expected = sorted(n["id"] for n in plan["nodes"] if n.get("parent") == node["id"])
                names = [str(page.Shapes.ItemFromID(int(identity)).NameU)
                         for identity in _sequence(shape.ContainerProperties.GetMemberShapes(16))]
                actual = sorted(name[5:] for name in names if name.startswith("node_"))
                if actual != expected:
                    raise ValueError(f"Explicit container membership differs for {node['id']}")
                memberships.append({"id": node["id"], "members": actual})
        for group in plan.get("groups", ()):
            shape = page.Shapes.ItemU("group_" + group["id"])
            texts.append(self.check_text(shape, group.get("text"), group["fontSize"], fonts, "visual-group",
                                         font_names=font_names))
            _check_frame(shape, group, height)
            _check_text_frame(shape, group.get("_textFrame"))
        if plan["page"].get("title"):
            shape = page.Shapes.ItemU("diagram_title")
            texts.append(self.check_text(shape, plan["page"]["title"], plan["page"].get("titleFontSize") or 16.,
                                         fonts, "title", font_names=font_names))
            _check_text_frame(shape, plan["page"].get("_title"))
        vertices, max_deviation, native_arcs = 0, 0., 0
        glue_index = _read_glue_index(page)
        tree_paths = None
        if "hierarchy" in plan and "tree_routing" in plan:
            from ._flow_layout import tree_bus, tree_routes
            tree_routes.verify(plan)
            tree_paths = tree_bus.geometry(plan, {n["id"]: i for i, n in enumerate(plan["nodes"], 1)})
            physical_rows = 0
        for index, edge in enumerate(plan["edges"], 1):
            line = page.Shapes.ItemU(f"edge_{index}")
            if not line.OneD or str(line.Master.NameU) != "Dynamic connector":
                raise ValueError(f"Not a native Dynamic connector: edge_{index}")
            points = edge.get("fontSize") or 10.
            if edge.get("label") and edge.get("text"):
                shape = page.Shapes.ItemU(f"edge_label_{index}")
                texts.append(self.check_text(shape, edge["text"], points, fonts, "edge-label", font_names=font_names))
                _check_frame(shape, edge["label"], height)
                _check_text_frame(shape, edge["label"])
                self.check_text(line, "", points, fonts, "connector", font_names=font_names)
            else:
                texts.append(self.check_text(line, edge.get("text"), points, fonts, "connector", font_names=font_names))
                _check_text_frame(line, edge.get("_inlineLabel"))
            _endpoint_glue(glue_index, line, "BeginX", page.Shapes.ItemU("node_" + edge["from"]))
            _endpoint_glue(glue_index, line, "EndX", page.Shapes.ItemU("node_" + edge["to"]))
            wanted = edge.get("routePoints") or []
            if len(wanted) < 2:
                raise ValueError(f"No resolved path for edge_{index}")
            rows = int(line.RowCount(10))
            physical = []
            for vertex in range(1, rows):
                kind = {138:"MoveTo",139:"LineTo",140:"ArcTo"}.get(line.RowType(10,vertex))
                bow = float(line.CellsSRC(10,vertex,2).ResultIU) if kind=="ArcTo" else None
                physical.append((kind, _page_vertex(line, vertex), bow))
                native_arcs += int(kind=="ArcTo")
            if tree_paths is not None:
                measured = [(kind, (x, height-y), arc) for kind, (x, y), arc in physical]
                deviation = tree_bus.check_rows(edge["id"], measured, tree_paths[edge["id"]], .0001)
                max_deviation = max(max_deviation, deviation)
                physical_rows += len(physical)
                vertices += len(wanted)
                continue
            centerline = logical_vertices(physical, tolerance=.0001)
            if len(centerline) != len(wanted):
                raise ValueError(f"Geometry centerline has {len(centerline)} vertices, expected {len(wanted)} on edge_{index}")
            for vertex, (target,actual) in enumerate(zip(wanted,centerline), 1):
                dx, dy = abs(actual[0] - target[0]), abs(height - actual[1] - target[1])
                max_deviation = max(max_deviation, dx, dy)
                if dx > .001 or dy > .001:
                    raise ValueError(f"Route mismatch: edge_{index} vertex {vertex - 1} actual={actual} "
                                     f"expected={target} in top-down coordinates")
                vertices += 1
        reading = {"pageIn": [_shape_value(page.PageSheet, "PageWidth"), height],
                   "shapes": int(page.Shapes.Count), "connects": int(page.Connects.Count),
                   "routeVertices": vertices, "maxRouteDeviationIn": max_deviation,
                   "texts": texts, "containers": memberships, "nativeArcRows": native_arcs}
        if tree_paths is not None:
            reading["physicalGeometryRows"] = physical_rows
        if lanes:
            reading["swimlanes"] = self.check_swimlanes(page)
            reading["businessEndpoints"] = len(glue_index)
            reading["printCells"] = {}
            for cell, expected in lanes.get("_printCells", {}).items():
                actual = _shape_value(page.PageSheet, cell)
                _assert_near(actual, expected, "Page print cell " + cell, .000001)
                reading["printCells"][cell] = actual
        return reading


def _export_preview(page, path, dpi, app, document, *, swimlanes=False):
    if dpi is None:
        page.Export(str(path))
        return
    settings = app.Settings
    resolution = settings.GetRasterExportResolution()
    size = settings.GetRasterExportSize()
    scope = None
    services = document.DiagramServicesEnabled
    try:
        settings.SetRasterExportResolution(3, float(dpi), float(dpi), 0)
        settings.SetRasterExportSize(2, 0., 0., 0)
        scope = app.BeginUndoScope("Export full page")
        document.DiagramServicesEnabled = 0
        width, height = _shape_value(page.PageSheet, "PageWidth"), _shape_value(page.PageSheet, "PageHeight")
        background = page.DrawRectangle(0., 0., width, height)
        background.CellsU("FillForegnd").FormulaU = "RGB(255,255,255)"
        if swimlanes:
            # A filled rectangle can hide native swimlane backgrounds even
            # after SendToBack.  An unfilled white outline establishes bounds.
            background.CellsU("FillPattern").FormulaU = "0"
            background.CellsU("LineColor").FormulaU = "RGB(255,255,255)"
            background.CellsU("LineWeight").FormulaU = "0 in"
            background.CellsU("LinePattern").FormulaU = "1"
        else:
            background.CellsU("FillPattern").FormulaU = "1"
            background.CellsU("LinePattern").FormulaU = "0"
        background.CellsU("ShdwPattern").FormulaU = "0"
        background.SendToBack()
        page.Export(str(path))
    finally:
        try:
            try:
                if scope is not None:
                    app.EndUndoScope(scope, False)
            finally:
                document.DiagramServicesEnabled = services
        finally:
            # Visio documents null unused sizes for non-custom modes.  The
            # setter still accepts numeric placeholders for those ignored args.
            try:
                settings.SetRasterExportSize(*(0 if value is None else value for value in size))
            finally:
                settings.SetRasterExportResolution(*(0 if value is None else value for value in resolution))


def _move_node(page, document, plan, node_id, result):
    node = page.Shapes.ItemU("node_" + node_id)
    affected = {node_id, *(item["id"] for item in plan["nodes"] if item.get("parent") == node_id)}
    before_x, before_y = _shape_value(node, "PinX"), _shape_value(node, "PinY")
    before, glue_index = [], _read_glue_index(page)
    for index, edge in enumerate(plan["edges"], 1):
        for end in ("from", "to"):
            if edge[end] not in affected:
                continue
            side = "Begin" if end == "from" else "End"
            line = page.Shapes.ItemU(f"edge_{index}")
            target = page.Shapes.ItemU("node_" + edge[end])
            x_name, y_name = side + "X", side + "Y"
            before.append({"line": line, "target": target, "xName": x_name, "yName": y_name,
                           "glue": _endpoint_glue(glue_index, line, x_name, target),
                           "x": _shape_value(line, x_name), "y": _shape_value(line, y_name)})
    document.DiagramServicesEnabled = 2
    selection = page.CreateSelection(0)
    selection.Select(node, 2)
    selection.Move(.18, .12)
    actual_x, actual_y = _shape_value(node, "PinX") - before_x, _shape_value(node, "PinY") - before_y
    move = {"node": node_id, "before": [before_x, before_y],
            "actualNodeDeltaIn": [actual_x, actual_y], "endpoints": []}
    result["move"] = move
    _assert_near(actual_x, .18, "Node move X")
    _assert_near(actual_y, .12, "Node move Y")
    result["stage"] = "glue-after-move"
    glue_index = _read_glue_index(page)
    for original in before:
        line = original["line"]
        glue = _endpoint_glue(glue_index, line, original["xName"], original["target"])
        if glue != original["glue"]:
            raise ValueError(f"Moved endpoint changed connection point: {line.NameU}")
        x, y = _shape_value(line, original["xName"]), _shape_value(line, original["yName"])
        _assert_near(x - original["x"], actual_x, f"{line.NameU} moved endpoint X")
        _assert_near(y - original["y"], actual_y, f"{line.NameU} moved endpoint Y")
        row = 1 if original["xName"] == "BeginX" else int(line.RowCount(10)) - 1
        vertex = _page_vertex(line, row)
        _assert_near(vertex[0], x, f"{line.NameU} moved geometry X")
        _assert_near(vertex[1], y, f"{line.NameU} moved geometry Y")
        move["endpoints"].append({"edge": str(line.NameU), "endpoint": original["xName"], "glue": glue,
                                  "deltaIn": [x - original["x"], y - original["y"]],
                                  "geometryPoint": list(vertex), "currentVertex": row})
    move["checkedEndpoints"] = len(move["endpoints"])
    move["endpointStatus"] = "PASS" if before else "NOT_APPLICABLE"


def _text_composition(page, vertical_names=()):
    """Ask Visio to compose each text shape on the reopened, disposable copy."""
    sheet = page.PageSheet
    name = "GateMeasure" + uuid4().hex
    if not sheet.SectionExists(242, 0):
        sheet.AddSection(242)
    row = sheet.AddNamedRow(242, name, 0)
    measure = sheet.CellsU("User." + name)
    readings = {}

    def visit(shape, key):
        lane_group = key.startswith("lane_") and "/" not in key and shape.Shapes.Count > 0
        if not lane_group and _text(shape.Text).strip():
            ref = f"Sheet.{shape.ID}!"
            data = {"availableWidthIn": _shape_value(shape, "TxtWidth"),
                    "availableHeightIn": _shape_value(shape, "TxtHeight")}
            # Visio TEXTWIDTH/HEIGHT take the line length even in vertical
            # writing. Supply the physical height and map back to page axes.
            vertical = key in vertical_names
            extent = "TxtHeight" if vertical else "TxtWidth"
            for field, formula in (
                ("composedHeightIn", f"TEXTHEIGHT({ref}TheText,{ref}{extent})"),
                ("composedWidthIn", f"TEXTWIDTH({ref}TheText,{ref}{extent})"),
                ("unwrappedHeightIn", f"TEXTHEIGHT({ref}TheText,10000 in)"),
            ):
                measure.FormulaU = formula
                data[field] = float(measure.ResultIU)
            if vertical:
                data["textDirection"] = _shape_value(shape, "TextDirection")
                data["letterSpacePt"] = 72 * _shape_value(shape, "Char.Letterspace")
                data["lineSpacing"] = shape.CellsU("Para.SpLine").FormulaU
                data["composedWidthIn"], data["composedHeightIn"] = data["composedHeightIn"], data["composedWidthIn"]
                data["unwrappedWidthIn"] = data.pop("unwrappedHeightIn")
            if key.startswith("lane_") and "/" in key:
                # The native lane header is a child of a themed master. Resolve
                # its actual colors in the open document, including inheritance.
                data["fillPattern"] = int(_shape_value(shape, "FillPattern"))
                data["fillTransparency"] = _shape_value(shape, "FillForegndTrans")
                data["textTransparency"] = _shape_value(shape, "Char.ColorTrans")
                data["characterRows"] = int(shape.RowCount(3))
                for field, cell in (("fontRgb", "Char.Color"), ("fillRgb", "FillForegnd")):
                    rgb = []
                    for component in ("RED", "GREEN", "BLUE"):
                        measure.FormulaU = f"{component}({ref}{cell})"
                        rgb.append(round(float(measure.ResultIU)))
                    data[field] = "#" + "".join(f"{v:02X}" for v in rgb)
            readings[key] = data
        for child in shape.Shapes:
            visit(child, key + "/" + str(child.NameU))

    try:
        for shape in page.Shapes:
            visit(shape, str(shape.NameU))
    finally:
        sheet.DeleteRow(242, row)
    return readings


def _visio_build(app):
    import win32api  # Only the native Windows operation needs pywin32.
    executable = str(Path(app.Path) / "VISIO.EXE")
    languages = win32api.GetFileVersionInfo(executable, r"\VarFileInfo\Translation")
    for language, codepage in languages:
        query = f"\\StringFileInfo\\{language:04x}{codepage:04x}\\ProductVersion"
        version = win32api.GetFileVersionInfo(executable, query)
        if version:
            return str(version)
    fixed = win32api.GetFileVersionInfo(executable, "\\")
    high, low = fixed["ProductVersionMS"], fixed["ProductVersionLS"]
    return f"{high >> 16}.{high & 65535}.{low >> 16}.{low & 65535}"


def validate_vsdx(vsdx, *, planned=None, report=None, preview_path=None, roundtrip_path=None,
                  move_node=None, swimlanes=None, export_dpi=None, application=None,
                  skip_move=False, record_baseline_fonts=False, deadline=None,
                  owner_path=None, evidence_dir=None):
    """Return native evidence; operational failures return a ``FAIL`` receipt.

    Invalid inputs and existing output paths raise before any Visio work.  A
    borrowed ``application`` stays open, and only documents opened here close.
    The caller must supply a typed Visio object from the active COM apartment.
    ``SkipMove`` and baseline-font observation retain their old opt-in semantics.
    """
    if export_dpi is not None and (not math.isfinite(float(export_dpi)) or not 36 <= float(export_dpi) <= 1200):
        raise ValueError("ExportDpi must be a finite number between 36 and 1200")
    source = Path(vsdx).resolve(strict=True)
    plan_path = Path(planned) if planned else source.with_suffix(".planned.json")
    plan = _read_json(plan_path)
    lane_spec = _read_json(swimlanes) if swimlanes else None
    for path in (report, preview_path, roundtrip_path):
        if path and os.path.lexists(path):
            raise FileExistsError(f"Refusing to overwrite: {path}")
    source_hash = _hash(source)
    result = {"status": "FAIL", "source": str(source), "sourceSha256": source_hash, "scope": "Desktop Visio COM"}
    generation_path = source.with_suffix(".validation.json")
    if generation_path.is_file():
        generation = _read_json(generation_path)
        run_id = generation.get("identity", {}).get("runId")
        if run_id and _text(generation.get("hashes", {}).get("vsdx")).lower() == source_hash:
            result["runId"] = run_id
    family, aliases = _font_aliases(plan)
    result.update(expectedFont=family, fontAliases=aliases,
                  fontVerification="BASELINE_OBSERVATION" if record_baseline_fonts else "REQUIRED",
                  environment={"windows": platform.version() if os.name == "nt" else None,
                               "culture": locale.getlocale()[0] or "", "powershell": None,
                               "python": platform.python_version(), "platform": sys.platform})
    validator = _Validator(plan, lane_spec, aliases, record_baseline_fonts)
    ownership = {"status": "NOT_CREATED", "owned": application is None,
                 "workerPid": os.getpid()}
    journal = None
    if owner_path and application is None:
        import win32api
        import win32process
        from .desktop import _Progress, _atomic_json
        created = win32process.GetProcessTimes(win32api.GetCurrentProcess())["CreationTime"].isoformat()
        ownership.update(workerCreated=created, run=os.environ.get("VISIO_VALIDATION_RUN") or uuid4().hex)
        if deadline is not None:
            journal = _Progress(Path(owner_path).parent, ownership, deadline)

    def mark(phase, **fields):
        if journal:
            journal.record(phase, **fields)

    def own(app, event, value):
        if event == "created":
            mark("identity-start")
            _, pid = win32process.GetWindowThreadProcessId(int(app.WindowHandle32))
            handle = win32api.OpenProcess(0x1000, False, pid)
            try:
                created = win32process.GetProcessTimes(handle)["CreationTime"].isoformat()
            finally:
                handle.Close()
            ownership.update(status="OWNED", pid=pid, created=created,
                             documents=None, visible=None, origin="DispatchEx Visio.InvisibleApp")
        elif event == "documents-start" and ownership["status"] != "OWNED":
            raise RuntimeError("Visio ownership not registered; Quit withheld")
        elif event == "documents-return":
            ownership["documents"] = value
        elif event == "visible-return":
            ownership["visible"] = value
        elif event == "quit":
            ownership["status"] = "QUIT_REQUESTED"
        elif event == "cleanup-failed":
            ownership.update(status="CLEANUP_FAILED", error=value)
        if event in ("created", "documents-return", "visible-return", "quit", "cleanup-failed"):
            _atomic_json(Path(owner_path), ownership)
        mark(event, **({"error": value} if event.endswith(("unknown", "failed")) else {}))

    def progress(stage):
        result["stage"] = stage
        mark(stage)
        if deadline is not None:
            result["remainingSeconds"] = max(0., deadline - monotonic())
        if report:
            if journal:
                _atomic_json(Path(report), result)
            else:
                Path(report).write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        if deadline is not None and monotonic() >= deadline - 2.:
            raise TimeoutError('The parent generation deadline leaves no native work time')

    def inspect(page, phase):
        path = Path(evidence_dir) / (phase + '-native.svg') if evidence_dir else None
        return inspect_page(page, plan, evidence_path=path)

    temporary = tempfile.TemporaryDirectory(prefix="visio-roundtrip-") if not roundtrip_path else None
    saved = Path(roundtrip_path).resolve() if roundtrip_path else Path(temporary.name) / "roundtrip.vsdx"
    try:
        from .desktop import visio_session
        progress("native-start")
        session = visio_session(application, ownership=own) if owner_path and application is None else visio_session(application)
        with session as app:
            document = page = None
            try:
                app.AlertResponse = 7
                result["visioVersion"] = str(app.Version)
                result["visioBuild"] = _visio_build(app)
                progress("open")
                document = app.Documents.OpenEx(str(source), 2)
                mark("open-return")
                result["opened"] = validator.check_drawing(document)
                ink = plan["edges"]
                if "hierarchy" in plan and "tree_routing" in plan:
                    from ._flow_layout.tree_routes import strokes
                    ink = strokes(plan)
                check_jumps = bool(intersections(ink) or result["opened"].get("nativeArcRows"))
                if check_jumps:
                    result["opened"]["lineJumps"] = inspect(document.Pages.Item(1), "opened")
                progress("save")
                document.SaveAs(str(saved))
                progress("saved")
                result["afterSave"] = validator.check_drawing(document)
                mark("close-original-start")
                document.Close()
                mark("close-original-return")
                document = None
                if not saved.is_file():
                    raise ValueError("Missing saved VSDX")
                result["savedSha256"] = _hash(saved)
                if temporary is None:
                    result["saved"] = str(saved)
                progress("reopen")
                document = app.Documents.OpenEx(str(saved), 0)
                mark("reopen-return")
                page = document.Pages.Item(1)
                result["reopened"] = validator.check_drawing(document)
                if check_jumps or result["reopened"].get("nativeArcRows"):
                    result["reopened"]["lineJumps"] = inspect(page, "reopened")
                try:
                    vertical = {"node_" + n["id"] for n in plan["nodes"] if n.get("_verticalText")}
                    result["reopened"]["textComposition"] = _text_composition(page, vertical)
                except Exception as error:
                    result["reopened"]["textCompositionError"] = str(error)
                if preview_path:
                    progress("export")
                    preview = Path(preview_path).resolve()
                    _export_preview(page, preview, export_dpi, app, document, swimlanes=bool(lane_spec))
                    if export_dpi is not None:
                        result["previewDpi"] = float(export_dpi)
                        result["previewBounds"] = "FULL_PAGE"
                        if page.Shapes.Count != result["reopened"]["shapes"]:
                            raise ValueError("Export background was not rolled back")
                    if not preview.is_file():
                        raise ValueError("Missing Visio preview")
                    result["preview"], result["previewSha256"] = str(preview), _hash(preview)
                if (move_node or plan["edges"]) and not skip_move:
                    progress("move")
                    selected = move_node or str(plan["edges"][0]["from"])
                    _move_node(page, document, plan, selected, result)
                    mark("move-return")
                    progress("reopen-edited-copy")
                    move = result["move"]
                    with tempfile.TemporaryDirectory(prefix="visio-edit-") as edited_dir:
                        edited = Path(edited_dir) / "edited.vsdx"
                        mark("save-edit-start")
                        document.SaveAs(str(edited))
                        mark("save-edit-return")
                        page = None
                        mark("close-saved-start")
                        document.Close()
                        document = None
                        mark("close-saved-return")
                        mark("open-edit-start")
                        document = app.Documents.OpenEx(str(edited), 2)
                        mark("open-edit-return")
                        try:
                            page = document.Pages.Item(1)
                            moved = page.Shapes.ItemU("node_" + selected)
                            for axis, cell in enumerate(("PinX", "PinY")):
                                _assert_near(_shape_value(moved, cell), move["before"][axis] +
                                             move["actualNodeDeltaIn"][axis], "Persisted " + cell)
                            index = _read_glue_index(page)
                            for end in move["endpoints"]:
                                line = page.Shapes.ItemU(end["edge"])
                                edge = plan["edges"][int(end["edge"].split("_")[1]) - 1]
                                owner = edge["from" if end["endpoint"] == "BeginX" else "to"]
                                glue = _endpoint_glue(index, line, end["endpoint"], page.Shapes.ItemU("node_" + owner))
                                if glue != end["glue"]:
                                    raise ValueError("Moved endpoint changed after saving the edit")
                                for coordinate, cell in zip(end["geometryPoint"],
                                                            (end["endpoint"], end["endpoint"][:-1] + "Y")):
                                    _assert_near(_shape_value(line, cell), coordinate, "Persisted endpoint " + cell)
                            move["editSavedReopened"] = True
                            move["editedSha256"] = _hash(edited)
                        finally:
                            # Drop shape and page proxies before closing their document.
                            line = moved = index = page = None
                            mark("close-edit-start")
                            document.Close()
                            document = None
                            mark("close-edit-return")
                        if journal and evidence_dir:
                            with (Path(evidence_dir)/"edited.vsdx").open("xb") as archive:
                                archive.write(edited.read_bytes())
                if _hash(source) != source_hash:
                    raise ValueError("Source was modified by the acceptance run")
                progress("finished")
                if not record_baseline_fonts:
                    result["fontVerification"] = "PASS"
                result["status"] = "PASS"
            finally:
                try:
                    if document is not None:
                        page = None
                        mark("close-pending-start")
                        document.Saved = True
                        document.Close()
                        mark("close-pending-return")
                finally:
                    # Drop owner-held proxies before the owning COM apartment closes.
                    document = page = app = None
                    if journal:
                        import gc
                        mark("document-release-start")
                        gc.collect()
                        mark("document-release-return")
    except Exception as error:
        mark("error", error=str(error))
        result["status"] = "FAIL"
        result["error"] = str(error)
        result["errorLocation"] = "".join(traceback.format_exception(type(error), error, error.__traceback__))
        if getattr(error, "code", None):
            result["errorCode"] = error.code
        if isinstance(error, TimeoutError):
            result["status"] = "UNKNOWN"
            result["errorCode"] = "TIME_LIMIT"
    finally:
        if temporary is not None:
            temporary.cleanup()
    if owner_path:
        result["ownership"] = ownership
        if ownership["status"] == "CLEANUP_FAILED":
            result["status"] = "FAIL"
            result["errorCode"] = "NATIVE_CLEANUP_FAILED"
    from .delivery_gate import _attest_native
    _attest_native(result)
    if journal:
        mark("validation-return", result=result["status"])
        result["progressSha256"] = _hash(journal.path)
    if report and journal:
        _atomic_json(Path(report), result)
    elif report:
        Path(report).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def _dpi(value):
    try:
        result = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("DPI must be a number") from error
    if not math.isfinite(result) or not 36 <= result <= 1200:
        raise argparse.ArgumentTypeError("DPI must be between 36 and 1200")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--vsdx", "-Vsdx", required=True)
    parser.add_argument("--planned", "-Planned")
    parser.add_argument("--report", "-Report")
    parser.add_argument("--preview-path", "-PreviewPath")
    parser.add_argument("--roundtrip-path", "-RoundTripPath")
    parser.add_argument("--move-node", "-MoveNode")
    parser.add_argument("--skip-move", "-SkipMove", action="store_true")
    parser.add_argument("--export-dpi", "-ExportDpi", type=_dpi)
    parser.add_argument("--record-baseline-fonts", "-RecordBaselineFonts", action="store_true")
    parser.add_argument("--swimlanes", "-Swimlanes")
    parser.add_argument("--deadline", type=float, help=argparse.SUPPRESS)
    parser.add_argument("--owner-path", help=argparse.SUPPRESS)
    parser.add_argument("--evidence-dir", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        receipt = validate_vsdx(**vars(args))
    except Exception as error:
        receipt = {"status": "FAIL", "source": args.vsdx, "scope": "Desktop Visio COM",
                   "error": str(error), "errorLocation": type(error).__name__}
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0 if receipt["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
