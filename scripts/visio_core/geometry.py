"""Geometry in page inches, with a top-left origin."""
import math

EPS = 1e-7
NORMALS = {"right": (1, 0), "bottom": (0, 1), "left": (-1, 0), "top": (0, -1)}
MM_PER_INCH = 25.4
STROKE_WIDTH = .75 / 72
HALF_STROKE = STROKE_WIDTH / 2
SVG_ARROW_LENGTH, SVG_ARROW_HEIGHT = .12, .10
# Safe envelope for the native basic-flow master arrow. The SVG fits inside it.
ARROW_LENGTH, ARROW_HALF_WIDTH = .16, .075
MIN_VISIBLE_CLEARANCE = 1.5 / MM_PER_INCH
MIN_PARALLEL_GAP = MIN_VISIBLE_CLEARANCE + STROKE_WIDTH
MIN_SOURCE_LENGTH = MIN_PARALLEL_GAP
TARGET_PADDING = .5 / MM_PER_INCH
MIN_TARGET_LENGTH = ARROW_LENGTH + TARGET_PADDING


def in_page(box, page):
    return (box["x"] >= -EPS and box["y"] >= -EPS and box["x"] + box["w"] <= page["width"] + EPS
            and box["y"] + box["h"] <= page["height"] + EPS)


def intersects(a, b):
    return (min(a["x"] + a["w"], b["x"] + b["w"]) > max(a["x"], b["x"]) + EPS
            and min(a["y"] + a["h"], b["y"] + b["h"]) > max(a["y"], b["y"]) + EPS)


def bounds(box, padding=0):
    return (box["x"] - padding, box["y"] - padding,
            box["x"] + box["w"] + padding, box["y"] + box["h"] + padding)


def overlaps_box_side(a, b, box):
    """Detect positive-length contact with a box border, excluding a single port."""
    left, top, right, bottom = bounds(box)
    if abs(a[0] - b[0]) <= EPS and min(abs(a[0] - left), abs(a[0] - right)) <= EPS:
        return min(max(a[1], b[1]), bottom) - max(min(a[1], b[1]), top) > EPS
    if abs(a[1] - b[1]) <= EPS and min(abs(a[1] - top), abs(a[1] - bottom)) <= EPS:
        return min(max(a[0], b[0]), right) - max(min(a[0], b[0]), left) > EPS
    return False


def crosses_box(a, b, box):
    """Segment clipping against the open rectangle, including legacy diagonal segments."""
    left, top, right, bottom = bounds(box)
    if a[0] == b[0]:
        return (left + EPS < a[0] < right - EPS
                and min(max(a[1], b[1]), bottom) > max(min(a[1], b[1]), top) + EPS)
    if a[1] == b[1]:
        return (top + EPS < a[1] < bottom - EPS
                and min(max(a[0], b[0]), right) > max(min(a[0], b[0]), left) + EPS)
    begin, end = 0.0, 1.0
    for start, finish, low, high in zip(a, b, (left, top), (right, bottom)):
        delta = finish - start
        low, high = low + EPS, high - EPS
        if low >= high:
            return False
        if abs(delta) <= EPS:
            if not low < start < high:
                return False
            continue
        t0, t1 = sorted(((low - start) / delta, (high - start) / delta))
        begin, end = max(begin, t0), min(end, t1)
        if end <= begin:
            return False
    return True


def box_distance(box, a, b):
    """Shortest distance from a label rectangle to a connector segment."""
    left, top, right, bottom = bounds(box)
    if a[0] == b[0] or a[1] == b[1]:
        return math.hypot(max(left - max(a[0], b[0]), min(a[0], b[0]) - right, 0),
                          max(top - max(a[1], b[1]), min(a[1], b[1]) - bottom, 0))
    if crosses_box(a, b, box):
        return 0.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    distances = [math.hypot(max(left - x, x - right, 0), max(top - y, y - bottom, 0)) for x, y in (a, b)]
    for x, y in ((left, top), (left, bottom), (right, top), (right, bottom)):
        fraction = min(1, max(0, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)))
        distances.append(math.hypot(x - a[0] - fraction * dx, y - a[1] - fraction * dy))
    return min(distances)


def proper_crossing(a, b, c, d):
    """True for an orthogonal intersection interior to both segments."""
    if a[0] == b[0]:
        a, b, c, d = c, d, a, b
    return (a[1] == b[1] and c[0] == d[0]
            and min(a[0], b[0]) + EPS < c[0] < max(a[0], b[0]) - EPS
            and min(c[1], d[1]) + EPS < a[1] < max(c[1], d[1]) - EPS)


def bend_count(points):
    axes = [a[0] == b[0] for a, b in zip(points, points[1:])]
    return sum(first != second for first, second in zip(axes, axes[1:]))


def effective_route(points):
    """Coalesce straight runs while retaining the turn at a reversal."""
    runs = []
    for point in points:
        if runs and math.dist(runs[-1], point) <= EPS:
            continue
        if len(runs) >= 2:
            a, b = runs[-2:]
            for axis in (0, 1):
                perpendicular = 1 - axis
                if (abs(a[perpendicular] - b[perpendicular]) <= EPS
                        and abs(a[perpendicular] - point[perpendicular]) <= EPS
                        and (b[axis] - a[axis]) * (point[axis] - b[axis]) > 0):
                    runs[-1] = point
                    break
            else:
                runs.append(point)
        else:
            runs.append(point)
    return runs


def _point_segment_distance(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length_squared = dx * dx + dy * dy
    if not length_squared:
        return math.dist(point, a)
    fraction = ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / length_squared
    fraction = max(0., min(1., fraction))
    return math.hypot(point[0] - (a[0] + fraction * dx), point[1] - (a[1] + fraction * dy))


def _diamond_clearance(a, b, node):
    """Shortest distance to the filled diamond, including finite edge endpoints."""
    x, y, w, h = (node[key] for key in ("x", "y", "w", "h"))
    cx, cy = x + w / 2, y + h / 2
    if any(abs(p[0] - cx) / (w / 2) + abs(p[1] - cy) / (h / 2) <= 1. for p in (a, b)):
        return 0.
    vertices = ((cx, y), (x + w, cy), (cx, y + h), (x, cy))
    dx, dy = b[0] - a[0], b[1] - a[1]
    distance = math.inf
    for c, d in zip(vertices, vertices[1:] + vertices[:1]):
        ex, ey = d[0] - c[0], d[1] - c[1]
        determinant = dx * ey - dy * ex
        if determinant:
            rx, ry = c[0] - a[0], c[1] - a[1]
            along = (rx * ey - ry * ex) / determinant
            across = (rx * dy - ry * dx) / determinant
            if 0. <= along <= 1. and 0. <= across <= 1.:
                return 0.
        # For disjoint segments a closest pair includes an endpoint. Each
        # diamond vertex is considered once; projections clamp to finite edges.
        distance = min(distance, _point_segment_distance(a, c, d),
                       _point_segment_distance(b, c, d), _point_segment_distance(c, a, b))
    return distance


def parallel_clearance(a, b, node):
    """Measure outline clearance for an orthogonal run sharing the node's span."""
    if abs(a[1] - b[1]) <= EPS:
        along, x, y, w, h = 0, node["x"], node["y"], node["w"], node["h"]
    elif abs(a[0] - b[0]) <= EPS:
        along, x, y, w, h = 1, node["y"], node["x"], node["h"], node["w"]
    else:
        return None
    lo = max(x, min(a[along], b[along]))
    hi = min(x + w, max(a[along], b[along]))
    if hi - lo <= EPS:
        return None
    kind = node.get("kind")
    if kind == "diamond":
        return _diamond_clearance(a, b, node)
    center = x + w / 2
    offset = max(lo - center, center - hi, 0.)
    half = h / 2
    if kind in ("ellipse", "pin"):
        half *= math.sqrt(max(0., 1. - (offset / (w / 2)) ** 2))
    elif kind == "terminator":
        radius = min(w, h) / 2
        corner = max(0., offset - (w / 2 - radius))
        half += math.sqrt(max(0., radius ** 2 - corner ** 2)) - radius
    return max(0., abs(a[1 - along] - (y + h / 2)) - half)
