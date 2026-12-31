"""Delivery decisions for a single final drawing, independent of layout search."""
import hashlib
import hmac
import io
import json
import math
import re
import secrets
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile

from .containers import hierarchy, related
from .contracts import load, normalize
from .edge_labels import label_obstruction, nearest_track, route_tracks, ownership_class
from .errors import GenerationError
from .geometry import EPS, STROKE_WIDTH, bounds, effective_route, in_page, intersects, proper_crossing
from .package_check import NS, cells, check_package, checked_xml, text_value
from .page_fit import DEFAULT_MINIMUM_PT, content_bounds
from .plan_routes import on_track, overlap
from .routing import detour_review
from .scene import route_checks, text_obstacles, visual_spacing
from .text_layout import TEXT_MARGIN, VERTICAL_MARGIN, WindowsFont, source_text

VERSION = "visio.delivery-gate/1.1"
RULES = (
    ("G1.1","Business objects, text, visible groups and native membership"),
    ("G1.2","Exactly the requested directed relationships and visible labels"),
    ("G2.1","Final canvas bounds, containment, overlap and specified clearance"),
    ("G2.2","Connector versus forbidden shapes, headings and labels"),
    ("G3.1","Effective minimum point size at the requested delivery scale"),
    ("G3.2","Text fits native frames, authored content and hard breaks survive"),
    ("G3.3","Visible foreground and background contrast"),
    ("G4.1","Correct glue, port direction and orthogonal geometry"),
    ("G4.2","Independent tracks, visible native line jumps, clearance and label attribution"),
    ("G4.3","Measured path length and detour advisories"),
    ("G5.1","ZIP, package relationships, final shape properties and geometry"),
    ("G5.2","Desktop open, save, reopen, editable shape and retained glue"),
)
# Only trusted application code can attest observations. This is a process-local
# integrity boundary for JSON inputs and receipts, not a sandbox for Python code.
_KEY = secrets.token_bytes(32)
_NATIVE_FIELDS = ("status","scope","sourceSha256","savedSha256","opened","afterSave","reopened",
                  "stage","fontVerification","visioVersion","move","error","errorCode","errorLocation")

def _signature(record):
    data = json.dumps([record.get(k) for k in _NATIVE_FIELDS], sort_keys=True, allow_nan=False,
                      ensure_ascii=False, separators=(",",":")).encode()
    return hmac.new(_KEY, data, hashlib.sha256).hexdigest()

def _attest_native(record):
    record["_gateAttestation"] = _signature(record)
    return record

def _native_record(callback, path, digest, scene):
    if callback is None:
        return None, ("UNKNOWN","NATIVE_NOT_RUN","Desktop Visio evidence is required")
    try:
        result = callback(path)
        if not isinstance(result, dict) or not hmac.compare_digest(str(result.get("_gateAttestation","")), _signature(result)):
            return None, ("UNKNOWN","UNTRUSTED_NATIVE","Native measurements lack current-process provenance")
        if result.get("sourceSha256","").lower() != digest:
            return None, ("UNKNOWN","STALE_NATIVE","Native evidence identifies different bytes")
        if result.get("status") != "PASS":
            stage = result.get("stage","environment")
            # A COM, file-system or desktop availability error is not proof the drawing is broken.
            status = "FAIL" if result.get("errorCode") == "DRAWING_MISMATCH" or (
                stage in ("open","saved","reopen","move","glue-after-move","reopen-edited-copy")
                and "ValueError:" in str(result.get("errorLocation",""))
                and "source was modified" not in str(result.get("error","")).lower()) else "UNKNOWN"
            return None, (status,"NATIVE_CHECK_"+status,stage+" / "+str(result.get("error","")))
        if result.get("scope")!="Desktop Visio COM" or result.get("stage")!="finished" or not result.get("visioVersion") or not re.fullmatch(r"[0-9a-fA-F]{64}",result.get("savedSha256","")):
            return None, ("UNKNOWN","INCOMPLETE_NATIVE","Missing desktop identity, save or completion evidence")
        if result.get("fontVerification") != "PASS":
            return None, ("UNKNOWN","NATIVE_FONT_UNVERIFIED","Font-family observation alone does not verify fonts")
        expected_links = 2*len(scene["edges"])
        expected_shapes = (len(scene["nodes"]) + len(scene["edges"]) + len(scene.get("groups",[]))
                           + bool(scene["page"].get("title")) + sum(bool(e.get("label") and e.get("text")) for e in scene["edges"]))
        if scene.get("swimlanes"):
            expected_shapes += 1+len(scene["swimlanes"])
        for phase in ("opened","afterSave","reopened"):
            reading = result.get(phase,{})
            if (reading.get("shapes")!=expected_shapes or reading.get("connects")!=expected_links
                    or reading.get("routeVertices")!=sum(len(e["routePoints"]) for e in scene["edges"])
                    or not isinstance(reading.get("texts"),list) or not isinstance(reading.get("pageIn"),list)):
                return None, ("UNKNOWN","INCOMPLETE_NATIVE",phase+" measurements are incomplete or for another plan")
        move = result.get("move",{})
        if move.get("node") not in {n["id"] for n in scene["nodes"]} or not math.isclose(math.dist([0,0], move.get("actualNodeDeltaIn",[0,0])),math.hypot(.18,.12),abs_tol=.001):
            return None, ("UNKNOWN","EDIT_UNVERIFIED","A measured representative node movement is required")
        if not move.get("editSavedReopened") or not re.fullmatch(r"[0-9a-fA-F]{64}",move.get("editedSha256","")):
            return None, ("UNKNOWN","EDIT_PERSISTENCE_UNVERIFIED","Saving and reopening the edited copy is required")
        if expected_links and (move.get("endpointStatus")!="PASS" or not move.get("checkedEndpoints")
                               or len(move.get("endpoints",[]))!=move["checkedEndpoints"]):
            return None, ("UNKNOWN","GLUE_EDIT_UNVERIFIED","Moving a connected shape must preserve its glued endpoints")
        return result, None
    except Exception as exc:
        return None, ("UNKNOWN","NATIVE_UNAVAILABLE",str(exc))

def _normal_text(value):
    return source_text(value or "").replace("\r\n","\n").replace("\r","\n")

def _matches_text(authored, visible):
    """Keep every character and authored line break, allowing additional soft breaks."""
    authored, visible = _normal_text(authored), _normal_text(visible)
    if authored.replace("\n","") != visible.replace("\n",""):
        return False
    def breaks(text):
        offset, result = 0, Counter()
        for char in text:
            if char=="\n":
                result[offset]+=1
            else:
                offset+=1
        return result
    return not (breaks(authored) - breaks(visible))

def _source(source):
    data = load(source)
    lane_defs = data.get("lanes") or data.get("swimlanes") or data.get("layout",{}).get("lanes")
    if lane_defs:
        from .swimlane_layout import _normalize_logical_inputs
        business, lanes, _ = _normalize_logical_inputs(data,None)
        return business,lanes,False
    business, _, legacy = normalize(data)
    return business,[],legacy

def _severity(check):
    return "Blocker" if check.startswith(("G1.","G5.")) or check=="G4.1" else "Critical"

class _Checks:
    def __init__(self):
        self.rows = {key:{"id":key,"status":"UNKNOWN","evidence":[]} for key,_ in RULES}
        self.defects = []
    def done(self,key):
        if not self.rows[key]["evidence"]:
            self.rows[key]["status"]="PASS"
    def issue(self,key,status,code,location,**details):
        item = {"check":key,"code":code,"location":str(location),"status":status,**details}
        if status=="FAIL":
            item["severity"]=_severity(key)
        self.defects.append(item)
        self.rows[key]["evidence"].append(len(self.defects)-1)
        if self.rows[key]["status"]!="FAIL":
            self.rows[key]["status"]=status
    def result(self,digest,metrics):
        def summary(states):
            return "FAIL" if "FAIL" in states else "UNKNOWN" if "UNKNOWN" in states else "PASS"
        groups = {}
        for k in ("G1","G2","G3","G4","G5"):
            rows=[v for key,v in self.rows.items() if key.startswith(k+".")]
            groups[k]={"status":summary([row["status"] for row in rows]),"checks":rows}
        status=summary([x["status"] for x in groups.values()])
        advisories=[{"check":"G4.3","severity":"Minor","code":"CONSTRAINED_DETOUR","location":d["id"],"measurement":d}
                    for d in metrics.get("constrainedDetours",[])]
        advisories.extend({"check":"G4.3","severity":"Minor","code":"SEVERE_DETOUR","location":d["id"],"measurement":d}
                          for d in metrics.get("severeDetours",[]))
        return {"version":VERSION,"status":status,"deliverable":status=="PASS","advisories":advisories,
                "decision":{"PASS":"ACCEPT","FAIL":"REPAIR","UNKNOWN":"VERIFY"}[status],
                "sha256":digest,"groups":groups,"defects":self.defects,"metrics":metrics}

def _structure(c, original, lanes, scene, page, shapes, native, color_fill, metrics):
    requested_page=original.get("page",{})
    if requested_page.get("splitCount",1)>1:
        c.issue("G1.1","FAIL","REQUIRED_PAGE_SET_INCOMPLETE","page.splitCount",
                expected=requested_page["splitCount"],actual=1)
    if requested_page.get("paperOrientation") and requested_page["paperOrientation"] != scene.get("page_fit",{}).get("orientation"):
        c.issue("G2.1","FAIL","PAPER_ORIENTATION_CHANGED","page.paperOrientation")
    if not (scene.get("_localLayout") or {}).get("fold",{}).get("status")=="folded":
        for axis in ("width","height"):
            if axis in requested_page and not math.isclose(scene["page"][axis],requested_page[axis],abs_tol=1e-6):
                c.issue("G2.1","FAIL","FIXED_CANVAS_DIMENSION","page."+axis,expected=requested_page[axis],actual=scene["page"][axis])
    nodes={n["id"]:n for n in scene["nodes"]}
    original_nodes={n["id"]:n for n in original["nodes"]}
    planned_edges={e["id"]:e for e in scene["edges"]}
    if original_nodes.keys()!=nodes.keys() or len(nodes)!=len(scene["nodes"]):
        c.issue("G1.1","FAIL","NODE_SET","nodes",expected=sorted(original_nodes),actual=sorted(nodes))
    wanted_groups=original.get("layout",{}).get("groups",[])
    groups={g["id"]:g for g in scene.get("groups",[])}
    if set(groups)!={g["id"] for g in wanted_groups}:
        c.issue("G1.1","FAIL","GROUP_SET","groups")
    expected={}
    if bool(original.get("page",{}).get("title")) != ("diagram_title" in shapes):
        c.issue("G1.1","FAIL","UNEXPECTED_OR_MISSING_TITLE","diagram_title")
    if original.get("page",{}).get("title"):
        expected["diagram_title"]=original["page"]["title"]
    for n in original_nodes.values():
        name="node_"+n["id"]
        expected[name]=n.get("text","")+("\n"+n["detail"] if n.get("detail") else "")
        planned=nodes.get(n["id"],{})
        if not lanes:
            use_color=original.get("page",{}).get("colorFill",True) if color_fill=="spec" else color_fill=="on"
            if "fill" in n or not use_color:
                actual=(planned.get("fill") or "#FFFFFF").upper()
                wanted=(n.get("fill") or "#FFFFFF").upper() if use_color else "#FFFFFF"
                if actual!=wanted:
                    c.issue("G5.1","FAIL","REQUIRED_FILL",name,expected=wanted,actual=actual)
            for key in ("dashed","bold","master","fontSize","detailFontSize"):
                if key in n and n[key] != planned.get(key):
                    c.issue("G5.1","FAIL","REQUIRED_SHAPE_PROPERTY",name+"."+key,expected=n[key],actual=planned.get(key))
            for field,axes in (("position",("x","y")),("size",("width","height"))):
                for axis in axes:
                    if axis in n.get(field,{}):
                        target={"width":"w","height":"h"}.get(axis,axis)
                        if not math.isclose(n[field][axis],planned.get(target,math.inf),abs_tol=1e-6):
                            c.issue("G2.1","FAIL","FIXED_SHAPE_GEOMETRY",name+"."+axis,expected=n[field][axis],actual=planned.get(target))
        if n.get("parent")!=planned.get("parent") or n.get("kind","box")!=planned.get("kind"):
            c.issue("G1.1","FAIL","NODE_KIND_OR_PARENT",name)
    for g in wanted_groups:
        expected["group_"+g["id"]]=g.get("title","")
        actual=groups.get(g["id"],{})
        if set(g["members"])!=set(actual.get("members",[])) or any(not _encloses(actual,nodes[n]) for n in g["members"] if n in nodes and "w" in actual):
            c.issue("G1.1","FAIL","GROUP_MEMBERS",g["id"])
    for name,txt in expected.items():
        if name not in shapes or not _matches_text(txt,text_value(shapes[name])):
            c.issue("G1.1","FAIL","MISSING_OR_CHANGED_TEXT",name,expected=txt,actual=text_value(shapes[name]) if name in shapes else None)
    if lanes or scene.get("swimlanes"):
        if not lanes:
            c.issue("G1.1","UNKNOWN","LANE_REQUIREMENTS_MISSING","swimlanes")
        readings=(native or {}).get("reopened",{}).get("swimlanes")
        if not readings:
            c.issue("G1.1","UNKNOWN","NATIVE_LANE_MEMBERSHIP","swimlanes")
        elif lanes:
            wanted=[(x["id"],x["title"],sorted(x["members"])) for x in lanes]
            actual=[(x["id"],x["title"],sorted(x["members"])) for x in readings]
            if actual!=wanted:
                c.issue("G1.1","FAIL","LANE_MEMBERSHIP","swimlanes",expected=wanted,actual=actual)
    c.done("G1.1")
    originals={e["id"]:e for e in original["edges"]}
    if set(originals)!=set(planned_edges) or len(planned_edges)!=len(scene["edges"]):
        c.issue("G1.2","FAIL","EDGE_SET","edges",expected=sorted(originals),actual=sorted(planned_edges))
    links=defaultdict(list)
    for link in page.findall("v:Connects/v:Connect",NS):
        links[(link.get("FromSheet"),link.get("FromCell"))].append(link.get("ToSheet"))
    expected_ends = {}
    for i,edge in enumerate(scene["edges"],1):
        e=originals.get(edge["id"])
        if not e:
            continue
        name=f"edge_{i}"
        line=shapes.get(name)
        if line is None:
            c.issue("G1.2","FAIL","MISSING_CONNECTION",edge["id"])
            continue
        for side,cell in (("from","BeginX"),("to","EndX")):
            node=shapes.get("node_"+e[side])
            expected_ends[line.get("ID"),cell] = node.get("ID") if node is not None else None
            if node is None or links[line.get("ID"),cell]!=[node.get("ID")] or edge[side]!=e[side]:
                c.issue("G1.2","FAIL","CONNECTION_ENDPOINT",edge["id"]+"."+side,expected=e[side])
                c.issue("G4.1","FAIL","GLUE_ENDPOINT",edge["id"]+"."+side,expected=e[side])
        fixed=e.get("route") or e.get("fixedRoute")
        if fixed is not None and fixed!=edge.get("routePoints"):
            c.issue("G4.1","FAIL","EXPLICIT_ROUTE_CHANGED",edge["id"])
        for k in ("lineColor","dashed","fontSize","bold"):
            if k in e and e[k]!=edge.get(k) and not lanes:
                c.issue("G5.1","FAIL","REQUIRED_EDGE_PROPERTY",edge["id"]+"."+k,expected=e[k],actual=edge.get(k))
        for k in ("fromPort","toPort","fromFraction","toFraction","role"):
            if k in e and e[k] != edge.get(k,.5 if k.endswith("Fraction") else None) and not lanes:
                c.issue("G4.1","FAIL","EXPLICIT_EDGE_PROPERTY",edge["id"]+"."+k,expected=e[k],actual=edge.get(k))
        label=shapes.get(f"edge_label_{i}")
        rendered=text_value(label) if label is not None else text_value(line)
        if not _matches_text(e.get("text",""),rendered):
            c.issue("G1.2","FAIL","EDGE_TEXT",edge["id"])
    extra = {key:targets for key,targets in links.items() if key not in expected_ends}
    if extra:
        c.issue("G4.1","FAIL","UNREQUESTED_GLUE","page",
                links=[{"sheet":key[0],"cell":key[1],"targets":targets} for key,targets in extra.items()])
    correct = sum(links[key] == [target] and target is not None for key,target in expected_ends.items())
    metrics.update(verifiedBusinessEndpoints=correct, missingOrWrongEndpoints=2*len(originals)-correct,
                   unexpectedGlueCount=sum(map(len,extra.values())))
    c.done("G1.2")

def _encloses(outer,inner):
    return all(inner[a]>=outer[a]-EPS and inner[a]+inner[b]<=outer[a]+outer[b]+EPS
               for a,b in (("x","w"),("y","h")))


def _check_jump(c, first, second, point, observations, phase):
    """Consume exactly one attested observation for this crossing on the reopened drawing."""
    pair = {first, second}
    matches = [row for row in observations if set(row.get("edges", ())) == pair
               and len(row.get("pointIn", ())) == 2 and math.dist(point, row["pointIn"]) <= 1e-4]
    if len(matches) == 1:
        row = matches[0]
        observations.remove(row)
        if (row.get("status") == "PASS" and {row.get("bridge"), row.get("under")} == pair
                and row.get("straightUnder") is True and row.get("radiusIn",0) > 0
                and row.get("underInkAtCenter") is True and row.get("arrowContact") is False
                and row.get("maxPaintedBowIn",0) >= STROKE_WIDTH):
            return row["bridge"]
        if (row.get("status") == "FAIL" or row.get("underInkAtCenter") is False
                or row.get("arrowContact") is True):
            c.issue("G4.2","FAIL","CROSSING_JUMP_NOT_VISIBLE",first,other=second,pointIn=point,phase=phase,observation=row)
            return None
    c.issue("G4.2","UNKNOWN","CROSSING_JUMP_UNVERIFIED",first,other=second,pointIn=point,phase=phase)
    return None


def _track_quality(c, original, scene, metrics, native, widths):
    from .routing import shared_axis, shared_glued_endpoint, track_pitch
    tree = "hierarchy" in scene and "tree_routing" in scene
    if tree:
        from ._flow_layout import tree_routes
        edges = tree_routes.strokes(scene)
        permitted_contact = tree_routes.junction
    else:
        edges = scene["edges"]
        permitted_contact = shared_glued_endpoint
    # A carrier owns distinct strokes with the same business ID. Compare
    # physical tracks by object identity and use the ID for native evidence.
    tracks = []
    for edge in edges:
        run = dict(edge, lineWidthIn=widths.get(edge["id"], STROKE_WIDTH))
        points = effective_route(edge["routePoints"])
        tracks.extend((run,i,a,b) for i,(a,b) in enumerate(zip(points,points[1:])))
    observed = {}
    for phase in ("opened","reopened"):
        report = (native or {}).get(phase, {}).get("lineJumps", {})
        svg_verified = report.get("method") == "VISIO_SVG" and re.fullmatch(r"[a-f0-9]{64}",report.get("svgSha256",""))
        observed[phase] = list(report.get("crossings", ())) if svg_verified else []
        if report.get("extras"):
            c.issue("G4.2","FAIL","UNMATCHED_NATIVE_JUMP","page",phase=phase,observations=report["extras"])
        if report.get("error"):
            c.issue("G4.2","UNKNOWN","NATIVE_JUMP_REVIEW_UNAVAILABLE","page",phase=phase,reason=report["error"])
    crossed = jumped = overlaps = spacing = 0
    merged = set()
    group_spacing = original.get("routing", {}).get("minSpacing", .12)
    for (left,i,a,b),(right,j,p,q) in combinations(tracks,2):
        first, second = left["id"], right["id"]
        if left is right:
            if overlap(a,b,p,q) or (j > i+1 and proper_crossing(a,b,p,q)):
                c.issue("G4.1","FAIL","SELF_OVERLAP_OR_CROSSING",first,segments=[i,j])
            continue
        if proper_crossing(a,b,p,q):
            point = [a[0],p[1]] if abs(a[0]-b[0]) <= EPS else [p[0],a[1]]
            crossed += 1
            sides = [_check_jump(c,first,second,point,events,phase) for phase,events in observed.items()]
            if all(sides):
                if sides[0] == sides[1]:
                    jumped += 1
                else:
                    c.issue("G4.2","FAIL","JUMP_SIDE_CHANGED_ON_REOPEN",first,other=second,pointIn=point)
            continue
        axis = shared_axis(a,b,p,q)
        if axis is not None:
            gap = abs(a[axis]-p[axis])
            required = track_pitch(left,right,group_spacing)
            if gap + EPS < required:
                coincident = gap <= EPS
                overlaps += coincident
                spacing += 1
                c.issue("G4.2","FAIL","COLLINEAR_OVERLAP" if coincident else "PARALLEL_TRACK_CLEARANCE",
                        first,other=second,segments=[i,j],centerGapIn=gap,requiredIn=required)
            continue
        # Non-orthogonal legacy connections are checked by their native profile.
        if any(abs(u[0]-v[0]) > EPS and abs(u[1]-v[1]) > EPS for u,v in ((a,b),(p,q))):
            continue
        for point,x,y in ((a,p,q),(b,p,q),(p,a,b),(q,a,b)):
            if not on_track(point,x,y):
                continue
            if permitted_contact(left,right,point):
                merged.add(tuple(point))
            else:
                c.issue("G4.2","FAIL","TRACK_VERTEX_CONTACT",first,other=second,pointIn=point)
            break
    for phase,extras in observed.items():
        if extras:
            c.issue("G4.2","FAIL","UNMATCHED_NATIVE_JUMP","page",phase=phase,observations=extras)
    metrics.update(crossingCount=crossed, lineJumpCount=jumped, unverifiedOrMissingJumps=crossed-jumped,
                   collinearOverlapCount=overlaps, parallelSpacingViolations=spacing, sharedNodeContacts=len(merged))


def _geometry(c, original, scene, metrics, legacy, native=None, widths=None):
    page=scene["page"]
    ns,_,_,ancestors=hierarchy(scene)
    nodes=list(ns.values())
    authored={n["id"]:n for n in original["nodes"]}
    original_edges={e["id"]:e for e in original["edges"]}
    l,t,r,b=content_bounds(scene)
    if min(l,t)<-EPS or r>page["width"]+EPS or b>page["height"]+EPS:
        c.issue("G2.1","FAIL","OUTSIDE_CANVAS","page",contentBoundsIn=[l,t,r,b],canvasIn=metrics["canvasIn"])
    for lane in scene.get("swimlanes",[]):
        l,t,r,b=lane["printableBoundsIn"]
        if min(l,t)<-EPS or r>page["width"]+EPS or b>page["height"]+EPS:
            c.issue("G2.1","FAIL","LANE_OUTSIDE_CANVAS",lane["id"],boundsIn=[l,t,r,b])
    overlap_count=0
    # The legacy solver applies minGap to placement_ok only after an actual
    # trial move or fold. It checks unrelated pairs across that trial drawing.
    # A requested, skipped fold / rejected move imposes no new drawing-wide gap.
    local=original.get("localLayout",{})
    trial=scene.get("_localLayout") or {}
    enforced=0.
    if trial.get("fold",{}).get("status")=="folded" and local.get("fold"):
        enforced=local["fold"].get("minGap",.15)
    elif trial.get("moves") and local.get("adjust"):
        enforced=local["adjust"].get("minGap",.15)
    for a,b in combinations(nodes,2):
        if related(a,b,ancestors):
            outer,inner=(a,b) if a["id"] in ancestors[b["id"]] else (b,a)
            if not _encloses(outer,inner):
                c.issue("G2.1","FAIL","CONTAINER_BOUNDS",inner["id"],container=outer["id"])
            continue
        if intersects(a,b):
            overlap_count+=1
            specified=all(any(k in authored.get(n["id"],{}) for k in ("x","position")) for n in (a,b))
            code="FIXED_POSITIONS_CONFLICT_WITH_NONOVERLAP" if specified else "UNRELATED_NODE_OVERLAP"
            c.issue("G2.1","FAIL",code,a["id"],other=b["id"],boundsIn=[bounds(a),bounds(b)])
        else:
            gap=max(max(a[k],b[k])-min(a[k]+a[s],b[k]+b[s]) for k,s in (("x","w"),("y","h")))
            stroke=STROKE_WIDTH*sum(n.get("kind")!="text" for n in (a,b))/2
            if gap+EPS<max(enforced,stroke):
                c.issue("G2.1","FAIL","NODE_SAFETY_GAP",a["id"],other=b["id"],actualIn=gap,requiredIn=max(enforced,stroke))
    metrics["nodeOverlapCount"]=overlap_count
    title=page.get("_title")
    for n in nodes:
        if title and intersects(title,n):
            c.issue("G2.1","FAIL","TITLE_OVERLAP",n["id"])
    c.done("G2.1")
    blockers=text_obstacles(scene)
    tracks=route_tracks(scene["edges"])
    labels=[]
    for e in scene["edges"]:
        try:
            route=e if legacy or not e.get("_legacySegment") else dict(e,_legacySegment=False)
            route_checks(route,ns,blockers,page,check_border=not legacy and not original_edges.get(e["id"],{}).get("route"))
        except GenerationError as exc:
            code=exc.diagnostic["code"]
            key="G2.2" if code in ("ROUTE_NODE_CROSSING","ROUTE_BORDER_OVERLAP") else "G4.1"
            c.issue(key,"FAIL",code,e["id"],diagnostic=exc.diagnostic)
        label=e.get("label") or e.get("_inlineLabel")
        if label and e.get("text"):
            other_tracks=tracks if e.get("label") else [x for x in tracks if x[0]!=e["id"]]
            obstruction,other=label_obstruction(label,page,blockers+labels,other_tracks,lambda:None) or (None,None)
            if obstruction:
                c.issue("G2.2","FAIL","LABEL_"+obstruction.upper(),e["id"],other=other,boundsIn=bounds(label))
            labels.append(dict(label,id=e["id"]))
            own_segments=[(a,b) for who,a,b in tracks if who==e["id"]]
            neighbors=[(a,b) for who,a,b in tracks if who!=e["id"]]
            if neighbors:
                own_distance=nearest_track(label,own_segments,lambda:None)
                other_distance=nearest_track(label,neighbors,lambda:None)
                relation=ownership_class(own_distance,other_distance)
                if relation != "OWN_CLOSER":
                    c.issue("G4.2","UNKNOWN","AMBIGUOUS_LABEL",e["id"],boundsIn=bounds(label),
                            ownershipClass=relation,deltaMm=(other_distance-own_distance)*25.4)
    c.done("G2.2")
    c.done("G4.1")
    _track_quality(c, original, scene, metrics, native, widths or {})
    for issue in visual_spacing(scene,original_edges)["issues"]:
        c.issue("G4.2","FAIL",issue["type"],issue["edgeId"],measurement=issue)
    c.done("G4.2")
    detours=detour_review(scene["edges"],original_edges)
    metrics["severeDetours"]=detours["severeDetours"]
    metrics["severeDetourCount"]=len(detours["severeDetours"])
    metrics["constrainedDetours"]=detours["constrainedDetours"]
    c.done("G4.3")

def _text_shapes(scene):
    page=scene["page"]
    if page.get("_title"):
        yield "diagram_title",page["_title"],page["_title"]
    for node in scene["nodes"]:
        if node.get("text") or node.get("detail"):
            yield "node_"+node["id"],node,node.get("_textFrame")
    for group in scene.get("groups",[]):
        yield "group_"+group["id"],dict(group,bold=True),group.get("_textFrame")
    for i,e in enumerate(scene["edges"],1):
        if e.get("text"):
            yield ("edge_label_" if e.get("label") else "edge_")+str(i),dict(e,fontSize=e.get("fontSize",10)),e.get("label") or e.get("_inlineLabel")

def _scale(scene, width, height):
    page,fit=scene["page"],scene.get("page_fit",{})
    original_targets=fit.get("display_target_mm") or (None,None)
    ratios=[limit/(page[k]*25.4)
            for target in (original_targets,(width,height))
            for limit,k in zip(target,("width","height")) if limit is not None]
    if all(value is None for value in original_targets):
        ratios.append(1.)
    if fit.get("tier")=="OVERSIZED_SCALED":
        from .page_fit import paper_size
        paper=paper_size(fit["orientation"])
        ratios.extend((limit-2*fit["margin_in"])/page[k] for limit,k in zip(paper,("width","height")))
    if not all(isinstance(r,(int,float)) and math.isfinite(r) and r>0 for r in ratios):
        raise ValueError("Invalid physical display target")
    return min(ratios,default=1.)

def _luminance(color):
    if not isinstance(color,str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}",color):
        return None
    values=[int(color[i:i+2],16)/255 for i in (1,3,5)]
    return sum(w*(v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4) for w,v in zip((.2126,.7152,.0722),values))

def _color(shape,name):
    cell=cells(shape).get(name)
    if cell is None or cell.get("F") not in (None,"Inh"):
        return None
    return cell.get("V")

def _background(shape,frame,scene,shapes,palette):
    # Visio indexes opaque text backing colors one above the document palette.
    # Consult actual custom entries first; default reserved entries 0/1 are black/white.
    text_bg=_color(shape,"TextBkgnd")
    if text_bg not in (None,"0","255"):
        if _color(shape,"TextBkgndTrans") not in (None,"0"):
            return None
        if text_bg.isdecimal():
            return palette.get(int(text_bg)-1)
        return None
    pattern=_color(shape,"FillPattern")
    if pattern=="1":
        return _color(shape,"FillForegnd") if _color(shape,"FillForegndTrans") in ("0",None) else None
    if pattern!="0" or frame is None:
        return None
    # Transparent title/label over a solid container/group inherits the visible
    # backing shape. Only wholly contained frames have a uniform background.
    backing="#FFFFFF"
    regions={"group_"+g["id"]:g for g in scene.get("groups",[])}
    regions.update({"node_"+n["id"]:n for n in scene["nodes"]})
    for key,other in shapes.items():
        if other is shape:
            break
        box=regions.get(key)
        if box and intersects(frame,box):
            if not _encloses(box,frame) or _color(other,"FillPattern")!="1":
                return None
            backing=_color(other,"FillForegnd")
    for lane in scene.get("swimlanes",[]):
        left,top,right,bottom=lane["printableBoundsIn"]
        box={"x":left,"y":top,"w":right-left,"h":bottom-top}
        if not intersects(frame,box):
            continue
        if not _encloses(box,frame):
            return None
        header=lane["headingFrameIn"]  # Native frame coordinates are bottom-up.
        head={"x":header[0],"y":scene["page"]["height"]-header[3],"w":header[2]-header[0],"h":header[3]-header[1]}
        if intersects(frame,head):
            return None
        parts=shapes["lane_"+lane["id"]].findall("v:Shapes/v:Shape",NS)
        bodies=[part for part in parts if not text_value(part) and _color(part,"FillPattern")=="1"]
        if len(bodies)!=1 or _color(bodies[0],"FillForegndTrans") not in ("0",None):
            return None
        backing=_color(bodies[0],"FillForegnd")
    return backing

def _readability(c,scene,shapes,native,metrics,minimum,width,height,palette):
    scale=_scale(scene,width,height)
    floor=max(DEFAULT_MINIMUM_PT,minimum or 0,scene.get("page_fit",{}).get("target_font_pt") or 0)
    points=[]
    composition=(native or {}).get("reopened",{}).get("textComposition",{})
    clipped=set()
    missing_fit=False
    try:
        with WindowsFont(scene["fontFamily"]) as font:
            for name,item,frame in _text_shapes(scene):
                shape=shapes[name]
                fg_bg=_luminance(_background(shape,frame,scene,shapes,palette))
                if _color(shape,"HideText") not in (None,"0"):
                    c.issue("G3.2","FAIL","HIDDEN_TEXT",name)
                rows=shape.findall("v:Section[@N='Character']/v:Row",NS)
                for row in rows:
                    pt=_color(row,"Size")
                    if pt is None:
                        c.issue("G3.1","UNKNOWN","INHERITED_TYPE_SIZE",name)
                    else:
                        actual=float(pt)*72*scale
                        points.append(actual)
                        if actual+1e-6<floor:
                            c.issue("G3.1","FAIL","BELOW_FONT_FLOOR",name,actualPt=actual,requiredPt=floor)
                    fg=_luminance(_color(row,"Color"))
                    opacity=_color(row,"ColorTrans")
                    if opacity=="1":
                        c.issue("G3.3","FAIL","INVISIBLE_TEXT",name)
                    elif opacity not in (None,"0"):
                        fg=None
                    if fg is None or fg_bg is None:
                        c.issue("G3.3","UNKNOWN","UNRESOLVED_COLORS",name)
                    else:
                        ratio=(max(fg,fg_bg)+.05)/(min(fg,fg_bg)+.05)
                        bold=int(_color(row,"Style") or 0)&1
                        required=3. if pt is not None and float(pt)*72*scale+1e-6 >= (14 if bold else 18) else 4.5
                        if ratio<required:
                            c.issue("G3.3","FAIL","LOW_TEXT_CONTRAST",name,actualRatio=ratio,requiredRatio=required)
                if not rows:
                    c.issue("G3.1","UNKNOWN","INHERITED_TEXT_RUNS",name)
                    c.issue("G3.3","UNKNOWN","INHERITED_TEXT_RUNS",name)
                if not frame:
                    c.issue("G3.2","UNKNOWN","TEXT_FRAME_UNAVAILABLE",name)
                    missing_fit=True
                    continue
                total_h=2*VERTICAL_MARGIN
                required_w=0.
                for key,pt,bold in (("text",item.get("fontSize",11),item.get("bold",False)),("detail",item.get("detailFontSize",10),False)):
                    if not item.get(key):
                        continue
                    lines=_normal_text(item[key]).split("\n")
                    measured=[font.measure(line,pt,bold) for line in lines]
                    total_h+=len(lines)*max(h for w,h in measured)
                    required_w=max(required_w,max(w for w,h in measured)+2*TEXT_MARGIN)
                    for line in lines:
                        missing=font.check_glyphs(line,pt,bold)
                        if missing:
                            c.issue("G3.2","FAIL","MISSING_GLYPH",name,glyph=missing)
                            break
                if item.get("_verticalText"):
                    required_w,total_h=total_h,required_w
                    if _color(shape,"TextDirection")!="1" or (native and composition.get(name,{}).get("textDirection")!=1):
                        c.issue("G3.2","FAIL","VERTICAL_TEXT_DIRECTION_MISMATCH",name)
                if required_w>frame["w"]+1e-6 or total_h>frame["h"]+1e-6:
                    clipped.add(name)
                    c.issue("G3.2","FAIL","TEXT_FRAME_OVERFLOW",name,requiredIn=[required_w,total_h],availableIn=[frame["w"],frame["h"]])
                if native and name not in composition:
                    c.issue("G3.2","UNKNOWN","NATIVE_COMPOSITION_MISSING",name)
                    missing_fit=True
        for name,reading in composition.items():
            # Visio may mirror a child header in group.Text, even when the
            # grouping shape has no Text element of its own and a zero text frame.
            if name in shapes and name.startswith("lane_") and shapes[name].find("v:Text",NS) is None:
                continue
            aw,ah,cw,ch=(reading[k] for k in ("availableWidthIn","availableHeightIn","composedWidthIn","composedHeightIn"))
            vertical=reading.get("textDirection")==1
            unwrapped=reading["unwrappedWidthIn" if vertical else "unwrappedHeightIn"]
            if not all(math.isfinite(v) and v>0 for v in (aw,ah,cw,ch,unwrapped)):
                c.issue("G3.2","UNKNOWN","INVALID_NATIVE_TEXT_MEASUREMENT",name)
                missing_fit=True
            elif cw>aw+.001 or ch>ah+.001:
                clipped.add(name)
                c.issue("G3.2","FAIL","NATIVE_TEXT_OVERFLOW",name,measurement=reading)
            elif (cw if vertical else ch)>unwrapped+.001:
                c.issue("G3.2","UNKNOWN" if name.startswith("lane_") else "FAIL","ADDITIONAL_NATIVE_WRAP",name,measurement=reading)
    except (GenerationError,OSError) as exc:
        c.issue("G3.2","UNKNOWN","FONT_MEASUREMENT_UNAVAILABLE","font",reason=str(exc))
        c.issue("G3.1","UNKNOWN","TEXT_ENUMERATION_INCOMPLETE","font")
        c.issue("G3.3","UNKNOWN","TEXT_ENUMERATION_INCOMPLETE","font")
        missing_fit=True
    for lane in scene.get("swimlanes",[]):
        # Native headers inherit master text and fill. XML cached business-shape
        # properties cannot determine the final compound header appearance.
        if not any(k.startswith("lane_"+lane["id"]+"/") for k in composition):
            c.issue("G3.2","UNKNOWN","LANE_HEADER_COMPOSITION",lane["id"])
            missing_fit=True
        headers=[v for k,v in composition.items() if k.startswith("lane_"+lane["id"]+"/")]
        if len(headers)==1 and headers[0].get("fillPattern")==1 and headers[0].get("fillTransparency")==0 and headers[0].get("textTransparency")==0 and headers[0].get("characterRows")==1:
            fg,bg=(_luminance(headers[0].get(k)) for k in ("fontRgb","fillRgb"))
        else:
            fg=bg=None
        if fg is None or bg is None:
            c.issue("G3.3","UNKNOWN","LANE_HEADER_INHERITED_CONTRAST",lane["id"])
        else:
            ratio=(max(fg,bg)+.05)/(min(fg,bg)+.05)
            pt=lane["headerFontSizePt"]*scale
            if ratio<3. or (pt<14 and ratio<4.5):
                c.issue("G3.3","FAIL","LOW_LANE_HEADER_CONTRAST",lane["id"],actualRatio=ratio)
            elif pt<18 and ratio<4.5:
                c.issue("G3.3","UNKNOWN","LANE_HEADER_WEIGHT_UNAVAILABLE",lane["id"],actualRatio=ratio)
        pt=lane["headerFontSizePt"]*scale
        points.append(pt)
        if pt+1e-6<floor:
            c.issue("G3.1","FAIL","BELOW_FONT_FLOOR",lane["id"],actualPt=pt,requiredPt=floor)
    metrics["minimumEffectivePt"]=round(min(points),6) if points else None
    metrics["textClippingCount"]=None if missing_fit else len(clipped)
    metrics["outputScale"]=scale
    for key in ("G3.1","G3.2","G3.3"):
        c.done(key)


def _legacy_com_structure(checks, scene, shapes, page_cells):
    """Read cached COM ShapeSheet data without imposing the Python writer's representation."""
    height = scene["page"]["height"]

    def check_cell(shape_cells, name, expected, location):
        cell = shape_cells.get(name)
        if cell is None:
            checks.issue("G5.1", "UNKNOWN", "COM_INHERITED_CELL", location + "." + name)
        elif not math.isclose(float(cell.get("V")), expected, abs_tol=1e-6):
            checks.issue("G5.1", "FAIL", "COM_CELL_MISMATCH", location + "." + name,
                         expected=expected, actual=cell.get("V"))

    for key in ("width", "height"):
        check_cell(page_cells, "Page" + key.title(), scene["page"][key], "page")
    for node in scene["nodes"]:
        name = "node_" + node["id"]
        item = shapes.get(name)
        if item is None:
            continue  # G1 has already recorded the missing business object.
        data = cells(item)
        for cell, expected in (("Width", node["w"]), ("Height", node["h"]),
                               ("PinX", node["x"] + node["w"] / 2),
                               ("PinY", height - node["y"] - node["h"] / 2)):
            check_cell(data, cell, expected, name)
        # DrawRectangle/DrawPolyline/DrawOval or the named stencil master are
        # legal under this backend. An explicit master still needs readback.
        if node.get("master"):
            checks.issue("G5.1", "UNKNOWN", "COM_MASTER_READBACK_REQUIRED", name,
                         expected=node["master"])
        if node.get("dashed"):
            check_cell(data, "LinePattern", 2., name)
        if node.get("kind") != "text" and data.get("FillForegnd") is not None:
            actual = data["FillForegnd"].get("V", "").upper()
            expected = (node.get("fill") or "#FFFFFF").upper()
            if re.fullmatch(r"#[0-9A-F]{6}", actual) and actual != expected:
                checks.issue("G5.1", "FAIL", "COM_FILL_MISMATCH", name, expected=expected, actual=actual)
        if node.get("text"):
            row = item.find("v:Section[@N='Character']/v:Row", NS)
            if row is not None:
                check_cell(cells(row), "Size", node.get("fontSize", 11.) / 72., name)
    for i, edge in enumerate(scene["edges"], 1):
        name = f"edge_{i}"
        item = shapes.get(name)
        if item is not None:
            check_cell(cells(item), "EndArrow", 4., name)
    # The COM writer measures Shapes.CellsU after reopening. Visio may omit
    # inherited/default print cells on disk (including fixed A4 orientation).
    # A missing cache does not establish a wrong desktop value.
    for name, expected in scene.get("page_fit", {}).get("reopened_print_cells", {}).items():
        check_cell(page_cells, name, expected, "page")
    checks.issue("G5.1", "UNKNOWN", "COM_NATIVE_PROPERTIES_REQUIRE_READBACK", "page",
                 reason="GlueTo/GlueToPos, resolved geometry and inherited style need a COM-specific final readback")
    checks.issue("G5.2", "UNKNOWN", "COM_EDIT_REOPEN_UNVERIFIED", "page",
                 reason="The compatibility render operation does not re-open a saved edit of this final file")


def evaluate_delivery(vsdx,source,scene,*,native=None,minimum_pt=None,target_width_mm=None,target_height_mm=None,color_fill="spec",legacy_com=False):
    """Inspect final bytes and authoritative demand. No accepted verdict is cached.

    native is an internal adapter running the desktop validator against the same
    file. No user-supplied PASS/FAIL flags or configurable rule severities exist.
    """
    path=Path(vsdx)
    c=_Checks()
    metrics=dict.fromkeys(("nodeCount","connectorCount","nodeOverlapCount","crossingCount",
                           "textClippingCount","severeDetourCount","minimumEffectivePt","canvasIn"))
    digest=None
    try:
        data=path.read_bytes()
        digest=hashlib.sha256(data).hexdigest()
        xml=checked_xml(io.BytesIO(data))
        types=xml["[Content_Types].xml"]
        if not any(x.get("PartName")=="/visio/document.xml" and x.get("ContentType")=="application/vnd.ms-visio.drawing.main+xml" for x in types):
            raise ValueError("Missing Visio drawing content type")
        if not any(x.get("Target","").lstrip("/")== "visio/document.xml" and x.get("Type","").endswith("/document") for x in xml["_rels/.rels"]):
            raise ValueError("Missing document relationship")
        pages=xml["visio/pages/pages.xml"].findall("v:Page",NS)
        if len(pages)!=1:
            raise ValueError("One final drawing page is required per output file")
        page=xml["visio/pages/page1.xml"]
        shapes_list=page.findall("v:Shapes/v:Shape",NS)
        shapes={s.get("NameU"):s for s in shapes_list}
        if len(shapes)!=len(shapes_list) or len({s.get("ID") for s in shapes_list})!=len(shapes_list):
            c.issue("G1.1","FAIL","DUPLICATE_SHAPE","page")
            raise ValueError("Duplicate shape ID or universal name")
        p=cells(pages[0].find("v:PageSheet",NS))
        metrics.update(nodeCount=sum(n.startswith("node_") for n in shapes),
                       connectorCount=sum(bool(re.fullmatch(r"edge_\d+",n)) for n in shapes),
                       canvasIn=[float(p["PageWidth"].get("V")),float(p["PageHeight"].get("V"))])
    except (BadZipFile,ET.ParseError,GenerationError,ValueError,KeyError,AttributeError,OSError,RuntimeError) as exc:
        c.issue("G5.1","FAIL","VSDX_INVALID",path,reason=str(exc))
        return c.result(digest,metrics)
    try:
        if not isinstance(scene,dict):
            scene=load(scene)
        original,lanes,legacy=_source(source)
    except (KeyError,ValueError,TypeError,GenerationError,OSError,AttributeError) as exc:
        c.issue("G1.1","UNKNOWN","REQUIREMENTS_OR_PLAN_UNAVAILABLE","input",reason=str(exc))
        return c.result(digest,metrics)
    com_profile = legacy and legacy_com is True
    native_record,native_error = (None, None) if com_profile else _native_record(native,path,digest,scene)
    if native_error:
        status,code,reason=native_error
        c.issue("G5.2",status,code,path,reason=reason)
    elif not com_profile:
        c.done("G5.2")
    try:
        if color_fill not in ("spec","off","on"):
            raise ValueError("Invalid requested color mode")
        _structure(c,original,lanes,scene,page,shapes,native_record,color_fill,metrics)
        expected={"node_"+n["id"] for n in scene["nodes"]}|{"group_"+g["id"] for g in scene.get("groups",[])}
        if scene["page"].get("title"):
            expected.add("diagram_title")
        if scene.get("swimlanes"):
            expected.add("native_swimlane_list")
            expected.update("lane_"+lane["id"] for lane in scene["swimlanes"])
        for i,e in enumerate(scene["edges"],1):
            expected.add(f"edge_{i}")
            if e.get("text") and e.get("label"):
                expected.add(f"edge_label_{i}")
        if expected!=set(shapes):
            c.issue("G1.1","FAIL","OUTPUT_SHAPE_SET","page",missing=sorted(expected-set(shapes)),extra=sorted(set(shapes)-expected))
        if com_profile:
            _legacy_com_structure(c,scene,shapes,p)
        elif not scene.get("swimlanes"):
            check_package(io.BytesIO(data),scene)
        elif native_record is None:
            c.issue("G5.1","UNKNOWN","REGISTERED_LANE_GEOMETRY","page",
                    reason="Native registered masters require full desktop geometry and membership readback")
        c.done("G5.1")
    except (TypeError,KeyError,ValueError,GenerationError,AttributeError,IndexError) as exc:
        c.issue("G5.1","FAIL","FINAL_FILE_PLAN_MISMATCH","page",reason=str(exc),
                at=getattr(exc,"diagnostic",{}).get("path","page"))
    if c.rows["G5.1"]["status"]=="PASS" or (com_profile and c.rows["G5.1"]["status"]=="UNKNOWN"):
        try:
            if not com_profile:
                widths = {edge["id"]:float(cells(shapes[f"edge_{n}"])["LineWeight"].get("V"))
                          for n,edge in enumerate(scene["edges"],1)}
                if not all(math.isfinite(width) and width > 0 for width in widths.values()):
                    raise ValueError("Invalid physical connector line width")
                _geometry(c,original,scene,metrics,legacy,native_record,widths)
            palette={0:"#000000",1:"#FFFFFF"}
            palette.update({int(row.get("IX")):row.get("RGB") for row in
                            xml["visio/document.xml"].findall("v:Colors/v:ColorEntry",NS)})
            _readability(c,scene,shapes,native_record,metrics,minimum_pt,target_width_mm,target_height_mm,palette)
        except (TypeError,KeyError,ValueError,AttributeError,IndexError,GenerationError) as exc:
            c.issue("G5.1","UNKNOWN","INCOMPLETE_ANALYSIS","page",reason=str(exc))
    try:
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            c.issue("G5.1","FAIL","FINAL_BYTES_CHANGED",path)
    except OSError as exc:
        c.issue("G5.1","FAIL","FINAL_FILE_LOST",path,reason=str(exc))
    return c.result(digest,metrics)

