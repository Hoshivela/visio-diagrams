"""Visio Dynamic Connector line jumps in page inches (top-left origin)."""
from collections import defaultdict
from itertools import combinations
from math import cos, dist, isfinite, pi, sin

from .geometry import ARROW_LENGTH, EPS, HALF_STROKE, STROKE_WIDTH, proper_crossing

# The desktop router uses half the product of LineToLineX and LineJumpFactorX.
JUMP_RADIUS = .03937007874015748  # 1 mm; 2.5 mm page separation times .8 / 2
# The existing native SVG inspector allows .002 in for coordinate rounding.
ARROW_CONTACT_TOL = .002
# EndArrow=4 at the existing .75 pt line weight was measured at 8.71--8.73
# line widths in the TASK-07 SVG. This slightly larger envelope is screened
# together with the rendered stroke width and the existing SVG tolerance.
NATIVE_ARROW_EXTENT = 8.75 * STROKE_WIDTH


def arrow_triangles(edges):
    """Conservative type-4 endpoint markers for the existing Visio writer."""
    result = []
    for edge in edges:
        points = edge.get('routePoints', ())
        if len(points) < 2:
            continue
        tip, previous = points[-1], points[-2]
        length = dist(tip, previous)
        if length <= EPS:
            continue
        tx,ty = (tip[0]-previous[0])/length, (tip[1]-previous[1])/length
        size = NATIVE_ARROW_EXTENT
        base = (tip[0]-tx*size,tip[1]-ty*size)
        result.append((base,tx,ty,size))
    return result


def arc_touches_arrow(point, radius, axis, direction, arrows):
    """Screen the painted semicircle against all native arrow envelopes."""
    margin = ARROW_CONTACT_TOL + HALF_STROKE
    for base,tx,ty,size in arrows:
        if dist(point,base) > radius+size+2*margin:
            continue
        for n in range(65):
            angle = pi*n/64
            along_arc,bulge = radius*cos(angle),direction*radius*sin(angle)
            x,y = ((point[0]+along_arc,point[1]+bulge) if axis==0 else
                   (point[0]+bulge,point[1]+along_arc))
            dx,dy=x-base[0],y-base[1]
            along,across=dx*tx+dy*ty,abs(dy*tx-dx*ty)
            if -margin < along < size+margin and across < (size-along)/2+margin:
                return True
    return False


def intersections(edges):
    segments = [(e, i, a, b) for e in edges for i, (a, b) in
                enumerate(zip(e.get("routePoints", ()), e.get("routePoints", ())[1:]))]
    result = []
    for first, second in combinations(segments, 2):
        if first[0] is second[0] or not proper_crossing(first[2], first[3], second[2], second[3]):
            continue
        horizontal, vertical = (first, second) if first[2][1] == first[3][1] else (second, first)
        result.append((horizontal, vertical, (vertical[2][0], horizontal[2][1])))
    return result


def bridge_rows(scene):
    """Reserve a one-sided native semicircle in clear space on the moving strand."""
    crossings = intersections(scene["edges"])
    output = defaultdict(list)
    occupied = []
    crossing_positions = defaultdict(list)
    for horizontal, vertical, point in crossings:
        for strand, axis in ((horizontal, 0), (vertical, 1)):
            crossing_positions[id(strand[0]), strand[1]].append(point[axis])
    segments = [(e, i, a, b) for e in scene["edges"] for i, (a, b) in
                enumerate(zip(e.get("routePoints", ()), e.get("routePoints", ())[1:]))]
    arrows = arrow_triangles(scene["edges"])
    boxes = list(scene["nodes"]) + [e["label"] for e in scene["edges"] if e.get("label")]
    boxes += [g["_textFrame"] for g in scene.get("groups", ()) if g.get("_textFrame")]
    if scene["page"].get("_title"):
        boxes.append(scene["page"]["_title"])
    bounds = [(b["x"], b["y"], b["x"]+b["w"], b["y"]+b["h"]) for b in boxes
              if b.get("kind") != "container"]
    for horizontal, vertical, point in crossings:
        # Keep the unbroken solid strand underneath an explicitly dashed flow.
        choices = ((horizontal, 0), (vertical, 1))
        if vertical[0].get("dashed") and not horizontal[0].get("dashed"):
            choices = choices[::-1]
        for strand, axis in choices:
            edge, index, a, b = strand
            radius = min(JUMP_RADIUS, .45*abs(point[axis]-a[axis]), .45*abs(point[axis]-b[axis]))
            # Reserve a share of the same strand for the next crossing
            # before an early full-size bridge can crowd it out.
            neighbors = [abs(at-point[axis]) for at in crossing_positions[id(edge), index]
                         if abs(at-point[axis]) > EPS]
            if neighbors:
                radius = min(radius, .49 * (min(neighbors) - STROKE_WIDTH))
            # A bump smaller than the pen footprint does not disambiguate the crossing.
            if radius < 2 * STROKE_WIDTH:
                continue
            minimum = 2 * STROKE_WIDTH
            radii = sorted({radius, max(minimum, .8*radius), minimum}, reverse=True)
            placed = False
            for candidate_radius in radii:
                directions = (-1, 1)
                under = vertical if strand is horizontal else horizontal
                under_edge, under_index, _, under_end = under
                tip = under_end[1-axis] - point[1-axis]
                if under_index == len(under_edge["routePoints"])-2 and abs(tip) < ARROW_LENGTH + candidate_radius:
                    directions = (-1,1) if tip > 0 else (1,-1)
                for direction in directions:
                    if arc_touches_arrow(point, candidate_radius, axis, direction, arrows):
                        continue
                    lo, hi = list(point), list(point)
                    lo[axis] -= candidate_radius
                    hi[axis] += candidate_radius
                    lo[1-axis] += min(0, direction*candidate_radius)
                    hi[1-axis] += max(0, direction*candidate_radius)
                    l, t, r, bottom = lo[0]-HALF_STROKE, lo[1]-HALF_STROKE, hi[0]+HALF_STROKE, hi[1]+HALF_STROKE
                    if min(l, t, scene["page"]["width"]-r, scene["page"]["height"]-bottom) < 0:
                        continue
                    def near(box):
                        return l < box[2] and r > box[0] and t < box[3] and bottom > box[1]
                    if any(near(box) for box in bounds) or any(near(box) for box in occupied):
                        continue
                    if any(near((min(p[0], q[0])-HALF_STROKE, min(p[1], q[1])-HALF_STROKE,
                                 max(p[0], q[0])+HALF_STROKE, max(p[1], q[1])+HALF_STROKE))
                           for e, i, p, q in segments
                           if (e is not horizontal[0] or i != horizontal[1]) and
                              (e is not vertical[0] or i != vertical[1])):
                        continue
                    sign = 1 if b[axis] > a[axis] else -1
                    start, end = list(point), list(point)
                    start[axis] -= sign*candidate_radius
                    end[axis] += sign*candidate_radius
                    sagitta = sign * direction * candidate_radius * (1 if axis == 0 else -1)
                    output[id(edge), index].append((start, end, sagitta))
                    occupied.append((l, t, r, bottom))
                    placed = True
                    break
                if placed:
                    break
            if placed:
                break
    return output


def dash_visibility_problems(scene):
    """Preflight native pattern-2 dash placement. Visio's export decides acceptance."""
    if not any(e.get("dashed") for e in scene["edges"]):
        return []
    rows = bridge_rows(scene)
    starts = {}
    arches = defaultdict(list)
    for edge in scene["edges"]:
        length = 0.
        points = edge.get("routePoints", ())
        for index,(a,b) in enumerate(zip(points,points[1:])):
            key = id(edge),index
            starts[key] = length
            for first,last,bow in rows.get(key, ()):
                center = tuple((x+y)/2 for x,y in zip(first,last))
                arches[id(edge)].append((length+dist(a,center),abs(bow)))
            length += dist(a,b)
    def position(strand, point):
        edge,index,a,_ = strand
        return starts[id(edge),index] + dist(a,point)

    def phase_at(edge, center_position, delta):
        # Each earlier arch replaces a straight chord in the connector's dash phase.
        prior = sum((pi-2)*radius for at,radius in arches[id(edge)] if at < center_position-EPS)
        return (center_position+prior+delta) % (12*STROKE_WIDTH)

    def ink_margin(phase):
        # Pattern 2 is seven pen widths of ink and five of space. Leave 0.001 in
        # at the dash ends when screening candidates for SVG coordinate rounding.
        return min(phase,7*STROKE_WIDTH-phase)

    problems = []
    for h,v,point in intersections(scene["edges"]):
        if not (h[0].get("dashed") or v[0].get("dashed")):
            continue
        issue = {"edges":[h[0]["id"],v[0]["id"]], "pointIn":list(point),"bridge":None,"under":None}
        for bridge,under in ((h,v),(v,h)):
            over_edge,under_edge = bridge[0],under[0]
            over_position = position(bridge, point)
            radius = next((r for at,r in arches[id(over_edge)] if abs(at-over_position) < EPS),None)
            if radius is None:
                continue
            issue.update(bridge=over_edge["id"],under=under_edge["id"])
            if under_edge.get("dashed"):
                phase = phase_at(under_edge, position(under,point), 0.)
                margin = ink_margin(phase)
                if margin < .001:
                    problems.append(dict(issue,reason="UNDER_STRAND_DASH_GAP_AT_CROSSING",phaseIn=phase,marginIn=margin))
            if over_edge.get("dashed"):
                start_phase = phase_at(over_edge,over_position,-radius)
                samples = (n/64 for n in range(65))
                bow = max((radius*sin(pi*t) for t in samples
                           if ink_margin((start_phase+pi*radius*t)%(12*STROKE_WIDTH)) >= .001),default=0.)
                if bow < STROKE_WIDTH+.001:
                    problems.append(dict(issue,reason="INSUFFICIENT_VISIBLE_ARC",maxPaintedBowIn=bow))
            break
        else:
            problems.append(dict(issue,reason="MISSING_BRIDGE"))
    return problems


def logical_vertices(rows, tolerance=2e-6):
    """Remove only a semicircular bridge joining two forward collinear line pieces."""
    points = [r[1] for r in rows]
    skip = set()
    for i, (kind, point, sagitta) in enumerate(rows):
        if not all(isfinite(coordinate) for coordinate in point):
            raise ValueError("Non-finite connector vertex")
        if kind == ("MoveTo" if i == 0 else "LineTo"):
            continue
        if kind != "ArcTo" or i < 2 or i+1 >= len(rows) or rows[i-1][0] != "LineTo" or rows[i+1][0] != "LineTo":
            raise ValueError("Unsupported connector geometry at vertex " + str(i))
        a, b, c, d = points[i-2:i+2]
        axis = 0 if abs(b[0]-c[0]) > abs(b[1]-c[1]) else 1
        chord = c[axis]-b[axis]
        if (not isfinite(sagitta) or abs(chord) < 4*STROKE_WIDTH-tolerance or abs(chord) > 2*JUMP_RADIUS+tolerance or
                abs(abs(sagitta) - abs(chord)/2) > tolerance or
                max(p[1-axis] for p in (a,b,c,d))-min(p[1-axis] for p in (a,b,c,d)) > tolerance or
                (b[axis]-a[axis])*chord <= 0 or (d[axis]-c[axis])*chord <= 0):
            raise ValueError("Connector arc is not a forward orthogonal line jump")
        skip.update((i-1, i))
    return [p for i,p in enumerate(points) if i not in skip]
