"""Incremental P5 scene sidecars: arithmetic for geometry, measure dirty text only."""
from copy import deepcopy
from dataclasses import dataclass
import json

from .._layout_model.coordinates import GlobalRect
from .._layout_model.model import RefKind
from .._layout_model.measurement import LEGACY_WIDTH_ALLOWANCE, LEGACY_HEIGHT_ALLOWANCE
from .._layout_render.adapter import PageTransform, adapt_topology, encoded, serialize, _union, _box, _contains
from ..text_layout import WindowsFont, fit_node_text, text_frame, TEXT_MARGIN, VERTICAL_MARGIN
from ..contracts import check_route
from ..page_fit import PagePolicy, apply_page
from types import SimpleNamespace


@dataclass(frozen=True)
class RenderUpdate:
    scene_json: str
    source_json: str
    provenance_json: str
    diagnostics: tuple
    measured_nodes: tuple
    reused_text_nodes: tuple

    @property
    def scene(self): return json.loads(self.scene_json)


def transform_of(scene):
    return PageTransform(GlobalRect(**scene["_p5Transform"]["globalPage"]))


def update_render(snapshot, geometry, description, *, tracker):
    """Reuse prior native text results. Never call full P5 adaptation on an edit."""
    if snapshot.render_scene is None:
        raise ValueError("P6_RENDER_BASE_MISSING: initialize through P5 before incremental rendering")
    old=snapshot.render_scene; scene=deepcopy(old); previous={n["id"]:n for n in old["nodes"]}
    options=snapshot.render_options; font_family=options.get("font_family","Microsoft YaHei")
    topology_input=deepcopy(description);topology_input.pop("_p6RoutingAttempts",None)
    # P6 has already positioned geometry. The old public auto schema forbids
    # authored paths; validate private P6 paths separately and emit a positioned
    # source below, without changing that public contract.
    authored_paths={e["id"]:e["route"] for e in topology_input["edges"] if "route" in e}
    private_constraints={e["id"]:{k:deepcopy(e[k]) for k in ("fromFraction","toFraction","bold") if k in e}
                         for e in topology_input["edges"]}
    for edge in topology_input["edges"]:
        edge.pop("route",None)
        for key in private_constraints[edge["id"]]:edge.pop(key)
    topology=adapt_topology(topology_input,geometry)
    diagnostics=[serialize(d) for d in topology.diagnostics]
    topology_edges=topology.edges
    for edge in topology_edges:
        for key,value in private_constraints[edge["id"]].items():
            valid=(type(value) is bool) if key=="bold" else type(value) in (int,float) and 0<=value<=1
            if not valid:diagnostics.append({"code":"INVALID_P6_EDGE_CONSTRAINT","object_id":edge["id"],"field":key})
            edge[key]=value
            edge["_p5Topology"]["constraints"][key]=value
            edge["_p5Topology"]["originalFields"][key]=value
            if key.endswith("Fraction") and value!=.5 and edge["id"] not in authored_paths:
                diagnostics.append({"code":"AUTOMATIC_ANCHOR_FRACTION_UNSUPPORTED","object_id":edge["id"],
                    "status":"UNKNOWN","message":"Existing Router chooses fractions automatically; a noncentral authored anchor requires an explicit path"})
        if edge["id"] in authored_paths:
            route=authored_paths[edge["id"]]
            if not edge.get("fromPort") or not edge.get("toPort"):
                diagnostics.append({"code":"INVALID_FIXED_ROUTE","object_id":edge["id"],"message":"P6 explicit paths require both authored port sides"})
            check_route(route,"P6.edge."+edge["id"]+".route")
            edge["fixedRoute"]=deepcopy(route)
            edge["_p5Topology"]["originalFields"]["route"]=deepcopy(route)
    normalized=json.loads(topology.normalized_json)
    authored={n["id"]:n for n in normalized.get("nodes",[])}
    originals={e.id:e for e in geometry.source_model.elements}
    objects={(o.target.kind,o.target.id):o for o in geometry.objects}
    layouts={x.plan.target.id:x for x in geometry.layouts}
    borders={b.source_block.id:b for b in geometry.block_geometries}
    global_boxes={}; frames={}; regions={}; provenance=[]; rows=[]
    existing={n.get("_p5Title",{}).get("blockId") for n in scene["nodes"]}
    for bid,bg in borders.items():
        if bg.source_block.title and bid not in existing:
            scene["nodes"].append({"id":"p5t_"+bid,"kind":"text","text":bg.source_block.title,
                "parent":"p5b_"+bid,"bold":True,"_p5Title":{"blockId":bid}})
    for row in scene["nodes"]:
        tracker.check()
        identity=row["id"]
        if "_p5Block" in row:
            bid=row["_p5Block"]["id"]; bg=borders[bid]
            if bg.style.base_font.font_family.casefold()!=font_family.casefold():
                aliases=bg.decoration.title_measurement.evidence.aliases
                if font_family.casefold() not in [s.casefold() for s in aliases]:
                    diagnostics.append({"code":"MIXED_FONT_UNSUPPORTED","object_id":bid})
            rect=objects[(RefKind.BLOCK,bid)].global_rect
            if rect is None:
                diagnostics.append({"code":"UNPOSITIONED_BLOCK","object_id":bid}); continue
            global_boxes[identity]=rect
            row.update(fill=bg.style.fill,fontSize=bg.style.title_font_size_pt,
                       padding=bg.decoration.spacing,headerHeight=bg.decoration.title_height+bg.decoration.spacing)
            row["_p5Block"].update(lineColor=bg.style.border_color,lineWidthPt=bg.style.border_width_pt,
                roundingIn=bg.style.corner_radius,fill=bg.style.fill)
        elif "_p5Title" in row:
            bid=row["_p5Title"]["blockId"]; bg=borders[bid]
            boundary=objects[(RefKind.BLOCK,bid)].global_rect
            if boundary is None: continue
            spaces={s.name:s.value for s in layouts[bid].spacing if s.index is None}
            left=spaces.get("left",bg.decoration.spacing); right=spaces.get("right",bg.decoration.spacing)
            measured=bg.decoration.title_measurement
            if not bg.source_block.title: continue
            if not measured.measured or measured.width<=0:
                diagnostics.append({"code":"P6_TITLE_MEASUREMENT_UNAVAILABLE","object_id":bid}); continue
            region=GlobalRect(boundary.x+left,boundary.y+boundary.h-bg.decoration.title_height,
                              max(1e-12,boundary.w-left-right),bg.decoration.title_height)
            regions[bid]=region
            if measured.width>region.w+1e-10: diagnostics.append({"code":"P5_TITLE_TOO_WIDE","object_id":bid})
            align={"left":0,"center":.5,"right":1}[bg.style.title_alignment]
            glyph=GlobalRect(region.x+align*(region.w-measured.width),region.y,measured.width,measured.height)
            width=glyph.w*LEGACY_WIDTH_ALLOWANCE+2*TEXT_MARGIN
            height=glyph.h*LEGACY_HEIGHT_ALLOWANCE+2*VERTICAL_MARGIN
            frames[identity]=GlobalRect(glyph.x+(glyph.w-width)/2,glyph.y+(glyph.h-height)/2,width,height)
            global_boxes[identity]=glyph
            row.update(text=bg.source_block.title,fontSize=bg.style.title_font_size_pt,
                       _lineHeight=measured.line_height*LEGACY_HEIGHT_ALLOWANCE)
            row["_p5Title"]["glyphGlobal"]=serialize(glyph)
            background=bg.style.fill; ancestor=bg.source_block.parent_id
            while background is None and ancestor:
                background=borders[ancestor].style.fill; ancestor=borders[ancestor].source_block.parent_id
            row["_p5Title"]["background"]=background or "#FFFFFF"
        else:
            obj=objects[(RefKind.ELEMENT,identity)]
            if obj.global_rect is None:
                diagnostics.append({"code":"UNPOSITIONED_ELEMENT","object_id":identity}); continue
            global_boxes[identity]=obj.global_rect
        rows.append(row)
    natural=_union([geometry.natural_canvas.bounds,*global_boxes.values(),*frames.values()])
    padding=options.get("canvas_padding")
    if padding:
        natural=GlobalRect(natural.x-padding["left"],natural.y-padding["bottom"],
            natural.w+padding["left"]+padding["right"],natural.h+padding["top"]+padding["bottom"])
    fixed=options.get("fixed_page")
    page=GlobalRect(**fixed) if fixed else geometry.fixed_page or natural
    transform=PageTransform(page)
    if fixed or geometry.fixed_page:
        for name,rect in {**global_boxes,**frames}.items():
            if not _contains(page,rect): diagnostics.append({"code":"FIXED_PAGE_OVERFLOW","object_id":name})
    measured_nodes=[]; reused=[]
    for row in rows:
        identity=row["id"]; prior=previous.get(identity,row); rect=global_boxes[identity]
        row.update(_box(transform.rectangle(rect)))
        if "_p5Title" in row:
            row["_p5Title"]["glyph"]=_box(transform.rectangle(rect))
            row["_textFrame"]=_box(transform.rectangle(frames[identity]))
        elif "_p5Block" not in row:
            source=authored[identity]
            changed=(source.get("text","")!=prior.get("sourceText",prior["text"]) or
                     any(source.get(k,default)!=prior.get(k,default) for k,default in (("fontSize",11),("bold",False))) or
                     any(abs(row[k]-prior[k])>1e-10 for k in ("w","h")))
            if changed:
                tracker.consume_evaluation()
                row.update(text=source["text"],fontSize=source.get("fontSize",11),bold=source.get("bold",False))
                row.pop("sourceText",None)
                with WindowsFont(font_family) as font:
                    row["_textFrame"]=text_frame(row)
                    fit_node_text(font,row,row["_textFrame"])
                measured_nodes.append(identity)
            else:
                dx,dy=row["x"]-prior["x"],row["y"]-prior["y"]
                row["_textFrame"]=dict(prior["_textFrame"],x=prior["_textFrame"]["x"]+dx,y=prior["_textFrame"]["y"]+dy)
                reused.append(identity)
    scene.update(nodes=rows,edges=topology_edges,_p5ModelRevision=geometry.model_revision)
    scene["_p6RoutingAttempts"]=deepcopy(description.get("_p6RoutingAttempts",{}))
    scene["page"].update(width=page.w,height=page.h)
    scene["_p5Transform"]={"unit":"in","globalPage":serialize(page),"originShift":[-page.x,-page.y],"yFlipAt":page.y+page.h}
    source=json.loads(snapshot.render_source_json)
    source["page"]=dict(scene["page"])
    source_nodes={n["id"]:n for n in source["nodes"]}
    for row in rows:
        node=source_nodes.setdefault(row["id"],{k:row[k] for k in ("id","kind","parent","bold") if k in row})
        node.update(text=originals[row["id"]].content if row["id"] in originals else row["text"],
                    fontSize=row.get("fontSize",11))
        for key in ("fill","bold","dashed","padding","headerHeight"):
            if key in row: node[key]=row[key]
        if row["kind"]!="container":
            node.update(position={"x":row["x"],"y":row["y"]},size={"width":row["w"],"height":row["h"]})
    source["nodes"]=[source_nodes[n["id"]] for n in rows]
    source["edges"]=[]
    for edge in topology_edges:
        item={k:deepcopy(v) for k,v in edge.items() if not k.startswith("_") and k not in
              ("role","bold","fromFraction","toFraction","routePoints","fixedRoute")}
        if "fixedRoute" in edge: item["route"]=deepcopy(edge["fixedRoute"])
        source["edges"].append(item)
    for row in json.loads(snapshot.provenance_json):
        row=deepcopy(row)
        if row["kind"]=="element":
            obj=objects[(RefKind.ELEMENT,row["id"])]; row.update(globalRect=serialize(obj.global_rect),localRect=serialize(obj.local_rect))
        elif row["kind"]=="block":
            bid=row["id"]; bg=borders[bid]; obj=objects[(RefKind.BLOCK,bid)]
            row.update(renderIds=["p5b_"+bid],shapeNames=["node_p5b_"+bid],
                       globalRect=serialize(obj.global_rect),renderTitleRegion=serialize(regions.get(bid)),
                       renderTitleGlyph=serialize(global_boxes.get("p5t_"+bid)))
            if bg.title_rect is not None:
                dx=obj.global_rect.x-bg.boundary.x;dy=obj.global_rect.y-bg.boundary.y
                row["p4TitleGlyph"]=serialize(GlobalRect(bg.title_rect.x+dx,bg.title_rect.y+dy,bg.title_rect.w,bg.title_rect.h))
            else: row["p4TitleGlyph"]=None
            row.pop("nativeTitleFrame",None)
            if "p5t_"+bid in frames:
                row["renderIds"].append("p5t_"+bid);row["shapeNames"].append("node_p5t_"+bid)
                row["nativeTitleFrame"]=serialize(frames["p5t_"+bid])
        elif row["kind"]=="connection":
            edge=next((e for e in topology_edges if e["id"]==row["id"]),None)
            if edge is None:continue
            row.update({"from":edge["from"],"to":edge["to"],"p4ObjectIds":[edge["from"],edge["to"]]})
        provenance.append(row)
    return RenderUpdate(encoded(scene),encoded(source),encoded(provenance),tuple(diagnostics),tuple(measured_nodes),tuple(reused))
