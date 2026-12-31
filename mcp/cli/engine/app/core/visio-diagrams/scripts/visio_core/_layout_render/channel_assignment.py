"""Private, bounded channel assignment on resolved orthogonal routes, in page inches."""
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from itertools import combinations
import math

from ..errors import GenerationError
from ..geometry import EPS, MIN_PARALLEL_GAP, MIN_SOURCE_LENGTH, MIN_TARGET_LENGTH, STROKE_WIDTH, proper_crossing
from ..line_jumps import JUMP_RADIUS
from ..routing import CLEARANCE, detour_review, route_statistics, shared_axis, track_pitch
from ..scene import check_track_contacts, route_checks


@dataclass(frozen=True)
class Corridor:
    axis: int
    low: float
    high: float
    start: float
    end: float
    near: frozenset
    far: frozenset

    def facing(self, edge):
        a, b = edge["from"], edge["to"]
        sides = ("right", "left") if self.axis == 0 else ("bottom", "top")
        if a in self.near and b in self.far:
            return sides
        if b in self.near and a in self.far:
            return sides[::-1]
        return None

    def intersects(self, a, b):
        x, y = self.axis, 1-self.axis
        return (max(a[x], b[x]) >= self.low and min(a[x], b[x]) <= self.high and
                max(a[y], b[y]) >= self.start and min(a[y], b[y]) <= self.end)


def resolve_corridor(scene, keys):
    """Use only the two supplied visible regions. Never infer traffic from text."""
    groups = {g["id"]: g for g in scene.get("groups", ())}
    children = defaultdict(set)
    for node in scene["nodes"]:
        if node.get("kind") == "container":
            groups[node["id"]] = node
        if node.get("parent"):
            children[node["parent"]].add(node["id"])

    def contents(group):
        owned = set(group.get("members", ())) | children[group["id"]]
        pending = list(owned)
        while pending:
            for k in children[pending.pop()] - owned:
                owned.add(k)
                pending.append(k)
        return frozenset(owned)

    if any(key not in groups for key in keys):
        raise GenerationError("MISSING_ROUTING_REGION", "Corridor endpoints must be visible groups or containers",
                              "candidate.corridor", requested=keys, available=sorted(groups))
    for i, (ax, dim, other, depth) in enumerate((("x", "w", "y", "h"), ("y", "h", "x", "w"))):
        a, b = sorted((groups[k] for k in keys), key=lambda g: g[ax])
        low, high = a[ax]+a[dim], b[ax]
        if high-low > EPS:
            return Corridor(i, low, high, min(a[other], b[other]),
                            max(a[other]+a[depth], b[other]+b[depth]), contents(a), contents(b))
    raise GenerationError("NO_ROUTING_CORRIDOR", "Regions leave no open horizontal or vertical interval",
                          "candidate.corridor", requested=keys)


def _verify(work, blockers, checkpoint):
    nodes = {node["id"]: node for node in work["nodes"]}
    edges = work["edges"]
    runs = []
    for edge in edges:
        checkpoint()
        route_checks(edge, nodes, blockers, work["page"])
        points = edge["routePoints"]
        runs.extend((edge, j, a, b) for j, (a, b) in enumerate(zip(points, points[1:])))
    check_track_contacts(edges)
    for idx, ((e, i, a, b), (f, j, p, q)) in enumerate(combinations(runs, 2)):
        if idx % 128 == 0:
            checkpoint()
        axis = shared_axis(a, b, p, q)
        if e is f:
            if (axis is not None and abs(a[axis]-p[axis]) <= EPS) or (j > i+1 and proper_crossing(a, b, p, q)):
                raise GenerationError("SELF_OVERLAP_OR_CROSSING", "Shifted track folds onto itself",
                                      "edge " + e["id"] + ".route", segments=[i, j])
        elif axis is not None and abs(a[axis]-p[axis])+EPS < track_pitch(e, f):
            raise GenerationError("PARALLEL_TRACK_NO_SPACE", "Shifting would violate parallel spacing",
                                  "edge " + e["id"] + ".route", other=f["id"], segments=[i, j],
                                  separation=abs(a[axis]-p[axis]), minimum=track_pitch(e, f))
    return nodes, [(e["id"], a, b) for e, _, a, b in runs]


def allocate(work, blockers, corridor, spec, checkpoint, record):
    """Spread interior legs only. A failed proposal cannot partially modify any edge."""
    axis = corridor.axis
    categories = spec.get("categories", {})
    roster, pinned = [], []
    for edge in work["edges"]:
        points = edge["routePoints"]
        for i, (a, b) in enumerate(zip(points, points[1:])):
            if (not corridor.intersects(a, b) or abs(a[axis]-b[axis]) > EPS or
                    not corridor.low < a[axis] < corridor.high):
                continue
            if (i == 0 or i == len(points)-2 or edge.get("fixedRoute") or edge.get("label") or
                    abs(points[i-1][1-axis]-a[1-axis]) > EPS or abs(points[i+2][1-axis]-b[1-axis]) > EPS):
                pinned.append(a[axis])
            else:
                roster.append((a[axis], edge, i))

    # Reserve the full ink/clearance pitch and a jump footprint. Clip enumeration
    # to the router's finite connection capacity even on an oversized page.
    pitch = max(CLEARANCE, MIN_PARALLEL_GAP, 2*JUMP_RADIUS + STROKE_WIDTH)
    width = corridor.high - corridor.low
    count = min(math.floor(width/pitch+.5), 2*80)
    slots = [corridor.low + pitch*(i+.5) for i in range(count)]
    slots = [x for x in slots if x < corridor.high-EPS and
             all(abs(x-p)+EPS >= max(MIN_PARALLEL_GAP, 2*JUMP_RADIUS+STROKE_WIDTH) for p in pinned)]
    record.update(axis="xy"[axis], boundsIn=[corridor.low, corridor.high],
                  alongIn=[corridor.start, corridor.end], pitchIn=pitch, availableSlotsIn=slots[:],
                  capacity=len(slots), pinnedIn=pinned, requested=len(roster))
    if not roster or len(slots)<len(roster):
        record["status"] = "NO_FREE_LEGS" if not roster else "INSUFFICIENT_FREE_SLOTS"
        return

    shared = {key: idx for idx, group in enumerate(spec.get("shared", [])) for key in group}
    preferred = {key:i for i,key in enumerate(spec.get("preferred", []))}
    direct_classes = {categories.get(e["id"]) for e in work["edges"] if corridor.facing(e)}
    class_order = list(dict.fromkeys(categories.get(e["id"]) for e in work["edges"]))
    def rank(item):
        x, edge, _ = item
        key = edge["id"]
        group = categories.get(key)
        # For semantic routing, through traffic precedes local classes. Keep
        # first-occurrence order between classes within each band.
        band = (group in direct_classes, class_order.index(group)) if spec["strategy"] == "C" else ()
        return preferred.get(key, len(preferred)), shared.get(key, len(shared)), band, x, key

    assigned = []
    for _ in roster:
        checkpoint()
        occupied = [corridor.low, corridor.high, *pinned, *assigned]
        x = max(slots, key=lambda slot: min(abs(slot-y) for y in occupied))
        assigned.append(x)
        slots.remove(x)
    changed = deepcopy(work)
    copied = {e["id"]: e for e in changed["edges"]}
    allocation = []
    for slot, (old, edge, i) in zip(sorted(assigned), sorted(roster, key=rank)):
        key = edge["id"]
        points = copied[key]["routePoints"]
        for j in (i, i+1):
            p = list(points[j])
            p[axis] = slot
            points[j] = p
        allocation.append(dict(connection=key, segment=i, category=categories.get(key),
                               beforeIn=old, proposedIn=slot))
    record["allocation"] = allocation
    try:
        for e in work["edges"]:
            before, after = e["routePoints"], copied[e["id"]]["routePoints"]
            if before == after:
                continue
            for j, required in ((0, MIN_SOURCE_LENGTH), (-2, MIN_TARGET_LENGTH)):
                prior = math.dist(before[j], before[j+1])
                actual = math.dist(after[j], after[j+1])
                if actual + EPS < min(required, prior):
                    raise GenerationError("SHORTENED_PORT_LEAD", "Reject a short terminal lead",
                                          "edge " + e["id"] + ".route", minimum=required, actual=actual)
        _verify(changed, blockers, checkpoint)
    except GenerationError as err:
        record.update(status="REJECTED", reason=err.diagnostic)
        return
    work["edges"] = changed["edges"]
    record["status"] = "ASSIGNED"


def refresh(work, authored, checkpoint):
    """Recompute all route metrics against the authored locks, not trial port preferences."""
    edges = work["edges"]
    nodes = {n["id"]:n for n in work["nodes"]}
    runs = [(e["id"],a,b) for e in edges for a,b in zip(e["routePoints"],e["routePoints"][1:])]
    stats = route_statistics(edges, nodes, runs, checkpoint=checkpoint)
    stats["routeQuality"] = detour_review(edges, authored)
    work["_routingValidation"].update(stats)

