"""Native connector frames for the F series, before lane or tree assembly."""
from hashlib import sha256
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from ..geometry import EPS, STROKE_WIDTH
from ..package_check import NS, cells, check_package, checked_xml, expect, text_value, value
from .._layout_render.writer_adapter import (V, _publish, _set_cell, check_render_styles,
                                             write_render_vsdx)

_PAGE = "visio/pages/page1.xml"


def _number(x):
    return format(x, ".15g")


def _limits(points, bows, axis):
    """Include the outward extrema of the signed semicircles from bridge_rows."""
    values = [p[axis] for p in points]
    for i, bow in enumerate(bows):
        if bow is None:
            continue
        start, end = points[i-1], points[i]
        expect(i > 0 and abs(math.dist(start, end) / 2 - abs(bow)) < EPS,
               "Expected a semicircular F bridge", _PAGE)
        # Positive bow lies to the right of the chord in bottom-up coordinates.
        nx, ny = end[1] - start[1], start[0] - end[0]
        direction = (nx, ny)[axis] * bow
        if direction:
            values.append((start[axis]+end[axis])/2 + math.copysign(abs(bow), direction))
    return min(values), max(values)


def _empty_text(shape):
    """Initialize the master handle and its caches, retaining SETATREF editing."""
    data = cells(shape)
    section = ET.Element(V+"Section", N="Control")
    row = ET.SubElement(section, V+"Row", N="TextPosition")
    shape.insert(list(shape).index(shape.find("v:Section", NS)), section)
    for axis, suffix in (("X", ""), ("Y", ".Y")):
        loc = "LocPin"+axis
        cached = data[loc].get("V")
        address = "Controls.TextPosition"+suffix
        ET.SubElement(row, V+"Cell", N=axis, V=cached, F=loc)
        ET.SubElement(row, V+"Cell", N=axis+"Dyn", V=cached, F=address)
        _set_cell(shape, "TxtPin"+axis, cached, formula=f"SETATREF({address})")


def _frame(shape, tree):
    data = cells(shape)
    rows = [cells(r) for r in shape.findall("v:Section[@N='Geometry']/v:Row", NS)
            if r.get("Del") != "1"]
    bows = [value(r, "A") if "A" in r else None for r in rows]
    lx, ly = value(data, "LocPinX"), value(data, "LocPinY")
    points = [(value(r, "X")-lx, value(r, "Y")-ly) for r in rows]
    co, si = math.cos(value(data, "Angle")), math.sin(value(data, "Angle"))
    inline = bool(text_value(shape))
    # For a bent connector with a diagonal chord, rotating the bounding box
    # back to the page can add large empty corners to Fit to Drawing.
    # Compound tree paths depend on the original chord and live GUARD formulas.
    aligned = not tree and not inline and len(rows) > 2 and abs(co*si) > EPS
    if aligned:
        points = [(x*co-y*si, x*si+y*co) for x,y in points]
        _set_cell(shape, "Angle", 0, formula="0")
    for index, (axis, dim) in enumerate((("X", "Width"), ("Y", "Height"))):
        if index == 0 and not aligned:
            continue
        low, high = _limits(points, bows, index)
        low, high = min(low, 0.), max(high, 0.)
        # A collinear route has no perpendicular span. Use its actual pen width.
        size = max(high-low, STROKE_WIDTH)
        pin = (size - high - low)/2
        _set_cell(shape, dim, _number(size), formula=_number(size)+" in")
        _set_cell(shape, "LocPin"+axis, _number(pin), formula=dim+"*"+_number(pin/size))
        for i, (row, point) in enumerate(zip(rows, points)):
            cell = row[axis]
            cell.set("V", _number(point[index]+pin))
            if aligned and i in (0, len(rows)-1):
                end = "Begin" if i == 0 else "End"
                cell.set("F", f"{end}{axis}-Pin{axis}+LocPin{axis}")
    if inline:
        # The carrier writes inline label centers as literal local coordinates.
        data["TxtPinY"].set("V", _number(value(data, "TxtPinY")-ly+pin))
    else:
        _empty_text(shape)


def write_flow_vsdx(scene, output):
    """Use the verified P5 carrier, then validate the exact F file before publication."""
    output = Path(output)
    if os.path.lexists(output):
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent) as folder:
        carrier, final = Path(folder)/"carrier.vsdx", Path(folder)/"flow.vsdx"
        report = write_render_vsdx(scene, carrier)
        expect(report["status"] == "PASS", "Invalid flow carrier", carrier)
        page = checked_xml(carrier)[_PAGE]
        by_id = {int(s.get("ID")):s for s in page.findall("v:Shapes/v:Shape", NS)}
        for edge in report["shape_map"]["connections"].values():
            _frame(by_id[edge["shapeId"]], "tree_routing" in scene)
        with ZipFile(carrier) as source, ZipFile(final, "x", ZIP_DEFLATED) as target:
            for name in source.namelist():
                target.writestr(name, ET.tostring(page, encoding="utf-8", xml_declaration=True)
                                if name == _PAGE else source.read(name))
        report.update(path=str(output), sha256=sha256(final.read_bytes()).hexdigest(),
                      package=check_package(final, scene), styles=check_render_styles(final, scene))
        _publish(final, output)
    return report
