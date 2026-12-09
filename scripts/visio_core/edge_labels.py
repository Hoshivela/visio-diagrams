"""Fit relation labels beside their own connector using measured text frames."""
from dataclasses import dataclass
import math

from .errors import GenerationError
from .execution import poll
from .geometry import EPS, bounds, box_distance, crosses_box, in_page, intersects
from .text_layout import fit_text, source_text, text_variants


@dataclass
class Placement:
    box: dict
    text: dict
    score: float
    segment: int
    ambiguous: bool = False
    ownership_margin: float = math.inf


def measure_labels(edges, font):
    return {edge["id"]: measure_label(edge, font) for edge in edges if edge.get("text") and not edge.get("label")}


def measure_label(edge, font):
    points = edge.get("fontSize", 10)
    bold = edge.get("bold", False)
    caps = (3.55, 3.15, 2.65, 2.20, 1.80, 1.55, 1.25, 1.05, .85, .72, .55, .45)
    return text_variants(font, edge["text"], points, bold, caps, f"edge {edge['id']}.text",
                         **label_line_metrics(font, points, bold))


def label_line_metrics(font, points, bold):
    # TEXTWIDTH includes about one space beyond the visible glyphs. Visio's
    # default paragraph SpLine=-1.2 also sets a font-independent line pitch.
    return {"line_end": font.measure(" ", points, bold)[0], "min_line_height": 1.2 * points / 72}


def fit_fixed_label(font, edge):
    fit_text(font, edge, edge["label"], f"edge {edge['id']}.text", base_size=10,
             **label_line_metrics(font, edge.get("fontSize", 10), edge.get("bold", False)))


def route_tracks(edges, checkpoint=poll):
    tracks = []
    for edge in edges:
        for a, b in zip(edge["routePoints"], edge["routePoints"][1:]):
            if len(tracks) % 64 == 0:
                checkpoint()
            tracks.append((edge["id"], a, b))
    return tracks


def label_obstruction(box, page, blockers, tracks, checkpoint):
    if not in_page(box, page):
        return "page", None
    for index, other in enumerate(blockers):
        if index and index % 64 == 0:
            checkpoint()
        if intersects(box, other):
            return "shape", other.get("id")
    for index, (edge_id, a, b) in enumerate(tracks):
        if index and index % 64 == 0:
            checkpoint()
        if crosses_box(a, b, box):
            return "connector", edge_id
    return None


def nearest_track(box, tracks, checkpoint):
    nearest = math.inf
    for index, (a, b) in enumerate(tracks):
        if index and index % 64 == 0:
            checkpoint()
        nearest = min(nearest, box_distance(box, a, b))
    return nearest


def ownership_class(own_distance, other_distance):
    """Classify unrounded distances in drawing inches with the geometry EPS."""
    if math.isinf(other_distance) and not math.isinf(own_distance):
        return "OWN_CLOSER"
    delta = other_distance - own_distance
    if delta > EPS:
        return "OWN_CLOSER"
    if delta < -EPS:
        return "OTHER_CLOSER"
    return "TIE"


def ownership_ambiguous(item):
    """Old in-memory receipts may predate the tie-aware field."""
    return item.get("ambiguous", item.get("otherCloser", False))


def frames(points, variants, blockers, *, near_only, checkpoint=poll):
    """Sample both sides of every segment, keeping the projected anchor on it."""
    pairs = list(enumerate(zip(points, points[1:])))
    pairs.sort(key=lambda pair: -math.dist(*pair[1]))
    for index, (a, b) in pairs:
        checkpoint()
        axis = 0 if abs(b[0] - a[0]) >= abs(b[1] - a[1]) else 1
        start, end = sorted((a[axis], b[axis]))
        length = end - start
        if length <= EPS:
            continue
        for measured in variants:
            w, h = measured["width"] + .02, measured["height"] + .02
            width, depth = (w, h) if axis == 0 else (h, w)
            gap = max(.04, min(.12, .32 * measured["lineHeight"]))
            for distance in (gap, .16) if near_only else (gap, .16, .30, .46):
                for side in (-1, 1):
                    anchors = [start + length * fraction for fraction in (.5, .35, .65, .15, .85)]
                    if not near_only and a[1 - axis] == b[1 - axis]:
                        # Try the space immediately before and after obstacles along long runs.
                        mid = a[1 - axis] + side * (distance + depth / 2)
                        for ordinal, box in enumerate(blockers):
                            if ordinal and ordinal % 64 == 0:
                                checkpoint()
                            extents = bounds(box)
                            along_min, along_max = extents[axis::2]
                            across_min, across_max = extents[1 - axis::2]
                            if across_min < mid + depth / 2 and across_max > mid - depth / 2:
                                anchors.extend((along_min - width / 2 - .02, along_max + width / 2 + .02))
                    for ordinal, anchor in enumerate(anchors):
                        if ordinal and ordinal % 64 == 0:
                            checkpoint()
                        if not start + EPS < anchor < end - EPS:
                            continue
                        cross = a[1 - axis] + (b[1 - axis] - a[1 - axis]) * (anchor - a[axis]) / (b[axis] - a[axis])
                        cross += side * (distance + depth / 2)
                        cx, cy = (anchor, cross) if axis == 0 else (cross, anchor)
                        box = {"x": cx - w / 2, "y": cy - h / 2, "w": w, "h": h}
                        projection = min(end, anchor + width / 2) - max(start, anchor - width / 2)
                        yield index, box, measured, projection / width, abs((anchor - start) / length - .5)


def label_support(edge_id, points, variants, page, blockers, tracks, *, checkpoint=poll, observe=None):
    """Estimate a route's label space before all connectors are placed."""
    own = [(edge_id, a, b) for a, b in zip(points, points[1:])]
    lines = own + tracks
    support = (2, 0)
    readable = 1 + min(item["text"].count("\n") for item in variants)
    count = 0
    try:
        for index, box, measured, coverage, _ in frames(points, variants, blockers, near_only=True,
                                                        checkpoint=checkpoint):
            count += 1
            if count % 32 == 0:
                checkpoint()
            if label_obstruction(box, page, blockers, lines, checkpoint):
                continue
            gap = box_distance(box, *own[index][1:])
            neighbors = nearest_track(box, ((a, b) for _, a, b in tracks), checkpoint)
            clean = neighbors >= gap + .35 * measured["lineHeight"] and coverage >= .65
            extra = max(0, measured["text"].count("\n") - readable)
            support = min(support, (int(not clean), extra))
            if support == (0, 0):
                break
    finally:
        if observe is not None:
            observe("labelSupportFrames", count)
    return support


def ownership_recovery_frames(points, variants, blockers, tracks, *, checkpoint=poll):
    """Refine the sampled spaces around a route that lacks a clear owner.

    The ordinary candidate set is tried first.  This bounded second pass uses
    additional positions between its distances, plus anchors derived from the
    projected ends of nearby tracks and obstacles.  It does not relax the
    collision or ownership checks, and is not used by the router's support
    estimate.
    """
    generated = 0
    limit = 24000
    for index, (a, b) in enumerate(zip(points, points[1:])):
        checkpoint()
        axis = 0 if abs(b[0]-a[0]) >= abs(b[1]-a[1]) else 1
        start, end = sorted((a[axis], b[axis]))
        length = end - start
        if length <= EPS:
            continue
        for measured in variants:
            w, h = measured['width']+.02, measured['height']+.02
            width, depth = (w, h) if axis == 0 else (h, w)
            gap = max(.04, min(.12, .32 * measured['lineHeight']))
            # Existing sampled distances span gap through .46 inches. Include
            # the existing minimum gap and intermediate positions in that span.
            distances = sorted(set([.04, gap] + [round(.04*i, 3) for i in range(2, 12)]))
            for side in (-1, 1):
                for distance in distances:
                    checkpoint()
                    cross = a[1-axis] + side*(distance+depth/2)
                    anchors = [start+length*i/20 for i in range(1,20)]
                    for box in blockers:
                        extents = bounds(box)
                        along_min, along_max = extents[axis::2]
                        across_min, across_max = extents[1-axis::2]
                        if across_min < cross+depth/2 and across_max > cross-depth/2:
                            anchors.extend((along_min-width/2-.02, along_max+width/2+.02))
                    for _, u, v in tracks:
                        across_min, across_max = sorted((u[1-axis],v[1-axis]))
                        if across_min <= cross+depth/2+.04 and across_max >= cross-depth/2-.04:
                            for value in (u[axis],v[axis]):
                                anchors.extend((value-width/2-.02, value+width/2+.02))
                    for anchor in sorted(set(anchors)):
                        if generated >= limit:
                            return
                        if not start+EPS < anchor < end-EPS:
                            continue
                        generated += 1
                        if generated % 32 == 0:
                            checkpoint()
                        line_cross = a[1-axis] + (b[1-axis]-a[1-axis])*(anchor-a[axis])/(b[axis]-a[axis])
                        line_cross += side*(distance+depth/2)
                        cx, cy = (anchor,line_cross) if axis == 0 else (line_cross,anchor)
                        box = {'x':cx-w/2,'y':cy-h/2,'w':w,'h':h}
                        projection = min(end,anchor+width/2)-max(start,anchor-width/2)
                        yield index, box, measured, projection/width, abs((anchor-start)/length-.5)


def placements(edge, variants, page, blockers, tracks, *, checkpoint=poll, observe=None, rejected=None,
               branch_label=False):
    points = edge["routePoints"]
    own = list(zip(points, points[1:]))
    lengths = [math.dist(a, b) for a, b in own]
    longest = max(lengths)
    others = [(a, b) for edge_id, a, b in tracks if edge_id != edge["id"]]
    original_lines = source_text(edge["text"]).count("\n")
    seen = set()
    candidates = []
    count = 0
    def collect(candidate_frames):
        nonlocal count
        for index, box, measured, coverage, eccentricity in candidate_frames:
            count += 1
            if count % 32 == 0:
                checkpoint()
            key = (index, *(round(value, 8) for value in box.values()), measured["text"])
            if key in seen:
                continue
            seen.add(key)
            obstruction = label_obstruction(box, page, blockers, tracks, checkpoint)
            if obstruction:
                if rejected is not None and len(rejected) < 8:
                    kind, object_id = obstruction
                    rejected.setdefault(obstruction, {"segment": index, "frame": box,
                                                      "objectKind": kind, "objectId": object_id})
                continue
            gap = box_distance(box, *own[index])
            nearest = nearest_track(box, others, checkpoint)
            nearest_own = nearest_track(box, own, checkpoint)
            separation = .55 * measured["lineHeight"]
            relation = ownership_class(nearest_own, nearest)
            interference = max(0, nearest_own + separation - nearest)
            added_lines = measured["text"].count("\n") - original_lines
            score = (gap + 2 * interference + 2 * (relation != "OWN_CLOSER") + .18 * (1 - coverage) + .24 * added_lines
                     + .13 * eccentricity + .18 * (1 - lengths[index] / longest))
            if branch_label:
                label_center = box["x"] + box["w"]/2, box["y"] + box["h"]/2
                score += .15 * min(4., math.dist(points[0], label_center))
            candidates.append(Placement(box, measured, score, index, relation != "OWN_CLOSER", nearest-nearest_own))
    try:
        collect(frames(points, variants, blockers, near_only=False, checkpoint=checkpoint))
        # A barely positive margin satisfies the numeric gate but can still
        # look like a tie. Reuse the router's existing 0.35-line-height visual
        # separation preference to decide whether to sample more positions.
        if not any(not option.ambiguous and option.ownership_margin >= .35*option.text["lineHeight"]
                   for option in candidates):
            collect(ownership_recovery_frames(points, variants, blockers, tracks, checkpoint=checkpoint))
    finally:
        if observe is not None:
            observe("labelFrames", count)
    return sorted(candidates, key=lambda choice: round(choice.score, 8))


def place_labels(scene, font, blockers, measured, *, compatible, authored_edges=None, checkpoint=None, observe=None):
    """Reserve fixed frames, then assign the best compatible set within a search budget."""
    page = scene["page"]
    checkpoint = checkpoint or poll
    authored = {edge["id"]: edge for edge in authored_edges or scene["edges"]}
    fixed = {node["id"] for node in scene["nodes"] if node.get("fixed")}
    labelled = [edge for edge in scene["edges"] if edge.get("text")]
    blockers = list(blockers)
    # A visual group's outline is permeable to connectors. Keep the label's
    # text frame clear of its ink on both sides (about two points per side).
    for group in scene.get("groups", ()):
        x, y, w, h = (group[k] for k in ("x", "y", "w", "h"))
        clearance = .03
        for border in (y, y + h):
            blockers.append(dict(id=group["id"], x=x-clearance, y=border-clearance, w=w+2*clearance, h=2*clearance))
        for border in (x, x + w):
            blockers.append(dict(id=group["id"], x=border-clearance, y=y-clearance, w=2*clearance, h=h+2*clearance))
    tracks = route_tracks(scene["edges"], checkpoint)
    choices = {}
    decisions = {node["id"] for node in scene["nodes"] if node.get("kind") == "diamond"}
    for edge in labelled:
        if not edge.get("label"):
            continue
        frame = edge["label"]
        path = f"edge {edge['id']}.text"
        checkpoint()
        if font is not None:
            fit_fixed_label(font, edge)
        if obstruction := label_obstruction(frame, page, blockers, tracks, checkpoint):
            raise GenerationError("LABEL_COLLISION", "Fixed label frame exceeds the page or touches diagram content",
                                  path, rectangle=frame, blockingKind=obstruction[0], blockingId=obstruction[1])
        blockers.append(dict(frame, id=edge["id"]))
    for edge in labelled:
        if edge.get("label"):
            continue
        checkpoint()
        edge_id = edge["id"]
        rejected = {}
        options = placements(edge, measured[edge_id], page, blockers, tracks,
                             checkpoint=checkpoint, observe=observe, rejected=rejected,
                             branch_label=edge["from"] in decisions)
        if not options:
            label_failure(edge, "No clear label frame near the route",
                          labelSpace=label_space(edge, authored[edge_id], fixed, measured[edge_id], rejected.values()))
        choices[edge_id] = options

    def assign(pool):
        # Prefer the least flexible label, with bounded backtracking.
        order = sorted(pool, key=lambda edge_id: (sum(option.score <= pool[edge_id][0].score + .20
                                                      for option in pool[edge_id]), -pool[edge_id][0].score))
        assigned = {}
        pending = [iter(pool[edge_id]) for edge_id in order]
        index = attempts = 0
        limit = max(16000, len(order) * 30)
        conflicting = {}
        while 0 <= index < len(order) and attempts < limit:
            if attempts % 32 == 0:
                checkpoint()
            edge_id = order[index]
            option = next(pending[index], None)
            if option is None:
                pending[index] = iter(pool[edge_id])
                index -= 1
                if index >= 0:
                    del assigned[order[index]]
                continue
            attempts += 1
            blocker = next((key for key, taken in assigned.items() if intersects(option.box, taken.box)), None)
            if blocker is not None:
                conflicting[edge_id] = {"segment": option.segment, "frame": option.box,
                                        "objectKind": "label", "objectId": blocker}
                continue
            assigned[edge_id] = option
            index += 1
        return assigned, order, index, attempts, limit, conflicting

    # First find a compatible set using unambiguous positions wherever they
    # exist. If that restricted set cannot fit, retain the original fallback
    # and let the unchanged ownership check report any unresolved ambiguity.
    preferred = {key:([option for option in options if not option.ambiguous] or options)
                 for key, options in choices.items()}
    attempts_total = 0
    try:
        assigned, order, index, attempts, limit, conflicting = assign(preferred)
        attempts_total += attempts
        if index != len(order) and any(len(preferred[k]) != len(choices[k]) for k in choices):
            assigned, order, index, attempts, limit, conflicting = assign(choices)
            attempts_total += attempts
    finally:
        if observe is not None:
            observe("labelAssignments", attempts_total)
    if index != len(order):
        crowded_id = next((edge_id for edge_id in order if edge_id in conflicting), order[0])
        crowded = next(edge for edge in labelled if edge["id"] == crowded_id)
        rejected = [conflicting[crowded_id]] if crowded_id in conflicting else []
        label_failure(crowded, "The movable label frames compete for space",
                      competingEdges=order, searchLimitReached=attempts == limit,
                      labelSpace=label_space(crowded, authored[crowded_id], fixed, measured[crowded_id], rejected))
    for edge in labelled:
        if (option := assigned.get(edge["id"])) is not None:
            original = source_text(edge["text"])
            if option.text["text"] != original:
                edge["sourceText"] = original
            edge["text"] = option.text["text"]
            edge["_lineHeight"] = option.text["lineHeight"]
            frame_key = "_inlineLabel" if compatible and not scene.get("localLayout") else "label"
            edge[frame_key] = option.box
    return {edge["id"]: ownership(edge, tracks, assigned.get(edge["id"]), checkpoint) for edge in labelled}


def label_space(edge, authored, fixed, variants, rejected):
    points = edge["routePoints"]
    return {
        "supportSegments": [{"index": i, "from": a, "to": b, "lengthIn": math.dist(a, b)}
                            for i, (a, b) in enumerate(zip(points, points[1:]))],
        "variants": [{"widthIn": item["width"]+.02, "heightIn": item["height"]+.02,
                      "lineCount": 1 + item["text"].count("\n")} for item in variants],
        "blockedSamples": list(rejected),
        "lockedPorts": {end: authored[end+"Port"] for end in ("from", "to") if authored.get(end+"Port")},
        "fixedRoute": bool(authored.get("fixedRoute")),
        "fixedEndpoints": sorted({edge[end] for end in ("from", "to") if edge[end] in fixed}),
    }


def label_failure(edge, message, **details):
    points = edge.get("fontSize", 10)
    raise GenerationError("LABEL_NO_SPACE", f"{message} at {points} pt. Allow more page or route space.",
                          f"edge {edge['id']}.text", edgeId=edge["id"], fontSize=points, **details)


def ownership(edge, tracks, option, checkpoint=poll):
    box = edge.get("label") or edge["_inlineLabel"]
    own, others = math.inf, (math.inf, None)
    for index, (edge_id, a, b) in enumerate(tracks):
        if index % 64 == 0:
            checkpoint()
        distance = box_distance(box, a, b)
        if edge_id == edge["id"]:
            own = min(own, distance)
        elif distance < others[0]:
            others = distance, edge_id
    relation = ownership_class(own, others[0])
    delta_mm = (others[0] - own) * 25.4 if others[1] else None
    return {"ownDistanceMm": round(own * 25.4, 3),
            "nearestOtherEdge": others[1], "nearestOtherDistanceMm": round(others[0] * 25.4, 3) if others[1] else None,
            "deltaMm": delta_mm, "ownershipClass": relation, "ambiguous": relation != "OWN_CLOSER",
            "otherCloser": relation == "OTHER_CLOSER", "supportSegment": option.segment if option else None}
