"""Fold ordered ranks without weakening business, endpoint or peer constraints."""
from functools import lru_cache
from itertools import accumulate

from .errors import GenerationError
from .execution import poll


def band_eligible(original, layout):
    return (len(original["nodes"]) >= 6 and not layout.get("groups")
            and all(n["kind"] != "container" and not ({"position", "draft"} & n.keys())
                    for n in original["nodes"])
            and all(not (e.get("route") or e.get("label")) for e in original["edges"]))


def cut_options(ranks, edges, strips, measured, horizontal):
    rank_of = {node: i for i, rank in enumerate(ranks) for node in rank}
    # Columns within a strip share a physical axis. The spine is aligned
    # within each band and can continue across either kind of boundary.
    forbidden = {rank_of[row[0]] for strip in strips for row in strip[1:]}
    axis = "height" if horizontal else "width"
    options = {}
    for i in range(2, len(ranks) - 1):
        poll()
        if i in forbidden:
            continue
        crossing = [e for e in edges if (rank_of[e["from"]] < i) != (rank_of[e["to"]] < i)]
        transfer = [e for e in crossing
                    if e.get("role", "main") == "main"
                    and rank_of[e["from"]] == i - 1 and rank_of[e["to"]] == i]
        single = len(crossing) == len(transfer) == len(ranks[i-1]) == len(ranks[i]) == 1
        label_extent = max((min(v[axis] for v in measured[e["id"]]) for e in crossing if measured.get(e["id"])),
                           default=0.)
        # Demand orders alternatives and reserves room; this is an estimate,
        # because separated stretches may use the same channel.
        endpoint_load = {}
        for edge in crossing:
            for end in ("from", "to"):
                endpoint = edge[end]
                endpoint_load[endpoint] = endpoint_load.get(endpoint, 0) + 1
        demand = (.28 * sum(e.get("role", "main") != "main" for e in crossing)
                  + .10 * sum(bool(e.get("fromPort")) + bool(e.get("toPort")) for e in crossing)
                  + .18 * max(endpoint_load.values(), default=0) + label_extent)
        options[i] = dict(type="singleBridge" if single else "general", rank=i,
                          outgoing=list(ranks[i-1]), incoming=list(ranks[i]),
                          crossingEdges=[e["id"] for e in crossing], transferEdges=[
                              {k: e[k] for k in ("id", "from", "to")} for e in transfer],
                          estimatedDemand=demand, estimatedLabelSpanIn=label_extent)
    return options


def partition_ranks(ranks, options, lengths, count, *, variant=0, focus_edge=None):
    cumulative = [0, *accumulate(lengths)]
    target = cumulative[-1] / count

    def cost(start, finish):
        return (cumulative[finish] - cumulative[start] - target) ** 2

    def cut_cost(cut):
        option = options[cut]
        return (.035 * target**2 if option["type"] == "general" else 0.) + option["estimatedDemand"] * min(target, 5.) * .20

    @lru_cache(None)
    def choose(start, remaining, bridges_only):
        if remaining == 1:
            return cost(start, len(ranks)), ()
        paths = []
        for cut, option in options.items():
            if (cut - start < 2 or len(ranks) - cut < 2 * (remaining - 1)
                    or (bridges_only and option["type"] != "singleBridge")):
                continue
            score, tail = choose(cut, remaining - 1, bridges_only)
            paths.append((score + cost(start, cut) + cut_cost(cut), (cut,) + tail))
        return min(paths, default=(float("inf"), ()))

    score, ends = choose(0, count, False)
    if score == float("inf"):
        raise GenerationError("INTENT_BAND_PARTITION", "No whole-rank cuts preserve the protected workflow strips.",
                              "$.layout", requestedBands=count, ranks=len(ranks))
    if not variant:
        # Prefer the old low-cost shared-turn plan if it keeps comparable
        # physical lengths. A severely unbalanced turn is not mandatory.
        bridge_score, bridges = choose(0, count, True)
        if bridge_score <= score + .025 * target**2:
            ends = bridges
        return ends

    # A failed or crowded boundary may move by only one rank. Prefer moves
    # that remove the edge from the actual crossing, then compare geometries.
    near = []
    for idx, end in enumerate(ends):
        if focus_edge and focus_edge not in options[end]["crossingEdges"]:
            continue
        for adjacent in (end - 1, end + 1):
            if adjacent not in options:
                continue
            trial = (*ends[:idx], adjacent, *ends[idx+1:])
            boundaries = (0, *trial, len(ranks))
            if min(b-a for a, b in zip(boundaries, boundaries[1:])) < 2:
                continue
            priority = (focus_edge in options[adjacent]["crossingEdges"],
                        sum(cost(a, b) for a, b in zip(boundaries, boundaries[1:]))
                        + sum(cut_cost(x) for x in trial), trial)
            near.append(priority)
    if not near:
        if focus_edge:
            return ends
        raise GenerationError("INTENT_BAND_PARTITION", "No adjacent legal fold adjustment for this boundary.",
                              "$.layout", requestedBands=count, edgeId=focus_edge)
    return min(near)[-1]


def align_shared_columns(items, bands, along, depth, gap):
    index = 0
    columns, gaps = {}, {}
    for band in bands:
        step = -1 if band["reverse"] else 1
        for i, rank in enumerate(band["ranks"]):
            if i:
                gaps[min(index, index + step)] = max(gaps.get(min(index, index + step), gap),
                                                     band["gaps"].get(i-1, gap))
                index += step
            columns.setdefault(index, []).extend(rank)
    offset = 0.
    for index in sorted(columns):
        members = [items[k] for k in columns[index]]
        size = max(item[depth] for item in members)
        for item in members:
            item[along] = offset + (size - item[depth]) / 2
        offset += size + gaps.get(index, gap)


def compact_gaps(ranks, edges, measured, horizontal, gap, cross_gap):
    """Reserve label approach space on the affected ranks instead of all ranks."""
    rank_of = {node: i for i, rank in enumerate(ranks) for node in rank}
    longitudinal, lateral = {}, {}
    for edge in edges:
        variants = measured.get(edge["id"])
        if not variants:
            continue
        source, target = rank_of[edge["from"]], rank_of[edge["to"]]
        if source == target:
            axis = "height" if horizontal else "width"
            size = min(v[axis] for v in variants)
            lateral[source] = max(lateral.get(source, cross_gap), min(.95, size + .14))
        elif abs(source - target) == 1:
            axis = "width" if horizontal else "height"
            wraps = min(v["text"].count("\n") for v in variants)
            size = min(v[axis] for v in variants if v["text"].count("\n") <= wraps + 1)
            i = min(source, target)
            longitudinal[i] = max(longitudinal.get(i, gap), min(1.20, size + .105))
    return longitudinal, lateral


def compact_envelope(items, bands, along, depth):
    """Move only across general cuts; true bridge groups keep their exact axis."""
    groups = []
    for band in bands:
        if not groups or band["cut"]["type"] == "general":
            groups.append([])
        groups[-1].extend(items[key] for row in band["ranks"] for key in row)
    extents = [(min(node[along] for node in group), max(node[along] + node[depth] for node in group))
               for group in groups]
    left, right = max(extents, key=lambda span: span[1] - span[0])
    for nodes, (lo, hi) in zip(groups, extents):
        shift = left - lo if lo < left else min(0., right - hi)
        for node in nodes:
            node[along] += shift


def arrange_bands(items, ranks, edges, horizontal, gap, cross_gap, slots, count, arrange,
                  *, strips=(), measured=None, variant=0, feedback=None, rank_gaps=None, sibling_gaps=None,
                  protected_spine=(), compact=False):
    along, depth, cross, breadth = ("x", "w", "y", "h") if horizontal else ("y", "h", "x", "w")
    measured = measured or {}
    rank_gaps = dict(rank_gaps or {})
    sibling_gaps = dict(sibling_gaps or {})
    if compact:
        local_along, local_across = compact_gaps(ranks, edges, measured, horizontal, gap, cross_gap)
        for i, value in local_along.items():
            rank_gaps[i] = max(value, rank_gaps.get(i, gap))
        # Same-rank label space applies to the full protected strip if that
        # rank uses shared column geometry.
        rank_of = {k: i for i, rank in enumerate(ranks) for k in rank}
        for strip in strips:
            members = [rank_of[row[0]] for row in strip]
            value = max((local_across.get(i, cross_gap) for i in members), default=cross_gap)
            for i in members:
                local_across[i] = value
        for i, value in local_across.items():
            sibling_gaps[i] = max(value, sibling_gaps.get(i, cross_gap))
    lengths = [rank_gaps.get(i, gap) + max(items[k][depth] for k in rank) for i, rank in enumerate(ranks)]
    options = cut_options(ranks, edges, strips, measured, horizontal)
    focus_edge = feedback["edgeId"] if feedback else None
    ends = partition_ranks(ranks, options, lengths, count, variant=variant, focus_edge=focus_edge)
    crossing_cuts = [k for k in ends if focus_edge in options[k]["crossingEdges"]]
    repair_cut = min(crossing_cuts, key=lambda k: abs(k - 1 - feedback["gapAfterRank"]), default=None)
    if repair_cut is not None:
        affected = feedback["gapAfterRank"]
        rank_gaps[affected] = max(rank_gaps.get(affected, gap) - feedback["extraGapIn"], gap,
                                  local_along.get(affected, gap) if compact else gap)
        feedback.update(action="interBandSpacing", cutRank=repair_cut)
    shared = all(options[cut]["type"] == "singleBridge" for cut in ends)
    reading = []
    lateral = previous_turn = 0.
    for number, (first, last) in enumerate(zip((0, *ends), (*ends, len(ranks)))):
        poll()
        rows = ranks[first:last]
        keys = [k for row in rows for k in row]
        reverse = bool(number % 2)
        gaps = {i-first: value for i, value in rank_gaps.items() if first <= i < last-1}
        peers = {i-first: value for i, value in sibling_gaps.items() if first <= i < last}
        width, height = arrange(items, rows, horizontal, gap, cross_gap, slots,
                                rank_gaps=gaps, sibling_gaps=peers)
        span, extent = (width, height) if horizontal else (height, width)
        incoming = options.get(first)
        reserve = 0.
        if incoming:
            reserve = max(.36, cross_gap)
            if incoming["type"] == "general":
                limit, weight = (.24, .075) if compact else (.32, .09)
                reserve += min(limit, weight * incoming["estimatedDemand"])
            if first == repair_cut:
                reserve += feedback["extraGapIn"]
            lateral += reserve
        if reverse and not shared:
            for k in keys:
                items[k][along] = span - items[k][along] - items[k][depth]
        shift = (previous_turn - (span if reverse else 0.)) if number and not shared else 0.
        if incoming and incoming["type"] == "singleBridge" and not shared:
            bridge = incoming["transferEdges"][0]
            a, b = items[bridge["from"]], items[bridge["to"]]
            shift = a[along] + a[depth] / 2 - b[along] - b[depth] / 2
        for k in keys:
            items[k][along] += shift
            items[k][cross] += lateral
        previous_turn = shift + (0. if reverse else span)
        lateral += extent
        reading.append(dict(ranks=rows, reverse=reverse,
                            direction=("left" if reverse else "right") if horizontal else ("up" if reverse else "down"),
                            firstRank=first, cut=incoming, reserveIn=reserve,
                            protectedStrips=[strip for strip in strips if strip[0][0] in keys],
                            protectedSpine=[k for k in protected_spine if k in keys],
                            gaps=gaps))
    if shared:
        align_shared_columns(items, reading, along, depth, gap)
    elif compact:
        compact_envelope(items, reading, along, depth)
    # General and shared turns can both extend beyond the first band's origin.
    # Normalize the complete physical envelope after placing all bands.
    start = min(node[along] for node in items.values())
    if start:
        for node in items.values():
            node[along] -= start
    high = max(node[along] + node[depth] for node in items.values())
    for band in reading:
        nodes = [items[k] for row in band["ranks"] for k in row]
        del band["gaps"]
        band["alongSpanIn"] = max(n[along] + n[depth] for n in nodes) - min(n[along] for n in nodes)
        band["crossSpanIn"] = max(n[cross] + n[breadth] for n in nodes) - min(n[cross] for n in nodes)
    return (high, lateral, reading) if horizontal else (lateral, high, reading)


def check_band_order(items, pairs, reading, horizontal):
    along, depth, cross, breadth = ("x", "w", "y", "h") if horizontal else ("y", "h", "x", "w")
    band_of = {k: i for i, band in enumerate(reading) for rank in band["ranks"] for k in rank}
    for first, second in pairs:
        a, b = items[first], items[second]
        before, after = band_of[first], band_of[second]
        if before == after:
            if reading[before]["reverse"]:
                a, b = b, a
            valid = a[along] + a[depth] <= b[along] + 1e-7
        else:
            valid = before < after and a[cross] + a[breadth] <= b[cross] + 1e-7
        if not valid:
            raise GenerationError("INTENT_ORDER_CONFLICT", "Reading bands conflict with workflow precedence.",
                                  "$.layout.order", first=first, second=second)
