"""Read the actually drawn bridge and continuous strand from Microsoft Visio's SVG export."""
from hashlib import sha256
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from .line_jumps import intersections, JUMP_RADIUS, ARROW_CONTACT_TOL
from .geometry import STROKE_WIDTH

NUM = r"[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[Ee][-+]?\d+)?"
# Visio rounds local path coordinates to two decimals in points and page transforms to six digits.
TOL = ARROW_CONTACT_TOL


def transformed(point, transforms):
    x,y = point
    for expression in reversed(transforms):
        ops = re.findall(r"(\w+)\(([^)]+)\)", expression)
        if re.sub(r"\s+", "", expression) != re.sub(r"\s+", "", "".join(f"{k}({v})" for k,v in ops)):
            raise ValueError("Unsupported native SVG transform")
        for kind, raw in reversed(ops):
            v = [float(n) for n in re.findall(NUM,raw)]
            if kind == "translate" and len(v) in (1,2):
                x,y = x+v[0], y+(v[1] if len(v)==2 else 0)
            elif kind == "rotate" and len(v) in (1,3):
                cx,cy = v[1:] if len(v)==3 else (0.,0.)
                a = math.radians(v[0]); c,s = math.cos(a),math.sin(a)
                x,y = cx+(x-cx)*c-(y-cy)*s, cy+(x-cx)*s+(y-cy)*c
            elif kind == "matrix" and len(v)==6:
                a,b,c,d,e,f=v
                x,y=a*x+c*y+e,b*x+d*y+f
            elif kind == "scale" and len(v) in (1,2):
                x,y = x*v[0], y*v[-1]
            else:
                raise ValueError("Unsupported native SVG transform " + kind)
    return x/72,y/72


def rendered_paths(svg, plan):
    root = ET.fromstring(svg)
    groups = {f"edge_{i}":edge["id"] for i,edge in enumerate(plan["edges"],1)}
    trunks = (plan["tree_routing"]["shared_trunks"]
              if "hierarchy" in plan and "tree_routing" in plan else ())
    carriers = {t["carrier"] for t in trunks}
    branches = {key for t in trunks for key in t["connection_ids"]}
    parent = {child:node for node in root.iter() for child in node}
    css = dict(re.findall(r"\.(\w+)\s*\{([^}]+)\}", root.findtext("{*}style","")))
    paths, patterns = {}, {}
    for group in root.findall(".//{*}g"):
        name = group.findtext("{*}title")
        if name not in groups:
            continue
        elements = [item for item in group if item.tag.rsplit("}",1)[-1] in ("line","path")]
        # Visio can export each MoveTo subpath as a separate path, including
        # an empty path for the non-painting anchor of a child branch.
        if len(elements) > 1 and groups[name] in branches:
            attributes = [{k: v for k, v in e.attrib.items() if k != "d"} for e in elements]
            carrier = groups[name] in carriers
            if (len(elements) != (3 if carrier else 2) or
                    any(not e.tag.endswith("}path") or a != attributes[0]
                        for e, a in zip(elements, attributes)) or
                    (not carrier and elements[0].get("d", "").strip()) or
                    any(not e.get("d", "").lstrip().startswith("M") for e in elements[0 if carrier else 1:])):
                raise ValueError("Unexpected Visio tree subpaths")
            elements[0].set("d", " ".join(e.get("d", "") for e in elements))
            elements = elements[:1]
        if len(elements) != 1:
            continue
        item = elements[0]
        style = css.get(item.get("class"),"") + ";" + item.get("style","")
        attrs = dict(part.strip().split(":",1) for part in style.split(";") if ":" in part)
        if (attrs.get("stroke","none")=="none" or float(attrs.get("stroke-opacity",1))==0 or
                float(attrs.get("stroke-width",1))==0 or attrs.get("display")=="none"):
            continue
        dash = attrs.get("stroke-dasharray","none")
        pattern = [] if dash=="none" else [float(n)/72 for n in re.findall(NUM,dash)]
        if (dash!="none" and not pattern) or any(n<=0 for n in pattern):
            raise ValueError("Unsupported Visio connector dash pattern")
        if len(pattern)%2:
            pattern = pattern*2
        patterns[groups[name]] = pattern, float(attrs.get("stroke-dashoffset",0))/72
        chain = []
        node = item
        while node is not None:
            if node.get("transform"):
                chain.append(node.get("transform"))
            node = parent.get(node)
        chain.reverse()
        segments = []
        if item.tag.endswith("}line"):
            x,y = float(item.get("x1","0")),float(item.get("y1","0"))
            target = float(item.get("x2","0")),float(item.get("y2","0"))
            segments.append(("L",transformed((x,y),chain),transformed(target,chain),None))
        else:
            commands = re.findall(r"[A-DF-Za-df-z]|"+NUM, item.get("d",""))
            i = 0; current = None
            while i < len(commands):
                op = commands[i]; count = {"M":2,"L":2,"A":7}.get(op)
                if count is None or i+count >= len(commands):
                    raise ValueError("Unsupported command in Visio connector SVG: " + op)
                values = list(map(float,commands[i+1:i+1+count]))
                point = transformed(values[-2:],chain)
                if op != "M" and current is not None:
                    segments.append((op,current,point,values[:5] if op=="A" else None))
                elif current is not None:
                    # A tree carrier draws stem, bus and its own branch in
                    # separate subpaths. No ink connects the three MoveTo rows.
                    # A non-carrier may retain a zero-ink MoveTo at its glue.
                    if groups[name] not in carriers and (segments or groups[name] not in branches):
                        raise ValueError("Discontinuous native connector path")
                    segments.append(("M", current, point, None))
                current = point
                i += count+1
        paths[groups[name]] = segments
    return paths, patterns


def ink_at(distance, pattern, offset):
    if not pattern:
        return True
    phase = (distance+offset) % sum(pattern)
    for i,size in enumerate(pattern):
        if phase < size:
            return i%2==0
        phase -= size
    return True


def svg_reading(svg, plan):
    edges = plan["edges"]
    if "hierarchy" in plan and "tree_routing" in plan:
        from ._flow_layout import tree_routes
        edges = tree_routes.strokes(plan)
    events = intersections(edges)
    output = {"method":"VISIO_SVG","svgSha256":sha256(svg).hexdigest(),"crossings":[],"extras":[]}
    paths, patterns = rendered_paths(svg,plan)
    # For the supported filled type-4 marker the SVG stroke stops at the base,
    # while the glued endpoint is the tip. Its native triangle is twice as long
    # as its half-width (Visio marker lend4: (2,1), (0,0), (2,-1)).
    arrows = []
    for edge in plan["edges"]:
        segments = paths.get(edge["id"])
        if segments:
            base = segments[-1][2]
            tip = edge["routePoints"][-1]
            size = math.dist(base,tip)
            if TOL < size < .2:
                arrows.append((base,(tip[0]-base[0])/size,(tip[1]-base[1])/size,size))
    def in_arrow(p):
        for base,tx,ty,size in arrows:
            dx,dy = p[0]-base[0],p[1]-base[1]
            along, across = dx*tx+dy*ty, abs(dy*tx-dx*ty)
            if -TOL < along < size+TOL and across < (size-along)/2+TOL:
                return True
        return False
    arcs = {}
    start_distances = {}
    for edge, segments in paths.items():
        position = 0.
        for i,(kind,a,b,params) in enumerate(segments):
            if kind == "M":
                position = 0.
                continue
            start_distances[edge,i] = position
            if kind == "A":
                center = tuple((s+t)/2 for s,t in zip(a,b))
                radius = math.dist(a,b)/2
                # All generated affine transforms preserve lengths; check the two SVG radii
                # against the actual chord to reject ellipses or a decorative rounded corner.
                arc = {"edge":edge, "pointIn":list(center), "radiusIn":radius,
                       "semicircle":2*STROKE_WIDTH-TOL<=radius<=JUMP_RADIUS+TOL and
                           all(abs(v/72-radius)<=TOL for v in params[:2])}
                length = math.pi*radius
                samples = [j/64 for j in range(65) if ink_at(position+j/64*length,*patterns[edge])]
                arc["maxPaintedBowIn"] = max((radius*math.sin(math.pi*t) for t in samples),default=0.)
                arc["paintedFraction"] = len(samples)/65
                hx,hy=(b[0]-a[0])/2,(b[1]-a[1])/2
                side = 1 if params[4] else -1
                arc["arrowContact"] = any(in_arrow((center[0]-math.cos(math.pi*t)*hx+side*math.sin(math.pi*t)*hy,
                                                    center[1]-math.cos(math.pi*t)*hy-side*math.sin(math.pi*t)*hx))
                                          for t in samples)
                arcs[edge,i]=arc
                position += length
            else:
                position += math.dist(a,b)
    used = set()
    for h,v,pt in events:
        ids = [h[0]["id"],v[0]["id"]]
        event = {"edges":ids,"pointIn":list(pt),"status":"FAIL","bridge":None,"under":None}
        output["crossings"].append(event)
        if any(key not in paths for key in ids):
            event.update(status="UNKNOWN",reason="MISSING_RENDERED_CONNECTOR")
            continue
        matches=[(key,arc) for key,arc in arcs.items() if key[0] in ids and math.dist(arc["pointIn"],pt)<=TOL]
        if len(matches) != 1 or not matches[0][1]["semicircle"]:
            event["reason"]="MISSING_OR_AMBIGUOUS_BRIDGE"
            continue
        key,arc = matches[0]
        bridge = key[0]; under = next(e for e in ids if e!=bridge)
        # A real crossing uses the interior of a straight drawn segment on the other connector.
        radius=arc["radiusIn"]
        through_axis = 1 if under==ids[1] else 0
        straight = next(((i,a) for i,(k,a,b,_) in enumerate(paths[under]) if
                    k=="L" and abs(a[1-through_axis]-pt[1-through_axis])<=TOL and
                    abs(b[1-through_axis]-pt[1-through_axis])<=TOL and
                    min(a[through_axis],b[through_axis])+STROKE_WIDTH-TOL<pt[through_axis]<
                    max(a[through_axis],b[through_axis])-STROKE_WIDTH+TOL),None)
        clear = straight is not None
        used.add(key)
        event.update(bridge=bridge,under=under,radiusIn=radius,straightUnder=clear,
                     bridgeDashIn=patterns[bridge][0],underDashIn=patterns[under][0],
                     maxPaintedBowIn=arc["maxPaintedBowIn"], paintedArcFraction=arc["paintedFraction"],
                     arrowContact=arc["arrowContact"])
        if straight:
            i,a = straight
            event["underInkAtCenter"] = ink_at(start_distances[under,i]+math.dist(a,pt),*patterns[under])
        if arc["arrowContact"]:
            event["reason"]="ARC_TOUCHES_ARROW"
        elif not clear:
            event["reason"]="UNDER_STRAND_NOT_CONTINUOUS"
        elif arc["maxPaintedBowIn"] < STROKE_WIDTH:
            event["reason"]="INSUFFICIENT_VISIBLE_ARC"
        elif not event["underInkAtCenter"]:
            event["reason"]="UNDER_STRAND_DASH_GAP_AT_CROSSING"
        else:
            event["status"]="PASS"
    output["extras"] = [arc for key,arc in arcs.items() if key not in used]
    return output


def inspect_page(page,plan, *, evidence_path=None):
    with TemporaryDirectory(prefix="visio-line-jumps-") as temp:
        drawing = Path(evidence_path) if evidence_path else Path(temp)/"page.svg"
        try:
            page.Export(str(drawing))
            result = svg_reading(drawing.read_bytes(),plan)
            if evidence_path:
                result["svgPath"] = str(drawing)
            return result
        except Exception as error:
            return {"method":"VISIO_SVG","error":str(error),"crossings":[],"extras":[]}
