"""SVG geometry preview from the resolved scene in page coordinates."""
from html import escape
from pathlib import Path
from xml.etree import ElementTree as ET

from .contracts import DEFAULT_LINE_COLOR
from .errors import GenerationError
from .execution import poll
from .geometry import STROKE_WIDTH, SVG_ARROW_HEIGHT, SVG_ARROW_LENGTH


SVG = "{http://www.w3.org/2000/svg}"
ARROW_PATH = "M 0 0 L 12 5 L 0 10 Z"
EDGE_DASH = ".075 .04"


def n(value):
    return f"{value:.8f}".rstrip("0").rstrip(".") or "0"


def text_svg(item, frame, font, default_points):
    text = item.get("text", "")
    if not text:
        return ""
    lines = text.split("\n")
    height = item["_lineHeight"]
    size = item.get("fontSize", default_points) / 72
    weight = 700 if item.get("bold") else 400
    cx = frame["x"] + frame["w"] / 2
    first_y = frame["y"] + (frame["h"] - height * (len(lines) - 1)) / 2
    if item.get("_verticalText"):
        return (f'<text x="{n(cx)}" y="{n(first_y)}" text-anchor="middle" dominant-baseline="central" '
                f'writing-mode="vertical-rl" text-orientation="mixed" xml:space="preserve" '
                f'font-family="{escape(font, quote=True)}" font-weight="{weight}" '
                f'font-size="{n(size)}">{escape(text)}</text>')
    rows = "".join(f'<tspan x="{n(cx)}" y="{n(first_y + i * height)}">{escape(line)}</tspan>'
                   for i, line in enumerate(lines))
    return (f'<text text-anchor="middle" dominant-baseline="central" xml:space="preserve" '
            f'font-family="{escape(font, quote=True)}" font-weight="{weight}" font-size="{n(size)}">{rows}</text>')


def node_svg(node):
    x, y, w, h = (node[key] for key in ("x", "y", "w", "h"))
    style = f'fill="{node.get("fill") or "#FFFFFF"}" stroke="#404040" stroke-width="{n(STROKE_WIDTH)}"'
    if node.get("dashed"):
        style += ' stroke-dasharray=".07 .045"'
    kind = node["kind"]
    if kind == "text":
        return ""
    if kind in ("ellipse", "pin"):
        return f'<ellipse cx="{n(x+w/2)}" cy="{n(y+h/2)}" rx="{n(w/2)}" ry="{n(h/2)}" {style}/>'
    if kind == "diamond":
        points = ((x+w/2, y), (x+w, y+h/2), (x+w/2, y+h), (x, y+h/2))
        return f'<polygon points="{polyline(points)}" {style}/>'
    rounding = min(w, h) / 2 if kind == "terminator" else 0
    return f'<rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" rx="{n(rounding)}" {style}/>'


def polyline(points):
    return " ".join(f"{n(x)},{n(y)}" for x, y in points)


def marker_id(color):
    return "arrow" if color == DEFAULT_LINE_COLOR else f"arrow-{color[1:].lower()}"


def write_preview(scene, path, scene_hash):
    page, font = scene["page"], scene["fontFamily"]
    width, height = n(page["width"]), n(page["height"])
    colors = {DEFAULT_LINE_COLOR, *(edge.get("lineColor", DEFAULT_LINE_COLOR) for edge in scene["edges"])}
    elements = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}in" height="{height}in" viewBox="0 0 {width} {height}">',
        f'<title>{escape(page.get("title") or "Diagram")}</title>',
        f'<desc>Geometry preview. Scene SHA-256 {scene_hash}</desc>',
        "<defs>",
        *(f'<marker id="{escape(marker_id(color), quote=True)}" markerUnits="userSpaceOnUse" viewBox="0 0 12 10" '
          f'markerWidth="{n(SVG_ARROW_LENGTH)}" markerHeight="{n(SVG_ARROW_HEIGHT)}" refX="12" refY="5" orient="auto">'
          f'<path d="{ARROW_PATH}" fill="{escape(color, quote=True)}"/></marker>' for color in sorted(colors)),
        "</defs>",
        f'<rect width="{width}" height="{height}" fill="white"/>',
    ]
    for group in scene.get("groups", []):
        elements.append(f'<g data-group="{escape(group["id"], quote=True)}"><rect '
                        f'x="{n(group["x"])}" y="{n(group["y"])}" width="{n(group["w"])}" height="{n(group["h"])}" '
                        f'fill="{group.get("fill", "#F3F6F8")}" stroke="#93A3B3" stroke-width="{n(.7/72)}"/>'
                        f'{text_svg(group, group["_textFrame"], font, 11)}</g>')
    for node in scene["nodes"]:
        detail = ""
        if node.get("detail"):
            item = {"text": node["detail"], "fontSize": node.get("detailFontSize", 10),
                    "_lineHeight": node["_detailLineHeight"]}
            detail = '<g fill="#303C48">' + text_svg(item, node["_detailFrame"], font, 10) + '</g>'
        elements.append(f'<g data-node="{escape(node["id"], quote=True)}">{node_svg(node)}'
                        f'{text_svg(node, node.get("_titleFrame") or node.get("_textFrame"), font, 11)}{detail}</g>')
    if page.get("_title"):
        elements.append(text_svg(page["_title"], page["_title"], font, 16))
    for edge in scene["edges"]:
        color = edge.get("lineColor", DEFAULT_LINE_COLOR)
        dashed = f' stroke-dasharray="{EDGE_DASH}"' if edge.get("dashed") else ""
        elements.append(f'<g data-edge="{escape(edge["id"], quote=True)}"><polyline fill="none" '
                        f'stroke="{escape(color, quote=True)}" stroke-width="{n(STROKE_WIDTH)}" '
                        f'points="{polyline(edge["routePoints"])}" '
                        f'marker-end="url(#{escape(marker_id(color), quote=True)})"{dashed}/>'
                        f'{text_svg(edge, edge.get("label") or edge.get("_inlineLabel"), font, 10)}</g>')
    Path(path).write_text("\n".join([*elements, "</svg>", ""]), encoding="utf-8")


def check_preview(path, scene):
    """Verify the generated SVG connector, dash and arrow properties before publishing."""
    root = ET.parse(path).getroot()
    definitions = root.findall(f"{SVG}defs/{SVG}marker")
    markers = {marker.get("id"): marker for marker in definitions}
    if root.tag != f"{SVG}svg" or len(definitions) != len(markers):
        raise GenerationError("SVG_STRUCTURE_MISMATCH", "Missing SVG root or repeated arrow ID", path)
    groups = root.findall(f"{SVG}g[@data-edge]")
    polylines = {g.get("data-edge"): g.find(f"{SVG}polyline") for g in groups}
    if len(groups) != len(polylines) or polylines.keys() != {edge["id"] for edge in scene["edges"]}:
        raise GenerationError("SVG_STRUCTURE_MISMATCH", "SVG connector set differs from scene", path)
    for edge in scene["edges"]:
        poll()
        edge_id, color = edge["id"], edge.get("lineColor", DEFAULT_LINE_COLOR)
        identity = marker_id(color)
        line = polylines[edge_id]
        dash = EDGE_DASH if edge.get("dashed") else None
        if (line is None or line.get("points") != polyline(edge["routePoints"])
                or line.get("stroke") != color or line.get("stroke-width") != n(STROKE_WIDTH)
                or line.get("stroke-dasharray") != dash or line.get("marker-end") != f"url(#{identity})"):
            raise GenerationError("SVG_STRUCTURE_MISMATCH", "SVG connector geometry or style differs from scene",
                                  f"edge {edge_id}")
        marker = markers.get(identity)
        arrow = marker.find(f"{SVG}path") if marker is not None else None
        if (arrow is None or arrow.get("fill") != color or arrow.get("d") != ARROW_PATH
                or marker.get("markerWidth") != n(SVG_ARROW_LENGTH) or marker.get("markerHeight") != n(SVG_ARROW_HEIGHT)
                or marker.get("markerUnits") != "userSpaceOnUse" or marker.get("orient") != "auto"
                or marker.get("refX") != "12" or marker.get("refY") != "5" or marker.get("viewBox") != "0 0 12 10"):
            raise GenerationError("SVG_STRUCTURE_MISMATCH", "SVG arrow differs from the connector style",
                                  f"edge {edge_id}")
    return {"status": "PASS", "edges": len(polylines), "scope": "Connector geometry, line color, dash and end arrow"}
