"""Joint port and orthogonal route selection for the diagram schema."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
import heapq
import itertools
import math

from .contracts import SIDES
from .edge_labels import label_support
from .errors import GenerationError
from .geometry import (EPS, MIN_PARALLEL_GAP, MIN_SOURCE_LENGTH, MIN_TARGET_LENGTH, MIN_VISIBLE_CLEARANCE, NORMALS, STROKE_WIDTH, bend_count,
                       bounds, overlaps_box_side, parallel_clearance, proper_crossing)
from .page_fit import HALF_STROKE, TOLERANCE_IN, connector_bounds, content_bounds, paper_size
from .plan_routes import on_track, overlap, point, simplify

CLEARANCE = .12
PORT_SPACING = .12
PREFERRED_PORT_SPACING = .25
BEND_COST = 1.5
STATE_LIMIT = 240000
SEVERE_DETOUR_RATIO = 2.2
SEVERE_DETOUR_LENGTH_IN = 4.


def ignore_checkpoint():
    pass


@dataclass(frozen=True)
class Port:
    side: str
    fraction: float
    xy: tuple
    penalty: float


def center(node):
    return (node["x"] + node["w"] / 2, node["y"] + node["h"] / 2)


def make_port(node, side, fraction=.5, crowding=0):
    return Port(side, fraction, tuple(point(node, side, fraction)), .45 * abs(fraction - .5) + 2 * crowding)


def axial_direction(a, b):
    return tuple(int(d > EPS) - int(d < -EPS) for d in (b[0] - a[0], b[1] - a[1]))


def minimum_turns(direction, start, goal):
    """A lower bound on orthogonal turns before reaching a grid goal."""
    dx, dy = axial_direction(start, goal)
    wanted = [(dx, 0)] if dx else []
    if dy:
        wanted.append((0, dy))
    if not wanted:
        return 0
    if len(wanted) == 2:
        return 1 if direction in wanted else 2
    if direction == wanted[0]:
        return 0
    if direction == tuple(-value for value in wanted[0]):
        return 2
    return 1


def connector_port(edge, end, nodes):
    return make_port(nodes[edge[end]], edge[end + "Port"], edge.get(end + "Fraction", .5))


def port_options(edge, end, nodes, used, claimed, checkpoint=ignore_checkpoint):
    node = nodes[edge[end]]
    peer = nodes[edge["to" if end == "from" else "from"]]
    fixed = edge.get(end + "Port")
    options = []
    for side in (fixed,) if fixed else SIDES:
        checkpoint()
        key = (node["id"], side)
        occupied = used[key]
        if node["kind"] != "box":
            if not occupied and (fixed or key not in claimed):
                options.append(make_port(node, side))
            continue
        axis = 1 if side in ("left", "right") else 0
        origin, size = (node["y"], node["h"]) if axis else (node["x"], node["w"])
        projected = center(peer)[axis] - origin
        if not occupied:
            positions = [size / 2]
            if node is not peer and PORT_SPACING <= projected <= size - PORT_SPACING:
                positions.append(projected)
        else:
            saved = sorted(fraction * size for fraction in occupied)
            # Legal intervals between reserved ports, with room for distinctly glued points.
            intervals = zip([PORT_SPACING, *(value + PORT_SPACING for value in saved)],
                            [*(value - PORT_SPACING for value in saved), size - PORT_SPACING])
            positions = []
            for index, (low, high) in enumerate(intervals):
                if index % 32 == 0:
                    checkpoint()
                if low <= high + EPS:
                    positions.extend((low, high, (low + high) / 2, min(high, max(low, projected)),
                                      min(high, max(low, size / 2))))
                    extra = PREFERRED_PORT_SPACING - PORT_SPACING
                    if index:
                        positions.append(min(high, low + extra))
                    if index < len(saved):
                        positions.append(max(low, high - extra))
            # Keep compact options on either side of center even when the peer is beyond one end.
            positions = sorted(set(round(value, 10) for value in positions))
            for side_positions in ([p for p in positions if p <= size / 2], [p for p in positions if p > size / 2]):
                closest = sorted(side_positions, key=lambda p: (abs(p - projected), abs(p - size / 2)))
                compact = sorted(side_positions, key=lambda p: (
                    abs(p - size / 2) + 2 * port_crowding(p, saved), p))
                best = dict.fromkeys(closest[:1] + compact[:2])
                options.extend(make_port(node, side, p / size, port_crowding(p, saved)) for p in best)
            continue
        options.extend(make_port(node, side, value / size) for value in dict.fromkeys(positions))
    if not options:
        raise GenerationError("PORT_CAPACITY", f"Node {node['id']!r} has no available connection point",
                              f"edge {edge['id']}.{end}Port", edgeId=edge["id"], nodeId=node["id"], side=fixed)
    return options


def port_crowding(position, occupied):
    return max(0, PREFERRED_PORT_SPACING - min(abs(position - other) for other in occupied))


class ChannelTracks:
    """Local axis indexes preserve exact track tests without scanning every reserved segment."""

    def __init__(self, tracks, vertices, checkpoint):
        axes = [[], []]
        self.unaligned = []
        for index, (_, a, b) in enumerate(tracks):
            if index % 64 == 0:
                checkpoint()
            if a[0] != b[0] and a[1] != b[1]:
                # Fixed paths may have a near-axis segment within the input tolerance.
                self.unaligned.append((a, b))
                continue
            axis = 0 if a[0] == b[0] else 1
            axes[axis].append((a[axis], min(a[1-axis], b[1-axis]), max(a[1-axis], b[1-axis])))
        self.axes = [sorted(entries) for entries in axes]
        self.coordinates = [[entry[0] for entry in entries] for entries in self.axes]
        self.vertices = [sorted((point[axis], point[1-axis]) for point in vertices) for axis in (0, 1)]
        self.checkpoint = checkpoint

    def nearby(self, axis, coordinate):
        keys = self.coordinates[axis]
        return self.axes[axis][bisect_left(keys, coordinate-EPS):bisect_right(keys, coordinate+EPS)]

    def on_line(self, point):
        for axis in (0, 1):
            coordinate, along = point[axis], point[1-axis]
            for index, (fixed, low, high) in enumerate(self.nearby(axis, coordinate)):
                if index and index % 64 == 0:
                    self.checkpoint()
                if fixed-1e-8 <= coordinate <= fixed+1e-8 and low-1e-8 <= along <= high+1e-8:
                    return True
        for index, (a, b) in enumerate(self.unaligned):
            if index % 64 == 0:
                self.checkpoint()
            if on_track(point, a, b):
                return True
        return False

    def obstructs(self, a, b, axis, low, high):
        coordinate = a[axis]
        vertices = self.vertices[axis]
        start = bisect_left(vertices, (coordinate-EPS,))
        end = bisect_right(vertices, (coordinate+EPS, math.inf))
        for index in range(start, end):
            if index > start and (index-start) % 64 == 0:
                self.checkpoint()
            fixed, along = vertices[index]
            if coordinate-1e-8 <= fixed <= coordinate+1e-8 and low-1e-8 <= along <= high+1e-8:
                return True
        for index, (fixed, first, last) in enumerate(self.nearby(axis, coordinate)):
            if index and index % 64 == 0:
                self.checkpoint()
            if abs(coordinate-fixed) < 1e-8 and min(high, last)-max(low, first) > 1e-8:
                return True
        for index, (c, d) in enumerate(self.unaligned):
            if index % 64 == 0:
                self.checkpoint()
            if overlap(a, b, c, d):
                return True
        return False

    def crossings(self, a, b):
        axis = 0 if a[0] == b[0] else 1
        lo, hi = sorted((a[1-axis], b[1-axis]))
        keys = self.coordinates[1-axis]
        start = bisect_right(keys, lo+EPS)
        end = bisect_left(keys, hi-EPS)
        cross = 0
        for index in range(start, end):
            if index > start and (index-start) % 64 == 0:
                self.checkpoint()
            _, first, last = self.axes[1-axis][index]
            cross += first+EPS < a[axis] < last-EPS
        return cross


class RouteSpace:
    """Guide automatic routes toward full visible bounds that can fit one allowed sheet."""

    def __init__(self, scene, policy):
        self.pinned = bool(policy and policy.pinned)
        self.occupied = None
        self.sheets = []
        if not policy or not policy.is_a4:
            return
        bounds_scene = dict(scene, edges=[dict(edge, routePoints=edge["fixedRoute"])
                                          if edge.get("fixedRoute") else edge for edge in scene["edges"]])
        self.occupied = content_bounds(bounds_scene)
        for orientation in policy.orientations:
            w, h = paper_size(orientation)
            safe = (policy.margin, policy.margin, w-policy.margin, h-policy.margin)
            if self.fits(self.occupied, safe):
                self.sheets.append(safe)

    def fits(self, extent, safe):
        left, top, right, bottom = extent
        x0, y0, x1, y1 = safe
        if self.pinned:
            return (left >= x0-TOLERANCE_IN and top >= y0-TOLERANCE_IN
                    and right <= x1+TOLERANCE_IN and bottom <= y1+TOLERANCE_IN)
        return right-left <= x1-x0+TOLERANCE_IN and bottom-top <= y1-y0+TOLERANCE_IN

    def envelope(self, points):
        left, top, right, bottom = connector_bounds(points)
        x0, y0, x1, y1 = self.occupied
        return min(x0, left), min(y0, top), max(x1, right), max(y1, bottom)

    def accept(self, points):
        if self.sheets:
            self.occupied = self.envelope(points)
            self.sheets = [safe for safe in self.sheets if self.fits(self.occupied, safe)]

    def penalty(self, points):
        if not self.sheets:
            return 0
        extent = self.envelope(points)
        return int(not any(self.fits(extent, safe) for safe in self.sheets))

    def guides(self):
        axes = [set(), set()]
        for safe in self.sheets:
            for axis in (0, 1):
                low, high = safe[axis], safe[axis+2]
                if not self.pinned:
                    width = high-low
                    # The envelope may translate as a whole. Both extreme
                    # expansions are legal separately if the other edge stays.
                    low = self.occupied[axis+2]-width
                    high = self.occupied[axis]+width
                axes[axis].update((low+HALF_STROKE, high-HALF_STROKE))
        return axes


class Channels:
    def __init__(self, page, blockers, edge, tracks, vertices, *, space=None, checkpoint=ignore_checkpoint):
        self.page = page
        self.blockers = blockers
        self.tracks = tracks
        self.vertices = vertices
        self.checkpoint = checkpoint
        self.space = space
        endpoints = (edge["from"], edge["to"])
        self.endpoints = endpoints
        self.endpoint_boxes = [box for box in blockers if box["id"] in endpoints]
        self.padded = [box if box["id"] is None or box["id"] in endpoints else
                       dict(box, x=box["x"] - CLEARANCE, y=box["y"] - CLEARANCE,
                            w=box["w"] + 2 * CLEARANCE, h=box["h"] + 2 * CLEARANCE)
                       for box in blockers]
        self.padded_bounds = [bounds(box) for box in self.padded]
        self.track_index = ChannelTracks(tracks, vertices, checkpoint)
        self.guides = self.lanes()
        # Per-connector cache avoids rechecking a leg shared by several candidates.
        self.clear = lru_cache(maxsize=8192)(self.clear)
        self.on_line = lru_cache(maxsize=8192)(self.on_line)
        self.obstacle_spans = lru_cache(maxsize=8192)(self.obstacle_spans)
        self.endpoint_gaps = lru_cache(maxsize=8192)(self.endpoint_gaps)

    def lanes(self):
        axes = [{0, self.page["width"], .25, self.page["width"] - .25},
                {0, self.page["height"], .25, self.page["height"] - .25}]
        if self.space is not None:
            for axis, guides in zip(axes, self.space.guides()):
                axis.update(guides)
        for box in self.padded:
            for values, pos, dim in zip(axes, ("x", "y"), ("w", "h")):
                values.update((box[pos], box[pos] + box[dim]))
        for box in self.endpoint_boxes:
            for values, pos, dim in zip(axes, ("x", "y"), ("w", "h")):
                for distance in (MIN_PARALLEL_GAP, CLEARANCE):
                    values.update((box[pos] - distance, box[pos] + box[dim] + distance))
        for index, (x, y) in enumerate(self.vertices):
            if index and index % 64 == 0:
                self.checkpoint()
            axes[0].update((x - CLEARANCE, x, x + CLEARANCE))
            axes[1].update((y - CLEARANCE, y, y + CLEARANCE))
        return axes

    def on_line(self, p):
        return self.track_index.on_line(p)

    def obstacle_spans(self, axis, coordinate):
        spans = []
        for index, rect in enumerate(self.padded_bounds):
            if index and index % 64 == 0:
                self.checkpoint()
            if rect[axis]+EPS < coordinate < rect[axis+2]-EPS:
                spans.append((rect[1-axis], rect[3-axis]))
        return spans

    def clear(self, a, b):
        if a == b or a[0] != b[0] and a[1] != b[1]:
            return False
        if any(not (-EPS <= x <= self.page["width"] + EPS and -EPS <= y <= self.page["height"] + EPS)
               for x, y in (a, b)):
            return False
        axis = 0 if a[0] == b[0] else 1
        low, high = sorted((a[1-axis], b[1-axis]))
        for index, (start, end) in enumerate(self.obstacle_spans(axis, a[axis])):
            if index and index % 64 == 0:
                self.checkpoint()
            if min(high, end) > max(low, start)+EPS:
                return False
        return (not any(overlaps_box_side(a, b, box) for box in self.endpoint_boxes)
                and not self.track_index.obstructs(a, b, axis, low, high))

    def endpoint_gaps(self, a, b):
        # Other obstacles already have the larger automatic clearance buffer.
        return tuple((box["id"], gap) for box in self.endpoint_boxes
                     if (gap := parallel_clearance(a, b, box)) is not None)

    def spacing(self, lengths, segments):
        deficits = [max(0., MIN_TARGET_LENGTH - lengths[-1])]
        if len(segments) > 1:
            deficits.append(max(0., MIN_SOURCE_LENGTH - lengths[0]))
        last = len(segments) - 1
        source, target = self.endpoints
        for i, (a, b) in enumerate(segments):
            if i == last == 0 and source != target:
                continue
            deficits.extend(max(0., MIN_PARALLEL_GAP - gap) for node, gap in self.endpoint_gaps(a, b)
                            if not (i == 0 and node == source or i == last and node == target))
        return sum(gap > EPS for gap in deficits), sum(deficits)

    def paths(self, source, target):
        a, b = source.xy, target.xy
        sa, sb = NORMALS[source.side], NORMALS[target.side]
        if a == b or self.on_line(a) or self.on_line(b):
            return
        axis = 0 if sa[0] else 1
        other = 1 - axis
        if sb[axis] == 0:
            corner = (b[0], a[1]) if axis == 0 else (a[0], b[1])
            yield (a, corner, b)
            if math.dist(a, corner) + EPS < MIN_SOURCE_LENGTH or math.dist(corner, b) + EPS < MIN_TARGET_LENGTH:
                # A short elbow can use the same ports with room for each turn.
                start = tuple(round(value + step * CLEARANCE, 10) for value, step in zip(a, sa))
                end = tuple(round(value + step * MIN_TARGET_LENGTH, 10) for value, step in zip(b, sb))
                middle = (start[0], end[1]) if axis == 0 else (end[0], start[1])
                if not proper_crossing(a, start, end, b):
                    yield (a, start, middle, end, b)
            return
        # Independently rounded port centers can straddle the last decimal.
        # A jog of at most EPS is a zero segment to route_checks. Project the
        # candidate onto the source axis before scoring, keeping both port specs.
        if abs(a[other] - b[other]) <= EPS:
            aligned = (b[0], a[1]) if axis == 0 else (a[0], b[1])
            yield (a, aligned)
            return
        channels = self.guides[axis] | {(a[axis] + b[axis]) / 2}
        for position in (a[axis], b[axis]):
            channels |= {position + offset for offset in (-.50, -.30, -.18, .18, .30, .50)}
        for index, lane in enumerate(sorted(channels)):
            if index and index % 32 == 0:
                self.checkpoint()
            lane = round(lane, 10)
            if (lane - a[axis]) * sa[axis] <= EPS or (lane - b[axis]) * sb[axis] <= EPS:
                continue
            first = (lane, a[1]) if axis == 0 else (a[0], lane)
            last = (lane, b[1]) if axis == 0 else (b[0], lane)
            yield (a, first, last, b)

    def score(self, points, source, target):
        if (len(points) < 2 or len(set(points)) != len(points)
                or axial_direction(points[0], points[1]) != NORMALS[source.side]
                or axial_direction(points[-1], points[-2]) != NORMALS[target.side]
                or any(self.on_line(p) for p in points)):
            return None
        segments = list(zip(points, points[1:]))
        if not all(self.clear(a, b) for a, b in segments):
            return None
        lengths = [math.dist(a, b) for a, b in segments]
        visual_defects, shortfall = self.spacing(lengths, segments)
        length = sum(lengths)
        direct = sum(abs(a-b) for a, b in zip(points[0], points[-1]))
        detour = length > max(SEVERE_DETOUR_LENGTH_IN, SEVERE_DETOUR_RATIO * direct) + EPS
        cost = length + shortfall
        if len(lengths) > 1:
            cost += 1.7 * sum(max(0, .30 - length) for length in lengths)
        cost += source.penalty + target.penalty
        fit_penalty = self.space.penalty(points) if self.space is not None else 0
        return visual_defects, fit_penalty, detour, len(points) - 2, round(cost, 8)

    def terminal_variants(self, points, source, target):
        """Give a short grid-route elbow room while retaining its glued endpoints."""
        if len(points) < 4:
            return
        candidate = points
        for reverse, port, distance in ((False, source, MIN_SOURCE_LENGTH), (True, target, MIN_TARGET_LENGTH)):
            path = candidate[::-1] if reverse else candidate
            if math.dist(path[0], path[1]) + EPS >= distance:
                continue
            normal = NORMALS[port.side]
            axis = 0 if normal[0] else 1
            turn = round(port.xy[axis] + normal[axis] * distance, 10)
            modified = list(path)
            for i in (1, 2):
                p = list(path[i])
                p[axis] = turn
                modified[i] = tuple(p)
            if axial_direction(modified[2], modified[3]) != axial_direction(path[2], path[3]):
                continue
            changed = list(zip(modified, modified[1:]))
            if any(proper_crossing(a, b, c, d) or overlap(a, b, c, d)
                   for i, (a, b) in enumerate(changed[:3]) for c, d in changed[i+2:]):
                continue
            modified = tuple(modified[::-1] if reverse else modified)
            if self.score(modified, source, target) is not None:
                candidate = modified
                yield modified

    def grid_route(self, sources, targets, consume):
        """Bounded multi-source A* for routes that need more than one channel."""
        axes = [set(axis) for axis in self.guides]
        for ports, distance in ((sources, MIN_SOURCE_LENGTH), (targets, MIN_TARGET_LENGTH)):
            for port in ports:
                self.checkpoint()
                for i, value in enumerate(port.xy):
                    axes[i].update((value - CLEARANCE, value, value + CLEARANCE))
                normal = NORMALS[port.side]
                axis = 0 if normal[0] else 1
                axes[axis].add(port.xy[axis] + distance * normal[axis])
        coordinates = [sorted({round(x, 10) for x in axis if -EPS <= x <= self.page[dim] + EPS})
                       for dim, axis in zip(("width", "height"), axes)]
        indices = [{value: i for i, value in enumerate(axis)} for axis in coordinates]
        def lead(port, length):
            return tuple(round(value + length * step, 10) for value, step in zip(port.xy, NORMALS[port.side]))

        # First and last grid turns occur beyond the minimum visible leads. The
        # optimizer cannot spend this reserved arrow space to win on length.
        starts = {(lead(port, MIN_SOURCE_LENGTH), NORMALS[port.side]): port for port in sources
                  if not self.on_line(port.xy) and self.clear(port.xy, lead(port, MIN_SOURCE_LENGTH))}
        goals = defaultdict(list)
        for port in targets:
            self.checkpoint()
            approach = lead(port, MIN_TARGET_LENGTH)
            if not self.on_line(port.xy) and self.clear(approach, port.xy):
                goals[approach].append(port)
        if not starts or not goals:
            return None

        @lru_cache(maxsize=None)
        def estimate(p, direction):
            return min(abs(p[0] - q[0]) + abs(p[1] - q[1]) + BEND_COST * minimum_turns(direction, p, q)
                       for q in goals)

        queue, best, previous = [], {}, {}
        sequence = itertools.count()

        def enqueue(p, direction, cost, parent):
            state = p, direction
            if state not in best or cost < best[state]:
                best[state] = cost
                previous[state] = parent
                remaining = estimate(p, direction)
                heapq.heappush(queue, (cost + remaining, remaining, next(sequence), state, cost))

        for (p, direction), port in starts.items():
            enqueue(p, direction, port.penalty, None)
        popped = 0
        while queue:
            popped += 1
            if popped % 32 == 0:
                self.checkpoint()
            _, _, _, state, cost = heapq.heappop(queue)
            if cost != best[state]:
                continue
            if not consume():
                return None
            p, direction = state
            for target in goals.get(p, ()):
                if direction == NORMALS[target.side]:
                    continue  # This arrival would reverse along the target lead.
                path = [target.xy, p]
                trace = state
                while previous[trace] is not None:
                    if len(path) % 64 == 0:
                        self.checkpoint()
                    trace = previous[trace]
                    path.append(trace[0])
                source = starts[trace]
                path.append(source.xy)
                points = tuple(simplify(list(reversed(path))))
                score = self.score(points, source, target)
                if score is not None and score[0] == 0:
                    return points, source, target
            i, j = indices[0][p[0]], indices[1][p[1]]
            on_track_at_p = self.on_line(p)
            for dx, dy in NORMALS.values():
                step = dx, dy
                if direction == (-dx, -dy) or on_track_at_p and direction != step:
                    continue
                if not (0 <= i + dx < len(coordinates[0]) and 0 <= j + dy < len(coordinates[1])):
                    continue
                q = coordinates[0][i + dx], coordinates[1][j + dy]
                if not self.clear(p, q):
                    continue
                turn = BEND_COST if direction is not None and direction != step else 0
                enqueue(q, step, cost + math.dist(p, q) + turn, (p, direction))
        return None

    def shorter_elbows(self, points, source, target):
        """Replace a local dogleg with a straight run or one elbow after checking the full path."""
        current = points
        score = self.score(current, source, target)
        i = 0
        while i + 3 < len(current):
            self.checkpoint()
            a, b = current[i], current[i+3]
            for elbow in ((a[0], b[1]), (b[0], a[1])):
                trial = tuple(simplify((*current[:i+1], elbow, *current[i+3:])))
                if len(trial) >= len(current):
                    continue
                segments = list(zip(trial, trial[1:]))
                if any(proper_crossing(u,v,p,q) or overlap(u,v,p,q) or
                       any(on_track(k,s,t) for k,s,t in ((u,p,q),(v,p,q),(p,u,v),(q,u,v)))
                       for n,(u,v) in enumerate(segments) for p,q in segments[n+2:]):
                    continue
                quality = self.score(trial, source, target)
                if quality is not None and quality < score:
                    current, score = trial, quality
                    i = max(0, i-2)
                    break
            else:
                i += 1
        return current

def route_edge(edge, channels, sources, targets, variants, consume, observe=None):
    candidates = []
    edges_tested = 0
    try:
        for source, target in itertools.product(sources, targets):
            channels.checkpoint()
            if edge["from"] == edge["to"] and (source.xy == target.xy or source.side == target.side and
                                              math.dist(source.xy, target.xy) + EPS < PORT_SPACING):
                continue
            for points in channels.paths(source, target):
                edges_tested += 1
                if (score := channels.score(points, source, target)) is not None:
                    candidates.append((score, points, source, target))
    finally:
        if observe is not None:
            observe("cheapPaths", edges_tested)
    candidates.sort(key=lambda item: item[0])

    if not candidates or candidates[0][0][0] or candidates[0][0][2]:
        search = consume
        if candidates:
            # An optional search for visual improvement leaves most grid
            # states available for edges that still need a legal path.
            remaining = iter(range(3000))
            search = lambda: next(remaining, None) is not None and consume()
        grid = channels.grid_route(sources, targets, search)
        if grid:
            points, source, target = grid
            reduced = channels.shorter_elbows(points, source, target)
            for path in dict.fromkeys(itertools.chain((points, reduced), channels.terminal_variants(reduced, source, target))):
                candidates.append((channels.score(path, source, target), path, source, target))
            candidates.sort(key=lambda item: item[0])
    if not candidates:
        raise GenerationError("ROUTE_UNAVAILABLE", "No legal orthogonal path with the available ports and obstacles",
                              f"edge {edge['id']}.route", edgeId=edge["id"], fromNode=edge["from"], toNode=edge["to"],
                              sourceSides=sorted({port.side for port in sources}),
                              targetSides=sorted({port.side for port in targets}))
    best = candidates[0]
    if variants:
        best = choose_label_support(edge["id"], channels, candidates, variants, observe)
    _, points, source, target = best
    for end, port in (("from", source), ("to", target)):
        edge[end + "Port"] = port.side
        if abs(port.fraction - .5) > EPS:
            edge[end + "Fraction"] = port.fraction
    # The numeric search grid rounds coordinates to ten decimals. A legal
    # paper-edge channel can therefore lie a fraction of EPS beyond the sheet.
    # Restore the exact boundary before reserving tracks and checking/exporting.
    w, h = channels.page["width"], channels.page["height"]
    edge["routePoints"] = [[min(w, max(0., x)), min(h, max(0., y))] for x, y in points]
    return edges_tested


def choose_label_support(edge_id, channels, candidates, variants, observe=None):
    """Compare similar routes and give crowded labels distinct port choices."""
    best = candidates[0]
    group, cost = best[0][:4], best[0][4]
    tested = defaultdict(int)
    best_support = (3, 0)
    for candidate in candidates:
        quality, points, source, target = candidate
        if sum(tested.values()) >= 24:
            break
        if quality[:4] != group:
            if best_support[0] < 2:
                break
            group, cost = quality[:4], quality[4]
        if quality[4] > cost + 2 * BEND_COST:
            continue
        pair = (source, target)
        if tested[pair] == 2:
            continue
        tested[pair] += 1
        support = label_support(edge_id, points, variants, channels.page, channels.blockers, channels.tracks,
                                checkpoint=channels.checkpoint, observe=observe)
        if support < best_support:
            best, best_support = candidate, support
        if support == (0, 0):
            break
    return best


def shared_axis(a, b, p, q):
    for axis in (0, 1):
        if abs(a[axis]-b[axis]) <= EPS and abs(p[axis]-q[axis]) <= EPS:
            along = 1-axis
            lo = max(min(a[along], b[along]), min(p[along], q[along]))
            hi = min(max(a[along], b[along]), max(p[along], q[along]))
            if hi-lo > EPS:
                return axis
    return None


def track_pitch(left, right, group_spacing=.12):
    """Required center distance, accounting for both actual stroke envelopes."""
    ink = (left.get("lineWidthIn", STROKE_WIDTH) + right.get("lineWidthIn", STROKE_WIDTH)) / 2
    minimum = ink + MIN_VISIBLE_CLEARANCE
    if left.get("routeGroup") and left.get("routeGroup") == right.get("routeGroup"):
        return max(minimum, group_spacing)
    return minimum


def shared_glued_endpoint(first, second, point):
    """Only a true business endpoint of both connectors can share a point."""
    return any(first[a] == second[b] and math.dist(point, first["routePoints"][i]) <= EPS
               and math.dist(point, second["routePoints"][j]) <= EPS
               for a, i in (("from", 0), ("to", -1)) for b, j in (("from", 0), ("to", -1)))


def _corridor(indexed, pair, axis, blockers, group_spacing):
    """Find the narrowest measured cross-section along this common projected span."""
    along = 1-axis
    first, second = pair
    low = max(min(run[2][along],run[3][along]) for run in pair)
    high = min(max(run[2][along],run[3][along]) for run in pair)
    centers = sorted((first[2][axis], second[2][axis]))
    walls = [bounds(box) for box in blockers if box.get("kind", "box") in ("box", "text", "label")]
    parallel = [r for r in indexed if abs(r[2][axis]-r[3][axis]) <= EPS and
                max(r[2][along],r[3][along]) > low and min(r[2][along],r[3][along]) < high]
    cuts = sorted({low, high} | {p for wall in walls for p in (wall[along],wall[along+2]) if low < p < high}
                  | {p[along] for _,_,a,b in parallel for p in (a,b) if low < p[along] < high})
    tightest = None
    for start, end in zip(cuts, cuts[1:]):
        mid = (start+end)/2
        faces = [w for w in walls if w[along] < mid < w[along+2]]
        left = max((w[axis+2] for w in faces if w[axis+2] <= centers[0]), default=None)
        right = min((w[axis] for w in faces if w[axis] >= centers[1]), default=None)
        if left is None or right is None or any(centers[0] < w[axis] < centers[1] for w in faces):
            continue
        tracks = sorted((r for r in parallel if left <= r[2][axis] <= right and
                         min(r[2][along],r[3][along]) < mid < max(r[2][along],r[3][along])),
                        key=lambda r:(r[2][axis],r[0]["id"],r[1]))
        pitch = sum(track_pitch(a[0],b[0],group_spacing) for a,b in zip(tracks,tracks[1:]))
        required = (2*MIN_VISIBLE_CLEARANCE + pitch +
                    (tracks[0][0].get("lineWidthIn",STROKE_WIDTH)+tracks[-1][0].get("lineWidthIn",STROKE_WIDTH))/2)
        slack = right-left-required
        if tightest is None or slack < tightest["slackIn"]:
            tightest = {"spanIn":[start,end], "wallsIn":[left,right], "tracks":len(tracks),
                        "availableWidthIn":right-left,"requiredWidthIn":required,"slackIn":slack}
    return tightest


def _shift_tracks(indexed, moving, anchor, axis, sign, group_spacing, checkpoint):
    """Propagate the smallest outward shift to neighboring occupied runs."""
    moved = {}
    pending = [(moving, anchor[2][axis] + sign * track_pitch(moving[0], anchor[0], group_spacing))]
    while pending:
        (edge, i, a, b), position = pending.pop()
        checkpoint()
        key = edge["id"], i
        current = moved.get(key, a[axis])
        if sign * (position-current) <= EPS:
            continue
        if edge.get("fixedRoute") or i == 0 or i+2 >= len(edge["routePoints"]):
            return {}
        moved[key] = position
        for other in indexed:
            peer, j, c, d = other
            if other is anchor or peer is edge or shared_axis(a,b,c,d) != axis:
                continue
            # Deterministic ordering breaks ties when several tracks coincide.
            order = sign * (c[axis]-a[axis])
            if order < -EPS or (abs(order) <= EPS and (peer["id"],j) <= key):
                continue
            pitch = track_pitch(edge, peer, group_spacing)
            peer_position = moved.get((peer["id"], j), c[axis])
            if sign * (peer_position-position) + EPS < pitch:
                pending.append((other, position+sign*pitch))
    return moved


def _legal_shifts(scene, blockers, nodes, moved, axis, group_spacing, checkpoint):
    paths = {edge["id"]: edge["routePoints"] for edge in scene["edges"]}
    trial = dict(paths)
    changed = {key for key,_ in moved}
    for key in changed:
        trial[key] = [list(point) for point in paths[key]]
    for (key,i), position in moved.items():
        trial[key][i][axis] = trial[key][i+1][axis] = position
    edges = {e["id"]:e for e in scene["edges"]}
    for key in changed:
        checkpoint()
        edge = edges[key]
        old, new = tuple(map(tuple, paths[key])), tuple(map(tuple, trial[key]))
        others = [(who,i,a,b) for who,pts in trial.items() if who != key
                  for i,(a,b) in enumerate(zip(pts,pts[1:]))]
        tracks = [(who,a,b) for who,_,a,b in others]
        vertices = {tuple(p) for _,a,b in tracks for p in (a,b)}
        channels = Channels(scene["page"], blockers, edge, tracks, vertices, checkpoint=checkpoint)
        ports = tuple(connector_port(edge, side, nodes) for side in ("from","to"))
        if channels.score(new, *ports) is None:
            return False
        old_segments, segments = list(zip(old,old[1:])), list(zip(new,new[1:]))
        lengths = lambda pairs: [math.dist(a,b) for a,b in pairs]
        if (channels.spacing(lengths(segments),segments)[0] >
                channels.spacing(lengths(old_segments),old_segments)[0]):
            return False
        direct = sum(abs(a-b) for a,b in zip(old[0],old[-1]))
        if sum(lengths(segments)) > max(sum(lengths(old_segments)), SEVERE_DETOUR_LENGTH_IN,
                                        SEVERE_DETOUR_RATIO * direct) + EPS:
            return False
        for i,((a,b),(p,q)) in enumerate(zip(segments,old_segments)):
            if axial_direction(a,b) != axial_direction(p,q):
                return False
            if any(proper_crossing(a,b,c,d) or overlap(a,b,c,d) or
                   any(on_track(k,u,v) for k,u,v in ((a,c,d),(b,c,d),(c,a,b),(d,a,b)))
                   for c,d in segments[i+2:]):
                return False
            for who,j,c,d in others:
                u,v = paths[who][j:j+2]
                parallel = shared_axis(a,b,c,d)
                if parallel is None:
                    continue
                pitch = track_pitch(edge, edges[who], group_spacing)
                old_pitch = abs(p[parallel]-u[parallel]) if shared_axis(p,q,u,v)==parallel else pitch
                if abs(a[parallel]-c[parallel]) + EPS < min(pitch, old_pitch):
                    return False
    return True


def separate_touching_tracks(scene, blockers, nodes, checkpoint):
    """Nudge automatic internal runs only if all affected paths stay legal."""
    indexed = [(e,i,p,q) for e in scene["edges"]
               for i,(p,q) in enumerate(zip(e["routePoints"], e["routePoints"][1:]))]
    repairs = []
    for number, (first, second) in enumerate(itertools.combinations(indexed, 2)):
        if number % 64 == 0:
            checkpoint()
        left, _, a, b = first
        right, _, p, q = second
        if left is right:
            continue
        axis = shared_axis(a, b, p, q)
        if axis is None:
            continue
        group_spacing = scene.get("routing", {}).get("minSpacing", .12)
        minimum = track_pitch(left, right, group_spacing)
        gap = abs(a[axis]-p[axis])
        if gap + EPS >= minimum:
            continue
        corridor = _corridor(indexed, (first, second), axis, blockers, group_spacing)
        record = {"edges":[left["id"], right["id"]], "segments":[first[1],second[1]], "axis":"xy"[axis], "beforeIn":gap,
                  "requiredIn":minimum, "corridor":corridor}
        if corridor and corridor["slackIn"] < -EPS:
            repairs.append(dict(record,status="INSUFFICIENT_CHANNEL_WIDTH"))
            continue
        for moving, neighbor in ((second, first), (first, second)):
            sign = 1 if moving[2][axis] >= neighbor[2][axis] else -1
            shifts = _shift_tracks(indexed,moving,neighbor,axis,sign,group_spacing,checkpoint)
            if shifts and _legal_shifts(scene,blockers,nodes,shifts,axis,group_spacing,checkpoint):
                for e,i,u,v in indexed:
                    if (e["id"],i) in shifts:
                        u[axis] = v[axis] = shifts[e["id"],i]
                record.update(status="MOVED", shifts=[{"edge":k,"segment":i,"coordinateIn":v}
                              for (k,i),v in shifts.items()], afterIn=abs(a[axis]-p[axis]))
                break
        record.setdefault("status", "NO_SAFE_LOCAL_SHIFT")
        repairs.append(record)
    return repairs


class _SeparatedChannels(Channels):
    """Local replan with the other connectors reserved at their physical track pitch."""

    def __init__(self, scene, blockers, edge, checkpoint, *, space=None):
        neighbors = [e for e in scene["edges"] if e["id"] != edge["id"]]
        tracks = [(e["id"],a,b) for e in neighbors for a,b in zip(e["routePoints"],e["routePoints"][1:])]
        vertices = [p for e in neighbors for p in e["routePoints"]]
        pitches = {e["id"]: track_pitch(edge,e,scene.get("routing",{}).get("minSpacing",.12)) for e in neighbors}
        self.occupied = [[], []]
        for who,a,b in tracks:
            axis = int(abs(a[0]-b[0]) > EPS)
            self.occupied[axis].append((a[axis], min(a[1-axis],b[1-axis]), max(a[1-axis],b[1-axis]), pitches[who]))
        super().__init__(scene["page"],blockers,edge,tracks,vertices,space=space,checkpoint=checkpoint)
        for axis, runs in enumerate(self.occupied):
            for coordinate, _, _, pitch in runs:
                self.guides[axis].update((coordinate-pitch, coordinate+pitch))

    def clear(self, a, b):
        if not super().clear(a,b):
            return False
        axis = int(abs(a[0]-b[0]) > EPS)
        lo, hi = sorted((a[1-axis],b[1-axis]))
        return not any(abs(a[axis]-coordinate) + EPS < pitch and min(hi,end)-max(lo,start) > EPS
                       for coordinate,start,end,pitch in self.occupied[axis])


def _replan_track(scene, edge, blockers, nodes, measured, consume, checkpoint, observe, authored_ports=None):
    if edge.get("fixedRoute"):
        return None
    ports = [connector_port(edge, end, nodes) for end in ("from", "to")]
    alternatives = [([ports[0]], [ports[1]], False)]
    if authored_ports is not None:
        # The current ports are generated results, not necessarily user locks.
        # Reconsider unoccupied ports only when the original input permits it.
        used = defaultdict(list)
        for neighbor in scene["edges"]:
            if neighbor["id"] == edge["id"]:
                continue
            for end in ("from", "to"):
                port = connector_port(neighbor, end, nodes)
                used[neighbor[end], port.side].append(port.fraction)
        candidate = dict(edge)
        for end in ("from", "to"):
            candidate.pop(end + "Fraction", None)
            if authored_ports.get(end) is None:
                candidate.pop(end + "Port", None)
            else:
                candidate[end + "Port"] = authored_ports[end]
        try:
            sources = port_options(candidate, "from", nodes, used, set(), checkpoint)
            targets = port_options(candidate, "to", nodes, used, set(), checkpoint)
            alternatives.append((sources, targets, True))
        except GenerationError as exc:
            if exc.diagnostic["code"] != "PORT_CAPACITY":
                raise
    old = edge["routePoints"]
    length = lambda points: sum(math.dist(a,b) for a,b in zip(points,points[1:]))
    for sources, targets, alternate in alternatives:
        candidate = dict(edge)
        if alternate:
            candidate.pop("fromFraction", None)
            candidate.pop("toFraction", None)
        channels = _SeparatedChannels(scene, blockers, candidate, checkpoint)
        try:
            count = route_edge(candidate, channels, sources, targets, measured.get(edge["id"]), consume, observe)
        except GenerationError as exc:
            if exc.diagnostic["code"] != "ROUTE_UNAVAILABLE":
                raise
            continue
        new = candidate["routePoints"]
        direct = sum(abs(a-b) for a,b in zip(new[0],new[-1]))
        if length(new) > max(length(old), SEVERE_DETOUR_LENGTH_IN, SEVERE_DETOUR_RATIO * direct) + EPS:
            continue
        for name in ("fromPort", "toPort", "fromFraction", "toFraction"):
            edge.pop(name, None)
            if name in candidate:
                edge[name] = candidate[name]
        edge["routePoints"] = new
        return count
    return None


def resolve_track_conflicts(scene, blockers, nodes, measured, consume, checkpoint, observe=None, authored_ports=None):
    repairs = separate_touching_tracks(scene, blockers, nodes, checkpoint)
    edges = {e["id"]:e for e in scene["edges"]}
    local_candidates = 0
    rerouted = set()
    for record in repairs:
        if record["status"] == "MOVED":
            continue
        if set(record["edges"]).intersection(rerouted):
            # The replacement path was checked against every other run at full pitch.
            record["status"] = "RESOLVED_BY_REPLAN"
            continue
        for who in reversed(record["edges"]):
            locks = None if authored_ports is None else authored_ports[who]
            count = _replan_track(scene,edges[who],blockers,nodes,measured,consume,checkpoint,observe,locks)
            if count is not None:
                record.update(status="REROUTED", reroutedEdge=who)
                local_candidates += count
                rerouted.add(who)
                break
        else:
            raise GenerationError("PARALLEL_TRACK_NO_SPACE",
                                  "Fixed ports, channel clearance and the available search could not separate these tracks",
                                  f"edge {record['edges'][0]}.route", trackConflict=record)
    return repairs, local_candidates


def route_auto(scene, blockers, measured, attempt, *, first_edges=(), checkpoint=None, order_key=None,
               observe=None, page_policy=None, repair_axis=None):
    checkpoint = checkpoint or ignore_checkpoint
    nodes = {node["id"]: node for node in scene["nodes"]}
    edges = [dict(edge) for edge in scene["edges"]]
    authored_ports = {edge["id"]: {end: edge.get(end + "Port") for end in ("from", "to")} for edge in edges}
    work = dict(scene, edges=edges)
    fixed = [edge for edge in edges if edge.get("fixedRoute")]
    free = [edge for edge in edges if not edge.get("fixedRoute")]
    used = defaultdict(list)
    degrees = Counter(edge[end] for edge in edges for end in ("from", "to"))
    claimed = {(edge[end], edge[end + "Port"]) for edge in edges for end in ("from", "to")
               if edge.get(end + "Port") and nodes[edge[end]]["kind"] != "box"}
    tracks, vertices, reserved = [], [], []

    def reserve(edge):
        points = edge["routePoints"]
        reserved.append(edge)
        for index, p in enumerate(points):
            if index % 64 == 0:
                checkpoint()
            vertices.append(tuple(p))
            if index:
                tracks.append((edge["id"], points[index-1], p))
        for end in ("from", "to"):
            port = connector_port(edge, end, nodes)
            used[edge[end], port.side].append(port.fraction)

    for edge in fixed:
        edge["routePoints"] = edge["fixedRoute"]
        reserve(edge)

    def priority(edge):
        checkpoint()
        first, second = nodes[edge["from"]], nodes[edge["to"]]
        a, b = center(first), center(second)
        direction = axial_direction(a, b)
        side = next((name for name in SIDES if NORMALS[name] == direction), None)
        straight = False
        if side:
            opposite = SIDES[(SIDES.index(side) + 2) % 4]
            source, target = make_port(first, side), make_port(second, opposite)
            if edge.get("fromPort", side) == side and edge.get("toPort", opposite) == opposite:
                channels = Channels(scene["page"], blockers, edge, tracks, vertices, checkpoint=checkpoint)
                straight = channels.score((source.xy, target.xy), source, target) is not None
        constrained = sum(end + "Port" in edge for end in ("from", "to"))
        distance = abs(a[0] - b[0]) + abs(a[1] - b[1])
        # A targeted retry reserves the named edge's still-legal ports before
        # neighboring edges can occupy them. Fixed routes are reserved first.
        key = edge["id"] not in first_edges, not straight, -constrained
        if attempt == 1 and len(edges) >= 20:
            # Give high-degree endpoints an early, bounded alternative ordering
            # before late fan-in edges inherit the remaining congested ports.
            # Explicit port constraints and targeted repairs still go first.
            degree = max(degrees[edge["from"]], degrees[edge["to"]])
            key = (edge["id"] not in first_edges, -constrained,
                   -degree if degree >= 5 else 0, not straight)
        if attempt == 2:
            return (*key, b, a)
        return (*key, distance if attempt == 0 else -distance, a, b)

    order = sorted(free, key=priority)
    if order_key is not None:
        order_key(tuple(edge["id"] for edge in itertools.chain(fixed, order)))
    space = RouteSpace(scene, page_policy)
    states = candidates = 0

    def consume():
        nonlocal states
        if states == STATE_LIMIT:
            return False
        states += 1
        if observe is not None and states % 256 == 0:
            observe("gridStates", 256)
        return True

    try:
        for edge in order:
            checkpoint()
            if observe is not None:
                observe("routingEdges")
            if attempt == 1 and len(edges) >= 20:
                # Reserve the physical width of already routed parallel runs
                # while choosing a path, instead of waiting for a late repair
                # after every endpoint and channel has already been consumed.
                partial = dict(work, edges=[*reserved, edge])
                channels = _SeparatedChannels(partial, blockers, edge, checkpoint, space=space)
            else:
                channels = Channels(work["page"], blockers, edge, tracks, vertices, space=space, checkpoint=checkpoint)
            sources = port_options(edge, "from", nodes, used, claimed, checkpoint)
            targets = port_options(edge, "to", nodes, used, claimed, checkpoint)
            if repair_axis is not None and edge["id"] in first_edges:
                # A severe detour can arise from an earlier sibling reserving
                # the exit facing this target. Try opposite, facing sides as
                # a separate checked candidate; authored ports take priority.
                delta = center(nodes[edge["to"]])[repair_axis] - center(nodes[edge["from"]])[repair_axis]
                if abs(delta) > EPS:
                    sides = ("right", "left") if repair_axis == 0 else ("bottom", "top")
                    start, end = sides if delta > 0 else reversed(sides)
                    if not edge.get("fromPort"):
                        sources = [p for p in sources if p.side == start] or sources
                    if not edge.get("toPort"):
                        targets = [p for p in targets if p.side == end] or targets
            try:
                candidates += route_edge(edge, channels, sources, targets, measured.get(edge["id"]), consume, observe)
            except GenerationError as error:
                if states == STATE_LIMIT:
                    error.diagnostic.update(code="ROUTE_SEARCH_LIMIT", searchStates=states,
                                            message="No legal route was found within the routing search budget")
                raise
            reserve(edge)
            space.accept(edge["routePoints"])
        repairs, extra = resolve_track_conflicts(work, blockers, nodes, measured, consume, checkpoint, observe,
                                                 authored_ports=authored_ports)
        candidates += extra
        if any(item.get("reroutedEdge") for item in repairs):
            tracks = [(e["id"],a,b) for e in edges for a,b in zip(e["routePoints"],e["routePoints"][1:])]
    finally:
        if observe is not None:
            observe("gridStates", states % 256)
    checkpoint()
    work["_routingValidation"] = {
        "algorithm": "Joint port/channel candidates with bounded orthogonal grid search",
        "plannedEdges": len(edges), "overlaps": 0, **route_statistics(edges, nodes, tracks, checkpoint=checkpoint),
        "searchStates": states, "gridLimitReached": states == STATE_LIMIT,
        "routeCandidatesTested": candidates, "fixedRoutes": len(fixed), "parallelTrackRepairs": repairs,
        "routeQuality": detour_review(edges, {e["id"]: e for e in scene["edges"]}),
    }
    return work


def detour_review(edges, authored):
    """Assess routed length against the distance between the actual glued endpoints."""
    severe, constrained = [], []
    for edge in edges:
        points = edge["routePoints"]
        direct = sum(abs(a-b) for a, b in zip(points[0], points[-1]))
        length = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
        if length <= max(SEVERE_DETOUR_LENGTH_IN, SEVERE_DETOUR_RATIO * direct) + EPS:
            continue
        source = authored[edge["id"]]
        issue = dict(id=edge["id"], type="SEVERE_DETOUR", lengthIn=round(length, 6),
                     directIn=round(direct, 6), ratio=round(length/direct, 6) if direct > EPS else None)
        if source.get("route") or source.get("fixedRoute"):
            issue["reason"] = "EXPLICIT_ROUTE"
        elif source.get("role") == "feedback" or source["from"] == source["to"]:
            issue["reason"] = "FEEDBACK_ROUTE"
        elif source.get("fromPort") and source.get("toPort"):
            issue["reason"] = "EXPLICIT_PORTS"
        (constrained if "reason" in issue else severe).append(issue)
    return {"status": "NEEDS_FIX" if severe else "PASS", "severeDetours": severe, "constrainedDetours": constrained}


def route_statistics(edges, nodes, tracks, *, checkpoint=ignore_checkpoint):
    """Measure the resolved connectors, shared by routing and page selection."""
    crossings = []
    for index, ((first, a, b), (second, c, d)) in enumerate(itertools.combinations(tracks, 2)):
        if index % 64 == 0:
            checkpoint()
        if first != second and proper_crossing(a, b, c, d):
            crossings.append((first, second))
    lengths = {edge["id"]: sum(math.dist(a, b) for a, b in zip(edge["routePoints"], edge["routePoints"][1:]))
               for edge in edges}
    detours = []
    for edge in edges:
        points = edge["routePoints"]
        direct = sum(abs(a - b) for a, b in zip(center(nodes[edge["from"]]), center(nodes[edge["to"]])))
        if not edge.get("fixedRoute") and len(points) > 3 and lengths[edge["id"]] > 1.5 * direct + .50:
            detours.append(edge["id"])
    return {
        "crossings": len(crossings), "crossingEdgePairs": crossings,
        "totalBends": sum(bend_count(edge["routePoints"]) for edge in edges),
        "routeLengthIn": round(sum(lengths.values()), 8), "detourEdges": detours,
        "straightEdges": sum(len(edge["routePoints"]) == 2 for edge in edges),
    }
