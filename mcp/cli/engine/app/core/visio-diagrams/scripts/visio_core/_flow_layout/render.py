"""Adapt F4 identities to native page inches. Preserve a separate authored gate view."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

from ..contracts import normalize
from ..errors import GenerationError
from ..page_fit import PagePolicy, apply_page
from .._layout_render.pipeline import _label_backgrounds
from .._layout_render.writer_adapter import write_render_preview
from .connector_bounds import write_flow_vsdx
from .._layout_render.inspection import inspect_render
from ..package_check import NS, checked_xml
from . import lane_native

DEFAULT_STYLES = {"BACKTRACK": {"lineColor": "#A13724"},
                  "CROSS_SEQUENCE": {"lineColor": "#345693"},
                  "CYCLE_CLOSING": {"lineColor": "#006B58"}}


def adapt(plan, geometry):
    intent = plan["intent"]
    page = deepcopy(geometry["page"])
    scene = dict(page=page, fontFamily=geometry["fontFamily"], nodes=deepcopy(geometry["nodes"]),
                 edges=[], groups=[], _labelOwnership={})
    authored = deepcopy(page)
    if "swimlane_plan" in plan:
        # Keep measured frame and soft wraps in the scene only. The gate reads the request.
        authored.pop("_title", None)
        authored.pop("sourceTitle", None)
        authored["title"] = intent.get("page_title", "")
    source = dict(schema="visio.diagram/1.0", page=authored, layout=dict(mode="positioned"),
                  nodes=[], edges=[])
    raw_nodes = {n["node_id"]:n for n in plan["nodes"]}
    for node in scene["nodes"]:
        item = {k:node[k] for k in ("id","kind","fontSize","fill","master","bold","dashed","pinId") if k in node}
        item.update(text=raw_nodes[node["id"]]["attributes"].get("text",""),
                    position=dict(x=node["x"],y=node["y"]), size=dict(width=node["w"],height=node["h"]))
        source["nodes"].append(item)
    for row in plan["edge_intents"]:
        attrs = row.get("attributes", {})
        name = row["connection_id"]
        style = dict(fontSize=intent.get("label_font_size",10))
        for role in reversed(row["roles"]):
            style.update(DEFAULT_STYLES.get(role, {}))
            style.update(intent.get("role_styles", {}).get(role, {}))
        style.update(attrs)
        style.update(intent.get("edge_styles", {}).get(name, {}))
        edge = {k:deepcopy(style[k]) for k in ("fromPort","toPort","dashed","lineColor","fontSize","label") if k in style}
        edge.update(id=name, text=attrs.get("text",""))
        edge["from"], edge["to"] = row["source"], row["target"]
        if edge["fontSize"] < 8:
            raise GenerationError("LABEL_FONT_BELOW_MINIMUM","Label requires at least 8 pt",name)
        if "label" in attrs:
            edge["label"] = deepcopy(attrs["label"])
        if "label_anchor" in attrs:
            edge["label"] = deepcopy(attrs["label_anchor"])
        if "lineColor" in edge:
            edge["lineColor"] = edge["lineColor"].upper()
        source["edges"].append(deepcopy(edge))
        if (style.get("perimeter") is True and "BACKTRACK" in row["roles"]
                and edge.get("fromPort") in ("right", "bottom") and edge["fromPort"] == edge.get("toPort")):
            edge["_perimeter"] = True
        scene["edges"].append(dict(edge, flowRoles=row["roles"], relationIds=row["relation_ids"]))
    normalize(deepcopy(source))
    if "swimlane_plan" in plan:
        lane_native.attach(plan,geometry,scene)
    if "hierarchy_plan" in plan:
        scene["hierarchy"] = dict(deepcopy(plan["hierarchy_plan"]), direction=plan["layout_direction"])
    return source, scene


def write(folder, scene, source):
    _label_backgrounds(scene)
    policy = PagePolicy("explicit_target", (), 0., 8., ("FlowGeometryScene.page",), True, True)
    config = SimpleNamespace(page_policy=policy, target_width_mm=None, target_height_mm=None)
    scene["page_fit"] = apply_page(scene,source,{},config,None,measured_bounds=lane_native.measured_bounds(scene))
    scene["page_fit"].update(canvas_source="FlowGeometryScene.page",
                             decision_reason="F5 natural page, original size, single canvas.")
    planned_bytes = (json.dumps(scene,ensure_ascii=False,allow_nan=False,indent=2)+"\n").encode()
    if "swimlanes" in scene:
        return lane_native.write(folder,scene,sha256(planned_bytes).hexdigest())
    if "hierarchy" in scene:
        from . import tree_native
        return tree_native.write(folder,scene,sha256(planned_bytes).hexdigest())
    report = write_flow_vsdx(deepcopy(scene),folder/"flow.vsdx")
    report["preview"] = write_render_preview(scene,folder/"preview.svg",sha256(planned_bytes).hexdigest())
    return report


def inspect_flow(plan, scene, writer, path):
    # Package checker verifies real master instances, shape text, geometry, and
    # endpoint cells. Check the extra identity chain the positioned view lacks.
    xml = checked_xml(path)["visio/pages/page1.xml"]
    shapes = xml.findall("v:Shapes/v:Shape",NS)
    ids = {s.get("ID") for s in shapes}
    links = {(c.get("FromSheet"),c.get("FromCell")):c.get("ToSheet")
             for c in xml.findall("v:Connects/v:Connect",NS)}
    mapping = writer["shape_map"]
    defects = []
    if None in ids or len(ids)!=len(shapes):
        defects.append("SHAPE_ID_COLLISION")
    nodes = {n["id"]:n for n in scene["nodes"]}
    if set(nodes) != {n["node_id"] for n in plan["nodes"]} or set(nodes)!=set(mapping["nodes"]):
        defects.append("NODE_SET")
    for n in plan["nodes"]:
        if n["kind"] in ("START","END") and nodes.get(n["node_id"],{}).get("kind")!="terminator":
            defects.append("ENDPOINT_MASTER/"+n["node_id"])
    edges = {e["id"]:e for e in scene["edges"]}
    if len(edges)!=len(scene["edges"]) or set(edges)!={e["connection_id"] for e in plan["edge_intents"]}:
        defects.append("EDGE_SET")
    evidence = []
    for r in plan["edge_intents"]:
        key = r["connection_id"]
        edge = edges.get(key,{})
        connector = mapping["connections"].get(key,{})
        sid = str(connector.get("shapeId"))
        if (edge.get("from"),edge.get("to"),edge.get("flowRoles"),edge.get("relationIds")) != (
                r["source"],r["target"],r["roles"],r["relation_ids"]):
            defects.append("RELATION/"+key)
        for cell, endpoint in (("BeginX","source"),("EndX","target")):
            if links.get((sid,cell)) != str(mapping["nodes"][r[endpoint]]["shapeId"]):
                defects.append("GLUE/"+key+"/"+cell)
        label = r["attributes"].get("text","")
        if edge.get("sourceText",edge.get("text"))!=label or (label and not connector.get("labelShapeId")):
            defects.append("LABEL/"+key)
        evidence.append(dict(connection_id=key,source=r["source"],target=r["target"],label=label,
                             roles=r["roles"],relations=r["relation_ids"],**connector))
    for s in plan["sequence_regions"]:
        if not s.get("closed"):
            continue
        members = s["members"]
        pair = members[-1]["node_id"], members[0]["node_id"]
        if not any((e["from"],e["to"])==pair and "CYCLE_CLOSING" in e["flowRoles"] for e in edges.values()):
            defects.append("MISSING_CLOSING/"+s["sequence_id"])
    return dict(status="FAIL" if defects else "PASS", issues=defects, shape_count=len(shapes),
                endpoints=len(links),nodes=mapping["nodes"],connections=evidence,
                special=plan["start_end_placements"],empty=plan["empty_branch_routes"])


def quality(folder, plan, scene, source, writer, deadline=None):
    if "swimlane_plan" in plan:
        report = lane_native.quality(folder, plan, scene, source, writer, deadline)
    elif "hierarchy_plan" in plan:
        from . import tree_native
        report = tree_native.quality(folder, plan, scene, source, writer, deadline)
    else:
        report = inspect_render(folder/"flow.vsdx",source,scene,planned_path=folder/"planned.json",
                                minimum_pt=8.,desktop=deadline is not None,deadline=deadline,
                                evidence_dir=folder/"desktop" if deadline is not None else None)
    report["flow"] = inspect_flow(plan,scene,writer,folder/"flow.vsdx")
    if report["flow"]["status"]!="PASS" or writer["status"]!="PASS":
        report["status"]="FAIL"
    return report
