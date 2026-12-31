"""Read-only analysis of rectangular routing space in page inches (top-left origin)."""
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
import math

from .geometry import (MIN_SOURCE_LENGTH, MIN_TARGET_LENGTH, MIN_VISIBLE_CLEARANCE,
                       STROKE_WIDTH, effective_route, intersects, parallel_clearance)
from .package_check import TOL

# This is a diagnostic ruler. The generator and delivery gate do not consult it.
GAP = MIN_VISIBLE_CLEARANCE
MARGIN = MIN_VISIBLE_CLEARANCE


def straight_capacity(width, tracks, *, stroke=STROKE_WIDTH, gap=GAP, clearance=MARGIN):
    """Raw wall-to-wall width includes side clearance; usable width excludes both sides."""
    if (not all(math.isfinite(v) for v in (width, stroke, gap, clearance))
            or min(width, gap, clearance) < 0 or stroke <= 0 or type(tracks) is not int or tracks < 0):
        raise ValueError("straight capacity requires finite lengths, positive stroke and nonnegative track count")
    usable = max(0., width - 2 * clearance)
    required = tracks * stroke + max(0, tracks - 1) * gap
    return {"usableWidth": usable, "requiredUsableWidth": required,
            "requiredWidth": required + (2 * clearance if tracks else 0),
            "availableTrackCapacity": math.floor(math.nextafter((usable + gap) / (stroke + gap), math.inf))}


def rectangle(axis, start, end, lower, upper):
    along, across = end - start, upper - lower
    if axis == 0:
        return dict(x=start, y=lower, w=along, h=across)
    return dict(x=lower, y=start, w=across, h=along)


def spans(box, axis):
    axes = (("x", "w"), ("y", "h"))
    along, across = axes[axis], axes[1-axis]
    return (box[along[0]], box[along[0]] + box[along[1]],
            box[across[0]], box[across[0]] + box[across[1]])


def rect_area(boxes):
    """Exact area of union of axis-aligned rectangles; coincident occupancy counts once."""
    events = defaultdict(list)
    for i, box in enumerate(boxes):
        x0, x1, y0, y1 = spans(box, 0)
        if x0 < x1 and y0 < y1:
            events[x0].append((i, (y0, y1)))
            events[x1].append((i, None))
    active, area, prev = {}, 0., None
    for x in sorted(events):
        if active and prev is not None:
            length, high = 0., -math.inf
            for low, top in sorted(active.values()):
                length += max(0., top - max(low, high))
                high = max(high, top)
            area += (x - prev) * length
        for i, interval in events[x]:
            if interval is None:
                active.pop(i)
            else:
                active[i] = interval
        prev = x
    return area


@dataclass(frozen=True)
class Run:
    edge: str
    index: int
    axis: int
    start: float
    end: float
    center: float
    source: str
    target: str
    stroke: float
    required_length: float
    forward: bool

    @property
    def ref(self):
        return f"{self.edge}:{self.index}"

    def footprint(self):
        return rectangle(self.axis, self.start, self.end,
                         self.center - self.stroke / 2, self.center + self.stroke / 2)


def _obstacles(scene):
    boxes = []
    for node in scene["nodes"]:
        if node.get("kind") == "container":
            if "headerHeight" in node:
                boxes.append(dict(node, id="header:" + node["id"], h=node["headerHeight"], kind="box"))
        else:
            boxes.append(dict(node))
    for group in scene.get("groups", []):
        if "_textFrame" in group:
            boxes.append(dict(group["_textFrame"], id="heading:" + group["id"]))
    if "_title" in scene["page"]:
        boxes.append(dict(scene["page"]["_title"], id="diagram_title"))
    for edge in scene["edges"]:
        label = edge.get("label") or edge.get("_inlineLabel")
        if label:
            boxes.append(dict(label, id="label:" + edge["id"], owner=edge["id"]))
    boxes.extend(dict(extra) for extra in scene.get("extraObstacles", []))
    return boxes


def _issue(kind, ids, where, actual, required, conclusion="CONFLICT"):
    return {"type": kind, "objectIds": list(ids), "bounds": where,
            "actual": actual, "required": required, "conclusion": conclusion}


def _gather(scene):
    nodes = {node["id"]: node for node in scene["nodes"]}
    runs, special = [], []
    for edge in scene["edges"]:
        source, target, eid = edge["from"], edge["to"], edge["id"]
        points = effective_route(edge.get("routePoints", []))
        stroke = edge.get("lineWidthIn", STROKE_WIDTH)
        if len(points) < 2:
            a, b = nodes.get(source), nodes.get(target)
            bounds = None
            if a and b:
                for axis in (0, 1):
                    first, second = sorted((spans(a, axis), spans(b, axis)))
                    lower, upper = max(first[2], second[2]), min(first[3], second[3])
                    if second[0] > first[1] and upper > lower:
                        bounds = rectangle(axis, first[1], second[0], lower, upper)
                        break
            special.append((eid, source, target, "potential", "unrouted", bounds))
            continue
        for i, (a, b) in enumerate(zip(points, points[1:])):
            dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
            if min(dx, dy) > TOL:
                x, y = min(a[0], b[0]), min(a[1], b[1])
                special.append((eid, source, target, "route-derived", "nonorthogonal",
                                dict(x=x, y=y, w=dx, h=dy)))
                continue
            axis = 0 if dx >= dy else 1
            lo, hi = sorted((a[axis], b[axis]))
            if hi - lo <= TOL:
                continue
            mid = (a[1-axis] + b[1-axis]) / 2
            required = MIN_TARGET_LENGTH if i == len(points)-2 else MIN_SOURCE_LENGTH if i == 0 else 0.
            runs.append(Run(eid, i, axis, lo, hi, mid, source, target, stroke, required, a[axis] < b[axis]))
        for p in points[1:-1]:
            r = stroke / 2
            special.append((eid, source, target, "route-derived", "bend",
                            dict(x=p[0]-r, y=p[1]-r, w=stroke, h=stroke)))
    return runs, special


def _inferred(runs, boxes, axis):
    """Sweep longitudinal slabs. Two parallel faces must enclose the whole slab."""
    paths = [r for r in runs if r.axis == axis]
    if not paths:
        return
    sides = [(spans(box, axis), box) for box in boxes]
    cuts = sorted({x for r in paths for x in (r.start, r.end)}
                  | {x for span, _ in sides for x in span[:2]})
    previous = {}
    for lo, hi in zip(cuts, cuts[1:]):
        if hi - lo <= TOL:
            continue
        mid = (lo + hi) / 2
        active = [(span, box) for span, box in sides if span[0] < mid < span[1]]
        groups = defaultdict(list)
        for r in paths:
            if not r.start < mid < r.end:
                continue
            # Only faces of rectangular objects establish the physical lateral bounds.
            walls = [(s, b["id"]) for s, b in active if b.get("kind", "box") in
                     ("box", "text", "label") and b.get("owner") != r.edge]
            lower = max(((s[3], name) for s, name in walls if s[3] <= r.center), default=None)
            upper = min(((s[2], name) for s, name in walls if s[2] >= r.center), default=None)
            groups[lower, upper].append(r)
        current = {}
        for (lower, upper), neighbors in groups.items():
            clusters = [[]]
            for run in sorted(neighbors, key=lambda item: (item.center, item.ref)):
                last = clusters[-1][-1] if clusters[-1] else None
                # For open space, group nearby observed tracks only; width remains unknown.
                if (last and not (lower and upper) and
                        run.center - last.center > 2*(GAP + max(run.stroke, last.stroke))):
                    clusters.append([])
                clusters[-1].append(run)
            for members in clusters:
                key = lower, upper, tuple(r.ref for r in members)
                start = previous.pop(key)[0] if key in previous else lo
                current[key] = (start, hi, lower, upper, members)
        yield from previous.values()
        previous = current
    yield from previous.values()


def _channel(cid, axis, box, members, evidence, walls=()):
    lo, hi, lower, upper = spans(box, axis)
    centers = []
    for r in sorted(members, key=lambda run: run.center):
        if not centers or abs(centers[-1] - r.center) > TOL:
            centers.append(r.center)
    sources = sorted({r.source for r in members})
    targets = sorted({r.target for r in members})
    edges = sorted({r.edge for r in members})
    topology = []
    if len(edges) > len(centers):
        topology.append("coincident-trunk")
        if any(len({r.forward for r in members if abs(r.center-c) <= TOL}) > 1 for c in centers):
            topology.append("opposed-overlap")
    if len(edges) > 1 and len(sources) == 1 and len(targets) > 1:
        topology.append("branch")
    if len(edges) > 1 and len(targets) == 1 and len(sources) > 1:
        topology.append("merge")
    if len(centers) > 1:
        topology.append("parallel")
    strokes = {round(r.stroke, 10) for r in members}
    comparable = bool(members and len(strokes) == 1)
    if evidence == "allocated" and members:
        # Allocations refer to whole indexed runs. A common cross-section is necessary.
        comparable &= max(r.start for r in members) < min(r.end for r in members) - TOL
    # Coincidence alone doesn't identify an authorized common electrical/business track.
    if "coincident-trunk" in topology and not {"branch", "merge"}.intersection(topology):
        comparable = False
    if "opposed-overlap" in topology:
        comparable = False
    has_walls = evidence == "allocated" or len(walls) == 2
    result = dict(id=cid, provenance=evidence, bounds=box, width=upper-lower, length=hi-lo,
                  direction=("horizontal", "vertical")[axis], sourceElements=sources, targetElements=targets,
                  connectors=edges, segments=[r.ref for r in members], wallElements=list(walls),
                  topology=topology or ["straight"], observedTrackCenters=centers,
                  requiredTrackCount=len(centers) if comparable else None,
                  availableTrackCapacity=None, clearance=MARGIN, status="UNKNOWN")
    issues = []
    base = (cid, *edges)
    if comparable and has_walls:
        ruler = straight_capacity(upper-lower, len(centers), stroke=members[0].stroke)
        result.update(ruler, status="OK")
        if upper-lower + TOL < ruler["requiredWidth"]:
            issues.append(_issue("INSUFFICIENT_WIDTH", base, box, upper-lower, ruler["requiredWidth"]))
        if len(centers) > ruler["availableTrackCapacity"]:
            issues.append(_issue("INSUFFICIENT_CAPACITY", base, box, ruler["availableTrackCapacity"], len(centers)))
        distance = min(centers[0]-lower, upper-centers[-1])
        required_distance = MARGIN + members[0].stroke/2
        if distance + TOL < required_distance:
            issues.append(_issue("BOUNDARY_MISMATCH", base, box, {"centerToWall": distance},
                                 {"centerToWall": required_distance}))
    if comparable:
        for a, b in zip(centers, centers[1:]):
            gap = b-a-members[0].stroke
            if gap+TOL < GAP:
                issues.append(_issue("TRACK_SPACING", base, box, {"visibleGap":gap}, {"visibleGap":GAP}))
    if issues:
        result["status"] = "CONFLICT"
    return result, issues


def analyze_channels(scene, *, allocated_channels=()):
    """Analyze resolved geometry without making a layout, routing or pagination call.

    Optional allocated_channels describe measured/reserved rectangles supplied by a caller,
    with id, direction, bounds and segments [[edgeId, zero-based straight run], ...].
    They are a diagnostic input, never a new drawing-spec field.
    """
    boxes = _obstacles(scene)
    runs, special = _gather(scene)
    channels, issues = [], []
    for axis in (0, 1):
        for lo, hi, lower, upper, members in _inferred(runs, boxes, axis):
            definite = lower is not None and upper is not None
            bottom = lower[0] if definite else min(r.center - r.stroke/2 for r in members)
            top = upper[0] if definite else max(r.center + r.stroke/2 for r in members)
            box = rectangle(axis, lo, hi, bottom, top)
            cid = f"candidate-{len(channels)+1}"
            walls = [w[1] for w in (lower, upper) if w is not None]
            channel, findings = _channel(cid, axis, box, members, "route-derived", walls)
            channel["boundsBasis"] = "flanking-rectangles" if definite else "observed-stroke-envelope"
            if definite:
                # A curved/partially intersected obstacle can cut a band into disjoint pieces.
                # The wall distance then describes an envelope, not its available capacity.
                interior = [b["id"] for b in boxes if b["id"] not in walls and intersects(b, box)]
                if interior:
                    channel.update(interiorElements=interior, availableTrackCapacity=None, usableWidth=None,
                                   status="UNKNOWN")
                    findings = [i for i in findings if i["type"] == "TRACK_SPACING"]
                    if findings:
                        channel["status"] = "CONFLICT"
            channels.append(channel)
            issues.extend(findings)
    for eid, source, target, provenance, topology, box in special:
        channels.append(dict(id=f"region-{len(channels)+1}", connectors=[eid], sourceElements=[source],
                             targetElements=[target], provenance=provenance, topology=[topology], bounds=box,
                             requiredTrackCount=None, availableTrackCapacity=None, status="UNKNOWN",
                             clearance=MARGIN, direction=None, length=None, width=None))

    # A segment's terminal length is measured once on the complete run, never on a slab.
    for r in runs:
        box = r.footprint()
        if r.end - r.start + TOL < r.required_length:
            issues.append(_issue("INSUFFICIENT_LENGTH", [r.ref], box, r.end-r.start, r.required_length))
        a = (r.start, r.center) if r.axis == 0 else (r.center, r.start)
        b = (r.end, r.center) if r.axis == 0 else (r.center, r.end)
        for node in boxes:
            if node.get("owner") == r.edge or node.get("kind") == "uncertain-envelope":
                continue
            distance = parallel_clearance(a, b, node)
            if distance is not None and distance + TOL < r.stroke/2 and intersects(box, node):
                issues.append(_issue("ELEMENT_INTRUSION", [r.ref, node["id"]], box,
                                     {"centerToOutline":distance}, {"centerToOutline":r.stroke/2}))

    indexed = {(r.edge, r.index): r for r in runs}
    for a, b in combinations(runs, 2):
        if a.axis == b.axis or {a.source, a.target}.intersection((b.source, b.target)):
            continue
        h, v = (a, b) if a.axis == 0 else (b, a)
        x, y = v.center, h.center
        # A vertex ending on an unrelated track is prohibited by scene.check_track_contacts.
        # An ordinary through-crossing and a connected branch do not satisfy this test.
        ends_on_v = min(abs(x-h.start), abs(x-h.end)) <= TOL and v.start+TOL < y < v.end-TOL
        ends_on_h = min(abs(y-v.start), abs(y-v.end)) <= TOL and h.start+TOL < x < h.end-TOL
        if ends_on_v or ends_on_h:
            issues.append(_issue("UNRELATED_TRACK_CONTACT", [h.ref, v.ref], dict(x=x,y=y,w=0.,h=0.),
                                 {"vertexToTrack":0.}, {"contactAllowed":False}))
    allocated = []
    channel_ids = {c["id"] for c in channels}
    for allocation in allocated_channels:
        cid, box = allocation["id"], dict(allocation["bounds"])
        if cid in channel_ids:
            raise ValueError(f"duplicate channel ID: {cid}")
        channel_ids.add(cid)
        axis = ("horizontal", "vertical").index(allocation["direction"])
        lo, hi, _, _ = spans(box, axis)
        if min(box["w"], box["h"]) <= 0 or not all(math.isfinite(box[k]) for k in ("x","y","w","h")):
            raise ValueError(f"allocation {cid}: invalid rectangle")
        refs = [tuple(ref) for ref in allocation["segments"]]
        members = [indexed[ref] for ref in refs if ref in indexed and indexed[ref].axis == axis]
        channel, findings = _channel(cid, axis, box, members, "allocated")
        channel["boundsBasis"] = "supplied-allocation"
        if len(members) != len(refs):
            findings.append(_issue("UNRESOLVED_SEGMENT", [cid], box, refs, "matching straight runs", "UNKNOWN"))
            channel.update(requiredTrackCount=None, availableTrackCapacity=None)
        if members:
            start, end = min(r.start for r in members), max(r.end for r in members)
            if hi-lo+TOL < end-start:
                findings.append(_issue("INSUFFICIENT_LENGTH", [cid], box, hi-lo, end-start))
            if lo > start + TOL or hi < end - TOL:
                findings.append(_issue("BOUNDARY_MISMATCH", [cid], box, [lo,hi], [start,end]))
        for node in boxes:
            if intersects(node, box) and node.get("kind", "box") in ("box", "text", "label"):
                overlap = _intersection(node, box)
                findings.append(_issue("ELEMENT_INTRUSION", [cid,node["id"]], overlap,
                                       overlap["w"]*overlap["h"], 0.))
                if channel["availableTrackCapacity"] is not None:
                    channel["unobstructedTrackCapacity"] = channel["availableTrackCapacity"]
                    channel.update(availableTrackCapacity=None, usableWidth=None)
        if any(f["conclusion"] == "CONFLICT" for f in findings):
            channel["status"] = "CONFLICT"
        elif findings:
            channel["status"] = "UNKNOWN"
        channels.append(channel)
        allocated.append((channel, allocation.get("exclusive") is True))
        issues.extend(findings)
    for (a, ea), (b, eb) in combinations(allocated, 2):
        if ea and eb and intersects(a["bounds"], b["bounds"]):
            overlap = _intersection(a["bounds"], b["bounds"])
            issues.append(_issue("EXCLUSIVE_CHANNEL_CONFLICT", [a["id"],b["id"]], overlap,
                                 overlap["w"]*overlap["h"], 0.))
            a["status"] = b["status"] = "CONFLICT"
    e_area = rect_area(boxes)
    occupied = [r.footprint() for r in runs]
    occupied.extend(channel["bounds"] for channel, _ in allocated)
    union = rect_area([*boxes, *occupied])
    unknown = sum(c["availableTrackCapacity"] is None or c["status"] == "UNKNOWN" for c in channels)
    return dict(version="02B.1", units="in", channels=channels, issues=issues,
                elementBounds=[{"id":b["id"], **{k:b[k] for k in ("x","y","w","h")}} for b in boxes],
                observedSegments=[dict(id=r.ref, axis=("horizontal","vertical")[r.axis], bounds=r.footprint(),
                                       start=r.start, end=r.end, center=r.center, stroke=r.stroke) for r in runs],
                space={"elementEnvelopeArea":e_area, "channelArea":rect_area(occupied), "unionArea":union,
                       "scope":"E obstruction envelopes; C observed straight stroke envelopes and supplied allocations"},
                summary={"capacityShortfalls":sum(i["type"]=="INSUFFICIENT_CAPACITY" for i in issues),
                         "spaceConflicts":sum(i["conclusion"]=="CONFLICT" for i in issues),
                         "unknownChannels":unknown, "channels":len(channels),
                         "measuredCapacityChannels":sum(c["availableTrackCapacity"] is not None for c in channels)})


def _intersection(a,b):
    x, y = max(a["x"], b["x"]), max(a["y"], b["y"])
    return dict(x=x, y=y, w=min(a["x"]+a["w"], b["x"]+b["w"])-x,
                h=min(a["y"]+a["h"], b["y"]+b["h"])-y)


def analyze_vsdx(path, spec=None):
    """Analyze final package bytes; counts represent confirmed findings only."""
    from .channel_vsdx import read_channel_scene
    scene, source = read_channel_scene(path, spec)
    if scene is None:
        return dict(version="02B.1", source=source, status="UNKNOWN", channels=[], issues=[],
                    summary=dict(capacityShortfalls=None, spaceConflicts=None, unknownChannels=None,
                                 channels=None, measuredCapacityChannels=0))
    result = analyze_channels(scene)
    # Geometry of an undecoded obstacle/route can reduce the remaining parallel capacity.
    # Conservative header envelopes are already included in the obstruction sweep.
    if any(not s.endswith(": conservative nested header envelope") for s in source["limitations"]):
        for channel in result["channels"]:
            if channel["availableTrackCapacity"] is not None:
                channel["capacityIfDecodedGeometryIsClear"] = channel["availableTrackCapacity"]
                channel["availableTrackCapacity"] = None
                if channel["status"] == "OK":
                    channel["status"] = "UNKNOWN"
        result["summary"].update(measuredCapacityChannels=0, unknownChannels=len(result["channels"]))
    result.update(source=source, status="PARTIAL" if source["limitations"] or result["summary"]["unknownChannels"]
                  else "ANALYZED")
    return result
