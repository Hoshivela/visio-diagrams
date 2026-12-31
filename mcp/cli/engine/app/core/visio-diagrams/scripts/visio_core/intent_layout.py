"""Bounded, text-aware block placement for explicitly classified relationships."""
from collections import defaultdict
from copy import deepcopy
from itertools import combinations
from statistics import median

from .containers import prepare
from .edge_labels import measure_labels
from .errors import GenerationError
from .execution import poll
from .geometry import MIN_VISIBLE_CLEARANCE, STROKE_WIDTH, in_page, intersects
from .intent_anchors import check_locked_overlap, fit_among_anchors
from .layout import port_loads, port_minimum, size_node
from .reading_bands import arrange_bands, check_band_order
from .text_layout import minimum_wrap_width, node_text_metrics, wrap_text
from .workflow_alignment import apply_workflow_tracks, workflow_rules


def fail(code, message, path, **details):
    raise GenerationError(code, message, path, **details)


def ranked(items, pairs, parallel, align_branches=False):
    """Collapse ordered peers before assigning longest-predecessor ranks."""
    representative = {item: item for item in items}
    for peers in parallel:
        for item in peers:
            representative[item] = peers[0]
    parents = {key: set() for key in representative.values()}
    for first, second in pairs:
        a, b = representative[first], representative[second]
        if a == b:
            fail("INTENT_RANK_CONFLICT", "Precedence contradicts parallel alignment", "$.layout",
                 first=first, second=second)
        parents[b].add(a)
    ranks = {}
    while len(ranks) < len(parents):
        poll()
        ready = [k for k in parents if k not in ranks and parents[k] <= ranks.keys()]
        if not ready:
            fail("INTENT_RANK_CYCLE", "Main relationships and local order contain a cycle", "$.layout",
                 items=[k for k in parents if k not in ranks])
        for key in ready:
            ranks[key] = max((ranks[p] for p in parents[key]), default=-1) + 1
    lanes = defaultdict(list)
    for key in dict.fromkeys(representative.values()):
        lanes[ranks[key]].append(key)
    peer_lists = {p[0]: p for p in parallel}
    lateral = {}
    ordered = []
    for rank in sorted(lanes):
        lane = lanes[rank]
        if align_branches and rank:
            # A whole declared parallel list moves together. Relative order
            # within it, and all along-axis ranks, remain authoritative.
            lane = sorted(lane, key=lambda key: median(lateral[p] for p in parents[key]))
        row = []
        count = sum(len(peer_lists.get(k, [k])) for k in lane)
        for key in lane:
            peers = peer_lists.get(key, [key])
            lateral[key] = (len(row) + len(peers) / 2) / count
            row.extend(peers)
        ordered.append(row)
    return ordered


def arrange(items, lanes, horizontal, gap, cross_gap, slots=None, *, rank_gaps=None, sibling_gaps=None):
    """Place measured rectangles into aligned ranks; return their occupied bounds."""
    main, cross, u, v = ("w", "h", "x", "y") if horizontal else ("h", "w", "y", "x")
    slots = slots or {}
    rank_gaps = rank_gaps or {}
    sibling_gaps = sibling_gaps or {}
    peer_gaps = [sibling_gaps.get(i, cross_gap) for i in range(len(lanes))]
    breadths = [[slots.get(k, items[k][cross]) for k in lane] for lane in lanes]
    spans = [sum(row) + peers * (len(row) - 1) for row, peers in zip(breadths, peer_gaps)]
    pivots = []
    for lane, row, span, peers in zip(lanes, breadths, spans, peer_gaps):
        middle = len(row) // 2
        if lane[0] in slots and len(row) % 2:
            # Place the actual middle track on the spine, even if a locked
            # outer shape makes the two halves use unequal amounts of paper.
            pivots.append(sum(row[:middle]) + peers * middle + row[middle] / 2)
        else:
            pivots.append(span / 2)
    axis = max(pivots)
    extent = axis + max(span - pivot for span, pivot in zip(spans, pivots))
    offset = 0
    for i, (lane, pivot) in enumerate(zip(lanes, pivots)):
        thickness = max(items[k][main] for k in lane)
        lateral = axis - pivot
        for k in lane:
            item = items[k]
            item[u] = offset + (thickness - item[main]) / 2
            slot = slots.get(k, item[cross])
            item[v] = lateral + (slot - item[cross]) / 2
            lateral += slot + peer_gaps[i]
        offset += thickness
        if i < len(lanes) - 1:
            offset += rank_gaps.get(i, gap)
    return (offset, extent) if horizontal else (extent, offset)


def leaf_sizes(nodes, edges, font, width_cap, use_draft, fit_titles=False):
    loads = port_loads(edges)
    for n in nodes.values():
        poll()
        size_node(n, font, loads[n["id"]], width_limit=width_cap if fit_titles else None)
        if n.get("detail") and "size" not in n.get("_input", {}):
            points = n.get("fontSize", 11)
            title = max(font.measure(s, points, n.get("bold", False))[0] for s in n["text"].split("\n"))
            body = max(font.measure(s, n.get("detailFontSize", 10), False)[0] for s in n["detail"].split("\n"))
            # Use a content-derived width for short cards; reserve enough width
            # for the longer text, then calculate height from its actual wrap.
            min_w, min_h = port_minimum(n["kind"], loads[n["id"]])
            text_floor = minimum_wrap_width(font, n["text"], points, n.get("bold", False))
            detail_floor = minimum_wrap_width(font, n["detail"], n.get("detailFontSize", 10), False)
            n["w"] = max(min_w, min(width_cap, max(title, body) + .23), text_floor, detail_floor)
            metrics = node_text_metrics(font, n, n["w"])
            n["h"] = max(min_h, metrics["height"] + .08)
        draft = n.get("draft", {}).get("size")
        if use_draft and draft and "size" not in n["_input"]:
            n.update(w=draft["width"], h=draft["height"])


def bounds(members):
    left = min(m["x"] for m in members)
    top = min(m["y"] for m in members)
    return left, top, max(m["x"] + m["w"] for m in members), max(m["y"] + m["h"] for m in members)


def frame_group(group, nodes, font):
    left, top, right, bottom = bounds([nodes[k] for k in group["members"]])
    padding = group.get("padding", .16)
    title = group.get("title", "")
    native = group.get("kind") == "container"
    bold = group.get("bold", False) if native else True
    points = group.get("fontSize", 11)
    # Like connector labels, an independent visual-group title is composed by
    # Visio with extra line-end width beyond GDI's visible-glyph measurement.
    # Include that space before wrapping and sizing, rather than clipping the
    # frame to the bare glyph width. Native container sizing is unchanged.
    line_end = font.measure(" ", points, bold)[0] if title and not native else 0
    right = max(right, left + minimum_wrap_width(font, title, points, bold) + line_end)
    box = wrap_text(font, title, points, bold, right-left, "group "+group["id"], line_end=line_end)
    header = group.get("headerHeight", box["height"] + .055)
    if native:
        # Use the same header metrics as prepare() for native containers.
        # Visual group headings have their own frame and type style.
        header = group.get("headerHeight", max(.32, box["height"] + .04) if title else .20)
    return {**group, "x": left-padding, "y": top-padding-header,
            "w": right-left+2*padding, "h": bottom-top+2*padding+header, "headerHeight": header,
            "_textFrame": {"x": left, "y": top-padding-header, "w": box["width"]+.002, "h": header},
            "fontSize": group.get("fontSize", 11), "text": box["text"], "bold": True, "_lineHeight":box["lineHeight"]}


def shift(items, dx, dy):
    for item in items:
        item["x"] += dx
        item["y"] += dy


def peer_components(blocks, owner, parallel):
    """Keep blocks linked by leaf alignment in a common coordinate system."""
    neighbors = {key: set() for key in blocks}
    before = {key: set() for key in blocks}
    after = {key: set() for key in blocks}
    index = {key: i for i, key in enumerate(blocks)}
    for peers in parallel:
        for first, second in zip(peers, peers[1:]):
            a, b = owner[first], owner[second]
            if a != b:
                neighbors[a].add(b)
                neighbors[b].add(a)
                before[b].add(a)
                after[a].add(b)

    components = {}
    assigned = set()
    for root in blocks:
        if root in assigned:
            continue
        connected = {root}
        pending = [root]
        while pending:
            others = neighbors[pending.pop()] - connected
            connected.update(others)
            pending.extend(others)
        assigned.update(connected)
        # Resolve cross-axis order only. Different members of the same block
        # may align with different ranks in several neighboring blocks.
        degree = {key: len(before[key]) for key in connected}
        ready = [key for key in connected if degree[key] == 0]
        ordered = []
        while ready:
            following = []
            for key in sorted(ready, key=index.__getitem__):
                ordered.append(key)
                for child in after[key]:
                    degree[child] -= 1
                    if degree[child] == 0:
                        following.append(child)
            ready = following
        if len(ordered) != len(connected):
            remaining = sorted((key for key in connected if degree[key]), key=index.__getitem__)
            fail("INTENT_PARALLEL_CONFLICT", "Parallel lists require conflicting block order",
                 "$.layout.parallel", blocks=remaining,
                 peers=[p for p in parallel if any(owner[n] in remaining for n in p)])
        components[root] = ordered
    return components


def place_component(keys, blocks, leaves, lanes, horizontal, along, across, font, local_lanes, spacings=()):
    """Align leaf centers on shared ranks, then pack their measured frames."""
    axis, length, cross, breadth = ("x","w","y","h") if horizontal else ("y","h","x","w")
    cursor = 0
    centers = {}
    for index, lane in enumerate(lanes):
        thickness = max(leaves[n][length] for n in lane)
        for n in lane:
            centers[n] = cursor + thickness / 2
        extra = max((s["extraGapIn"] for s in spacings
                     if s["action"] == "rankApproach" and s["gapAfterRank"] == index), default=0)
        cursor += thickness + along + extra

    members = []
    frames = []
    lateral = 0
    for key in keys:
        block = blocks[key]
        ids = set(block["members"])
        rows = [[n for n in lane if n in ids] for lane in lanes]
        local_lanes[key] = [row for row in rows if row]
        sibling = {}
        for spacing in spacings:
            if spacing["action"] != "siblingSpacing":
                continue
            wanted = spacing["gapAfterRank"]
            local_index = sum(bool(row) for row in rows[:wanted])
            if wanted < len(rows) and len(rows[wanted]) > 1:
                sibling[local_index] = max(sibling.get(local_index, across), across + spacing["extraGapIn"])
        arrange(leaves, local_lanes[key], horizontal, along, across, sibling_gaps=sibling)
        items = [leaves[n] for n in block["members"]]
        members.extend(items)
        for item in items:
            item[axis] = centers[item["id"]] - item[length] / 2
        frame = frame_group(block, leaves, font) if "id" in block else leaves[key].copy()
        offset = lateral - frame[cross]
        for item in items:
            item[cross] += offset
        frame[cross] = lateral
        frames.append(frame)
        lateral += frame[breadth] + across
    left, top, right, bottom = bounds(frames)
    shift(members, -left, -top)
    return {"w": right-left, "h": bottom-top}


def label_spacing_repair(original, ranks, horizontal, details):
    """Translate a specific label failure into a bounded estimate of extra space."""
    if not details or not original:
        return None
    edge = next((e for e in original["edges"] if e["id"] == details.get("edgeId")), None)
    space = details.get("labelSpace", details)
    variants = space.get("variants", [])
    if not edge or not variants or space.get("fixedRoute") or space.get("fixedEndpoints"):
        return None
    indices = {k: i for i, row in enumerate(ranks) for k in row}
    if edge["from"] not in indices or edge["to"] not in indices:
        return None
    first, last = indices[edge["from"]], indices[edge["to"]]
    peer_gap = first == last
    axis = "widthIn" if horizontal != peer_gap else "heightIn"
    needed = min(variant[axis] for variant in variants)
    lengths = [row["lengthIn"] for row in space.get("supportSegments", [])
               if (row["from"][1] == row["to"][1]) == (axis == "widthIn")]
    extra = max(.26, min(.70, needed + .12 - max(lengths, default=0.)))
    return dict(edgeId=edge["id"], action="siblingSpacing" if peer_gap else "rankApproach",
                gapAfterRank=first if peer_gap else max(0, last - 1 if first < last else last),
                extraGapIn=extra, amountKind="ESTIMATE")


def label_reservation_feedback(edge, measured):
    """Estimate space for every labeled relationship from its measured variants."""
    variants = measured.get(edge["id"])
    if not variants:
        return None
    return {"edgeId":edge["id"], "labelSpace":{
        "variants":[{"widthIn":item["width"]+.02, "heightIn":item["height"]+.02} for item in variants],
        "supportSegments":[]}}


def track_spacing_repair(original, ranks, horizontal, details, positions=None):
    """Reserve room at the actual rank boundary implicated by a track conflict."""
    from .routing import CLEARANCE
    conflict = (details or {}).get("trackConflict")
    if not original or not conflict or conflict.get("axis") != ("x" if horizontal else "y"):
        return None
    indices = {node:i for i,row in enumerate(ranks) for node in row}
    nodes = {node["id"]:node for node in original["nodes"]}
    if any(nodes[key].get("position") for key in indices):
        return None
    for key in conflict.get("edges", ()):
        edge = next((item for item in original["edges"] if item["id"] == key), None)
        if not edge or edge.get("route"):
            continue
        involved = [indices[edge[end]] for end in ("from", "to") if edge[end] in indices]
        if not involved or len(ranks) < 2 or len(involved) == 2 and involved[0] == involved[1]:
            continue
        corridor = conflict.get("corridor") or {}
        shortfall = max(0., corridor.get("requiredWidthIn", 0) - corridor.get("availableWidthIn", 0))
        pitch = conflict["requiredIn"]
        walls = corridor.get("wallsIn")
        if len(involved) == 2:
            possible = range(min(involved), max(involved))
        elif positions and walls:
            possible = range(len(ranks)-1)
        else:
            continue
        boundary = max(possible)
        if positions and walls and len(walls) == 2:
            axis, span = ("x", "w") if horizontal else ("y", "h")
            def distance(index):
                start = max(positions[key][axis]+positions[key][span] for key in ranks[index])
                end = min(positions[key][axis] for key in ranks[index+1])
                return abs(start-walls[0])+abs(end-walls[1])
            boundary = min(possible, key=distance)
            if len(involved) == 1 and distance(boundary) > 2*CLEARANCE:
                continue
        return {"edgeId":key, "action":"rankApproach",
                "gapAfterRank":boundary,
                "extraGapIn":min(.8, shortfall + 2*pitch), "amountKind":"TRACK_CLEARANCE"}
    return None


def arrange_blocks(blocks, owner, leaves, pairs, parallel, horizontal, along, across, font,
                   row_limit=None, align_branches=False, workflow_source=None, trial=None, band_count=None,
                   *, band_variant=0, measured=None, space_feedback=None, compact_bands=False):
    if all("id" not in block for block in blocks.values()):
        # Without group frames, leaf coordinates already share both axes.
        ranks = ranked(blocks, pairs, parallel, align_branches)
        slots = {}
        strips = ()
        protected_spine = ()
        if workflow_source is not None:
            rules = workflow_rules(workflow_source, ranks)
            strips = rules["strips"]
            if parallel and rules["columns"]:
                protected_spine = rules["spine"]
            if rules["strips"]:
                ranks, slots = apply_workflow_tracks(leaves, ranks, rules, horizontal)
                if trial is not None:
                    trial["workflowTracks"] = True
        bands = None
        rank_gaps, sibling_gaps = {}, {}
        repair = label_spacing_repair(workflow_source, ranks, horizontal, space_feedback)
        if repair:
            index, extra = repair["gapAfterRank"], repair["extraGapIn"]
            if repair["action"] == "rankApproach":
                rank_gaps[index] = along + extra
            else:
                # A column strip uses one peer separation throughout.
                group = next((strip for strip in strips if set(ranks[index]) in (set(row) for row in strip)),
                             (ranks[index],))
                members = {n for row in group for n in row}
                sibling_gaps = {i: across + extra for i, row in enumerate(ranks) if row[0] in members}
            if trial is not None:
                trial["labelSpacingRepair"] = repair
        if band_count:
            w, h, bands = arrange_bands(leaves, ranks, workflow_source["edges"], horizontal,
                                        along, across, slots, band_count, arrange,
                                        strips=strips, measured=measured, rank_gaps=rank_gaps,
                                        sibling_gaps=sibling_gaps, variant=band_variant, feedback=repair,
                                        protected_spine=protected_spine, compact=compact_bands)
        else:
            w, h = arrange(leaves, ranks, horizontal, along, across, slots,
                           rank_gaps=rank_gaps, sibling_gaps=sibling_gaps)
        return w, h, {n: [[n]] for n in blocks}, ranks, bands

    local_lanes = {}
    components = peer_components(blocks, owner, parallel)
    units = {}
    unit_of = {}
    applied = [dict(row) for row in (space_feedback or {}).get("carriedSpacing", ())]

    def keep(spacing):
        key = (spacing["componentKey"], spacing["action"], spacing["gapAfterRank"])
        for index, item in enumerate(applied):
            if (item["componentKey"], item["action"], item["gapAfterRank"]) == key:
                if spacing["extraGapIn"] > item["extraGapIn"]:
                    applied[index] = spacing
                return
        applied.append(spacing)

    for root, keys in components.items():
        members = [n for key in keys for n in blocks[key]["members"]]
        ids = set(members)
        unit_of.update(dict.fromkeys(ids, root))
        internal_pairs = [(a,b) for a,b in pairs if a in ids and b in ids]
        internal_parallel = [p for p in parallel if p[0] in ids]
        lanes = ranked(members, internal_pairs, internal_parallel, align_branches)
        if len(keys) == 1 and not internal_pairs and not internal_parallel and len(lanes) == 1 and len(lanes[0]) >= 4:
            # Wrap unlinked multi-item blocks (e.g. legends or tag pools) into compact rows of up to 3 items.
            row = lanes[0]
            lanes = [row[i:i + 3] for i in range(0, len(row), 3)]
        track = (space_feedback or {}).get("selectedTrackSpacing")
        if track and (space_feedback or {}).get("componentKey") in keys:
            keep(dict(track, componentKey=space_feedback["componentKey"]))
        label = label_spacing_repair(workflow_source, lanes, horizontal, space_feedback)
        if label:
            keep(dict(label, componentKey=keys[0]))
        if (space_feedback or {}).get("preallocateLabels") and workflow_source:
            for edge in workflow_source["edges"]:
                feedback = label_reservation_feedback(edge, measured or {})
                label = label_spacing_repair(workflow_source, lanes, horizontal, feedback)
                if label:
                    keep(dict(label, componentKey=keys[0]))
        spacings = [item for item in applied if item["componentKey"] in keys]
        units[root] = place_component(keys, blocks, leaves, lanes, horizontal, along, across,
                                      font, local_lanes, spacings=spacings)
    outer_pairs = [(unit_of[a],unit_of[b]) for a,b in pairs if unit_of[a] != unit_of[b]]
    ranks = ranked(units, outer_pairs, [], align_branches)
    # Independent components can occupy successive rows. Each component
    # already includes every group coupled by an explicit parallel list.
    if row_limit and not horizontal:
        if row_limit > 0:
            ranks = [lane[i:i+row_limit] for lane in ranks for i in range(0, len(lane), row_limit)]
        elif len(ranks) >= 2:
            cols = -row_limit
            is_module = {
                root: any("id" in blocks[k] for k in keys)
                for root, keys in components.items()
            }
            folded_ranks = []
            mod_buf = []
            for lane in ranks:
                if all(is_module[u] for u in lane):
                    for u in lane:
                        mod_buf.append(u)
                        if len(mod_buf) == cols:
                            folded_ranks.append(mod_buf)
                            mod_buf = []
                else:
                    if mod_buf:
                        folded_ranks.append(mod_buf)
                        mod_buf = []
                    folded_ranks.extend(lane[i:i+4] for i in range(0, len(lane), 4))
            if mod_buf:
                folded_ranks.append(mod_buf)
            ranks = folded_ranks
            across = max(across, .58)
    if workflow_source and space_feedback:
        feedbacks = [space_feedback]
        if space_feedback.get("preallocateLabels"):
            feedbacks.extend(filter(None, (label_reservation_feedback(edge, measured or {})
                                          for edge in workflow_source["edges"])))
        edges_by_id = {e["id"]:e for e in workflow_source["edges"]}
        for feedback in feedbacks:
            edge = edges_by_id.get(feedback.get("edgeId"))
            if edge and unit_of[edge["from"]] != unit_of[edge["to"]]:
                mapped = dict(workflow_source, edges=[dict(edge, **{"from":unit_of[edge["from"]],
                                                                    "to":unit_of[edge["to"]]})])
                outer = label_spacing_repair(mapped, ranks, horizontal, feedback)
                if outer:
                    keep(dict(outer, componentKey="__outer__"))
    rank_gaps, sibling_gaps = {}, {}
    for item in applied:
        if item["componentKey"] != "__outer__":
            continue
        target, base = (rank_gaps, along) if item["action"] == "rankApproach" else (sibling_gaps, across)
        index = item["gapAfterRank"]
        target[index] = max(target.get(index, base), base + item["extraGapIn"])
    bw,bh = arrange(units, ranks, horizontal, along, across, rank_gaps=rank_gaps, sibling_gaps=sibling_gaps)
    if trial is not None and applied:
        trial["spacingRepairs"] = applied
        for item in applied:
            field = "trackSpacingRepair" if item["amountKind"] == "TRACK_CLEARANCE" else "labelSpacingRepair"
            trial[field] = item
    for n, root in unit_of.items():
        leaves[n]["x"] += units[root]["x"]
        leaves[n]["y"] += units[root]["y"]
    outer_lanes = [[key for root in lane for key in components[root]] for lane in ranks]
    return bw, bh, local_lanes, outer_lanes, None


def place_intent(original, layout, font, measured, width, gap, cross_gap, use_draft, row_limit=None,
                 fit_branches=False, align_only=False, workflow_fallback=None, trial=None, band_count=None,
                 *, band_variant=0, space_feedback=None, compact_bands=False):
    scene = deepcopy(original)
    page = scene["page"]
    leaves = {n["id"]: n for n in scene["nodes"] if n["kind"] != "container"}
    for key, n in leaves.items():
        # size_node consumes the size constraint, so retain its provenance here.
        n["_input"] = {field: n[field] for field in ("size", "position", "draft") if field in n}
    leaf_sizes(leaves, scene["edges"], font, width, use_draft, fit_branches)
    visual = layout.get("groups", [])
    blocks = {}
    for n in scene["nodes"]:
        if n["kind"] == "container":
            members = [key for key, leaf in leaves.items() if leaf.get("parent") == n["id"]]
            if n.get("parent") or not members:
                fail("INTENT_CONTAINMENT_DEPTH", "Intent placement supports a single layer of nonempty containers",
                     "node " + n["id"])
            blocks[n["id"]] = dict(n, members=members, title=n.get("text", ""),
                                    padding=n.get("padding", .25))
    for group in visual:
        if group["id"] in blocks or any(set(group["members"]) & set(b["members"]) for b in blocks.values()):
            fail("INTENT_GROUP_CONTAINMENT", "Overlapping visual and containment blocks require separate layouts",
                 "group " + group["id"])
        blocks[group["id"]] = dict(group)
    owner = {k: key for key, b in blocks.items() for k in b["members"]}
    for k in sorted(leaves):
        if k not in owner:
            owner[k] = k
            blocks[k] = {"members": [k]}

    horizontal = layout["direction"] == "right"
    pairs = [(e["from"], e["to"]) for e in scene["edges"] if e.get("role", "main") == "main"]
    for order in layout.get("order", []):
        pairs.extend(zip(order, order[1:]))
    parallel = layout.get("parallel", [])
    label_width = max((min(option["width"] for option in choices
                           if option["text"].count("\n") == min(x["text"].count("\n") for x in choices))
                       for choices in measured.values() if choices), default=0)
    along, across = gap, cross_gap
    if not compact_bands:
        if horizontal:
            along = max(gap, min(1.20, label_width + .105))
        else:
            across = max(cross_gap, min(1.40, label_width + .16))
    bw, bh, local_lanes, outer_lanes, bands = arrange_blocks(
        blocks, owner, leaves, pairs, parallel, horizontal, along, across, font, row_limit,
        fit_branches or align_only, None if workflow_fallback else original, trial, band_count,
        band_variant=band_variant, measured=measured, space_feedback=space_feedback,
        compact_bands=compact_bands)
    margin = .32 if bands else .18
    title_h = 0
    title_min_width = 0
    if page.get("title"):
        title_min_width = minimum_wrap_width(font, page["title"], page.get("titleFontSize", 16), True) + .6
        planned_w = page.get("width", max(3.5, bw + 2*margin, title_min_width))
        title_h = max(.38, wrap_text(font, page["title"], page.get("titleFontSize",16), True,
                                     max(.5, planned_w - .6), "$.page.title")["height"])
        page["_titleHeight"] = title_h
    top = title_h + .21 if title_h else .18
    # Reserve clearance for the outside of turns and the two sides of a
    # decision, even when letter rounding leaves little space in a peer row.
    page.setdefault("width", max(3.5, bw + 2*margin, title_min_width))
    page.setdefault("height", max(2.2, bh + top + margin))
    dx = max(margin, (page["width"]-bw)/2)
    dy = max(top, (page["height"]-top-bh-(margin if bands else 0))/2+top)
    # Measured peer frames can fit a fixed sheet with a smaller outside
    # margin. Keep title clearance and distribute the remaining whitespace.
    if dx + bw > page["width"]:
        dx = max(0, (page["width"] - bw) / 2)
    if dy + bh > page["height"]:
        usable_top = title_h + .10 if title_h else 0
        dy = usable_top + max(0, (page["height"] - usable_top - bh) / 2)
    anchors = [n for n in leaves.values() if "position" in n]
    if anchors:
        dx, dy = (median(n["position"][axis] - n[axis] for n in anchors) for axis in ("x", "y"))
    shift(leaves.values(), dx, dy)
    for n in leaves.values():
        if "position" in n:
            n.update(n.pop("position"), fixed=True)
        elif use_draft:
            n.update(n.get("draft", {}).get("position", {}))
    check_locked_overlap(anchors)
    if len(anchors) > 1 and not use_draft:
        fit_among_anchors(leaves, anchors, original["page"], title_h + .10 if title_h else 0.,
                          pairs, parallel, horizontal, along, across)
    constraints = []
    for n in leaves.values():
        source = n.pop("_input")
        for key in ("position","size"):
            if key in source:
                constraints.append(dict(node=n["id"], field=key, status="locked", value=source[key]))
        for key, draft in n.pop("draft", {}).items():
            actual = {"width":n["w"], "height":n["h"]} if key=="size" else {"x":n["x"], "y":n["y"]}
            constraints.append(dict(node=n["id"], field=key, requested=draft, selected=actual,
                                    status="retained" if draft==actual else "adjusted",
                                    reason="Measured content, relative ranks, routing channels and page fit"))
    for edge in scene["edges"]:
        for key in ("fromPort", "toPort", "route", "label"):
            if edge.get(key) is not None:
                constraints.append(dict(edge=edge["id"], field=key, status="locked", value=edge[key]))
        route = edge.pop("route", None)
        if route is not None:
            edge["fixedRoute"] = route
        if edge.get("label") is None:
            edge.pop("label", None)
    scene = prepare(scene, font=font)
    scene["groups"] = [frame_group(group, leaves, font) for group in visual]
    # Bounds are evaluated after honoring all fixed positions.
    boxes = scene["nodes"] + scene["groups"]
    page = scene["page"]
    if anchors and not use_draft:
        for dim, axis, length in (("width", "x", "w"), ("height", "y", "h")):
            if dim not in original["page"]:
                required = max(box[axis]+box[length] for box in boxes) + margin
                page[dim] = max(page[dim], required)
    for box in boxes:
        if not in_page(box, page) or (title_h and box["y"] < title_h+.10):
            fail("INTENT_PAGE_CAPACITY", "Object exceeds available drawing region", "object "+box["id"],
                 page=[page["width"],page["height"]], bounds={k:box[k] for k in ("x","y","w","h")},
                 locks=constraints)
    outer = list(scene["groups"]) + [n for n in scene["nodes"] if n["id"] not in owner or owner[n["id"]]==n["id"]]
    for a,b in list(combinations(outer, 2)) + list(combinations(leaves.values(), 2)):
        if intersects(a,b):
            fail("INTENT_OVERLAP", "Objects overlap after applying layout constraints", "object "+a["id"],
                 other=b["id"], locks=constraints)
    ax,dim,c,v = ("x","w","y","h") if horizontal else ("y","h","x","w")
    if bands:
        check_band_order(leaves, pairs, bands, horizontal)
    else:
        for a,b in pairs:
            if leaves[a][ax]+leaves[a][dim] > leaves[b][ax]+1e-7:
                fail("INTENT_ORDER_CONFLICT", "Locked geometry conflicts with precedence", "$.layout.order",
                     first=a, second=b, locks=constraints)
    for peers in parallel:
        for a,b in zip(peers,peers[1:]):
            na,nb=leaves[a],leaves[b]
            if (abs(na[ax]+na[dim]/2-nb[ax]-nb[dim]/2)>1e-7 or na[c]+na[v]>nb[c]+1e-7):
                fail("INTENT_PARALLEL_CONFLICT", "Geometry conflicts with aligned peer order", "$.layout.parallel",
                     first=a, second=b, locks=constraints)
    placement = dict(direction=layout["direction"], blockRanks=outer_lanes, memberRanks=local_lanes,
                     constraints=constraints, cardWidthLimitIn=width, rankGapIn=along, peerGapIn=across)
    if bands:
        for band in bands:
            members = {key for rank in band["ranks"] for key in rank}
            band["protectedParallel"] = [peers for peers in parallel if peers[0] in members]
        placement["readingBands"] = bands
        placement["compactBandSpacing"] = compact_bands
        scene["_readingBands"] = bands
    if trial and "labelSpacingRepair" in trial:
        placement["labelSpacingRepair"] = trial["labelSpacingRepair"]
    if workflow_fallback:
        placement["workflowAlignmentFallback"] = workflow_fallback
    return scene, placement


def same_size_branch_trial(candidates, trials, selected):
    """Keep the winning card sizes, rank gaps and block limits for a local reorder."""
    option, already_aligned = candidates[selected - 1]
    route = trials[selected - 1]["routeQuality"]
    if not already_aligned and not option[3] and (route[0] or route[3]):
        yield option, False


def resolve_intent(original, layout, font, config, result, execution=None):
    from .reading_bands import band_eligible
    from .search import solve

    if execution:
        execution.set_stage("text")
    measured = measure_labels(original["edges"], font)
    policy = getattr(config, "page_policy", None)
    a4 = bool(policy and policy.is_a4)
    presentation = config.target_width_mm is not None or config.target_height_mm is not None
    target = a4 or presentation
    direction = layout["direction"]
    directions = [direction]
    free = (not any(n.get("position") for n in original["nodes"])
            and not any(e.get("route") or e.get("label") for e in original["edges"]))
    if a4 and not layout.get("_directionExplicit", True) and free:
        directions.append("right" if direction == "down" else "down")

    options = [(2.50,.48,.40), (2.85,.39,.26), (2.15,.40,.25),
               (3.15,.34,.18), (1.85,.33,.22), (2.40,.63,.54)]
    fitted = (1.45,.30,.22,False,None)
    ordinary = [(options[0]+(False,None), False, direction)]
    if any(n.get("draft") for n in original["nodes"]):
        ordinary.insert(0, (options[0]+(True,None), False, direction))
    if free:
        ordinary.insert(1, (fitted, True, direction))
    if target:
        ordinary.append((fitted, False, direction))
    if target and layout.get("groups") and direction == "down":
        ordinary.extend([((1.85,.45,.30,False,2), False, direction),
                         ((2.15,.42,.32,False,1), False, direction)])
    has_modules = bool(layout.get("groups")) or any(n.get("kind") == "container" for n in original["nodes"])
    if a4 and has_modules and direction == "down":
        ordinary.append(((1.55,.34,.24,False,2), True, direction))
        mod_owner = {}
        for g in layout.get("groups", []):
            for m in g["members"]:
                mod_owner[m] = g["id"]
        for n in original["nodes"]:
            if n.get("parent"):
                mod_owner[n["id"]] = n["parent"]
        has_seq_modules = any(
            mod_owner.get(a) and mod_owner.get(b) and mod_owner[a] != mod_owner[b]
            for a, b in [
                *((e["from"], e["to"]) for e in original["edges"] if e.get("role", "main") == "main"),
                *(pair for seq in layout.get("order", []) for pair in zip(seq, seq[1:])),
            ]
        )
        if has_seq_modules:
            ordinary.extend([((1.65,.36,.58,False,-2), True, direction),
                             ((1.50,.32,.58,False,-3), True, direction)])
    ordinary.extend((option+(False,None), False, direction) for option in options[1:])
    for other in directions[1:]:
        ordinary.extend([(options[0]+(False,None), False, other), (fitted, True, other)])

    def recipe(option, branches, direct, *, bands=None, variant=0, feedback=None, fallback=None, compact=False):
        width, gap, cross, use_draft, row_limit = option
        metadata = dict(family="folded" if bands else "straight", direction=direct,
                        cardWidthLimitIn=width, gapIn=gap, peerGapIn=cross, tryDraft=use_draft,
                        maxIndependentBlocksPerRow=row_limit)
        if bands:
            metadata.update(requestedBands=bands, bandVariant=variant, compactBands=compact)
        if branches:
            metadata.update(branchOrder="median predecessor position", titleWidthLimitIn=width)
        if feedback:
            if feedback.get("edgeId") or feedback.get("selectedTrackSpacing"):
                metadata["repair"] = {"reason": "track_space" if feedback.get("trackConflict") else "label_space",
                                      "edgeId": feedback.get("edgeId") or feedback.get("selectedTrackSpacing",{}).get("edgeId")}
            elif feedback.get("preallocateLabels"):
                metadata["labelPreallocation"] = "measured dense grouped relationships"
        if fallback:
            metadata["fixedPageRecovery"] = True

        def build(trial):
            active = dict(layout, direction=direct)
            source = original
            if use_draft and not {"width","height"} <= source["page"].keys():
                natural, _ = place_intent(original, active, font, measured, width, gap, cross, False,
                                          workflow_fallback=fallback, trial=trial)
                source = dict(original, page=dict(original["page"], width=natural["page"]["width"],
                                                  height=natural["page"]["height"]))
            extras = {}
            if bands:
                extras.update(band_variant=variant, compact_bands=compact)
            if feedback:
                extras["space_feedback"] = feedback
            return place_intent(source, active, font, measured, width, gap, cross, use_draft,
                                row_limit, branches, False, fallback, trial, bands, **extras)
        return metadata, build

    large = len(original["edges"]) >= 20
    reserve = (large and bool(layout.get("groups")) and free and not target
               and not any(key in original["page"] for key in ("width", "height")))
    if reserve:
        # A busy endpoint can bring several independently spaced tracks through
        # its neighborhood. Reserve their measured stroke/clearance budget up
        # front instead of spending whole route attempts discovering it.
        from .routing import CLEARANCE
        degree = defaultdict(int)
        for edge in original["edges"]:
            degree[edge["from"]] += 1
            degree[edge["to"]] += 1
        width,gap,cross,draft,rows = ordinary[0][0]
        gap = max(gap, min(.95, CLEARANCE + max(degree.values()) * (MIN_VISIBLE_CLEARANCE + STROKE_WIDTH)))
        ordinary[0] = ((width,gap,cross,draft,rows),ordinary[0][1],ordinary[0][2])
    straight = [recipe(option, branches, direct,
                       feedback={"preallocateLabels":True} if reserve and index==0 else None)
                for index,(option, branches, direct) in enumerate(ordinary)]
    folded = []
    unavailable = []
    if target and band_eligible(original, layout):
        n = len(original["nodes"])
        counts = list(range(2, min(5, n // 2) + 1))
        desired = min(counts[-1], max(2, round(n / 8)))
        counts.sort(key=lambda count: (abs(desired-count), count))
        for bands in counts:
            for direct in directions:
                compact_width = 2.15 if direct == "right" else 1.45
                if large and a4:
                    widths = ((1.65, True), (compact_width, True), (1.65, False))
                elif a4:
                    widths = ((1.65, False), (1.45, False), (2.15, False))
                else:
                    widths = ((1.65, False), (2.15, False))
                for width, compact in widths:
                    folded.append(recipe((width,.32,.27,False,None), True, direct, bands=bands, compact=compact))
    else:
        unavailable = [{"family": "folded", "layoutDirection": direct, "status": "NOT_APPLICABLE",
                        "reason": "No physical target or linked/locked geometry is outside fold scope."}
                       for direct in directions]

    def repair(trial, work, placement, error):
        details = error.diagnostic.get("details", {})
        if error.diagnostic["code"] == "LABEL_OWNERSHIP" and details.get("completedCandidate"):
            from .ownership_repair import repair_ownership
            revised = repair_ownership(original, work, font, measured,
                                       checkpoint=execution.check if execution else lambda:None)
            if revised is None:
                return None
            adjusted,changes = revised
            metadata = {key:deepcopy(value) for key,value in trial.items() if key != "build"}
            metadata["repair"] = {"reason":"completed_ownership", "sourceCandidate":details.get("candidateId"),
                                  "sourceRouteAttempt":details.get("routeAttempt"), "changes":changes}
            def build(_):
                return deepcopy(adjusted), deepcopy(placement)
            return metadata, build
        if error.diagnostic["code"] == "PARALLEL_TRACK_NO_SPACE" and details.get("trackConflict"):
            conflict = details["trackConflict"]
            if not conflict.get("axis") or not conflict.get("requiredIn"):
                return None
            corridor = conflict.get("corridor") or {}
            if (conflict.get("status") == "NO_SAFE_LOCAL_SHIFT" and corridor.get("slackIn", 0) >= 0
                    and not trial.get("trackSpacingRepair")):
                # A failed local shift with remaining measured capacity is not
                # itself proof that the original corridor is too narrow.
                return None
            # Only schedule the targeted expansion when an internal rank
            # boundary of this geometry can actually absorb the conflict.
            horizontal = trial["direction"] == "right"
            positions = {node["id"]:node for node in work["nodes"]}
            chosen = next(((group, spacing) for group, ranks in placement.get("memberRanks", {}).items()
                           if (spacing := track_spacing_repair(original, ranks, horizontal, details, positions))), None)
            if not chosen:
                return None
            component, spacing = chosen
            previous = trial.get("trackSpacingRepair")
            if (previous and previous.get("componentKey") == component
                    and previous["gapAfterRank"] == spacing["gapAfterRank"]):
                total = min(.8, previous["extraGapIn"] + spacing["extraGapIn"])
                if total <= previous["extraGapIn"] + 1e-8:
                    return None
                spacing = dict(spacing, extraGapIn=total)
            feedback = {**details, "componentKey":component, "selectedTrackSpacing":spacing,
                        "carriedSpacing":trial.get("spacingRepairs", [])}
            return recipe((trial["cardWidthLimitIn"], trial["gapIn"], trial["peerGapIn"], False,
                           trial["maxIndependentBlocksPerRow"]), "branchOrder" in trial, trial["direction"],
                          bands=trial.get("requestedBands"), variant=1 if trial.get("requestedBands") else 0,
                          feedback=feedback, compact=trial.get("compactBands", False))
        if error.diagnostic["code"] != "LABEL_NO_SPACE" or not details.get("edgeId"):
            return None
        space = details.get("labelSpace", {})
        if space.get("fixedEndpoints") or space.get("fixedRoute"):
            return None
        feedback = {**details, "carriedSpacing":trial.get("spacingRepairs", []),
                    "preallocateLabels":len(original["edges"]) >= 20 and not target
                    and not any(key in original["page"] for key in ("width", "height"))}
        return recipe((trial["cardWidthLimitIn"], trial["gapIn"], trial["peerGapIn"], False,
                       trial["maxIndependentBlocksPerRow"]), "branchOrder" in trial, trial["direction"],
                      bands=trial.get("requestedBands"), variant=1 if trial.get("requestedBands") else 0,
                      feedback=feedback, compact=trial.get("compactBands", False))

    def recover(trials):
        if a4 or not {"width", "height"}.intersection(original["page"]):
            return
        aligned = [t for t in trials if t.get("workflowTracks") and t.get("failure") and not t.get("requestedBands")]
        capacity = {"INTENT_PAGE_CAPACITY", "LABEL_NO_SPACE", "ROUTE_UNAVAILABLE", "PORT_CAPACITY"}
        if not aligned or not any(t["failure"]["code"] in capacity for t in aligned):
            return
        if any(t.get("stage") == "candidate_checks" for t in aligned):
            return
        fallback = {"reason": "fixedPage", "failedAlignedAttempts": [
            {"attempt": trials.index(t)+1, "code": t["failure"]["code"], "stage": t.get("stage")}
            for t in aligned]}
        for option, branches, direct in ordinary:
            yield recipe(option, branches, direct, fallback=fallback)

    pending = (folded + straight) if large and folded else (straight + folded)
    work, placement, router = solve(original, config, result, font, measured, pending,
                                    execution=execution, repair=repair if free else None,
                                    recover=recover, unavailable=unavailable)
    if placement["attempts"][0].get("tryDraft") and placement["selection"]["selectedAttempt"] != 1:
        failure = placement["attempts"][0].get("failure")
        for row in placement["constraints"]:
            if row["status"] == "adjusted":
                row["reason"] = (f"Draft layout rejected: {failure['code']} {failure['message']}" if failure
                                 else f"Draft layout ranked below candidate {placement['selection']['selectedAttempt']}.")
    work["_intentPlacement"] = dict(placement, selection={k: v for k, v in placement["selection"].items()
                                                           if k != "elapsedSeconds"})
    return work, placement, router
