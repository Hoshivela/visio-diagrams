"""Single-A4 feasibility assessment, isomorphic graph partitioning, and paired schematic pin injection."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from functools import lru_cache
import math
import os
from pathlib import Path
import tempfile

from .delivery_layout import text_runs
from .edge_labels import measure_labels
from .errors import GenerationError
from .execution import poll
from .intent_layout import place_intent, ranked
from .layout import layers, place, select_strategy
from .page_fit import TOLERANCE_IN, content_bounds, paper_size

MAX_SPLIT_PAGES = 8
PACK_FILL_FACTOR = 0.90


def can_paginate(original: dict, layout: dict, compatible: bool, config) -> bool:
    """Return True only when the input explicitly authorizes pagination."""
    if config.backend != "python" or compatible:
        return False
    if getattr(config, "single_sheet", False):
        return False
    page = original.get("page", {})
    if page.get("splitPolicy") == "single_sheet" or page.get("splitCount") == 1:
        return False
    if page.get("splitPolicy") != "auto" and page.get("splitCount", 1) <= 1:
        return False
    policy = getattr(config, "page_policy", None)
    if not policy or not policy.is_a4 or policy.fixed_sheet or policy.pinned:
        return False
    if layout.get("mode") not in ("intent", "auto"):
        return False
    leaves = [n for n in original.get("nodes", []) if n.get("kind") != "container"]
    return len(leaves) >= 2


def has_architecture_modules(original: dict, layout: dict) -> bool:
    if layout.get("groups"):
        return True
    return any(n.get("kind") == "container" for n in original.get("nodes", []))


def _source_minimum_pt(original: dict) -> float | None:
    pts = []
    if original.get("page", {}).get("title"):
        pts.append(float(original["page"].get("titleFontSize", 16)))
    for n in original.get("nodes", []):
        if n.get("kind") == "container":
            if n.get("text"):
                pts.append(float(n.get("fontSize", 11)))
            continue
        if n.get("text"):
            pts.append(float(n.get("fontSize", 11)))
        if n.get("detail"):
            pts.append(float(n.get("detailFontSize", 10)))
    for g in original.get("layout", {}).get("groups", []):
        if g.get("title"):
            pts.append(float(g.get("fontSize", 11)))
    for e in original.get("edges", []):
        if e.get("text"):
            pts.append(float(e.get("fontSize", 10)))
    return min(pts) if pts else None


def _required_a4_scale_ratio(original: dict, policy) -> tuple[float, float | None, float | None]:
    """Return (min_required_scale_ratio, floor_pt, min_source_pt) for single-A4 legibility."""
    floor = policy.minimum
    src_min = _source_minimum_pt(original)
    if floor is None or src_min is None:
        return 0.0, floor, src_min
    if src_min + 1e-8 < floor:
        # Authored text is already smaller than the requested floor even at 1:1;
        # splitting pages cannot scale above 1.0, so only require 1.0 geometric fit.
        return 1.0, floor, src_min
    return min(1.0, float(floor) / float(src_min)), floor, src_min


def _unclamped_a4_ratio(work: dict, policy) -> float:
    """Return unclamped max(min(safe_w / content_w, safe_h / content_h)) across allowed orientations."""
    left, top, right, bottom = content_bounds(dict(work, edges=[]))
    width = max(1e-6, right - left)
    height = max(1e-6, bottom - top)
    ratios = []
    for orientation in policy.orientations:
        paper_w, paper_h = paper_size(orientation)
        allowance = 2 * (TOLERANCE_IN - policy.margin)
        ratios.append(min((paper_w + allowance) / width, (paper_h + allowance) / height))
    return max(ratios)


def _channel_overhead_factor(original: dict) -> float:
    """Estimate linear bounding-box expansion required by orthogonal connector tracks & edge labels."""
    edges = original.get("edges") or []
    labeled = sum(1 for e in edges if e.get("text"))
    return 1.0 + min(0.08, 0.0018 * len(edges) + 0.0030 * labeled)


def _minimum_2d_area_pages(work: dict, original: dict, policy, req_scale: float) -> float:
    """Compute 2D minimum required A4 sheets from measured node/group footprints and channel density."""
    paper_w, paper_h = paper_size("portrait")
    safe_area = max(1.0, (paper_w - 2 * policy.margin) * (paper_h - 2 * policy.margin))
    chan = _channel_overhead_factor(original)
    node_area = sum((n["w"] + 0.28) * (n["h"] + 0.28) for n in work.get("nodes", []) if n.get("kind") != "container")
    group_overhead = sum(0.45 * g["w"] for g in work.get("groups", []))
    scaled_area = (req_scale * chan) ** 2 * (node_area + group_overhead)
    return scaled_area / (0.72 * safe_area)


def assess_single_a4_feasibility(original: dict, layout: dict, font, config,
                                 *, safety: float = 1.0, require_one_to_one: bool = False,
                                 include_channel_overhead: bool = True) -> dict:
    """Algorithmically decide whether the diagram CAN fit on a single A4 page at the minimum readable floor."""
    policy = config.page_policy
    req_scale, floor_pt, src_min_pt = _required_a4_scale_ratio(original, policy)
    if require_one_to_one:
        req_scale = 1.0
    chan = _channel_overhead_factor(original) if include_channel_overhead else 1.0
    threshold = (req_scale * chan / safety) - TOLERANCE_IN if safety < 1.0 else (req_scale * chan) - TOLERANCE_IN

    measured = measure_labels(original["edges"], font)
    mode = layout["mode"]
    direction = layout["direction"]
    directions = [direction]
    free = (not any(n.get("position") for n in original["nodes"])
            and not any(e.get("route") or e.get("label") for e in original["edges"]))
    if not layout.get("_directionExplicit", True) and free:
        directions.append("right" if direction == "down" else "down")

    best_raw = 0.0
    min_area_pages = float("inf")
    any_succeeded = False
    if mode == "intent":
        from .reading_bands import band_eligible
        has_modules = has_architecture_modules(original, layout)
        trials = []
        for direct in directions:
            trials.append((1.45, 0.30, 0.22, direct, None, None))
            trials.append((2.15, 0.38, 0.25, direct, None, None))
            if has_modules and direct == "down":
                trials.append((1.55, 0.34, 0.24, direct, None, 2))
                trials.append((1.85, 0.42, 0.28, direct, None, 2))
                trials.append((1.45, 0.32, 0.22, direct, None, 3))
                trials.append((1.65, 0.36, 0.58, direct, None, -2))
                trials.append((1.50, 0.32, 0.58, direct, None, -3))
        if band_eligible(original, layout):
            n = len(original["nodes"])
            for bands in range(2, min(5, n // 2) + 1):
                for direct in directions:
                    w = 2.15 if direct == "right" else 1.45
                    trials.append((w, 0.32, 0.27, direct, bands, None))
        for width, gap, cross, direct, bands, row_limit in trials:
            poll()
            try:
                work, _ = place_intent(
                    original, dict(layout, direction=direct), font, measured,
                    width, gap, cross, False, row_limit, True, False, None, None, bands,
                    compact_bands=bool(bands),
                )
            except GenerationError as err:
                if err.diagnostic["code"] in {"INTENT_RANK_CYCLE", "INTENT_RANK_CONFLICT",
                                              "INTENT_CONTAINMENT_DEPTH", "INTENT_GROUP_CONTAINMENT"}:
                    raise
                continue
            any_succeeded = True
            raw = _unclamped_a4_ratio(work, policy)
            best_raw = max(best_raw, raw)
            min_area_pages = min(min_area_pages, _minimum_2d_area_pages(work, original, policy, req_scale))
            if raw >= threshold:
                pred_scale = min(1.0, best_raw / chan)
                eff_pt = (src_min_pt * pred_scale) if src_min_pt is not None else None
                return {
                    "feasible": True,
                    "verdict": "SINGLE_A4_CANDIDATE",
                    "bestRawScaleRatio": round(best_raw, 6),
                    "predictedRoutedScaleRatio": round(pred_scale, 6),
                    "requiredScaleRatio": round(req_scale, 6),
                    "channelOverheadFactor": round(chan, 4),
                    "estimatedAreaPages": round(min_area_pages, 3),
                    "predictedEffectivePt": round(eff_pt, 4) if eff_pt is not None else None,
                    "requiredMinPt": floor_pt,
                    "minSourcePt": src_min_pt,
                }
    else:
        columns = layers(original["nodes"], original["edges"])[0]
        max_col = max(columns) if columns else 0
        for direct in directions:
            poll()
            try:
                strat = select_strategy(original, dict(layout, direction=direct))[0]
                ranks = {r: -0.35 for r in range(max_col)}
                peers = {k: -0.40 for k, row in columns.items() if len(row) > 1 and strat == "layered"}
                work, _ = place(original, dict(layout, direction=direct), strat, font, measured, ranks, peers)
            except GenerationError as err:
                if err.diagnostic["code"] in {"LAYOUT_CYCLE", "LAYER_CONFLICT"}:
                    raise
                continue
            any_succeeded = True
            raw = _unclamped_a4_ratio(work, policy)
            best_raw = max(best_raw, raw)
            min_area_pages = min(min_area_pages, _minimum_2d_area_pages(work, original, policy, req_scale))
            if raw >= threshold:
                pred_scale = min(1.0, best_raw / chan)
                eff_pt = (src_min_pt * pred_scale) if src_min_pt is not None else None
                return {
                    "feasible": True,
                    "verdict": "SINGLE_A4_CANDIDATE",
                    "bestRawScaleRatio": round(best_raw, 6),
                    "predictedRoutedScaleRatio": round(pred_scale, 6),
                    "requiredScaleRatio": round(req_scale, 6),
                    "channelOverheadFactor": round(chan, 4),
                    "estimatedAreaPages": round(min_area_pages, 3),
                    "predictedEffectivePt": round(eff_pt, 4) if eff_pt is not None else None,
                    "requiredMinPt": floor_pt,
                    "minSourcePt": src_min_pt,
                }

    if not any_succeeded:
        return {
            "feasible": True,
            "verdict": "SINGLE_A4_CANDIDATE",
            "bestRawScaleRatio": 1.0,
            "predictedRoutedScaleRatio": 1.0,
            "requiredScaleRatio": round(req_scale, 6),
            "channelOverheadFactor": round(chan, 4),
            "estimatedAreaPages": 1.0,
            "predictedEffectivePt": src_min_pt,
            "requiredMinPt": floor_pt,
            "minSourcePt": src_min_pt,
        }
    pred_scale = min(1.0, best_raw / chan)
    eff_pt = (src_min_pt * pred_scale) if src_min_pt is not None else None
    return {
        "feasible": False,
        "verdict": "SINGLE_A4_IMPOSSIBLE",
        "bestRawScaleRatio": round(best_raw, 6),
        "predictedRoutedScaleRatio": round(pred_scale, 6),
        "requiredScaleRatio": round(req_scale, 6),
        "channelOverheadFactor": round(chan, 4),
        "estimatedAreaPages": round(min_area_pages, 3) if math.isfinite(min_area_pages) else None,
        "predictedEffectivePt": round(eff_pt, 4) if eff_pt is not None else None,
        "requiredMinPt": floor_pt,
        "minSourcePt": src_min_pt,
    }


def single_routed_page_satisfies_a4(work: dict, decision: dict | None, original: dict, config) -> tuple[bool, dict]:
    """Verify whether the solved single-page scene actually satisfies A4 legibility & routing quality."""
    policy = config.page_policy
    req_scale, floor_pt, src_min_pt = _required_a4_scale_ratio(original, policy)
    if decision is None:
        return True, {"verdict": "SINGLE_A4_CONFIRMED", "tier": None}

    scale = float(decision.get("a4_scale_ratio") or 1.0)
    smallest = min((pt for _, _, _, pt in text_runs(work)), default=None)
    eff_pt = (smallest * scale) if smallest is not None else None

    if floor_pt is not None and eff_pt is not None and src_min_pt is not None and src_min_pt + 1e-8 >= floor_pt:
        if eff_pt + 1e-8 < floor_pt:
            return False, {
                "verdict": "SINGLE_A4_ROUTED_FONT_BELOW_FLOOR",
                "tier": decision.get("tier"),
                "measuredScaleRatio": round(scale, 6),
                "measuredMinEffectivePt": round(eff_pt, 4),
                "requiredMinPt": floor_pt,
            }

    routing = work.get("_routingValidation") or {}
    crossings = int(routing.get("crossings") or 0)
    severe = len((routing.get("routeQuality") or {}).get("severeDetours") or ())
    if decision.get("tier") == "OVERSIZED_SCALED" and scale < 0.82 and (crossings > 0 or severe >= 2):
        return False, {
            "verdict": "SINGLE_A4_OVERCROWDED_ROUTING",
            "tier": decision.get("tier"),
            "measuredScaleRatio": round(scale, 6),
            "crossings": crossings,
            "severeDetours": severe,
        }

    return True, {
        "verdict": "SINGLE_A4_CONFIRMED",
        "tier": decision.get("tier"),
        "measuredScaleRatio": round(scale, 6),
        "measuredMinEffectivePt": round(eff_pt, 4) if eff_pt is not None else None,
        "requiredMinPt": floor_pt,
    }


def _acyclic_ranks(item_ids: list[str], directed_pairs: list[tuple[str, str]],
                   parallel: list[list[str]] | None = None) -> list[list[str]]:
    """Compute topological ranks; gracefully break unexpected cycles if needed."""
    parallel = parallel or []
    try:
        return ranked(item_ids, directed_pairs, parallel, align_branches=True)
    except GenerationError:
        index = {item: i for i, item in enumerate(item_ids)}
        forward = [(a, b) for a, b in directed_pairs if index.get(a, 0) < index.get(b, 0)]
        return ranked(item_ids, forward, [], align_branches=False)


def _extract_architecture_units(original: dict, layout: dict) -> list[dict]:
    """Group nodes by visual groups or native containers, ordered by architectural layer."""
    leaves = [n["id"] for n in original["nodes"] if n.get("kind") != "container"]
    leaf_set = set(leaves)
    units = []
    claimed = set()

    for n in original["nodes"]:
        if n.get("kind") == "container":
            members = [m["id"] for m in original["nodes"] if m.get("parent") == n["id"] and m["id"] in leaf_set]
            if members:
                units.append({
                    "unitId": n["id"],
                    "kind": "container",
                    "title": n.get("text", n["id"]),
                    "members": members,
                })
                claimed.update(members)

    for g in layout.get("groups", []):
        members = [m for m in g["members"] if m in leaf_set and m not in claimed]
        if members:
            units.append({
                "unitId": g["id"],
                "kind": "group",
                "title": g.get("title", g["id"]),
                "members": members,
            })
            claimed.update(members)

    for leaf_id in leaves:
        if leaf_id not in claimed:
            units.append({
                "unitId": leaf_id,
                "kind": "leaf",
                "title": "",
                "members": [leaf_id],
            })
            claimed.add(leaf_id)

    owner = {m: u["unitId"] for u in units for m in u["members"]}
    unit_ids = [u["unitId"] for u in units]
    unit_map = {u["unitId"]: u for u in units}

    pairs = []
    for edge in original["edges"]:
        if edge.get("role", "main") == "feedback":
            continue
        a, b = owner.get(edge["from"]), owner.get(edge["to"])
        if a and b and a != b:
            pairs.append((a, b))
    for seq in layout.get("order", []):
        for x, y in zip(seq, seq[1:]):
            a, b = owner.get(x), owner.get(y)
            if a and b and a != b:
                pairs.append((a, b))

    # Place completely disconnected auxiliary units (like standalone legends) at the end rather than rank 0
    connected_units = {u for pair in pairs for u in pair}
    main_unit_ids = [u for u in unit_ids if u in connected_units or len(unit_ids) == 1]
    aux_unit_ids = [u for u in unit_ids if u not in main_unit_ids]

    ordered_units = []
    if main_unit_ids:
        unit_ranks = _acyclic_ranks(main_unit_ids, pairs)
        for layer_idx, row in enumerate(unit_ranks):
            for uid in row:
                ordered_units.append(dict(unit_map[uid], layerIndex=layer_idx))
    next_layer = (ordered_units[-1]["layerIndex"] + 1) if ordered_units else 0
    for uid in aux_unit_ids:
        ordered_units.append(dict(unit_map[uid], layerIndex=next_layer))
    return ordered_units


def build_split_subspecs(original: dict, layout: dict, partitions: list[list[str]],
                         policy, *, group_continuations: dict[tuple[int, str], str] | None = None) -> tuple[list[dict], list[dict]]:
    """Construct independent visio.diagram/1.0 sub-specs and paired P1..Pn pin records."""
    mode = layout["mode"]
    k = len(partitions)
    part_of = {}
    for page_idx, member_ids in enumerate(partitions, start=1):
        for nid in member_ids:
            part_of[nid] = page_idx

    pin_font_pt = max(9.5, float(policy.minimum or 8.0))
    base_title = original.get("page", {}).get("title", "").strip()
    nodes_by_id = {n["id"]: n for n in original["nodes"]}
    containers = {n["id"]: n for n in original["nodes"] if n.get("kind") == "container"}
    groups = layout.get("groups", [])
    group_continuations = group_continuations or {}

    part_nodes = {i: [] for i in range(1, k + 1)}
    part_edges = {i: [] for i in range(1, k + 1)}
    cross_pins = []
    pin_counter = 0

    for page_idx, member_ids in enumerate(partitions, start=1):
        used_containers = []
        for cid, cnode in containers.items():
            if any(nodes_by_id[m].get("parent") == cid for m in member_ids):
                c_copy = deepcopy(cnode)
                cont_suffix = group_continuations.get((page_idx, cid))
                if cont_suffix and c_copy.get("text"):
                    c_copy["text"] = c_copy["text"] + cont_suffix
                used_containers.append(c_copy)
        part_nodes[page_idx].extend(used_containers)
        for nid in member_ids:
            n_copy = deepcopy(nodes_by_id[nid])
            n_copy.pop("position", None)
            if mode == "auto":
                n_copy.pop("layer", None)
            part_nodes[page_idx].append(n_copy)

    for edge in original["edges"]:
        u, v = edge["from"], edge["to"]
        pu, pv = part_of.get(u), part_of.get(v)
        if pu is None or pv is None:
            continue
        if pu == pv:
            e_copy = deepcopy(edge)
            e_copy.pop("route", None)
            e_copy.pop("label", None)
            part_edges[pu].append(e_copy)
        else:
            pin_counter += 1
            pin_id = f"P{pin_counter}"
            out_node_id = f"pin_out_{pin_id}"
            in_node_id = f"pin_in_{pin_id}"

            pin_out_node = {
                "id": out_node_id,
                "pinId": pin_id,
                "kind": "pin",
                "text": pin_id,
                "fontSize": pin_font_pt,
                "bold": True,
                "fill": "#EEF4FA",
            }
            pin_in_node = {
                "id": in_node_id,
                "pinId": pin_id,
                "kind": "pin",
                "text": pin_id,
                "fontSize": pin_font_pt,
                "bold": True,
                "fill": "#EEF4FA",
            }
            part_nodes[pu].append(pin_out_node)
            part_nodes[pv].append(pin_in_node)

            out_edge = {
                "id": f"{edge['id']}__out_{pin_id}",
                "from": u,
                "to": out_node_id,
            }
            in_edge = {
                "id": f"{edge['id']}__in_{pin_id}",
                "from": in_node_id,
                "to": v,
            }
            if edge.get("text"):
                out_edge["text"] = edge["text"]
            for style_key in ("fontSize", "dashed"):
                if style_key in edge:
                    out_edge[style_key] = edge[style_key]
                    in_edge[style_key] = edge[style_key]
            if mode == "intent":
                if "lineColor" in edge:
                    out_edge["lineColor"] = edge["lineColor"]
                    in_edge["lineColor"] = edge["lineColor"]
                out_edge["role"] = "main" if edge.get("role", "main") == "main" else "auxiliary"
                in_edge["role"] = "main" if edge.get("role", "main") == "main" else "auxiliary"

            part_edges[pu].append(out_edge)
            part_edges[pv].append(in_edge)
            cross_pins.append({
                "pinId": pin_id,
                "edgeId": edge["id"],
                "fromPage": pu,
                "fromNode": u,
                "outPinNodeId": out_node_id,
                "toPage": pv,
                "toNode": v,
                "inPinNodeId": in_node_id,
                "edgeLabel": edge.get("text", ""),
                "role": edge.get("role", "main"),
            })

    subspecs = []
    for page_idx, member_ids in enumerate(partitions, start=1):
        member_set = set(member_ids)
        sub_page = {k_name: deepcopy(val) for k_name, val in original.get("page", {}).items()
                    if k_name not in ("width", "height", "splitPolicy", "splitCount")}
        # Subpages use the existing A4 selection, while their single_sheet config
        # prevents recursive splitting.
        sub_page["splitPolicy"] = "auto"
        if base_title:
            sub_page["title"] = f"{base_title}（{page_idx}/{k}）"

        sub_layout = {"mode": mode}
        if layout.get("_directionExplicit"):
            sub_layout["direction"] = layout["direction"]
        if mode == "auto" and layout.get("strategy", "auto") != "positioned":
            sub_layout["strategy"] = "auto"

        if mode == "intent":
            sub_groups = []
            for g in groups:
                kept = [m for m in g["members"] if m in member_set]
                if kept:
                    g_copy = deepcopy(g)
                    g_copy["members"] = kept
                    cont_suffix = group_continuations.get((page_idx, g["id"]))
                    if cont_suffix:
                        g_copy["title"] = g_copy["title"] + cont_suffix
                    sub_groups.append(g_copy)
            if sub_groups:
                sub_layout["groups"] = sub_groups

            sub_orders = []
            for seq in layout.get("order", []):
                kept = [m for m in seq if m in member_set]
                if len(kept) >= 2:
                    sub_orders.append(kept)
            if sub_orders:
                sub_layout["order"] = sub_orders

            sub_parallel = []
            for seq in layout.get("parallel", []):
                kept = [m for m in seq if m in member_set]
                if len(kept) >= 2:
                    sub_parallel.append(kept)
            if sub_parallel:
                sub_layout["parallel"] = sub_parallel

        subspecs.append({
            "schema": "visio.diagram/1.0",
            "page": sub_page,
            "layout": sub_layout,
            "nodes": part_nodes[page_idx],
            "edges": part_edges[page_idx],
        })
    return subspecs, cross_pins


def _subspec_fits_comfortably(subspec: dict, font, config, *, safety: float = PACK_FILL_FACTOR) -> bool:
    from .contracts import normalize
    norm, sub_layout, _ = normalize(deepcopy(subspec))
    sub_layout["_directionExplicit"] = "direction" in subspec.get("layout", {})
    verdict = assess_single_a4_feasibility(
        norm, sub_layout, font, config, safety=safety, include_channel_overhead=False
    )
    return verdict["feasible"]


def _split_oversized_unit(unit: dict, original: dict, layout: dict, font, config) -> list[tuple[list[str], bool]]:
    """Split a single huge module/group along its internal topological ranks ONLY when it cannot fit 1 A4 alone."""
    members = unit["members"]
    if len(members) <= 1:
        return [(members, False)]
    member_set = set(members)
    pairs = [(e["from"], e["to"]) for e in original["edges"]
             if e.get("role", "main") != "feedback" and e["from"] in member_set and e["to"] in member_set]
    for seq in layout.get("order", []):
        kept = [x for x in seq if x in member_set]
        pairs.extend(zip(kept, kept[1:]))
    parallel = [p for p in layout.get("parallel", []) if set(p) <= member_set]
    ranks = _acyclic_ranks(members, pairs, parallel)
    if len(ranks) <= 1:
        chunks = []
        cur = []
        for item_id in members:
            trial_specs, _ = build_split_subspecs(original, layout, [[*cur, item_id]], config.page_policy)
            if cur and not _subspec_fits_comfortably(trial_specs[0], font, config, safety=0.90):
                chunks.append((cur, bool(chunks)))
                cur = [item_id]
            else:
                cur.append(item_id)
        if cur:
            chunks.append((cur, bool(chunks)))
        if len(chunks) <= 1 and len(members) >= 2:
            mid = max(1, len(members) // 2)
            return [(members[:mid], False), (members[mid:], True)]
        return chunks

    chunks = []
    current_ranks = []
    for row in ranks:
        candidate_members = [m for r in (*current_ranks, row) for m in r]
        test_specs, _ = build_split_subspecs(original, layout, [candidate_members], config.page_policy)
        if current_ranks and not _subspec_fits_comfortably(test_specs[0], font, config, safety=0.92):
            chunks.append(([m for r in current_ranks for m in r], bool(chunks)))
            current_ranks = [row]
        else:
            current_ranks.append(row)
    if current_ranks:
        chunks.append(([m for r in current_ranks for m in r], bool(chunks)))
    return chunks


def _partition_architecture(original: dict, layout: dict, font, config, target_pages: int = 2) -> tuple[list[list[str]], dict]:
    """Pack complete architectural modules/layers into the MINIMUM pages (starting at target_pages)."""
    units = _extract_architecture_units(original, layout)
    expanded_blocks = []
    for u in units:
        poll()
        single_spec, _ = build_split_subspecs(original, layout, [u["members"]], config.page_policy)
        if len(u["members"]) > 1 and not _subspec_fits_comfortably(single_spec[0], font, config, safety=1.0):
            for chunk_members, is_cont in _split_oversized_unit(u, original, layout, font, config):
                expanded_blocks.append({
                    "unitId": u["unitId"],
                    "kind": u["kind"],
                    "layerIndex": u["layerIndex"],
                    "members": chunk_members,
                    "continuation": is_cont,
                })
        else:
            expanded_blocks.append({
                "unitId": u["unitId"],
                "kind": u["kind"],
                "layerIndex": u["layerIndex"],
                "members": u["members"],
                "continuation": False,
            })

    if len(expanded_blocks) <= target_pages:
        pages = [list(blk["members"]) for blk in expanded_blocks]
        cont = {(i + 1, blk["unitId"]): "（续）" for i, blk in enumerate(expanded_blocks) if blk["continuation"]}
        return pages, cont

    # First try balanced k-way contiguous block partition into exactly target_pages
    weights = [len(blk["members"]) for blk in expanded_blocks]
    prefix = [0]
    for w in weights:
        prefix.append(prefix[-1] + w)
    ideal = prefix[-1] / target_pages

    @lru_cache(None)
    def dp_blocks(start: int, rem: int) -> tuple[float, tuple[int, ...]]:
        if rem == 1:
            span = prefix[len(expanded_blocks)] - prefix[start]
            return (span - ideal) ** 2, ()
        best = (float("inf"), ())
        for cut in range(start + 1, len(expanded_blocks) - (rem - 1) + 1):
            span = prefix[cut] - prefix[start]
            # Reward cutting between distinct architectural layers
            same_layer = 1.5 if expanded_blocks[cut - 1]["layerIndex"] == expanded_blocks[cut]["layerIndex"] else 0.0
            tail_cost, tail_cuts = dp_blocks(cut, rem - 1)
            cost = (span - ideal) ** 2 + same_layer + tail_cost
            if cost < best[0]:
                best = (cost, (cut,) + tail_cuts)
        return best

    _, cuts = dp_blocks(0, target_pages)
    boundaries = (0, *cuts, len(expanded_blocks))
    candidate_pages = []
    candidate_cont = {}
    for p_idx, (a, b) in enumerate(zip(boundaries, boundaries[1:]), start=1):
        members = []
        for blk in expanded_blocks[a:b]:
            members.extend(blk["members"])
            if blk["continuation"]:
                candidate_cont[(p_idx, blk["unitId"])] = "（续）"
        candidate_pages.append(members)

    # Check if all balanced target_pages chunks fit comfortably (including actual cross-page pins!)
    full_subspecs, _ = build_split_subspecs(original, layout, candidate_pages, config.page_policy, group_continuations=candidate_cont)
    if all(_subspec_fits_comfortably(sp, font, config, safety=0.98) for sp in full_subspecs):
        return candidate_pages, candidate_cont

    # Allow paginate_and_generate to try k+1 balanced partitions before falling back to greedy packing
    if target_pages < min(len(expanded_blocks), MAX_SPLIT_PAGES):
        return [], {}

    # Otherwise greedily pack as many whole modules onto each page as fit
    pages = []
    continuations = {}
    current = []
    for blk in expanded_blocks:
        poll()
        trial_members = current + blk["members"]
        if current:
            trial_specs, _ = build_split_subspecs(original, layout, [trial_members], config.page_policy)
            fits = _subspec_fits_comfortably(trial_specs[0], font, config, safety=0.98)
        else:
            fits = True
        if current and not fits:
            pages.append(current)
            current = list(blk["members"])
        else:
            current.extend(blk["members"])
        if blk["continuation"]:
            continuations[(len(pages) + 1, blk["unitId"])] = "（续）"
    if current:
        pages.append(current)
    return pages, continuations


def _flowchart_ranks(original: dict, layout: dict) -> list[list[str]]:
    leaves = [n["id"] for n in original["nodes"] if n.get("kind") != "container"]
    if layout["mode"] == "intent":
        pairs = [(e["from"], e["to"]) for e in original["edges"] if e.get("role", "main") == "main"]
        for seq in layout.get("order", []):
            pairs.extend(zip(seq, seq[1:]))
        return _acyclic_ranks(leaves, pairs, layout.get("parallel", []))
    by_layer, _ = layers(original["nodes"], original["edges"])
    return [[n["id"] for n in by_layer[k]] for k in sorted(by_layer)]


def _partition_flowchart(original: dict, layout: dict, font, config, target_pages: int) -> list[list[str]]:
    """DP partition over topological ranks minimizing cut edges and balancing physical span."""
    ranks = _flowchart_ranks(original, layout)
    if len(ranks) < target_pages:
        leaves = [m for row in ranks for m in row]
        if len(leaves) < target_pages:
            raise GenerationError("PAGINATION_INDIVISIBLE", "Cannot split fewer leaves than requested pages.", "$.nodes")
        return [leaves[i * len(leaves) // target_pages:(i + 1) * len(leaves) // target_pages]
                for i in range(target_pages)]

    rank_of = {nid: idx for idx, row in enumerate(ranks) for nid in row}
    weights = [max(1.0, sum(1.0 + 0.04 * len(n.get("text", "")) for n in original["nodes"] if n["id"] in row))
               for row in ranks]
    prefix = [0.0]
    for w in weights:
        prefix.append(prefix[-1] + w)
    ideal = prefix[-1] / target_pages

    cut_edges = {}
    for cut in range(1, len(ranks)):
        crossing = sum(1 for e in original["edges"] if (rank_of[e["from"]] < cut) != (rank_of[e["to"]] < cut))
        cut_edges[cut] = crossing

    @lru_cache(None)
    def dp(start: int, rem: int) -> tuple[float, tuple[int, ...]]:
        if rem == 1:
            span = prefix[len(ranks)] - prefix[start]
            return (span - ideal) ** 2, ()
        best = (float("inf"), ())
        for cut in range(start + 1, len(ranks) - (rem - 1) + 1):
            span = prefix[cut] - prefix[start]
            penalty = (span - ideal) ** 2 + 1.35 * cut_edges[cut] * max(1.0, ideal * 0.25)
            tail_cost, tail_cuts = dp(cut, rem - 1)
            total = penalty + tail_cost
            if total < best[0]:
                best = (total, (cut,) + tail_cuts)
        return best

    _, cuts = dp(0, target_pages)
    boundaries = (0, *cuts, len(ranks))
    return [[nid for row in ranks[a:b] for nid in row]
            for a, b in zip(boundaries, boundaries[1:])]


def paginate_and_generate(original: dict, layout: dict, output: Path, config, font,
                          result: dict, execution, *, trigger_reason: str,
                          feasibility_evidence: dict | None = None, requested_count: int | None = None) -> bool:
    """Split an oversized diagram into the MINIMUM necessary A4 single-page .vsdx files (2..8)."""
    from .service import GenerationConfig, generate, json_bytes, publish, synchronize_execution

    if not can_paginate(original, layout, False, config):
        raise GenerationError("PAGINATION_NOT_AUTHORIZED", "Pagination requires explicit authorization and compatible geometry.", "$.page")
    policy = config.page_policy
    arch_mode = has_architecture_modules(original, layout)
    stem = output.stem
    parent = output.parent.resolve()
    master_report_path = parent / f"{stem}.validation.json"
    if os.path.lexists(master_report_path):
        raise GenerationError("OUTPUT_EXISTS", f"Refusing to overwrite {master_report_path}", master_report_path)

    feasibility = feasibility_evidence or assess_single_a4_feasibility(original, layout, font, config)
    req_scale = max(0.15, float(feasibility.get("requiredScaleRatio") or 1.0))
    best_raw = max(0.05, float(feasibility.get("bestRawScaleRatio") or 0.5))
    area_pages = float(feasibility.get("estimatedAreaPages") or 0.0)
    overflow_factor = max(req_scale / best_raw, area_pages)
    if overflow_factor > MAX_SPLIT_PAGES * 1.02:
        raw_min_k = max(MAX_SPLIT_PAGES + 1, math.ceil(overflow_factor))
        raise GenerationError(
            "PAGINATION_LIMIT_EXCEEDED",
            f"Diagram requires at least {raw_min_k} A4 pages (limit {MAX_SPLIT_PAGES}); split by subsystem.",
            "$.nodes", requiredPages=raw_min_k, maxPages=MAX_SPLIT_PAGES,
        )

    estimated_k = max(2, min(MAX_SPLIT_PAGES, math.ceil(area_pages * 0.90))) if arch_mode else max(
        2, min(MAX_SPLIT_PAGES, math.ceil(overflow_factor / PACK_FILL_FACTOR))
    )
    tried_partition_keys = set()

    for k in ([requested_count] if requested_count is not None else range(estimated_k, MAX_SPLIT_PAGES + 1)):
        poll()
        if arch_mode:
            partitions, continuations = _partition_architecture(original, layout, font, config, target_pages=k)
            if not partitions:
                continue
            if len(partitions) > MAX_SPLIT_PAGES:
                raise GenerationError(
                    "PAGINATION_LIMIT_EXCEEDED",
                    f"Architecture diagram requires {len(partitions)} A4 pages (limit {MAX_SPLIT_PAGES}); split by subsystem.",
                    "$.nodes", requiredPages=len(partitions), maxPages=MAX_SPLIT_PAGES,
                )
        else:
            continuations = {}
            partitions = _partition_flowchart(original, layout, font, config, k)

        part_key = tuple(tuple(p) for p in partitions)
        if part_key in tried_partition_keys:
            continue
        tried_partition_keys.add(part_key)

        actual_k = len(partitions)
        if requested_count is not None and actual_k != requested_count:
            continue
        for idx in range(1, actual_k + 1):
            for suffix in (".vsdx", ".svg", ".planned.json", ".validation.json"):
                target = parent / f"{stem}-p{idx}{suffix}"
                if os.path.lexists(target):
                    raise GenerationError("OUTPUT_EXISTS", f"Refusing to overwrite {target}", target)

        subspecs, cross_pins = build_split_subspecs(
            original, layout, partitions, policy, group_continuations=continuations
        )

        if not arch_mode and actual_k < MAX_SPLIT_PAGES:
            if not all(_subspec_fits_comfortably(sp, font, config, safety=0.96) for sp in subspecs):
                continue

        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="visio-split-", dir=parent) as stage_root:
            stage_dir = Path(stage_root)
            part_reports = []
            staged_transfers = []
            need_more_pages = False

            remaining_total = (execution.deadline - execution.clock()) if execution and execution.deadline else 60.0
            per_part_budget = max(5.0, (remaining_total - 2.0) / max(1, actual_k))

            for idx, subspec in enumerate(subspecs, start=1):
                poll()
                staged_vsdx = stage_dir / f"{stem}-p{idx}.vsdx"
                sub_config = GenerationConfig(
                    stencil=config.stencil,
                    font_family=config.font_family,
                    color_fill=config.color_fill,
                    backend="python",
                    min_font_pt=config.min_font_pt,
                    paper_orientation=config.paper_orientation,
                    page_margin_in=config.page_margin_in,
                    single_sheet=True,
                    time_budget_seconds=per_part_budget,
                    verify_delivery=config.verify_delivery,
                )
                sub_report = generate(subspec, staged_vsdx, config=sub_config)
                if sub_report["status"] == "FAILED":
                    code = (sub_report.get("diagnostics") or [{}])[-1].get("code", "")
                    if actual_k < MAX_SPLIT_PAGES and code in {"ROUTE_UNAVAILABLE", "LABEL_NO_SPACE", "PORT_CAPACITY", "TIME_LIMIT"}:
                        need_more_pages = True
                        break
                    raise GenerationError(
                        code or "SPLIT_PART_FAILED",
                        f"Split part {idx}/{actual_k} failed: {(sub_report.get('diagnostics') or [{}])[-1].get('message', '')}",
                        f"part {idx}",
                    )
                readability = (sub_report.get("deliveryLayout") or {}).get("readabilityStatus")
                if readability == "BELOW_TARGET" and actual_k < MAX_SPLIT_PAGES:
                    if len(partitions[idx - 1]) > 1:
                        need_more_pages = True
                        break

                dest_map = {}
                for art_key, suffix in (("vsdx", ".vsdx"), ("preview", ".svg"),
                                        ("scene", ".planned.json"), ("report", ".validation.json")):
                    src = Path(sub_report["artifacts"][art_key])
                    dst = parent / f"{stem}-p{idx}{suffix}"
                    staged_transfers.append((src, dst))
                    dest_map[art_key] = str(dst)

                part_saved = dict(sub_report, artifacts=dest_map, partIndex=idx, splitCount=actual_k)
                Path(sub_report["artifacts"]["report"]).write_bytes(json_bytes(part_saved))
                part_reports.append(part_saved)

            if need_more_pages:
                if requested_count is not None:
                    break
                if arch_mode and k >= len(_extract_architecture_units(original, layout)):
                    arch_mode = False
                continue

            min_eff_pt = min(
                (p["deliveryLayout"]["minimumEffectivePt"] for p in part_reports
                 if p.get("deliveryLayout", {}).get("minimumEffectivePt") is not None),
                default=None,
            )
            target_pt = (part_reports[0].get("deliveryLayout", {}).get("target") or {}).get("minimumPt")
            all_text_runs = [r for p in part_reports for r in p.get("deliveryLayout", {}).get("textRuns", [])]
            any_below = any(p.get("deliveryLayout", {}).get("readabilityStatus") == "BELOW_TARGET" for p in part_reports)
            readability_status = "BELOW_TARGET" if any_below else "MEETS_TARGET"

            all_severe = [
                {**d, "partIndex": p["partIndex"]}
                for p in part_reports
                for d in p.get("checks", {}).get("scene", {}).get("routeQuality", {}).get("severeDetours", [])
            ]
            all_constrained = [
                {**d, "partIndex": p["partIndex"]}
                for p in part_reports
                for d in p.get("checks", {}).get("scene", {}).get("routeQuality", {}).get("constrainedDetours", [])
            ]
            all_spacing_issues = [
                {**d, "partIndex": p["partIndex"]}
                for p in part_reports
                for d in p.get("checks", {}).get("scene", {}).get("visualSpacing", {}).get("issues", [])
            ]
            total_bends = sum(p.get("routing", {}).get("totalBends", 0) for p in part_reports)
            total_crossings = sum(p.get("routing", {}).get("crossings", 0) for p in part_reports)
            min_scale = min((p.get("page_fit", {}).get("a4_scale_ratio") or 1.0) for p in part_reports)
            tiers = sorted({p.get("page_fit", {}).get("tier") for p in part_reports if p.get("page_fit", {}).get("tier")})
            status = "DEGRADED" if any(p["status"] == "DEGRADED" for p in part_reports) else "GENERATED"

            artifacts = {
                "parts": [p["artifacts"]["vsdx"] for p in part_reports],
                "previews": [p["artifacts"]["preview"] for p in part_reports],
                "scenes": [p["artifacts"]["scene"] for p in part_reports],
                "partReports": [p["artifacts"]["report"] for p in part_reports],
                "report": str(master_report_path),
            }

            result["strategy"]["pagination"] = "architecture-modules" if has_architecture_modules(original, layout) else "topological-ranks"
            result["pagination"] = {
                "split": True,
                "splitCount": actual_k,
                "mode": result["strategy"]["pagination"],
                "triggerReason": trigger_reason,
                "singleA4Feasibility": feasibility,
                "partitions": partitions,
                "crossPagePins": cross_pins,
            }
            result["parts"] = [
                {
                    "partIndex": p["partIndex"],
                    "nodeCount": len(partitions[p["partIndex"] - 1]),
                    "status": p["status"],
                    "page_fit": p["page_fit"],
                    "artifacts": p["artifacts"],
                    "hashes": p["hashes"],
                    "preview": p["preview"],
                    "checks": p["checks"],
                    "routing": p["routing"],
                }
                for p in part_reports
            ]
            from .delivery_review import split_review
            result["deliveryGate"] = split_review(original, subspecs, [p["deliveryGate"] for p in part_reports], cross_pins)
            result["checks"]["vsdx"] = {"status": "PASS", "partsVerified": actual_k}
            result["checks"]["svg"] = {"status": "PASS", "partsVerified": actual_k}
            result["checks"]["scene"] = {
                "status": "PASS",
                "routeQuality": {
                    "status": "NEEDS_FIX" if all_severe else "PASS",
                    "severeDetours": all_severe,
                    "constrainedDetours": all_constrained,
                },
                "visualSpacing": {
                    "status": "WARN" if all_spacing_issues else "PASS",
                    "issues": all_spacing_issues,
                },
            }
            result["routing"] = {
                "crossings": total_crossings,
                "totalBends": total_bends,
                "parts": actual_k,
            }
            result["deliveryLayout"] = {
                "readabilityStatus": readability_status,
                "minimumEffectivePt": min_eff_pt,
                "target": {"minimumPt": target_pt},
                "targetSource": "explicit-a4" if policy.source == "explicit_a4" else "default-a4",
                "page": {"scale": min_scale},
                "textRuns": all_text_runs,
            }
            result["page_fit"] = {
                "tier": tiers[0] if len(tiers) == 1 else "A4_MULTI_PART",
                "part_tiers": [p["page_fit"]["tier"] for p in part_reports],
                "a4_scale_ratio": min_scale,
                "output_scale_ratio": min_scale,
                "print_scale_ratio": min_scale,
                "policy_source": policy.source,
                "page_fit_status": "SPLIT_FITTED",
                "source_status": "LEGAL",
                "minimum_effective_pt": min_eff_pt,
                "target_font_pt": target_pt,
                "readability_status": readability_status,
                "single_a4_feasibility": feasibility,
                "decision_reason": (f"Explicitly requested {actual_k} A4 pages." if requested_count is not None else
                                    f"Single-page A4 infeasible ({trigger_reason}); split into {actual_k} A4 pages."),
                "verification": {s: "NOT_RUN" for s in ("native", "print", "pdf")},
            }
            if execution:
                execution.guard = "EVALUATED"
                execution.finish_search("COMPLETED")
                execution.set_stage("publish")
                synchronize_execution(result, execution, timing_scope="PRE_COMMIT")

            staged_master = stage_dir / f"{stem}.validation.json"
            staged_master.write_bytes(
                json_bytes({key: val for key, val in result.items() if key != "_stage"}
                           | {"status": status, "artifacts": artifacts})
            )
            staged_transfers.append((staged_master, master_report_path))

            def committed():
                result.update(status=status, artifacts=artifacts)

            publish(staged_transfers, on_commit=committed)
            result.pop("_stage", None)
            return True

    if requested_count is not None:
        raise GenerationError("PAGINATION_COUNT_UNSATISFIABLE",
                              f"Cannot produce exactly {requested_count} pages with the existing layout and quality constraints.",
                              "$.page.splitCount", requestedCount=requested_count)
    raise GenerationError(
        "PAGINATION_LIMIT_EXCEEDED",
        f"Diagram could not fit within {MAX_SPLIT_PAGES} A4 pages at the requested font floor; split by subsystem.",
        "$.nodes", maxPages=MAX_SPLIT_PAGES,
    )
