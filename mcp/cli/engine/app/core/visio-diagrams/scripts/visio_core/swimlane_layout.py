"""Automatic coordinate-free layout and 1:1 A4 multi-file pagination for swimlanes."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import math

from .contracts import check_text, reject, validate_pagination
from .errors import GenerationError
from .intent_layout import ranked
from .layout import port_loads, port_minimum, size_node
from .page_fit import DEFAULT_MARGIN_IN, DEFAULT_MINIMUM_PT, paper_size
from .pagination import MAX_SPLIT_PAGES
from .resources import DEFAULT_FONT
from .text_layout import TEXT_MARGIN, WindowsFont, minimum_wrap_width, node_text_metrics, wrap_text

HEADER_POINTS = 15
DEFAULT_LANE_FILL = "#F4F7FA"
DEFAULT_HEADER_FILL = "#DDE8EF"


def is_logical_swimlane(flow: dict, lanes: dict | None) -> bool:
    """Return True when the caller supplied logical swimlane ownership instead of full coordinates."""
    if lanes is None:
        return True
    if not isinstance(lanes, dict):
        return False
    mode = (flow.get("layout") or {}).get("mode", "auto")
    if mode != "positioned":
        return True
    nodes = flow.get("nodes") or []
    if any(isinstance(n, dict) and "position" not in n and "x" not in n for n in nodes):
        return True
    if "page" not in lanes:
        return True
    orientation = lanes.get("orientation", "horizontal")
    extent = ("top", "headerBottom", "bottom") if orientation == "vertical" else ("left", "headerRight", "right")
    if not all(k in lanes for k in extent):
        return True
    band_keys = ("left", "right") if orientation == "vertical" else ("top", "bottom")
    if any(not all(k in row for k in band_keys) for row in (lanes.get("lanes") or [])):
        return True
    return False


def _normalize_logical_inputs(flow: dict, lanes: dict | None) -> tuple[dict, list[dict], str]:
    """Extract clean business nodes, edges, ordered lanes, and node->lane mapping."""
    work = deepcopy(flow)
    embedded_lanes = work.pop("lanes", None) or work.pop("swimlanes", None)
    layout = work.get("layout") or {}
    if isinstance(layout, dict) and "lanes" in layout and embedded_lanes is None:
        layout = dict(layout)
        embedded_lanes = layout.pop("lanes")
        work["layout"] = layout

    lane_source = lanes if lanes is not None else (
        embedded_lanes if isinstance(embedded_lanes, dict) else {"lanes": embedded_lanes}
    )
    if not isinstance(lane_source, dict) or not isinstance(lane_source.get("lanes"), list) or not lane_source["lanes"]:
        raise ValueError("Provide non-empty swimlanes via lanes JSON or top-level 'lanes' array.")

    orientation = lane_source.get("orientation") or work.pop("laneOrientation", None) or "horizontal"
    if orientation not in ("horizontal", "vertical"):
        raise ValueError("Swimlane orientation must be 'horizontal' or 'vertical'.")

    nodes = work.get("nodes")
    edges = work.get("edges")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("Swimlane diagram requires a non-empty 'nodes' list.")
    if not isinstance(edges, list):
        raise ValueError("Swimlane diagram requires an 'edges' list.")

    lane_rows = []
    lane_ids = set()
    node_to_lane = {}

    for row in lane_source["lanes"]:
        if not isinstance(row, dict):
            raise ValueError("Each swimlane definition must be an object.")
        lid = row.get("id")
        title = row.get("title")
        check_text(lid, "$.lanes[].id", identifier=True)
        check_text(title, f"lane {lid}.title")
        if not title or not title.strip():
            raise ValueError(f"Swimlane {lid!r} requires a non-empty title.")
        if lid.casefold() in lane_ids:
            raise ValueError(f"Duplicate swimlane ID: {lid!r}")
        lane_ids.add(lid.casefold())
        entry = {
            "id": lid,
            "title": title,
            "fill": row.get("fill", DEFAULT_LANE_FILL),
            "headerFill": row.get("headerFill", DEFAULT_HEADER_FILL),
            "members": [],
        }
        for mid in row.get("members") or []:
            if mid in node_to_lane and node_to_lane[mid] != lid:
                raise ValueError(f"Node {mid!r} is assigned to multiple swimlanes.")
            node_to_lane[mid] = lid
        lane_rows.append(entry)

    valid_lane_ids = {r["id"] for r in lane_rows}
    clean_nodes = []
    node_map = {}
    for idx, raw_node in enumerate(nodes):
        if not isinstance(raw_node, dict):
            raise ValueError(f"Node at index {idx} must be an object.")
        node = deepcopy(raw_node)
        nid = node.get("id")
        check_text(nid, f"$.nodes[{idx}].id", identifier=True)
        if nid in node_map:
            raise ValueError(f"Duplicate node ID {nid!r}")
        if node.get("kind") == "container":
            raise ValueError("Native swimlane members cannot be explicit container nodes.")
        declared_lane = node.pop("lane", None)
        if declared_lane is not None:
            if declared_lane not in valid_lane_ids:
                raise ValueError(f"Node {nid!r} references unknown lane {declared_lane!r}.")
            if nid in node_to_lane and node_to_lane[nid] != declared_lane:
                raise ValueError(f"Conflicting lane ownership for node {nid!r}.")
            node_to_lane[nid] = declared_lane
        if nid not in node_to_lane:
            raise ValueError(f"Node {nid!r} has no swimlane assignment (set node.lane or lanes[].members).")
        node.pop("position", None)
        node.pop("draft", None)
        node.pop("layer", None)
        node.setdefault("kind", "box")
        node_map[nid] = node
        clean_nodes.append(node)

    for r in lane_rows:
        r["members"] = [n["id"] for n in clean_nodes if node_to_lane[n["id"]] == r["id"]]

    clean_edges = []
    for idx, raw_edge in enumerate(edges):
        if not isinstance(raw_edge, dict):
            raise ValueError(f"Edge at index {idx} must be an object.")
        edge = deepcopy(raw_edge)
        edge.setdefault("id", f"edge-{idx + 1}")
        if edge.get("from") not in node_map or edge.get("to") not in node_map:
            raise ValueError(f"Edge {edge['id']!r} references an unknown node.")
        edge.pop("route", None)
        edge.pop("label", None)
        clean_edges.append(edge)

    work["nodes"] = clean_nodes
    work["edges"] = clean_edges
    work["node_to_lane"] = node_to_lane
    return work, lane_rows, orientation


def _topological_ranks(nodes: list[dict], edges: list[dict], order_lists: list[list[str]]) -> list[list[str]]:
    ids = [n["id"] for n in nodes]
    id_pos = {nid: i for i, nid in enumerate(ids)}
    pairs = []
    for e in edges:
        if e.get("role") == "feedback" or e["from"] == e["to"]:
            continue
        pairs.append((e["from"], e["to"]))
    for seq in order_lists:
        kept = [x for x in seq if x in id_pos]
        pairs.extend(zip(kept, kept[1:]))
    try:
        return ranked(ids, pairs, [], align_branches=True)
    except GenerationError:
        # Break cycles by keeping forward edges in declaration order
        forward = [(a, b) for a, b in pairs if id_pos[a] < id_pos[b]]
        return ranked(ids, forward, [], align_branches=False)


def _measure_nodes_and_headers(work: dict, lane_rows: list[dict], orientation: str,
                               font: WindowsFont, min_font_pt: float,
                               *, width_cap: float | None = None,
                               default_node_pt: float = 10.0,
                               header_pts: float = HEADER_POINTS,
                               min_header_w: float = 1.15) -> tuple[dict[str, dict], dict]:
    vertical = orientation == "vertical"
    nodes = {n["id"]: deepcopy(n) for n in work["nodes"]}
    loads = port_loads(work["edges"])
    if width_cap is None:
        width_cap = 1.65 if vertical else 1.85

    for nid, n in nodes.items():
        if "fontSize" in n:
            n["fontSize"] = max(float(n["fontSize"]), min_font_pt)
        else:
            n["fontSize"] = max(default_node_pt, min_font_pt)
        if "detail" in n:
            n["detailFontSize"] = max(float(n.get("detailFontSize", max(8.5, default_node_pt - 0.5))), min_font_pt)
        n["_input"] = {f: n[f] for f in ("size",) if f in n}
        size_node(n, font, loads[nid], width_limit=width_cap)
        if n.get("detail") and "size" not in n["_input"]:
            pts = n["fontSize"]
            title_w = max(font.measure(s, pts, n.get("bold", True))[0] for s in n["text"].split("\n"))
            body_w = max(font.measure(s, n["detailFontSize"], False)[0] for s in n["detail"].split("\n"))
            min_w, min_h = port_minimum(n["kind"], loads[nid])
            tf = minimum_wrap_width(font, n["text"], pts, n.get("bold", True))
            df = minimum_wrap_width(font, n["detail"], n["detailFontSize"], False)
            n["w"] = max(min_w, min(width_cap, max(title_w, body_w) + 0.23), tf, df)
            n.setdefault("bold", True)
            metrics = node_text_metrics(font, n, n["w"])
            n["h"] = max(min_h, metrics["height"] + 0.08)
        n.pop("_input", None)

    header_info = {}
    if not vertical:
        # Horizontal swimlanes: heading width is shared across all lanes; heading height is lane height.
        min_hw = max(
            min_header_w,
            max(minimum_wrap_width(font, r["title"], header_pts, True) for r in lane_rows) + 0.20,
        )
        header_w = min(1.75, min_hw)
        lane_min_h = {}
        for r in lane_rows:
            wrapped = wrap_text(font, r["title"], header_pts, True, header_w - 0.08, f"lane {r['id']}.title")
            lane_min_h[r["id"]] = max(0.92, wrapped["height"] + 0.24)
        header_info = {"headerThickness": header_w, "laneMinThickness": lane_min_h}
    else:
        # Vertical swimlanes: heading width is lane width; heading height is shared across all lanes.
        lane_min_w = {}
        max_hh = 0.64
        for r in lane_rows:
            mw = max(1.28, minimum_wrap_width(font, r["title"], header_pts, True) + 0.22)
            lane_min_w[r["id"]] = mw
            wrapped = wrap_text(font, r["title"], header_pts, True, mw - 0.08, f"lane {r['id']}.title")
            max_hh = max(max_hh, wrapped["height"] + 0.22)
        header_info = {"headerThickness": max_hh, "laneMinThickness": lane_min_w}

    return nodes, header_info


def _build_positioned_part(
    part_idx: int,
    total_parts: int,
    rank_slice: list[list[str]],
    active_lanes: list[dict],
    all_nodes: dict[str, dict],
    node_to_lane: dict[str, str],
    in_pins: list[dict],
    out_pins: list[dict],
    part_edges: list[dict],
    base_page: dict,
    orientation: str,
    paper_orient: str | None,
    margin: float,
    header_info: dict,
    font: WindowsFont,
    min_font_pt: float,
    *,
    compact: bool = False,
    ultra_compact: bool = False,
) -> tuple[dict, dict] | None:
    """Place a slice on an A4 sheet, or on its natural canvas when orientation is None."""
    vertical = orientation == "vertical"
    natural = paper_orient is None
    if natural:
        pw = max(5.6, sum(n["w"] for n in all_nodes.values()) + 2 * margin + 2)
        ph = max(3., sum(n["h"] for n in all_nodes.values()) + 2 * margin + 2)
    else:
        pw, ph = paper_size(paper_orient)
    safe_pad = margin + 0.04
    base_title = (base_page.get("title") or "").strip()
    title = (f"{base_title}（{part_idx}/{total_parts}）" if total_parts > 1 and base_title else base_title)
    title_pts = float(base_page.get("titleFontSize", 16))
    title_h = 0.0
    if title:
        wrapped_title = wrap_text(font, title, title_pts, True, pw - 2 * safe_pad - 0.2, "$.page.title")
        title_h = max(0.38, wrapped_title["height"])

    table_left = safe_pad
    table_right = pw - safe_pad
    table_top = (safe_pad + title_h + 0.14) if title else safe_pad
    table_bottom = ph - safe_pad
    avail_w = table_right - table_left
    avail_h = table_bottom - table_top
    if avail_w <= 2.0 or avail_h <= 2.0:
        return None

    lane_inner_pad = 0.14 if ultra_compact else (0.20 if compact else 0.24)
    peer_stack_gap = 0.14 if ultra_compact else (0.18 if compact else 0.22)
    along_pad = 0.12 if ultra_compact else (0.20 if compact else 0.26)
    rank_gap = 0.24 if ultra_compact else (0.34 if compact else 0.50)
    pin_size = 0.44
    pin_font_pt = max(9.5, min_font_pt)

    # Assemble columns/rows along progress axis: [optional in_pins] + rank_slice + [optional out_pins]
    columns: list[list[dict]] = []
    if in_pins:
        columns.append(in_pins)
    for r in rank_slice:
        columns.append([deepcopy(all_nodes[nid]) for nid in r])
    if out_pins:
        columns.append(out_pins)

    # Group items per (col_idx, lane_id)
    cell_items: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for col_idx, col_nodes in enumerate(columns):
        for item in col_nodes:
            lid = item["_lane"] if "_lane" in item else node_to_lane[item["id"]]
            cell_items[(col_idx, lid)].append(item)

    # Compute required thickness per lane and depth per column
    lane_thickness = {}
    for r in active_lanes:
        lid = r["id"]
        req = header_info["laneMinThickness"][lid]
        for col_idx in range(len(columns)):
            items = cell_items.get((col_idx, lid), ())
            if not items:
                continue
            if not vertical:
                stack = sum(it["h"] for it in items) + peer_stack_gap * (len(items) - 1)
            else:
                stack = sum(it["w"] for it in items) + peer_stack_gap * (len(items) - 1)
            req = max(req, stack + 2 * lane_inner_pad)
        lane_thickness[lid] = req

    col_depths = []
    for col_idx in range(len(columns)):
        depth = 0.44
        for r in active_lanes:
            items = cell_items.get((col_idx, r["id"]), ())
            for it in items:
                depth = max(depth, it["h"] if vertical else it["w"])
        col_depths.append(depth)

    header_thick = header_info["headerThickness"]
    body_along_req = 2 * along_pad + sum(col_depths) + rank_gap * max(0, len(col_depths) - 1)
    total_along_req = header_thick + body_along_req
    total_across_req = sum(lane_thickness[r["id"]] for r in active_lanes)

    if natural:
        pw = (total_across_req if vertical else total_along_req) + 2 * safe_pad
        if title:
            pw = max(pw, minimum_wrap_width(font, title, title_pts, True) + 2 * safe_pad + .2)
            title_h = max(.38, wrap_text(font, title, title_pts, True,
                                         pw - 2 * safe_pad - .2, "$.page.title")["height"])
        ph = (total_along_req if vertical else total_across_req) + 2 * safe_pad + (title_h + .14 if title else 0)
        table_right, table_bottom = pw - safe_pad, ph - safe_pad
        table_top = (safe_pad + title_h + .14) if title else safe_pad
        avail_w, avail_h = table_right - table_left, table_bottom - table_top

    avail_along = avail_h if vertical else avail_w
    avail_across = avail_w if vertical else avail_h
    if total_along_req > avail_along + 1e-6 or total_across_req > avail_across + 1e-6:
        return None

    # Center or distribute cleanly inside the available safe area
    extra_across = max(0.0, avail_across - total_across_req)
    bonus_per_lane = min(0.35, extra_across / max(1, len(active_lanes)))
    for r in active_lanes:
        lane_thickness[r["id"]] += bonus_per_lane
    used_across = sum(lane_thickness[r["id"]] for r in active_lanes)

    extra_along = max(0.0, avail_along - total_along_req)
    if len(col_depths) > 1:
        bonus_gap = min(0.32, extra_along * 0.6 / (len(col_depths) - 1))
        rank_gap += bonus_gap
    used_along = max(total_along_req, min(avail_along, header_thick + 2 * along_pad + sum(col_depths) + rank_gap * max(0, len(col_depths) - 1) + min(0.4, extra_along * 0.3)))

    if not vertical:
        t_left = table_left + (avail_w - used_along) / 2
        t_right = t_left + used_along
        h_right = t_left + header_thick
        t_top = table_top + (avail_h - used_across) / 2
        lane_bounds = {}
        cursor_y = t_top
        for r in active_lanes:
            lh = lane_thickness[r["id"]]
            lane_bounds[r["id"]] = (cursor_y, cursor_y + lh)
            cursor_y += lh
        t_bottom = cursor_y
    else:
        t_top = table_top + (avail_h - used_along) / 2
        t_bottom = t_top + used_along
        h_bottom = t_top + header_thick
        t_left = table_left + (avail_w - used_across) / 2
        lane_bounds = {}
        cursor_x = t_left
        for r in active_lanes:
            lw = lane_thickness[r["id"]]
            lane_bounds[r["id"]] = (cursor_x, cursor_x + lw)
            cursor_x += lw
        t_right = cursor_x

    # Place every node inside its (col, lane) cell
    placed_nodes = []
    lane_members = {r["id"]: [] for r in active_lanes}
    body_start = (h_bottom if vertical else h_right) + along_pad
    body_span = (t_bottom - h_bottom if vertical else t_right - h_right) - 2 * along_pad
    content_span = sum(col_depths) + rank_gap * max(0, len(col_depths) - 1)
    along_cursor = body_start + max(0.0, (body_span - content_span) / 2)

    for col_idx, depth in enumerate(col_depths):
        for r in active_lanes:
            lid = r["id"]
            items = cell_items.get((col_idx, lid), ())
            if not items:
                continue
            lo, hi = lane_bounds[lid]
            if not vertical:
                stack_h = sum(it["h"] for it in items) + peer_stack_gap * (len(items) - 1)
                cy = lo + (hi - lo - stack_h) / 2
                for it in items:
                    px = along_cursor + (depth - it["w"]) / 2
                    py = cy
                    cy += it["h"] + peer_stack_gap
                    node_entry = _to_positioned_node(it, px, py, pin_font_pt)
                    placed_nodes.append(node_entry)
                    lane_members[lid].append(node_entry["id"])
            else:
                stack_w = sum(it["w"] for it in items) + peer_stack_gap * (len(items) - 1)
                cx = lo + (hi - lo - stack_w) / 2
                for it in items:
                    px = cx
                    py = along_cursor + (depth - it["h"]) / 2
                    cx += it["w"] + peer_stack_gap
                    node_entry = _to_positioned_node(it, px, py, pin_font_pt)
                    placed_nodes.append(node_entry)
                    lane_members[lid].append(node_entry["id"])
        along_cursor += depth + rank_gap

    # Build visio.diagram/1.0 positioned flow spec + lane_spec
    page_dict = {
        "width": pw,
        "height": ph,
        "colorFill": base_page.get("colorFill", True),
    }
    if paper_orient is not None:
        page_dict["paperOrientation"] = paper_orient
    if title:
        page_dict["title"] = title
        page_dict["titleFontSize"] = title_pts

    clean_part_edges = []
    for e in part_edges:
        ec = {k: v for k, v in e.items() if k in ("id", "from", "to", "text", "fontSize", "dashed", "lineColor", "fromPort", "toPort")}
        clean_part_edges.append(ec)

    flow_spec = {
        "schema": "visio.diagram/1.0",
        "page": page_dict,
        "layout": {"mode": "positioned"},
        "nodes": placed_nodes,
        "edges": clean_part_edges,
    }

    out_lanes = []
    for r in active_lanes:
        lid = r["id"]
        lo, hi = lane_bounds[lid]
        row_dict = {
            "id": lid,
            "title": r["title"],
            "fill": r["fill"],
            "headerFill": r["headerFill"],
            "members": lane_members[lid],
        }
        if vertical:
            row_dict.update(left=lo, right=hi)
        else:
            row_dict.update(top=lo, bottom=hi)
        out_lanes.append(row_dict)

    lane_spec = {
        "orientation": orientation,
        "page": {"width": pw, "height": ph},
        "lanes": out_lanes,
    }
    if vertical:
        lane_spec.update(top=t_top, headerBottom=h_bottom, bottom=t_bottom)
    else:
        lane_spec.update(left=t_left, headerRight=h_right, right=t_right)

    return flow_spec, lane_spec


def _to_positioned_node(item: dict, x: float, y: float, pin_font_pt: float) -> dict:
    w, h = float(item["w"]), float(item["h"])
    if item.get("kind") == "pin":
        return {
            "id": item["id"],
            "pinId": item["pinId"],
            "kind": "pin",
            "text": item["text"],
            "fontSize": pin_font_pt,
            "bold": True,
            "fill": item.get("fill", "#EEF4FA"),
            "position": {"x": x, "y": y},
            "size": {"width": w, "height": h},
        }
    text = item.get("text", "")
    if item.get("detail"):
        text = f"{text}\n{item['detail']}" if text else item["detail"]
    out = {
        "id": item["id"],
        "kind": item.get("kind", "box"),
        "text": text,
        "fontSize": item.get("fontSize", 10.5),
        "position": {"x": x, "y": y},
        "size": {"width": w, "height": h},
    }
    for k in ("fill", "bold", "dashed", "master"):
        if k in item:
            out[k] = item[k]
    return out


def plan_logical_swimlanes(
    flow: dict,
    lanes: dict | None,
    *,
    font_family: str | None = None,
    paper_orientation: str | None = None,
    page_margin_in: float | None = None,
    min_font_pt: float | None = None,
) -> dict:
    """Plan one natural canvas unless the caller explicitly authorizes pagination."""
    work, lane_rows, orientation = _normalize_logical_inputs(flow, lanes)
    page = work.get("page") or {}
    validate_pagination(page)
    requested_count = page.get("splitCount")
    authorized = (requested_count != 1 and page.get("splitPolicy") != "single_sheet" and
                  (page.get("splitPolicy") == "auto" or (requested_count or 1) > 1))
    vertical = orientation == "vertical"
    margin = DEFAULT_MARGIN_IN if page_margin_in is None else float(page_margin_in)
    floor_pt = DEFAULT_MINIMUM_PT if min_font_pt is None else float(min_font_pt)
    declared_orient = paper_orientation or (work.get("page") or {}).get("paperOrientation")
    if declared_orient:
        orientations = (declared_orient,)
    else:
        orientations = ("portrait", "landscape") if vertical else ("landscape", "portrait")

    family = DEFAULT_FONT if font_family is None else font_family
    order_lists = (work.get("layout") or {}).get("order") or []
    ranks = _topological_ranks(work["nodes"], work["edges"], order_lists)
    node_to_lane = work["node_to_lane"]

    with WindowsFont(family) as font:
        if not authorized:
            sized, headers = _measure_nodes_and_headers(work, lane_rows, orientation, font, floor_pt)
            single = _build_positioned_part(1, 1, ranks, lane_rows, sized, node_to_lane, [], [],
                                            work["edges"], page, orientation, None, margin, headers, font, floor_pt)
            if single is None:
                raise ValueError("Unable to place the logical swimlane on its natural single canvas.")
            flow_spec, lane_spec = single
            return {"split": False, "splitCount": 1, "orientation": orientation, "paperOrientation": None,
                    "parts": [{"partIndex": 1, "flow": flow_spec, "lanes": lane_spec,
                               "nodes": [nid for row in ranks for nid in row]}], "crossPagePins": []}
        # Step 1: Single-A4 feasibility ladder down to minimum readable dimensions
        single_profiles = (
            (None, 10.0, HEADER_POINTS, 1.15, False, False),
            (1.42, 9.5, 14.0, 1.04, True, False),
            (0.98, floor_pt, max(11.5, floor_pt + 3.0), 0.90, True, True),
        )
        for cap, def_pt, h_pts, min_hw, is_compact, is_ultra in (() if (requested_count or 1) > 1 else single_profiles):
            sized_ca, header_ca = _measure_nodes_and_headers(
                work, lane_rows, orientation, font, floor_pt,
                width_cap=cap, default_node_pt=def_pt, header_pts=h_pts, min_header_w=min_hw,
            )
            for p_orient in orientations:
                single = _build_positioned_part(
                    1, 1, ranks, lane_rows, sized_ca, node_to_lane,
                    [], [], work["edges"], work.get("page") or {},
                    orientation, p_orient, margin, header_ca, font, floor_pt,
                    compact=is_compact, ultra_compact=is_ultra,
                )
                if single is not None:
                    flow_spec, lane_spec = single
                    return {
                        "split": False,
                        "splitCount": 1,
                        "singleA4Feasibility": {"feasible": True, "verdict": "SINGLE_A4_CONFIRMED"},
                        "orientation": orientation,
                        "paperOrientation": p_orient,
                        "parts": [{"partIndex": 1, "flow": flow_spec, "lanes": lane_spec, "nodes": [nid for r in ranks for nid in r]}],
                        "crossPagePins": [],
                    }
        sized_nodes, header_info = _measure_nodes_and_headers(
            work, lane_rows, orientation, font, floor_pt, width_cap=1.35, default_node_pt=9.5
        )

        # Otherwise split into k = 2 .. MAX_SPLIT_PAGES 1:1 A4 pages
        primary_paper = orientations[0]
        pw, ph = paper_size(primary_paper)
        safe_pad = margin + 0.04
        avail_across = (pw if vertical else ph) - 2 * safe_pad

        # Check if all lanes fit across a single page; if not, group lanes into lane-bands
        total_lane_across = sum(header_info["laneMinThickness"][r["id"]] + 0.24 for r in lane_rows)
        lane_groups: list[list[dict]] = []
        if total_lane_across <= avail_across:
            lane_groups = [lane_rows]
        else:
            cur_group = []
            cur_span = 0.0
            for r in lane_rows:
                need = header_info["laneMinThickness"][r["id"]] + 0.30
                if cur_group and cur_span + need > avail_across:
                    lane_groups.append(cur_group)
                    cur_group = [r]
                    cur_span = need
                else:
                    cur_group.append(r)
                    cur_span += need
            if cur_group:
                lane_groups.append(cur_group)

        for time_slices_count in range(max(1, 2 if len(lane_groups) == 1 else 1), MAX_SPLIT_PAGES + 1):
            total_pages = time_slices_count * len(lane_groups)
            if total_pages < 2:
                continue
            if total_pages > MAX_SPLIT_PAGES:
                break
            if len(ranks) < time_slices_count:
                break

            # Evenly slice ranks into time_slices_count chunks
            step = len(ranks) / time_slices_count
            rank_chunks = [
                ranks[round(i * step):round((i + 1) * step)]
                for i in range(time_slices_count)
            ]
            if any(not c for c in rank_chunks):
                continue

            # Map each business node to its page index 1..total_pages
            page_definitions = []
            part_of = {}
            p_idx = 0
            for t_idx, r_chunk in enumerate(rank_chunks):
                for l_group in lane_groups:
                    l_ids = {r["id"] for r in l_group}
                    filtered_ranks = [[nid for nid in row if node_to_lane[nid] in l_ids] for row in r_chunk]
                    filtered_ranks = [row for row in filtered_ranks if row]
                    if not filtered_ranks:
                        continue
                    p_idx += 1
                    for row in filtered_ranks:
                        for nid in row:
                            part_of[nid] = p_idx
                    # Keep all lanes if lane_groups == 1 so every page shares identical lane table structure
                    active = lane_rows if len(lane_groups) == 1 else l_group
                    page_definitions.append((p_idx, filtered_ranks, active))

            actual_total = len(page_definitions)
            if actual_total < 2:
                continue
            if requested_count is not None and actual_total != requested_count:
                continue

            # Build paired pins P1..Pn inside their owning swimlanes
            in_pins_by_page: dict[int, list[dict]] = defaultdict(list)
            out_pins_by_page: dict[int, list[dict]] = defaultdict(list)
            edges_by_page: dict[int, list[dict]] = defaultdict(list)
            cross_pins = []
            pin_seq = 0

            for e in work["edges"]:
                u, v = e["from"], e["to"]
                pu, pv = part_of[u], part_of[v]
                if pu == pv:
                    edges_by_page[pu].append(deepcopy(e))
                else:
                    pin_seq += 1
                    pin_id = f"P{pin_seq}"
                    out_id = f"pin_out_{pin_id}"
                    in_id = f"pin_in_{pin_id}"
                    out_pins_by_page[pu].append({
                        "id": out_id, "pinId": pin_id, "kind": "pin", "text": pin_id,
                        "w": 0.44, "h": 0.44, "_lane": node_to_lane[u],
                    })
                    in_pins_by_page[pv].append({
                        "id": in_id, "pinId": pin_id, "kind": "pin", "text": pin_id,
                        "w": 0.44, "h": 0.44, "_lane": node_to_lane[v],
                    })
                    out_edge = {"id": f"{e['id']}__out_{pin_id}", "from": u, "to": out_id}
                    in_edge = {"id": f"{e['id']}__in_{pin_id}", "from": in_id, "to": v}
                    if e.get("text"):
                        out_edge["text"] = e["text"]
                    for sk in ("fontSize", "dashed", "lineColor"):
                        if sk in e:
                            out_edge[sk] = e[sk]
                            in_edge[sk] = e[sk]
                    edges_by_page[pu].append(out_edge)
                    edges_by_page[pv].append(in_edge)
                    cross_pins.append({
                        "pinId": pin_id,
                        "edgeId": e["id"],
                        "fromPage": pu,
                        "fromNode": u,
                        "fromLane": node_to_lane[u],
                        "toPage": pv,
                        "toNode": v,
                        "toLane": node_to_lane[v],
                        "edgeLabel": e.get("text", ""),
                    })

            built_parts = []
            all_fit = True
            for p_num, f_ranks, active_l in page_definitions:
                placed = None
                for is_comp, is_ult in ((False, False), (True, False), (True, True)):
                    placed = _build_positioned_part(
                        p_num, actual_total, f_ranks, active_l, sized_nodes, node_to_lane,
                        in_pins_by_page[p_num], out_pins_by_page[p_num], edges_by_page[p_num],
                        work.get("page") or {}, orientation, primary_paper, margin, header_info, font, floor_pt,
                        compact=is_comp, ultra_compact=is_ult,
                    )
                    if placed is not None:
                        break
                if placed is None:
                    all_fit = False
                    break
                f_spec, l_spec = placed
                built_parts.append({
                    "partIndex": p_num,
                    "flow": f_spec,
                    "lanes": l_spec,
                    "nodes": [nid for row in f_ranks for nid in row],
                })
            if all_fit and built_parts:
                return {
                    "split": True,
                    "splitCount": actual_total,
                    "orientation": orientation,
                    "paperOrientation": primary_paper,
                    "parts": built_parts,
                    "crossPagePins": cross_pins,
                }

    if requested_count is not None and requested_count > 1:
        raise ValueError(f"Cannot generate exactly {requested_count} swimlane pages with the existing layout and quality constraints.")
    raise ValueError(f"Swimlane diagram exceeds the {MAX_SPLIT_PAGES}-page 1:1 A4 split limit; split by business phase.")
