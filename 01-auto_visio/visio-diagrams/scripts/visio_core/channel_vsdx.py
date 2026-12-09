"""Recover the writer's supported cached page geometry for read-only channel analysis."""
import hashlib
import io
import math
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from .package_check import NS, TOL, cells, text_value, to_page, value
from .line_jumps import logical_vertices


def _cell(data, key, default=0.):
    return value(data, key) if key in data else default


def _frame(data, height):
    if abs(_cell(data, "Angle")) > TOL or _cell(data, "FlipX") or _cell(data, "FlipY"):
        raise ValueError("rotated or flipped obstacle")
    w, h = value(data, "Width"), value(data, "Height")
    x, y = to_page(data, 0, h, 0.)
    return dict(x=x, y=height-y, w=w, h=h)


def _text_frame(data, height):
    angle = _cell(data, "Angle")
    if abs(math.sin(angle + _cell(data, "TxtAngle"))) > TOL:
        raise ValueError("rotated text bounds")
    x, y = to_page(data, value(data, "TxtPinX"), value(data, "TxtPinY"), angle)
    w, h = value(data, "TxtWidth"), value(data, "TxtHeight")
    if abs(_cell(data, "TxtLocPinX", w/2) - w/2) > TOL or abs(_cell(data, "TxtLocPinY", h/2)-h/2) > TOL:
        raise ValueError("off-center text pin")
    return dict(x=x-w/2, y=height-y-h/2, w=w, h=h)


def _lane_header(shape, height):
    """Bound the native nested heading through every possible inherited child rotation."""
    lane = cells(shape)
    _frame(lane, height)  # Parent local coordinates must be aligned with the page.
    headings = [s for s in shape.findall("v:Shapes/v:Shape", NS) if text_value(s).strip()]
    if len(headings) != 1:
        raise ValueError("expected one text-bearing lane header")
    data = cells(headings[0])
    x, y = to_page(lane, value(data, "PinX"), value(data, "PinY"), 0.)
    w, h = value(data, "Width"), value(data, "Height")
    px, py = value(data, "LocPinX"), value(data, "LocPinY")
    radius = math.hypot(max(abs(px), abs(w-px)), max(abs(py), abs(h-py)))
    return dict(x=x-radius, y=height-y-radius, w=2*radius, h=2*radius, kind="uncertain-envelope")


def _route(shape, data, height):
    if _cell(data, "FlipX") or _cell(data, "FlipY"):
        raise ValueError("flipped connector")
    sections = [s for s in shape.findall("v:Section[@N='Geometry']", NS) if s.get("Del") != "1"]
    if len(sections) != 1:
        raise ValueError("unsupported geometry sections")
    points = []
    rows = [row for row in sections[0].findall("v:Row", NS) if row.get("Del") != "1"]
    for index, row in enumerate(rows):
        local = cells(row)
        angle = _cell(data, "Angle")
        if "X" in local and "Y" in local:
            x, y = to_page(data, value(local, "X"), value(local, "Y"), angle)
        elif index in (0, len(rows)-1):
            # Visio may discard a zero inherited cell. Its global endpoint is explicit.
            end = "Begin" if index == 0 else "End"
            x, y = value(data, end+"X"), value(data, end+"Y")
            dx, dy = x-value(data, "PinX"), y-value(data, "PinY")
            expected = {"X": value(data, "LocPinX")+dx*math.cos(angle)+dy*math.sin(angle),
                        "Y": value(data, "LocPinY")-dx*math.sin(angle)+dy*math.cos(angle)}
            if any(abs(value(local, key)-v) > TOL for key,v in expected.items() if key in local):
                raise ValueError("inherited endpoint disagrees with explicit coordinate")
        else:
            raise ValueError("inherited interior geometry cell")
        points.append((row.get("T"), [round(x, 7), round(height-y, 7)],
                       value(local, "A") if row.get("T") == "ArcTo" else None))
    points = logical_vertices(points)
    if len(points) < 2:
        raise ValueError("missing straight route")
    for p, name in ((points[0], "Begin"), (points[-1], "End")):
        if math.dist(p, (value(data, name+"X"), height-value(data, name+"Y"))) > TOL:
            raise ValueError("cached geometry differs from endpoints")
    return points


def read_channel_scene(path, spec=None):
    """Read core/native-swimlane single-page output; report all unsupported shapes by name."""
    source = {"kind":"final-vsdx", "file":Path(path).name, "sha256":None, "limitations":[]}
    try:
        content = Path(path).read_bytes()
        source["sha256"] = hashlib.sha256(content).hexdigest()
        with ZipFile(io.BytesIO(content)) as package:
            pages = ET.fromstring(package.read("visio/pages/pages.xml")).findall("v:Page", NS)
            if len(pages) != 1:
                raise ValueError("requires a single foreground page")
            page = cells(pages[0].find("v:PageSheet", NS))
            height = value(page, "PageHeight")
            scene = dict(page={"height":height, "width":value(page,"PageWidth")}, nodes=[], edges=[],
                         groups=[], extraObstacles=[])
            masters = {m.get("ID"): m.get("NameU") for m in ET.fromstring(package.read("visio/masters/masters.xml"))}
            xml = ET.fromstring(package.read("visio/pages/page1.xml"))
        shapes = xml.findall("v:Shapes/v:Shape", NS)
        names = {s.get("ID"):s.get("NameU","") for s in shapes}
        glue = {(l.get("FromSheet"), l.get("FromCell")): names.get(l.get("ToSheet"),"").removeprefix("node_")
                for l in xml.findall("v:Connects/v:Connect",NS)}
        edges = (spec or {}).get("edges", [])
        edge_ids = {}
        for shape in shapes:
            name, sid = shape.get("NameU",""), shape.get("ID")
            data, master = cells(shape), masters.get(shape.get("Master"))
            try:
                if name.startswith("node_"):
                    frame = _frame(data, height)
                    kind = {"Decision":"diamond", "Start/End":"terminator", "On-page reference":"pin",
                            "Process":"box"}.get(master)
                    # Unmastered nodes include plain text/ellipses and containers.
                    if shape.find("v:Section[@N='User']/v:Row[@N='msvStructureType']", NS) is not None:
                        scene["extraObstacles"].append(dict(_text_frame(data,height), id="header:"+name))
                        continue
                    if not kind:
                        kind = "ellipse" if shape.find("v:Section[@N='Geometry']/v:Row[@T='Ellipse']", NS) is not None else "box"
                    scene["nodes"].append(dict(frame, id=name[5:], kind=kind))
                elif name.startswith("group_"):
                    scene["groups"].append(dict(id=name[6:], _textFrame=_text_frame(data, height)))
                elif name == "diagram_title":
                    scene["page"]["_title"] = _frame(data, height)
                elif name.startswith("edge_label_"):
                    scene["extraObstacles"].append(dict(_frame(data,height), id=name, owner=name.replace("edge_label_","edge_")))
                elif re.fullmatch(r"edge_[0-9]+", name) and master == "Dynamic connector":
                    start = glue.get((sid,"BeginX"))
                    end = glue.get((sid,"EndX"))
                    if not start or not end:
                        raise ValueError("unresolved endpoint glue")
                    ed = dict(id=name, **{"from":start, "to":end}, routePoints=_route(shape,data,height),
                              lineWidthIn=value(data,"LineWeight"))
                    order = int(name.removeprefix("edge_"))-1
                    if 0 <= order < len(edges) and (edges[order].get("from"),edges[order].get("to")) == (start,end):
                        ed["id"] = edges[order].get("id") or name
                    edge_ids[name] = ed["id"]
                    scene["edges"].append(ed)
                    if text_value(shape).strip():
                        ed["_inlineLabel"] = _text_frame(data,height)
                elif master == "Swimlane":
                    scene["extraObstacles"].append(dict(_lane_header(shape, height), id="header:"+name))
                    source["limitations"].append(f"{name}: conservative nested header envelope")
                elif master != "Swimlane List":
                    source["limitations"].append(f"{name}: unsupported shape")
            except (KeyError, TypeError, ValueError) as exc:
                source["limitations"].append(f"{name}: {exc}")
        # Label ownership comes from the actual connector slot, not the input's geometric claims.
        for box in scene["extraObstacles"]:
            if "owner" in box:
                box["owner"] = edge_ids.get(box["owner"], box["owner"])
        return scene, source
    except (OSError, BadZipFile, ET.ParseError, KeyError, TypeError, ValueError, AttributeError) as exc:
        source["limitations"].append(str(exc))
        return None, source
