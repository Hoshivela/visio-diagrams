"""Read-only GeometryScene/topology adaptation at one coordinate boundary."""
from dataclasses import dataclass, is_dataclass
from copy import deepcopy
from enum import Enum
import json
import re

from ..contracts import normalize
from ..errors import GenerationError
from ..text_layout import (WindowsFont, TEXT_MARGIN, VERTICAL_MARGIN, fit_node_text, text_frame)
from .._layout_model.coordinates import GlobalPoint, GlobalRect, LegacyPoint, LegacyRect
from .._layout_model.measurement import LEGACY_WIDTH_ALLOWANCE, LEGACY_HEIGHT_ALLOWANCE
from .._layout_model.model import RefKind, MemberRef


_PUBLIC_EDGE_FIELDS = frozenset(("id", "from", "to", "text", "fontSize", "dashed",
    "fromPort", "toPort", "route", "label", "lineColor"))
_PRIVATE_EDGE_FIELDS = ("role", "fromFraction", "toFraction", "bold")


def _page_coordinate(value):
    # Subtracting the final union bounds may yield -1e-16 at a true page edge.
    # Preserve every material coordinate; absorb only arithmetic roundoff.
    return 0.0 if abs(value)<=1e-12 else value


def serialize(value):
    if is_dataclass(value): return {k:serialize(v) for k,v in vars(value).items()}
    if isinstance(value,Enum): return value.value
    if isinstance(value,dict): return {str(k):serialize(v) for k,v in value.items()}
    if isinstance(value,(tuple,list)): return [serialize(v) for v in value]
    if isinstance(value,(set,frozenset)): return sorted(serialize(v) for v in value)
    return value


def encoded(value):
    return json.dumps(serialize(value),ensure_ascii=False,sort_keys=True,allow_nan=False)


@dataclass(frozen=True)
class AdapterDiagnostic:
    code: str
    object_id: str
    message: str
    status: str = "FAIL"
    blocking: bool = True


@dataclass(frozen=True)
class PageTransform:
    """P4 global inches -> old top-left page inches. No implicit pt/mm."""
    bounds: GlobalRect
    unit: str = "in"

    def __post_init__(self):
        if type(self.bounds) is not GlobalRect or self.unit!="in":
            raise ValueError("PageTransform requires a finite GlobalRect in inches")

    @property
    def width(self): return self.bounds.w
    @property
    def height(self): return self.bounds.h
    def point(self,point):
        if type(point) is not GlobalPoint: raise TypeError("Expected GlobalPoint in inches")
        return LegacyPoint(_page_coordinate(point.x-self.bounds.x),_page_coordinate(self.bounds.y+self.bounds.h-point.y))
    def rectangle(self,rect):
        if type(rect) is not GlobalRect: raise TypeError("Expected GlobalRect in inches")
        return LegacyRect(_page_coordinate(rect.x-self.bounds.x),_page_coordinate(self.bounds.y+self.bounds.h-rect.y-rect.h),rect.w,rect.h)
    def inverse_point(self,point):
        if type(point) is not LegacyPoint: raise TypeError("Expected LegacyPoint in inches")
        return GlobalPoint(point.x+self.bounds.x,self.bounds.y+self.bounds.h-point.y)
    def inverse_rectangle(self,rect):
        if type(rect) is not LegacyRect: raise TypeError("Expected LegacyRect in inches")
        return GlobalRect(rect.x+self.bounds.x,self.bounds.y+self.bounds.h-rect.y-rect.h,rect.w,rect.h)
    def path(self,points):
        return tuple(self.point(p) for p in points)


@dataclass(frozen=True)
class ConnectionTopology:
    original_json: str
    normalized_json: str
    edges_json: str
    diagnostics: tuple
    complete: bool

    @property
    def edges(self): return json.loads(self.edges_json)


def adapt_topology(description, geometry):
    """The existing edges schema is the sole business connection authority."""
    original=encoded(description); issues=[]
    try:
        normalized,_,legacy=normalize(deepcopy(description))
    except (GenerationError,ValueError,TypeError) as exc:
        detail=getattr(exc,"diagnostic",{})
        object_id=detail.get("details",{}).get("edgeId")
        raw_edges=description.get("edges",[]) if isinstance(description,dict) else []
        match=re.search(r"\$\.edges\[(\d+)\]",detail.get("path",""))
        if object_id is None and match and int(match[1])<len(raw_edges):
            raw=raw_edges[int(match[1])]
            if isinstance(raw,dict): object_id=raw.get("id",f"edge-{int(match[1])+1}")
        issues.append(AdapterDiagnostic(detail.get("code","INVALID_TOPOLOGY_SOURCE"),object_id or "topology",str(exc)))
        # A rejected source cannot be normalized selectively without changing its
        # contract. List each retained-but-unadapted connection explicitly.
        for index,raw in enumerate(raw_edges):
            if isinstance(raw,dict):
                issues.append(AdapterDiagnostic("TOPOLOGY_NOT_ADAPTED",raw.get("id",f"edge-{index+1}"),
                    "Source validation failed; original connection is retained in topology.original_json"))
        fallback=original if isinstance(description,dict) else "{}"
        return ConnectionTopology(original,fallback,"[]",tuple(issues),False)
    objects={o.target.id:o for o in geometry.objects if o.target.kind is RefKind.ELEMENT}
    edges=[]
    for index,edge in enumerate(normalized["edges"]):
        item=deepcopy(edge)
        raw=description["edges"][index]
        for side in ("from","to"):
            node=objects.get(edge[side])
            if node is None or node.global_rect is None:
                issues.append(AdapterDiagnostic("UNMAPPED_CONNECTION_ENDPOINT",edge["id"],f"{side}={edge[side]!r} has no positioned P4 element"))
        item["_p5Topology"]={"source":"description.edges","index":index,"legacy":legacy,
                              "id":edge["id"],"from":edge["from"],"to":edge["to"],
                              "coordinateSpace":"legacy_page_inches",
                              "constraintSource":"normalized description.edges",
                              "constraints":{k:deepcopy(edge[k]) for k in _PRIVATE_EDGE_FIELDS if k in edge},
                              "originalFields":deepcopy(raw)}
        if legacy and "lineColor" in raw:
            issues.append(AdapterDiagnostic("UNSUPPORTED_LEGACY_LINE_COLOR",edge["id"],
                "Legacy input removes lineColor; use the existing public positioned/intent schema to author connector color"))
        if "role" in edge and edge["role"] not in ("main","auxiliary","feedback"):
            issues.append(AdapterDiagnostic("INVALID_EDGE_ROLE",edge["id"],"Expected main, auxiliary or feedback"))
        if legacy:
            supported=_PUBLIC_EDGE_FIELDS | set(_PRIVATE_EDGE_FIELDS) | {"fixedRoute","routePoints"}
            for field in sorted(set(raw)-supported):
                issues.append(AdapterDiagnostic("UNSUPPORTED_CONNECTION_FIELD",edge["id"],
                    f"Legacy edge field {field!r} has no verified P5 mapping; original value is retained"))
            if "route" in raw:
                issues.append(AdapterDiagnostic("UNSUPPORTED_LEGACY_ROUTE",edge["id"],
                    "Legacy input authors fixedRoute, not public route; no route is inferred"))
        elif edge.get("route") is not None:
            item["fixedRoute"]=deepcopy(edge["route"])
            item.pop("route")
        # Derived old routes cannot become authored constraints by accident.
        if item.get("routePoints") is not None:
            issues.append(AdapterDiagnostic("DERIVED_ROUTE_REJECTED",edge["id"],"Old derived routePoints are not a new authored route"))
            item.pop("routePoints")
        edges.append(item)
    return ConnectionTopology(original,encoded(normalized),encoded(edges),tuple(issues),not issues)


@dataclass(frozen=True)
class RenderScene:
    geometry: object
    model_revision: str
    topology: ConnectionTopology
    transform: PageTransform | None
    scene_json: str
    source_json: str
    provenance_json: str
    diagnostics: tuple
    complete: bool

    @property
    def scene(self): return json.loads(self.scene_json)
    @property
    def source(self): return json.loads(self.source_json)
    @property
    def provenance(self): return json.loads(self.provenance_json)


def _box(rect): return {"x":rect.x,"y":rect.y,"w":rect.w,"h":rect.h}
def _union(rects):
    x=min(r.x for r in rects); y=min(r.y for r in rects)
    return GlobalRect(x,y,max(r.x+r.w for r in rects)-x,max(r.y+r.h for r in rects)-y)
def _contains(outer,inner):
    return (inner.x>=outer.x-1e-8 and inner.y>=outer.y-1e-8 and
            inner.x+inner.w<=outer.x+outer.w+1e-8 and inner.y+inner.h<=outer.y+outer.h+1e-8)


def adapt_geometry(geometry, description, *, font_family="Microsoft YaHei", canvas_padding=None, fixed_page=None):
    """Freeze an isolated old-pipeline scene. No layout/size/route decisions."""
    return _adapt_geometry(geometry, description, font_family=font_family,
                           canvas_padding=canvas_padding, fixed_page=fixed_page)


def _adapt_geometry(geometry, description, *, font_family, canvas_padding, fixed_page, decorate=None):
    topology=adapt_topology(description,geometry)
    notes=list(topology.diagnostics)
    provenance=[]
    normalized=json.loads(topology.normalized_json)
    if not geometry.complete or geometry.status!="COMPLETE":
        notes.append(AdapterDiagnostic("INCOMPLETE_GEOMETRY_SCENE",geometry.source_model.id,
                     f"P4 {geometry.status}, complete={geometry.complete}; retained partial output is not deliverable","UNKNOWN"))
    for d in geometry.diagnostics:
        if d.blocking:
            notes.append(AdapterDiagnostic("P4_"+d.code,d.object_id,d.message,str(d.status)))
    source_nodes={n["id"]:n for n in normalized.get("nodes",[]) if isinstance(n,dict) and "id" in n}
    elements={e.id:e for e in geometry.source_model.elements}
    objects={o.target:o for o in geometry.objects}
    blocks={b.id:b for b in geometry.source_model.blocks}
    layouts={layout.plan.target.id:layout for layout in geometry.layouts}
    block_ids={name:"p5b_"+name for name in blocks}
    title_ids={name:"p5t_"+name for name in blocks}
    all_ids=list(elements)+list(block_ids.values())+list(title_ids.values())
    if len(set(all_ids))!=len(all_ids):
        notes.append(AdapterDiagnostic("RENDER_ID_COLLISION","scene","Element IDs collide with reserved P5 decoration IDs"))
    nodes=[]; global_rects={}; title_rows=[]; title_frames={}
    for name,element in elements.items():
        obj=objects.get(MemberRef(RefKind.ELEMENT,name))
        if obj is None or obj.global_rect is None:
            notes.append(AdapterDiagnostic("UNPOSITIONED_ELEMENT",name,"No final global rectangle","UNKNOWN")); continue
        authored=source_nodes.get(name)
        if authored is None:
            notes.append(AdapterDiagnostic("MISSING_NODE_RENDER_STYLE",name,"The explicit old source must include this P4 element")); continue
        if authored.get("text","")!=element.content:
            notes.append(AdapterDiagnostic("ELEMENT_TEXT_MISMATCH",name,"P4 content differs from old topology source text"))
        kind=authored.get("kind","box")
        if kind=="container":
            notes.append(AdapterDiagnostic("ELEMENT_CONTAINER_CONFLICT",name,"A P4 basic element cannot be reinterpreted as a business Block")); continue
        row={k:deepcopy(authored[k]) for k in ("kind","fill","fontSize","bold","dashed","master","pinId") if k in authored}
        row.update(id=name,kind=kind,text=element.content,fontSize=authored.get("fontSize",11))
        if element.block_id: row["parent"]=block_ids[element.block_id]
        if row["fontSize"]<8: notes.append(AdapterDiagnostic("BELOW_FONT_FLOOR",name,"Explicit node font is below 8pt"))
        nodes.append(row); global_rects[name]=obj.global_rect
        provenance.append({"id":name,"kind":"element","p4ObjectId":name,"renderIds":[name],"shapeNames":["node_"+name],
                           "localRect":serialize(obj.local_rect),"globalRect":serialize(obj.global_rect),"frameId":obj.frame_id})
    # Source edges/styles remain independent of the renderer. Extra old nodes
    # have no implicit P4 position and cannot silently disappear.
    for name in source_nodes:
        if name not in elements:
            notes.append(AdapterDiagnostic("SOURCE_NODE_NOT_IN_P4",name,"No P4 basic element maps to this original node"))
    def depth(name):
        d=0
        while blocks[name].parent_id is not None: name=blocks[name].parent_id; d+=1
        return d
    border_rows=[]
    for bg in sorted(geometry.block_geometries,key=lambda bg:depth(bg.source_block.id)):
        block=bg.source_block; ref=MemberRef(RefKind.BLOCK,block.id); obj=objects.get(ref)
        if obj is None or obj.global_rect is None or bg.boundary is None:
            notes.append(AdapterDiagnostic("UNPOSITIONED_BLOCK",block.id,"Block boundary is incomplete","UNKNOWN")); continue
        if not bg.complete:
            notes.append(AdapterDiagnostic("INCOMPLETE_BLOCK_GEOMETRY",block.id,
                "Available Block boundary is retained with its unresolved P4 diagnostics","UNKNOWN"))
        if bg.style.base_font.font_family.casefold()!=font_family.casefold():
            aliases=bg.decoration.title_measurement.evidence.aliases
            if font_family.casefold() not in [s.casefold() for s in aliases]:
                notes.append(AdapterDiagnostic("MIXED_FONT_UNSUPPORTED",block.id,"Legacy Writer and gates require one explicit font family"))
        boundary=obj.global_rect; s=bg.decoration.spacing; title_h=bg.decoration.title_height
        left=right=s
        layout=layouts.get(block.id)
        if layout:
            values={space.name:space.value for space in layout.spacing if space.index is None}
            left,right=values.get("left",s),values.get("right",s)
        if boundary.w-left-right<=0:
            notes.append(AdapterDiagnostic("INVALID_TITLE_REGION",block.id,
                "Final left/right padding leaves no positive title region"))
            continue
        region=GlobalRect(boundary.x+left,boundary.y+boundary.h-title_h,boundary.w-left-right,title_h)
        measured=bg.decoration.title_measurement
        if measured.width>region.w+1e-10:
            notes.append(AdapterDiagnostic("P5_TITLE_TOO_WIDE",block.id,"Original measured single-line title exceeds explicit left/right content region"))
        dx=obj.global_rect.x-bg.boundary.x; dy=obj.global_rect.y-bg.boundary.y
        source_title=None if bg.title_rect is None else GlobalRect(bg.title_rect.x+dx,bg.title_rect.y+dy,bg.title_rect.w,bg.title_rect.h)
        glyph=None
        if measured.width>0:
            align={"left":0,"center":.5,"right":1}[bg.style.title_alignment]
            glyph=GlobalRect(region.x+align*(region.w-measured.width),region.y,measured.width,measured.height)
            if source_title!=glyph:
                notes.append(AdapterDiagnostic("P5_TITLE_REGION_ADAPTED",block.id,"Title uses final explicit left/right padding; P4 object remains unchanged","PASS",False))
        bid=block_ids[block.id]
        background=bg.style.fill
        ancestor=block.parent_id
        while background is None and ancestor is not None:
            parent_bg=next((x for x in geometry.block_geometries if x.source_block.id==ancestor),None)
            background=parent_bg.style.fill if parent_bg else None
            ancestor=blocks[ancestor].parent_id
        background=background or "#FFFFFF"
        row={"id":bid,"kind":"container","text":"","fontSize":bg.style.title_font_size_pt,"fill":bg.style.fill,
             "padding":s,"headerHeight":title_h+s,
             "_p5Block":{"id":block.id,"lineColor":bg.style.border_color,"lineWidthPt":bg.style.border_width_pt,
                 "roundingIn":bg.style.corner_radius,"fill":bg.style.fill,"logicalMembers":[serialize(m) for m in block.members]}}
        if block.parent_id: row["parent"]=block_ids[block.parent_id]
        border_rows.append(row); global_rects[bid]=boundary
        p={"id":block.id,"kind":"block","p4ObjectId":block.id,"renderIds":[bid],"shapeNames":["node_"+bid],
           "logicalMembers":[serialize(m) for m in block.members],"parentId":block.parent_id,"p4TitleGlyph":serialize(source_title),
           "renderTitleRegion":serialize(region),"renderTitleGlyph":serialize(glyph),"p4Drawn":bg.drawn}
        if glyph:
            # Reverse P2's documented removal of the legacy measurement safety
            # allowance. This is arithmetic on recorded metrics, not remeasure.
            w=glyph.w*LEGACY_WIDTH_ALLOWANCE+2*TEXT_MARGIN
            h=glyph.h*LEGACY_HEIGHT_ALLOWANCE+2*VERTICAL_MARGIN
            native=GlobalRect(glyph.x+(glyph.w-w)/2,glyph.y+(glyph.h-h)/2,w,h)
            tid=title_ids[block.id]; global_rects[tid]=glyph; title_frames[tid]=native
            title_rows.append({"id":tid,"kind":"text","text":block.title,"fontSize":bg.style.title_font_size_pt,
                  "bold":True,"parent":bid,"_lineHeight":measured.line_height*LEGACY_HEIGHT_ALLOWANCE,
                  "_p5Title":{"blockId":block.id,"glyphGlobal":serialize(glyph),"background":background}})
            p["renderIds"].append(tid); p["shapeNames"].append("node_"+tid); p["nativeTitleFrame"]=serialize(native)
        provenance.append(p)
    nodes=[*border_rows,*nodes,*title_rows]
    bounds=geometry.natural_canvas.bounds
    if bounds is None and not global_rects:
        return RenderScene(geometry,geometry.model_revision,topology,None,encoded({"nodes":[],"edges":[],"page":{}}),"{}",encoded(provenance),tuple(notes),False)
    visible=[*global_rects.values(),*title_frames.values()]+([bounds] if bounds else [])
    natural=_union(visible)
    if canvas_padding is not None:
        natural=GlobalRect(natural.x-canvas_padding.left,natural.y-canvas_padding.bottom,
                           natural.w+canvas_padding.left+canvas_padding.right,natural.h+canvas_padding.top+canvas_padding.bottom)
    page=fixed_page or geometry.fixed_page or natural
    if fixed_page is not None or geometry.fixed_page is not None:
        for name,rect in global_rects.items():
            if not _contains(page,rect): notes.append(AdapterDiagnostic("FIXED_PAGE_OVERFLOW",name,"Native frame does not fit the explicit fixed page"))
        for name,rect in title_frames.items():
            if not _contains(page,rect) and _contains(page,global_rects[name]):
                notes.append(AdapterDiagnostic("FIXED_PAGE_OVERFLOW",name,"Native title text frame does not fit the explicit fixed page"))
    transform=PageTransform(page)
    for row in nodes:
        row.update(_box(transform.rectangle(global_rects[row["id"]])))
        row["_textFrame"]={key:row[key] for key in ("x","y","w","h")}
        if row.get("_p5Title"):
            # The shape's geometry is the P4 glyph rectangle inside its Block.
            # Writer already supports a larger text frame at the same center.
            row["_textFrame"]=_box(transform.rectangle(title_frames[row["id"]]))
            g=row["_p5Title"]["glyphGlobal"]
            row["_p5Title"]["glyph"]=_box(transform.rectangle(GlobalRect(g["x"],g["y"],g["w"],g["h"])))
        elif row["kind"]=="container":
            row.pop("_textFrame")  # Empty border has no business text.
    try:
        with WindowsFont(font_family) as font:
            for row in nodes:
                if row.get("_p5Title") or row["kind"]=="container": continue
                # Only a text sidecar changes; P4 rectangle/size stay fixed.
                frame=text_frame(row)
                row["_textFrame"]=frame
                try: fit_node_text(font,row,frame)
                except GenerationError as exc:
                    notes.append(AdapterDiagnostic(exc.diagnostic["code"],row["id"],str(exc)))
                    row.setdefault("_lineHeight",row["fontSize"]/72)
    except (GenerationError,OSError) as exc:
        notes.append(AdapterDiagnostic("FONT_ADAPTATION_FAILED","font",str(exc),"UNKNOWN"))
    ids={row["id"] for row in nodes}
    all_edges=topology.edges
    edges=[edge for edge in all_edges if edge["from"] in ids and edge["to"] in ids]
    for index,edge in enumerate(edges,1):
        provenance.append({"id":edge["id"],"kind":"connection","from":edge["from"],"to":edge["to"],
                           "source":"description.edges","renderIds":[edge["id"]],"shapeNames":[f"edge_{index}",f"edge_label_{index}"],
                           "p4ObjectIds":[edge["from"],edge["to"]],"routeCoordinateSpace":"legacy_page_inches"})
    scene={"page":{"width":transform.width,"height":transform.height,"title":"","titleFontSize":16},
           "fontFamily":font_family,"nodes":nodes,"edges":edges,"groups":[],"_labelOwnership":{},
           "_p5Transform":{"unit":"in","globalPage":serialize(page),"originShift":[-page.x,-page.y],"yFlipAt":page.y+page.h},
           "_p5ModelRevision":geometry.model_revision}
    if decorate is not None:
        # The private intent path has real P4 title/group geometry. Its gate
        # input remains the original intent including every role and group.
        decorate(scene, normalized, transform, provenance)
        return RenderScene(geometry,geometry.model_revision,topology,transform,encoded(scene),encoded(description),
                           encoded(provenance),tuple(notes),not any(n.blocking for n in notes))
    if normalized.get("page",{}).get("title"):
        notes.append(AdapterDiagnostic("PAGE_TITLE_INTENT_REQUIRED","page.title","P4 has no page-title geometry; page title cannot be silently added or discarded","UNKNOWN"))
    source={"schema":"visio.diagram/1.0","page":dict(scene["page"]),"layout":{"mode":"positioned"},"nodes":[],"edges":[]}
    for row in nodes:
        n={k:deepcopy(row[k]) for k in ("id","kind","fill","fontSize","bold","dashed","master","pinId","parent","padding","headerHeight") if k in row}
        n["text"]=elements[row["id"]].content if row["id"] in elements else row["text"]
        # Public containers derive their geometry. Their exact P4 rectangle stays
        # in scene; the unchanged gates compare those real render bytes.
        if row["kind"]!="container":
            n.update(position={"x":row["x"],"y":row["y"]},size={"width":row["w"],"height":row["h"]})
        source["nodes"].append(n)
    for edge in all_edges:
        original={k:deepcopy(v) for k,v in edge.items() if k in _PUBLIC_EDGE_FIELDS}
        # Private constraints remain on the real edge and are checked separately
        # by the P5 Inspector against _p5Topology.constraints. Never fall back to
        # legacy normalization, which would silently strip public lineColor.
        if edge.get("fixedRoute") is not None: original["route"]=deepcopy(edge["fixedRoute"])
        source["edges"].append(original)
    try:
        normalize(deepcopy(source))
    except (GenerationError,ValueError,TypeError) as exc:
        notes.append(AdapterDiagnostic("UNSUPPORTED_GATE_SOURCE","source",
            "Public positioned inspection view cannot express this input: "+str(exc)))
    return RenderScene(geometry,geometry.model_revision,topology,transform,encoded(scene),encoded(source),encoded(provenance),tuple(notes),
                       not any(n.blocking for n in notes))
