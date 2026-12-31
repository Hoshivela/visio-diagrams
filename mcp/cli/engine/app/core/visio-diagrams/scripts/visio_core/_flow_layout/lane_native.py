"""Native swimlane adapter for the private F5 scene, in top-down page inches."""
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
import json
from math import pi
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from ..contracts import normalize
from ..delivery_gate import _matches_text
from ..delivery_review import _lane_geometry, review_files
from ..errors import GenerationError
from ..page_fit import content_bounds
from ..package_check import (NS, cells, checked_xml, check_frame, check_package,
                             check_run, close, expect, text_value, value)
from ..preview import SVG, check_preview, n
from ..scene import scene_checks
from .._layout_render.inspection import (_failed_check, _object_findings,
                                         _provenance_rows, _topology_constraints)
from .._layout_render.writer_adapter import check_render_styles, write_render_preview
from .connector_bounds import write_flow_vsdx


@lru_cache(maxsize=1)
def _assembly():
    # Bind the shipped helper or its source-checkout counterpart, never a CLI on PATH.
    scripts = Path(__file__).resolve().parents[2]
    path = scripts/"swimlane_shapes.py"
    if not path.is_file():
        path = scripts.parents[1]/"agent-trial/scripts/swimlane_shapes.py"
    spec = spec_from_file_location("_f52_swimlane_shapes",path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _frame(rect, height):
    return [rect["x"],height-rect["y"]-rect["h"],rect["x"]+rect["w"],height-rect["y"]]


def attach(plan, geometry, scene):
    lanes = plan["swimlane_plan"]
    rows = scene["swimlanes"] = deepcopy(geometry["swimlanes"])
    scene["cross_lane_channel_policy"] = lanes["cross_lane_channel_policy"]
    _match(lanes,rows)
    title = plan["intent"].get("page_title", "")
    if not _matches_text(title, scene["page"]["title"]):
        raise GenerationError("LANE_PLAN_MISMATCH","页面标题与泳道图请求不符","$.content.title")
    height = scene["page"]["height"]
    points = _assembly().HEADER_POINTS
    for row in rows:
        left,bottom,right,top = _frame(row,height)
        row.update(frameIn=[left,bottom,right,top],headingFrameIn=_frame(row["header"],height),
                   printableBoundsIn=[left-.003,height-top-.003,right+.003,height-bottom+.003],
                   headerFontSizePt=points)


def _match(lanes, rows):
    fields = ("id","title","members","fill","headerFill")
    expected = [[row[k] for k in fields] for row in lanes["lanes"]]
    actual = [[row[k] for k in fields] for row in rows]
    owners = {name:row["id"] for row in rows for name in row["members"]}
    if (not rows or actual!=expected or any(row["orientation"]!=lanes["orientation"] for row in rows)
            or owners!=lanes["ownership"] or len(owners)!=sum(len(r["members"]) for r in rows)):
        raise GenerationError("LANE_PLAN_MISMATCH","泳道顺序、方向、样式或成员与布局计划不符")


def measured_bounds(scene):
    if "swimlanes" not in scene:
        return None
    boxes = [content_bounds(scene),*(r["printableBoundsIn"] for r in scene["swimlanes"])]
    return [op(b[i] for b in boxes) for i,op in enumerate((min,min,max,max))]


def _spec(scene):
    spec = _lane_geometry(scene)
    spec.update(page=scene["page"],_headerPoints=scene["swimlanes"][0]["headerFontSizePt"])
    for row, style in zip(spec["lanes"],scene["swimlanes"]):
        row.update(fill=style["fill"],headerFill=style["headerFill"])
    return spec


def _membership(shape, *relations):
    terms = []
    for role, members in relations:
        if members:
            refs = ",".join(f"Sheet.{sid}!SheetRef()" for sid in members)
            terms.append(f"DEPENDSON({role},{refs})")
    actual = cells(shape).get("Relationships")
    expect(actual is not None and actual.get("F")=="SUM("+",".join(terms)+")",
           "Native lane membership differs from scene",shape.get("NameU"))


def _inspect_lane(row, shape, height, font, spec, index):
    key = row["id"]
    vertical = row["orientation"]=="vertical"
    check_frame(cells(shape),row,height,key)
    body, heading = shape.findall("v:Shapes/v:Shape",NS)
    check_frame(cells(body),dict(x=0.,y=0.,w=row["w"],h=row["h"]),row["h"],key+".body")
    expect(text_value(body)=="" and _matches_text(row["title"],text_value(heading)),
           "Native heading text differs",key)
    for part, color in ((body,row["fill"]),(heading,row["headerFill"])):
        data = cells(part)
        expect(data["FillForegnd"].get("V")==color and value(data,"FillPattern")==1 and
               value(data,"FillForegndTrans")==0,"Native lane fill differs",key)
    check_run(heading.find("v:Section[@N='Character']/v:Row",NS),row["headerFontSizePt"],font,key,True)
    hdr = row["header"]
    h = cells(heading)
    for field, expected in (("TxtWidth",hdr["w"]),("TxtHeight",hdr["h"]),
                            ("PinX",hdr["w"]/2),("PinY",row["h"]-hdr["h"]/2),
                            ("Width",hdr["w"] if vertical else hdr["h"]),
                            ("Height",hdr["h"] if vertical else hdr["w"])):
        close(value(h,field),expected,key+"."+field)
    close(value(h,"Angle"),0 if vertical else pi/2,key+".headingAngle")
    close(value(h,"Angle")+value(h,"TxtAngle"),0,key+".textAngle")
    expect(row["frameIn"]==_frame(row,height) and row["headingFrameIn"]==_frame(hdr,height),
           "Planned native lane coordinates differ",key)
    expected_frame = spec["lanes"][index]
    if vertical:
        wanted = (expected_frame["left"],spec["top"],expected_frame["right"],spec["bottom"])
        split = spec["headerBottom"]
    else:
        wanted = (spec["left"],expected_frame["top"],spec["right"],expected_frame["bottom"])
        split = spec["headerRight"]
    x,y,right,bottom = wanted
    boxes = [(row,(x,y,right,bottom)),(hdr,(x,y,right if vertical else split,split if vertical else bottom)),
             (row["content"],(x if vertical else split,split if vertical else y,right,bottom))]
    for rect, expected in boxes:
        actual = rect["x"],rect["y"],rect["x"]+rect["w"],rect["y"]+rect["h"]
        for a,b in zip(actual,expected):
            close(a,b,key+".bounds")
    return dict(id=key,shapeId=int(shape.get("ID")),headingId=int(heading.get("ID")),
                text=text_value(heading),members=row["members"])


def inspect_package(path, scene):
    """Check the *final* OPC and both directions of membership before projecting
    only the verified list/lanes and node Relationships for the core checker.
    All business bytes, including final labels, routes and glue, are checked.
    """
    xml = checked_xml(path)
    page_key = "visio/pages/page1.xml"
    page = xml[page_key]
    shapes = page.find("v:Shapes",NS)
    rows = scene["swimlanes"]
    ids = [shape.get("ID") for shape in page.iter("{"+NS["v"]+"}Shape")]
    expect(None not in ids and len(ids)==len(set(ids)),"Duplicate native shape IDs",path)
    title = scene["page"].get("_title")
    title_shapes = [s for s in shapes if s.get("NameU") == "diagram_title"]
    expect(len(title_shapes) == int(bool(title)) == int(bool(scene["page"]["title"])),
           "Missing or duplicate swimlane page title",path)
    if title:
        shape, = title_shapes
        expect(shape.get("Type") == "Shape" and "Relationships" not in cells(shape)
               and text_value(shape) == scene["page"]["title"],
               "Page title must be a separate text shape",path)
        expect(title["y"] >= 0 and title["y"]+title["h"] < min(r["y"] for r in rows),
               "Page title must clear every lane and header",path)
    table,*bands = list(shapes)[:len(rows)+1]
    names = [s.get("NameU") for s in [table,*bands]]
    expect(names==["native_swimlane_list",*("lane_"+r["id"] for r in rows)],
           "Swimlane order or z-order differs",path)
    specs = _spec(scene)
    vertical = specs["orientation"]=="vertical"
    master = "Swimlane (vertical)" if vertical else "Swimlane"
    masters = {m.get("ID"):m.get("NameU") for m in xml["visio/masters/masters.xml"].findall("v:Master",NS)}
    expect(masters.get(table.get("Master"))=="Swimlane List" and
           all(masters.get(s.get("Master"))==master for s in bands),"Missing XFUNC masters",path)
    direction = table.find("v:Section[@N='User']/v:Row[@N='msvSDListDirection']/v:Cell[@N='Value']",NS)
    expect(direction is not None and direction.get("V")==("0" if vertical else "2"),
           "Swimlane list orientation differs",path)
    first, last = rows[0],rows[-1]
    frame = cells(table)
    for field, expected in (("PinX",first["x"]),("PinY",scene["page"]["height"]-first["y"]),
                            ("Width",last["x"]+last["w"]-first["x"]),
                            ("Height",last["y"]+last["h"]-first["y"])):
        close(value(frame,field),expected,"native_swimlane_list."+field)
    nodes = {s.get("NameU")[5:]:s for s in shapes if s.get("NameU","").startswith("node_")}
    _membership(table,(2,[s.get("ID") for s in bands]),(1,[s.get("ID") for s in nodes.values()]))
    by_lane = {}
    seen = set()
    for i,(row,shape) in enumerate(zip(rows,bands)):
        reference = shape.find("v:Section[@N='User']/v:Row[@N='SwimlaneListGUID']/v:Cell[@N='Value']",NS)
        expect(reference is not None and table.get("UniqueID") and reference.get("V")==table.get("UniqueID"),
               "Lane GUID does not reference its native list",row["id"])
        by_lane[row["id"]] = _inspect_lane(row,shape,scene["page"]["height"],scene["fontFamily"],specs,i)
        _membership(shape,(5,[table.get("ID")]),(1,[nodes[k].get("ID") for k in row["members"]]))
        for key in row["members"]:
            node = nodes[key]
            _membership(node,(4,[shape.get("ID"),table.get("ID")]))
            node.remove(cells(node)["Relationships"])
            seen.add(key)
    expect(seen==set(nodes),"Missing lane members",path)
    _assembly()._validate(specs,xml["visio/pages/pages.xml"].find("v:Page/v:PageSheet",NS),nodes)
    for shape in [table,*bands]:
        shapes.remove(shape)
    business = BytesIO()
    with ZipFile(path) as original, ZipFile(business,"w") as projected:
        for name in original.namelist():
            projected.writestr(name,ET.tostring(page) if name==page_key else original.read(name))
    checked = check_package(business,scene)
    return dict(status="PASS",lanes=by_lane,listId=int(table.get("ID")),business=checked,
                styles=check_render_styles(business,scene),
                shapeCount=len(names)+checked["shapeCount"],gluedEndpoints=checked["gluedEndpoints"])


def _preview(folder, scene, digest, lanes):
    # Use the final XML's wrapped heading text, including balanced line breaks.
    file = folder/"preview.svg"
    result = write_render_preview(scene,file,digest)
    root = ET.parse(file).getroot()
    pos = next(i for i,c in enumerate(root) if c.tag==SVG+"g")
    for i,row in enumerate(scene["swimlanes"]):
        group = ET.Element(SVG+"g",{"data-lane":row["id"]})
        root.insert(pos+i,group)
        hdr = row["header"]
        for rect,color in ((row,row["fill"]),(hdr,row["headerFill"])):
            attrs = {name:n(rect[k]) for name,k in zip(("x","y","width","height"),"xywh")}
            ET.SubElement(group,SVG+"rect",dict(attrs,fill=color,stroke="#A5B3BB",**{"stroke-width":".006"}))
        size = row["headerFontSizePt"]/72
        title = ET.SubElement(group,SVG+"text",{"font-family":scene["fontFamily"],
            "text-anchor":"middle","dominant-baseline":"central","font-size":n(size),
            "font-weight":"700","fill":"#173B4D","{http://www.w3.org/XML/1998/namespace}space":"preserve"})
        lines = lanes[row["id"]]["text"].split("\n")
        for j,line in enumerate(lines):
            y = hdr["y"]+hdr["h"]/2+(j-(len(lines)-1)/2)*size*1.25
            ET.SubElement(title,SVG+"tspan",x=n(hdr["x"]+hdr["w"]/2),y=n(y)).text = line
    file.write_bytes(ET.tostring(root,encoding="utf-8",xml_declaration=True))
    result.update(sha256=sha256(file.read_bytes()).hexdigest(),check=check_preview(file,scene),lanes=len(lanes))
    return result


def write(folder, scene, digest):
    spec = _spec(scene)
    with (folder/"lanes.json").open("x",encoding="utf8") as stream:
        json.dump(spec,stream,ensure_ascii=False,indent=2,allow_nan=False)
    base = folder/"activities.vsdx"
    output = folder/"flow.vsdx"
    carrier = deepcopy(scene)
    carrier.pop("swimlanes")
    report = write_flow_vsdx(carrier,base)
    if report["status"]!="PASS":
        raise GenerationError("LANE_ACTIVITY_PACKAGE_FAILED","泳道业务图层未通过原始 Writer 校验",base,
                              package=report["package"],styles=report["styles"])
    _assembly().write_swimlanes(base,spec,output,font_family=scene["fontFamily"])
    package = inspect_package(output,scene)
    report["activities"] = {k:report[k] for k in ("path","sha256","package","styles")}
    report.update(path=str(output),sha256=sha256(output.read_bytes()).hexdigest(),package=package,styles=package["styles"])
    report["shape_map"]["lanes"] = package["lanes"]
    report["preview"] = _preview(folder,scene,digest,package["lanes"])
    return report


def quality(folder, plan, scene, source, writer, deadline):
    """G1–G5 on the final drawing, with an independent ordered lane source."""
    from .lane_routes import verify
    path, planned = folder/"flow.vsdx",folder/"planned.json"
    diagnostics = []
    lanes = plan["swimlane_plan"]
    planned_matches = json.loads(planned.read_bytes())==scene
    try:
        expect(planned_matches,"Stored scene differs from memory",planned)
        expect(sha256(path.read_bytes()).hexdigest()==writer["sha256"],"Final VSDX replaced",path)
        _match(lanes,scene["swimlanes"])
        structure = inspect_package(path,scene)
        expect(structure["lanes"]==writer["shape_map"]["lanes"],"Writer lane identity differs",path)
    except (GenerationError, OSError, ValueError, KeyError, TypeError, IndexError, ET.ParseError) as exc:
        structure = _failed_check("lane-package",exc,diagnostics)
    try:
        original,_,compatible = normalize(deepcopy(source))
        scenecheck = scene_checks(deepcopy(scene),original,compatible=compatible)
        scenecheck["laneRoutes"] = verify(scene)
    except (GenerationError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        scenecheck = _failed_check("lane-scene",exc,diagnostics)
    constraints = _topology_constraints(scene,diagnostics)
    gate = review_files(path,dict(source,lanes=lanes),planned,minimum_pt=8.,
                        desktop=deadline is not None,deadline=deadline,
                        evidence_dir=folder/"desktop" if deadline is not None else None)
    evidence = gate.get("nativeEvidence")
    native = dict(requested=deadline is not None,performed=bool(evidence),
                  status=evidence["status"] if evidence else ("NOT_RUN" if deadline is None else "UNKNOWN"),
                  gateStatus=next(c["status"] for c in gate["groups"]["G5"]["checks"] if c["id"]=="G5.2"))
    if evidence:
        native["evidence"] = evidence
    rows = _provenance_rows([],scene)
    rows.extend(dict(id=r["id"],originalId=r["id"],kind="lane",renderIds=[r["id"]],
                     shapeNames=["lane_"+r["id"]]) for r in lanes["lanes"])
    statuses = {item["status"] for item in (structure,scenecheck,constraints,gate)}
    status = "FAIL" if "FAIL" in statuses else "UNKNOWN" if "UNKNOWN" in statuses or diagnostics else "PASS"
    return dict(status=status,structure=structure,scenecheck=scenecheck,topologyConstraints=constraints,
                deliveryGate=gate,native=native,diagnostics=diagnostics,provenance=rows,
                objectFindings=_object_findings(rows,scene,gate,diagnostics,path),
                plannedMatchesScene=planned_matches,artifactsRetained=path.is_file())
