"""P5 native output adapter; the legacy Writer and checks remain unchanged.

Only private, isolated carrier nodes are flattened. Their identities and frames
stay fixed, and the final package restores the explicit Render Scene hierarchy.
"""
import copy
from hashlib import sha256
import math
import os
from pathlib import Path
import re
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from ..containers import hierarchy
from ..errors import GenerationError
from ..package_check import NS, cells, check_package, checked_xml, value
from ..preview import SVG, check_preview, n, write_preview
from ..vsdx_writer import build, write_vsdx

V = "{" + NS["v"] + "}"


def _require(condition, message, path):
    if not condition:
        raise GenerationError("P5_RENDER_STYLE_MISMATCH", message, path)


def _color(color, owner):
    _require(isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color) is not None,
             "An explicit RGB color is required", owner)
    return color.upper()


def _block_style(node):
    meta = node["_p5Block"]
    _require(node.get("kind") == "container" and not node.get("text"),
             "A Block border is an empty native container, with a separate title", node["id"])
    color = _color(meta.get("lineColor", "#000000"), node["id"])
    width, rounding = meta.get("lineWidthPt", .25), meta.get("roundingIn", 0)
    _require(all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in (width, rounding)),
             "Block line width and rounding must be finite nonnegative values", node["id"])
    fill = meta.get("fill")
    if fill is not None:
        fill = _color(fill, node["id"])
        _require(_color(node.get("fill") or "#FFFFFF", node["id"]) == fill,
                 "Render node fill must match the explicit Block fill", node["id"])
    return color, float(width), float(rounding), fill


def _background(node):
    if node.get("_p5Title"):
        return node["_p5Title"].get("background")
    return node.get("_p5Background")


def _set_cell(shape, name, value, *, formula=None, unit=None):
    cell = shape.find(f"v:Cell[@N='{name}']", NS)
    if cell is None:
        cell = ET.Element(V + "Cell", {"N": name})
        first_section = next((i for i, item in enumerate(shape) if item.tag != V + "Cell"), len(shape))
        shape.insert(first_section, cell)
    cell.attrib = {"N": name, "V": str(value)}
    if formula is not None:
        cell.set("F", formula)
    if unit is not None:
        cell.set("U", unit)


def _relationships(node, node_ids, parents, children):
    terms = []
    if node["id"] in parents:
        terms.append(f"DEPENDSON(4,Sheet.{node_ids[parents[node['id']]]}!SheetRef())")
    if children[node["id"]]:
        terms.append("DEPENDSON(1," + ",".join(f"Sheet.{node_ids[k]}!SheetRef()" for k in children[node["id"]]) + ")")
    return "SUM(" + ",".join(terms) + ")" if terms else None


def _palette_index(document, color):
    color = _color(color, "text background")
    palette = document.find("v:Colors", NS)
    if palette is None:
        palette = ET.SubElement(document, V + "Colors")
    for entry in palette:
        if entry.get("RGB", "").upper() == color:
            return int(entry.get("IX"))
    index = max([int(entry.get("IX")) for entry in palette] + [1]) + 1
    ET.SubElement(palette, V + "ColorEntry", {"IX": str(index), "RGB": color})
    return index


def _backing(shape, document, color):
    # TextBkgnd's opaque-color index is one greater than the document color IX.
    _set_cell(shape, "TextBkgnd", _palette_index(document, color) + 1)
    _set_cell(shape, "TextBkgndTrans", 0)


def _restore_connector_geometry(page, masters_xml, scene, stencil):
    """Reuse the old Writer with real obstacle kinds, without its prepare step.

Carrier text rectangles would incorrectly block bridges inside ancestor Blocks.
Only connector Geometry is copied; package resources, IDs and glue stay intact.
    """
    rendered_page, rendered_masters, *_ = build(copy.deepcopy(scene), stencil,
                                               style_profile="B1_NATIVE_STABLE_V2")
    actual = ET.fromstring(rendered_page)
    _require(ET.tostring(ET.fromstring(masters_xml)) == ET.tostring(ET.fromstring(rendered_masters)),
             "Carrier and real scene selected different native masters", "Masters")
    carrier_shapes = {s.get("NameU"): s for s in page.findall("v:Shapes/v:Shape", NS)}
    real_shapes = {s.get("NameU"): s for s in actual.findall("v:Shapes/v:Shape", NS)}
    _require(set(carrier_shapes) == set(real_shapes), "Carrier and real scene Shape sets differ", "Shapes")
    for name, shape in carrier_shapes.items():
        other = real_shapes[name]
        _require((shape.get("ID"), shape.get("Master")) == (other.get("ID"), other.get("Master")),
                 "Carrier and real scene Shape ID or master differs", name)
    _require(ET.tostring(page.find("v:Connects", NS)) == ET.tostring(actual.find("v:Connects", NS)),
             "Carrier and real scene native glue differs", "Connects")
    for index, edge in enumerate(scene["edges"], 1):
        name = f"edge_{index}"
        target, source = carrier_shapes[name], real_shapes[name]
        old_geometry = target.findall("v:Section[@N='Geometry']", NS)
        new_geometry = source.findall("v:Section[@N='Geometry']", NS)
        _require(len(old_geometry) == len(new_geometry) == 1, "Unexpected native connector Geometry sections", edge["id"])
        stripped = []
        for shape in (target, source):
            copy_shape = copy.deepcopy(shape)
            for section in copy_shape.findall("v:Section[@N='Geometry']", NS):
                copy_shape.remove(section)
            stripped.append(ET.tostring(copy_shape))
        _require(stripped[0] == stripped[1], "Connector cells, endpoint formulas or metadata differ", edge["id"])
        position = list(target).index(old_geometry[0])
        target.remove(old_geometry[0])
        target.insert(position, copy.deepcopy(new_geometry[0]))


def _patch_package(carrier, output, scene, stencil):
    with ZipFile(carrier) as z:
        payload = {name: z.read(name) for name in z.namelist()}
    page = ET.fromstring(payload["visio/pages/page1.xml"])
    document = ET.fromstring(payload["visio/document.xml"])
    _restore_connector_geometry(page, payload["visio/masters/masters.xml"], scene, stencil)
    shapes = page.find("v:Shapes", NS)
    by_name = {s.get("NameU"): s for s in shapes}
    _, parents, children, ancestors = hierarchy(scene)
    ids = {node["id"]: by_name["node_" + node["id"]].get("ID") for node in scene["nodes"]}
    for node in scene["nodes"]:
        shape = by_name["node_" + node["id"]]
        formula = _relationships(node, ids, parents, children)
        if formula:
            _set_cell(shape, "Relationships", 0, formula=formula)
        if node.get("_p5Block"):
            color, width, rounding, fill = _block_style(node)
            shape.attrib.pop("Master", None)
            _set_cell(shape, "LinePattern", 1)
            _set_cell(shape, "LineColor", color)
            _set_cell(shape, "LineWeight", format(width / 72, ".16g"), unit="PT")
            _set_cell(shape, "Rounding", format(rounding, ".16g"), unit="IN")
            _set_cell(shape, "FillPattern", 0 if fill is None else 1)
            # Keep the cached color consistent with the final scene even when
            # FillPattern=0 makes that color non-visible.
            _set_cell(shape, "FillForegnd", node.get("fill") or "#FFFFFF")
            _set_cell(shape, "FillForegndTrans", 0)
            _set_cell(shape, "ShapePlaceStyle", 15)
            user = shape.find("v:Section[@N='User']", NS)
            if user is None:
                user = ET.SubElement(shape, V + "Section", {"N": "User"})
            row = ET.SubElement(user, V + "Row", {"N": "msvStructureType"})
            ET.SubElement(row, V + "Cell", {"N": "Value", "V": "Container", "U": "STR"})
        backing = _background(node)
        if backing is not None:
            _backing(shape, document, backing)
    for index, edge in enumerate(scene["edges"], 1):
        if edge.get("text") and edge.get("_p5Background") is not None:
            key = f"edge_label_{index}" if edge.get("label") else f"edge_{index}"
            _backing(by_name[key], document, edge["_p5Background"])
    # Container backdrops are drawn first, parent before child, while stable
    # Shape IDs and every connector's endpoint references remain unchanged.
    border_nodes = sorted((node for node in scene["nodes"] if node.get("_p5Block")),
                          key=lambda node: len(ancestors[node["id"]]))
    borders = [by_name["node_" + node["id"]] for node in border_nodes]
    others = [shape for shape in shapes if shape not in borders]
    shapes[:] = borders + others
    ET.register_namespace("", NS["v"])
    ET.register_namespace("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships")
    payload["visio/pages/page1.xml"] = ET.tostring(page, encoding="utf-8", xml_declaration=True)
    payload["visio/document.xml"] = ET.tostring(document, encoding="utf-8", xml_declaration=True)
    with ZipFile(output, "x", ZIP_DEFLATED) as z:
        for name, data in payload.items():
            z.writestr(name, data)


def _check_backing(shape, expected, palette, owner):
    if expected is None:
        return
    data = cells(shape)
    entry = data.get("TextBkgnd")
    _require(entry is not None and entry.get("F") is None and entry.get("V", "").isdecimal(),
             "Expected a real opaque text background palette entry", owner)
    index = int(entry.get("V")) - 1
    _require(palette.get(index, "").upper() == _color(expected, owner), "Text backing differs from the recorded background", owner)
    _require(data.get("TextBkgndTrans") is not None and value(data, "TextBkgndTrans") == 0,
             "Text background transparency differs", owner)


def check_render_styles(path, scene):
    """Check final bytes for P5 additions not covered by the legacy checker."""
    xml = checked_xml(path)
    ordered = xml["visio/pages/page1.xml"].findall("v:Shapes/v:Shape", NS)
    shapes = {s.get("NameU"): s for s in ordered}
    palette = {0: "#000000", 1: "#FFFFFF"}
    palette.update({int(x.get("IX")): x.get("RGB") for x in xml["visio/document.xml"].findall("v:Colors/v:ColorEntry", NS)})
    positions = {s.get("NameU"): i for i, s in enumerate(ordered)}
    _, parents, children, _ = hierarchy(scene)
    node_ids = {node["id"]: shapes["node_" + node["id"]].get("ID") for node in scene["nodes"]}
    blocks, titles, backings = [], [], []
    for node in scene["nodes"]:
        key = "node_" + node["id"]
        shape = shapes[key]
        data = cells(shape)
        formula = _relationships(node, node_ids, parents, children)
        _require((data["Relationships"].get("F") if "Relationships" in data else None) == formula,
                 "Final native membership differs from the Render Scene", key)
        if node.get("_p5Block"):
            color, width, rounding, fill = _block_style(node)
            _require(data["LineColor"].get("V", "").upper() == color and data["LineColor"].get("F") is None,
                     "Block border color differs", key)
            for cell, expected in (("LineWeight", width / 72), ("Rounding", rounding), ("LinePattern", 1),
                                   ("FillPattern", 0 if fill is None else 1), ("FillForegndTrans", 0)):
                _require(data.get(cell) is not None and data[cell].get("F") is None
                         and abs(value(data, cell) - expected) <= 2e-9, "Block " + cell + " differs", key)
            _require(shape.get("Master") is None, "Block must preserve its native explicit rectangle", key)
            marker = shape.find("v:Section[@N='User']/v:Row[@N='msvStructureType']/v:Cell[@N='Value']", NS)
            _require(marker is not None and marker.get("V") == "Container", "Native container marker missing", key)
            for child in children[node["id"]]:
                _require(positions[key] < positions["node_" + child], "Container must be behind every direct member", key)
            blocks.append(node["_p5Block"].get("id", node["id"]))
        backing = _background(node)
        _check_backing(shape, backing, palette, key)
        if backing is not None:
            backings.append(key)
        if node.get("_p5Title"):
            _require(node["kind"] == "text" and data["LinePattern"].get("V") == "0" and data["FillPattern"].get("V") == "0",
                     "Title must remain an independent editable text Shape", key)
            titles.append(node["_p5Title"]["blockId"])
    for index, edge in enumerate(scene["edges"], 1):
        if edge.get("text") and edge.get("_p5Background") is not None:
            key = f"edge_label_{index}" if edge.get("label") else f"edge_{index}"
            _check_backing(shapes[key], edge["_p5Background"], palette, key)
            backings.append(key)
    return {"status": "PASS", "blocks": blocks, "titles": titles, "textBackgrounds": backings,
            "scope": "Final Block style, z-order, native membership and real text backgrounds"}


def _shape_map(path, scene):
    page = checked_xml(path)["visio/pages/page1.xml"]
    shapes = {s.get("NameU"): int(s.get("ID")) for s in page.findall("v:Shapes/v:Shape", NS)}
    return {"nodes": {n["id"]: {"name": "node_" + n["id"], "shapeId": shapes["node_" + n["id"]]} for n in scene["nodes"]},
            "connections": {e["id"]: {"name": f"edge_{i}", "shapeId": shapes[f"edge_{i}"],
                "labelShapeId": shapes.get(f"edge_label_{i}")} for i, e in enumerate(scene["edges"], 1)}}


def _check_result(function, *args):
    try:
        return function(*args)
    except (GenerationError, ValueError, KeyError, TypeError, ET.ParseError) as exc:
        return {"status": "FAIL", "error": str(exc), "diagnostic": getattr(exc, "diagnostic", None)}


def _publish(temporary, output):
    # Windows rename fails if the destination already exists. Both paths are
    # in the same directory, so the complete file becomes visible atomically.
    # POSIX rename replaces destinations; an exclusive link is required there.
    if os.name == "nt":
        os.rename(temporary, output)
    else:
        os.link(temporary, output)
        temporary.unlink()


def write_render_vsdx(scene, out, stencil=None):
    out = Path(out)
    if os.path.lexists(out):
        raise FileExistsError("Refusing to overwrite: " + str(out))
    out.parent.mkdir(parents=True, exist_ok=True)
    token = uuid4().hex
    base, adapted = (out.parent / (".p5-" + token + suffix) for suffix in (".carrier.vsdx", ".adapted.vsdx"))
    carrier = copy.deepcopy(scene)
    for node in carrier["nodes"]:
        node.pop("parent", None)
        if node.get("_p5Block"):
            _block_style(node)
            node["kind"] = "text"
            node.pop("master", None)
    masters = write_vsdx(carrier, base, stencil, style_profile="B1_NATIVE_STABLE_V2")
    try:
        _patch_package(base, adapted, scene, stencil)
        package = _check_result(check_package, adapted, scene)
        styles = _check_result(check_render_styles, adapted, scene)
        mapping = _shape_map(adapted, scene)
        _publish(adapted, out)
    except Exception:
        # The carrier is this run's own diagnostic artifact, not a user file.
        # Leave it on failure rather than claiming no file was ever generated.
        raise
    else:
        base.unlink()
    return {"status": "PASS" if package["status"] == styles["status"] == "PASS" else "FAILED",
            "generation": "GENERATED", "path": str(out), "sha256": sha256(out.read_bytes()).hexdigest(),
            "package": package, "styles": styles, "shape_map": mapping, "masters": masters}


def write_render_preview(scene, out, scene_hash):
    out = Path(out)
    if os.path.lexists(out):
        raise FileExistsError("Refusing to overwrite: " + str(out))
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.parent / (".p5-" + uuid4().hex + ".svg")
    write_preview(copy.deepcopy(scene), temporary, scene_hash)
    root = ET.parse(temporary).getroot()
    groups = {g.get("data-node"): g for g in root.findall(SVG + "g[@data-node]")}
    _, _, _, ancestors = hierarchy(scene)
    borders = []
    for node in scene["nodes"]:
        group = groups[node["id"]]
        if node.get("_p5Block"):
            color, width, rounding, fill = _block_style(node)
            border = group.find(SVG + "rect")
            _require(border is not None, "Preview Block rectangle missing", node["id"])
            border.set("fill", "none" if fill is None else fill)
            border.set("stroke", color)
            border.set("stroke-width", n(width / 72))
            border.set("rx", n(rounding))
            borders.append((len(ancestors[node["id"]]), group))
        backing = _background(node)
        if backing is not None and node.get("text"):
            frame = node.get("_titleFrame") or node["_textFrame"]
            background = ET.Element(SVG + "rect", {"x": n(frame["x"]), "y": n(frame["y"]), "width": n(frame["w"]),
                "height": n(frame["h"]), "fill": _color(backing, node["id"]), "data-text-background": "true"})
            group.insert(0, background)
    for _, group in borders:
        root.remove(group)
    insertion = next((i for i, child in enumerate(root) if child.tag == SVG + "g"), len(root))
    for offset, (_, group) in enumerate(sorted(borders, key=lambda item: item[0])):
        root.insert(insertion + offset, group)
    edge_groups = {g.get("data-edge"): g for g in root.findall(SVG + "g[@data-edge]")}
    for edge in scene["edges"]:
        if not edge.get("text") or edge.get("_p5Background") is None:
            continue
        frame = edge.get("label") or edge.get("_inlineLabel")
        if frame is None:
            continue
        background = ET.Element(SVG + "rect", {"x": n(frame["x"]), "y": n(frame["y"]), "width": n(frame["w"]),
            "height": n(frame["h"]), "fill": _color(edge["_p5Background"], edge["id"]), "data-text-background": "true"})
        edge_groups[edge["id"]].insert(1, background)
    ET.register_namespace("", SVG[1:-1])
    temporary.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
    check = check_preview(temporary, scene)
    # Verify adapted block attributes against the same explicit metadata.
    for node in scene["nodes"]:
        if node.get("_p5Block"):
            color, width, rounding, fill = _block_style(node)
            border = groups[node["id"]].find(SVG + "rect")
            _require((border.get("stroke"), border.get("stroke-width"), border.get("fill"), border.get("rx")) ==
                     (color, n(width / 72), "none" if fill is None else fill, n(rounding)), "SVG Block style differs", node["id"])
    _publish(temporary, out)
    return {"status": "PASS", "path": str(out), "sha256": sha256(out.read_bytes()).hexdigest(),
            "check": check, "scope": "Geometry SVG preview; not a native Visio rendering"}
