"""Bottom-up subtree envelopes, then top-down local to page transforms."""
from collections import Counter
from copy import deepcopy
from time import monotonic

from ..contracts import check_number
from ..errors import GenerationError
from ..layout import NODE_PAD_X, port_minimum
from ..text_layout import TEXT_MARGIN, WindowsFont, text_frame
from .measure import measure
from .tree_routes import min_gap, min_span


def measure_tree(plan, prior):
    """Measure changed nodes only. Connection load affects minimum port space."""
    old = prior.get("plan", {})
    opts, before = plan["intent"], old.get("intent", {})
    if not old.get("hierarchy_plan") or any(opts[k] != before[k] for k in ("fontFamily", "fontSize")):
        return measure(plan)
    cached = {n["id"]:n for n in prior["measured"]["nodes"]}
    original = {n["node_id"]:n for n in old["nodes"]}
    reusable, dirty = {}, []
    for n in plan["nodes"]:
        key = n["node_id"]
        if (original.get(key) == n and
                opts.get("node_styles", {}).get(key) == before.get("node_styles", {}).get(key) and
                all(old["hierarchy_plan"][field].get(key) == plan["hierarchy_plan"][field].get(key)
                    for field in ("children", "parent"))):
            reusable[key] = deepcopy(cached[key])
        else:
            dirty.append(n)
    result = measure(dict(plan, nodes=dirty))
    if result["status"] == "COMPLETE":
        chosen = {**reusable, **{n["id"]:n for n in result["nodes"]}}
        result["nodes"] = [chosen[n["node_id"]] for n in plan["nodes"]]
        result["reused"] = list(reusable)
    return result


def _fit_level_widths(plan, nodes, notes):
    """Size the physical X axis only. Portrait boxes are still pre-transpose here."""
    from .._layout_model.measurement import FontContext, MeasurementSession

    model = plan["hierarchy_plan"]
    vertical = set(plan.get("vertical_leaves", ()))
    pinned = {n["node_id"] for n in plan["nodes"] if "size" in n["attributes"]}
    with MeasurementSession() as session:
        for depth, level in enumerate(model["levels"], 1):
            if any(k in vertical or k in pinned or nodes[k]["kind"] != "box" for k in level):
                # Keep hard business sizes and the existing rules for other shape kinds.
                continue
            low, preferred, high = 0., 0., float("inf")
            for key in level:
                node = nodes[key]
                context = FontContext(plan["intent"]["fontFamily"], node["fontSize"], node.get("bold", False))
                m = session.measure(node["text"], context)
                if not m.measured:
                    raise GenerationError(m.diagnostic.code, m.diagnostic.message, key)
                children = len(model["children"][key])
                ports = Counter({None: children + int(key in model["parent"])})
                # Retain native frame clearance, all ports and the shared bus span.
                low = max(low, port_minimum("box", ports)[0], min_span(children),
                          m.width * m.evidence.width_allowance_removed + 2 * TEXT_MARGIN,
                          m.width + 2 * m.u_width)
                preferred = max(preferred, m.width + 2.5 * m.u_width)
                high = min(high, m.width + 3 * m.u_width)
            # Prefer 1.25 U per side. When no common interval exists, preserve the
            # longest label's minimum and accept more whitespace on shorter labels.
            width = max(low, min(preferred, high))
            for key in level:
                nodes[key]["w"] = width
            notes.append(dict(code="TREE_LEVEL_WIDTH", depth=depth, width=width,
                              minimum=low, maximum=high, excess=low > high + 1e-9))


# Visio Letterspace is specified in points, stored in drawing inches.
# This is an internal typographic choice, independent of the user protocol.
VERTICAL_SPACING_PT = 1.5


def _portrait_metrics(plan, nodes, fixed, notes):
    leaves = plan.get("vertical_leaves", ())
    if not leaves:
        return
    # A vertical column needs the full, unwrapped inline advance, not the
    # width of the most economical horizontal multi-line variant.
    raw = {row["node_id"]:row["attributes"].get("text", "") for row in plan["nodes"]}
    with WindowsFont(plan["intent"]["fontFamily"]) as font:
        for key in leaves:
            item, text = nodes[key], raw[key]
            if key in fixed:
                notes.append(dict(code="EXPLICIT_SIZE_PRESERVED", nodes=[key], policy="native spacing"))
                continue
            if not text or "\n" in text or "\r" in text:
                continue  # Explicit line breaks remain invalid in the portrait check.
            width, _ = font.measure(text, item["fontSize"], item.get("bold", False))
            advance = max(len(text) - 1, 0) * VERTICAL_SPACING_PT / 72.
            natural = width + advance + NODE_PAD_X + 2*TEXT_MARGIN
            item["w"] = max(natural, item["w"])
            if "sourceText" in item:
                item.pop("sourceText")
                item["text"] = text
                item["h"] = max(port_minimum(item["kind"], Counter())[1],
                                item["_lineHeight"] + 2*TEXT_MARGIN)
            item["_letterSpacePt"] = VERTICAL_SPACING_PT
            notes.append(dict(code="PORTRAIT_METRICS", node=key, measured_in=width,
                              tracking_in=advance, natural_in=natural, inline_in=item["w"]))


def _align_portrait_rows(plan, nodes, leading, scene):
    # Group by the actual leading coordinate too: an incremental layout can
    # preserve different offsets at the same logical depth.
    rows = {}
    for key in plan.get("vertical_leaves", ()):
        if "_letterSpacePt" in nodes[key]:
            level = plan["hierarchy_plan"]["depth"][key]
            rows.setdefault((level, round(leading[key], 9)), []).append(key)
    for (level, top), keys in rows.items():
        height = max(nodes[key]["h"] for key in keys)
        for key in keys:
            nodes[key]["h"] = height
        scene["size_notes"].append(dict(code="PORTRAIT_ROW", level=level, top=top,
                                         height=height, nodes=keys))


def _sizes(plan, nodes, scene):
    """Uniformity is local to siblings unless a whole level was requested."""
    intent = plan["intent"]
    spec, model = intent["hierarchy"], plan["hierarchy_plan"]
    uniform = spec.get("uniform_levels")
    fixed = {n["node_id"] for n in plan["nodes"] if "size" in n["attributes"]
             or "size" in intent.get("node_styles", {}).get(n["node_id"], {})}
    scene["size_notes"] = notes = []
    _portrait_metrics(plan, nodes, fixed, notes)
    if spec.get("fit_level_widths"):
        _fit_level_widths(plan, nodes, notes)
    dim = "w" if plan["layout_direction"]=="down" else "h"
    for n, kids in model["children"].items():
        required = min_span(len(kids))
        if nodes[n][dim] < required:
            if n in fixed:
                raise GenerationError("TREE_PORT_CAPACITY", "固定尺寸不足以容纳独立端口", n,
                                      required=required)
            nodes[n][dim] = required
    if uniform is False:
        return "individual"
    groups = model["levels"] if uniform else model["children"].values()
    for group in groups:
        if len(group) < 2:
            continue
        size = {d:max(nodes[n][d] for n in group) for d in ("w","h")}
        if uniform is None and any(size["w"]*size["h"] > 3*nodes[n]["w"]*nodes[n]["h"] for n in group):
            notes.append(dict(code="LARGE_SIZE_VARIANCE", nodes=group, policy="individual"))
            continue
        conflicts = [n for n in group if n in fixed and any(nodes[n][d]!=size[d] for d in size)]
        if conflicts:
            if uniform:
                raise GenerationError("TREE_SIZE_CONFLICT", "指定同层统一尺寸与固定尺寸冲突", nodes=conflicts)
            notes.append(dict(code="EXPLICIT_SIZE_PRESERVED", nodes=conflicts))
        for n in group:
            if n not in fixed:
                nodes[n].update(size)
    return "level" if uniform else "siblings"


def _anchor(scene, nodes, fixed, margin):
    """Preserve the parent/child offsets when anchoring the drawing."""
    delta = None
    if not isinstance(fixed, dict):
        raise GenerationError("INVALID_FIXED_POSITION", "固定位置必须为节点到坐标的映射")
    for n, point in fixed.items():
        if n not in nodes or not isinstance(point, dict):
            raise GenerationError("INVALID_FIXED_POSITION", "固定位置引用错误", n)
        for k in ("x", "y"):
            check_number(point.get(k), n)
        offset = {k:round(point[k]-nodes[n][k], 9) for k in ("x", "y")}
        if (delta is not None and offset != delta) or min(offset.values()) + margin < .12:
            raise GenerationError("TREE_FIXED_CONFLICT", "无法同时保持固定位置、页面净距与子树结构", n)
        delta = offset
    if delta:
        for n, node in nodes.items():
            region = scene["subtrees"][n]
            for k in ("x","y"):
                node[k] = round(node[k]+delta[k],9)
                region["bounds"][k] = round(region["bounds"][k]+delta[k],9)
                if region["parent"] is None:
                    region["local_origin"][k] = region["bounds"][k]
            node["_textFrame"] = text_frame(node)
        for k, dim in (("x","width"), ("y","height")):
            scene["page"][dim] = round(scene["page"][dim]+delta[k],9)


def place(plan, measured, previous, scene):
    t = monotonic()
    model, intent = plan["hierarchy_plan"], plan["intent"]
    spec, children = intent["hierarchy"], model["children"]
    down = plan["layout_direction"] == "down"
    span, extent = ("w", "h") if down else ("h", "w")
    levels = model["levels"]
    gap = spec.get("level_gap", intent.get("gap", 1.08))
    sibling = spec.get("sibling_gap", intent.get("branch_gap", .36))
    subtree = spec.get("subtree_gap", intent.get("region_gap", .64))
    margin = intent.get("margin", .5)
    for k, v in (("level_gap", gap), ("sibling_gap", sibling),
                 ("subtree_gap", subtree), ("margin", margin)):
        check_number(v, k, positive=True)
    scene["step_limit"] = plan["budget"]["max_layout_steps"]

    def spend(n=1):
        if scene["steps"] + n > scene["step_limit"]:
            raise GenerationError("LAYOUT_BUDGET_EXHAUSTED", "子树布局工作量已达到预算")
        scene["steps"] += n

    def rect(x, y, w, h):
        values = (x, y, w, h) if down else (y, x, h, w)
        return dict(zip(("x","y","w","h"), (round(v, 9) for v in values)))

    previous = previous or {}
    if previous and (previous.get("flow_id") != plan["flow_id"] or "subtrees" not in previous):
        raise GenerationError("PREVIOUS_FLOW_MISMATCH", "历史几何来自另一个流程或布局类型")
    nodes = {n["id"]:deepcopy(n) for n in measured["nodes"]}
    offsets, heights = [], []
    policy = _sizes(plan, nodes, scene)
    scene["strategy"] = dict(direction=plan["layout_direction"], level_gap=gap, sibling_gap=sibling,
                             subtree_gap=subtree, margin=margin, size_policy=policy)
    if spec.get("fit_level_widths"):
        scene["strategy"]["fit_level_widths"] = True
    if plan.get("vertical_leaves"):
        # Measurements, including port minima, are in the original inline
        # and block axes. Transpose once, before computing any subtree.
        scene["strategy"]["vertical_leaves"] = list(plan["vertical_leaves"])
        for name in plan["vertical_leaves"]:
            spend()
            n = nodes[name]
            if n["kind"] != "box" or n["w"] <= n["h"] or "\n" in n["text"] or "\r" in n["text"]:
                raise GenerationError("INVALID_VERTICAL_LEAF", "最下层竖写需要单行原文和可转置的矩形", name)
            n["w"], n["h"] = n["h"], n["w"]
            n["_verticalText"] = True
    fixed = intent.get("fixed_positions", {})
    if not isinstance(fixed, dict):
        raise GenerationError("INVALID_FIXED_POSITION", "固定位置必须是节点到坐标的映射")
    scene["constraints"] = dict(fixed_positions=fixed, movable=[n for n in nodes if n not in fixed])
    old = {n["id"]:n for n in previous.get("nodes", [])}
    cached = previous.get("subtrees", {})
    stable = previous.get("strategy") == scene["strategy"]
    cursor = margin
    for row in levels:
        spend(len(row))
        offsets.append(cursor)
        degree = max(len(children[n]) for n in row)
        heights.append(max(nodes[n][extent] for n in row))
        cursor += heights[-1] + max(gap, min_gap(degree))
    scene["level_offsets"] = offsets
    # Align the edges nearest each parent. A taller sibling does not pull
    # shorter peers down. In a local revision use the previous row while it
    # still has room, advancing only descendants that need more clearance.
    leading = {}
    for depth,row in enumerate(levels):
        for n in row:
            parent = model["parent"].get(n)
            prior = cached.get(n, {})
            if parent is None:
                leading[n] = margin
                continue
            required = leading[parent] + nodes[parent][extent] + max(gap, min_gap(len(children[parent])))
            preferred = offsets[depth]
            if stable and prior.get("parent") == parent and prior.get("depth") == depth+1:
                preferred = prior.get("leading", preferred)
            leading[n] = max(preferred, required)
    _align_portrait_rows(plan, nodes, leading, scene)
    t1 = monotonic()

    # Recurrence evaluated in reverse level order so a deep chain cannot
    # exhaust the Python call stack. Width includes descendants and whitespace.
    widths, centers, child_x, bottoms = {}, {}, {}, {}
    scene["level_heights"] = heights
    reused = set()
    scene["computed_bounds"] = computed = []
    for depth in reversed(range(len(levels))):
        for n in levels[depth]:
            kids = children[n]
            spend(1 + len(kids))
            width = nodes[n][span]
            prior = cached.get(n, {})
            if (stable and n in old and prior.get("children") == kids and prior["depth"] == depth+1
                    and prior.get("leading") == leading[n]
                    and all(nodes[n][d] == old[n][d] for d in ("w","h"))
                    and all(c in reused for c in kids)):
                widths[n], centers[n], bottoms[n] = prior["span"], prior["center"], prior["bottom"]
                child_x.update(prior["offsets"])
                reused.add(n)
                continue
            centers[n] = width / 2
            bottoms[n] = leading[n] + nodes[n][extent]
            computed.append(n)
            if not kids:
                widths[n] = width
                continue
            cursor = 0.
            for i, child in enumerate(kids):
                if i:
                    cursor += max(sibling, subtree) if children[child] or children[kids[i-1]] else sibling
                child_x[child] = cursor
                cursor += widths[child]
                bottoms[n] = max(bottoms[n], bottoms[child])
            mid = sum(child_x[k] + centers[k] for k in (kids[0], kids[-1])) / 2
            shift = max(0., width / 2 - mid)
            for child in kids:
                child_x[child] += shift
            centers[n] = mid + shift
            widths[n] = max(cursor + shift, centers[n] + width / 2)
            if stable and prior.get("children") == kids and widths[n] <= prior["span"]:
                widths[n] = prior["span"]

    t2 = monotonic()
    roots = model["roots"]
    cursor = margin
    starts = {}
    for n in roots:
        starts[n] = cursor
        cursor += widths[n] + subtree
    scene["subtrees"] = regions = {}
    for depth, row in enumerate(levels):
        for n in row:
            spend()
            node = nodes[n]
            parent = model["parent"].get(n)
            if parent is not None:
                starts[n] = starts[parent] + child_x[n]
            x, y = starts[n], leading[n]
            node.update(rect(x + centers[n] - node[span]/2, y,
                             node[span], node[extent]))
            node["_textFrame"] = text_frame(node)
            box = rect(x, y, widths[n], bottoms[n]-y)
            regions[n] = dict(node_id=n, parent=parent, depth=depth+1, children=list(children[n]),
                              span=widths[n], center=centers[n], bottom=bottoms[n], leading=y,
                              offsets={c:child_x[c] for c in children[n]},
                              bounds=box, local_origin={k:round(box[k] - (regions[parent]["bounds"][k]
                                           if parent is not None else 0.), 9) for k in ("x","y")})
    t3 = monotonic()
    scene["nodes"] = list(nodes.values())
    page = rect(0, 0, cursor-subtree+margin, max(bottoms.values())+margin)
    scene["page"] = dict(width=page["w"], height=page["h"], title="", titleFontSize=16)
    _anchor(scene, nodes, fixed, margin)
    scene["preserved"] = [n for n in nodes if n in old and all(
        old[n][k] == nodes[n][k] for k in ("x","y","w","h"))]
    scene["regions"] = [dict(node_id=k, bounds=v["bounds"].copy()) for k,v in regions.items()]
    if previous:
        scene["impact"] = dict(
            reason="local_bounds" if stable else "level_spacing_or_strategy",
            resized=[n for n in nodes if n in old and any(old[n][k]!=nodes[n][k] for k in ("w","h"))],
            advanced_for_clearance=[n for n in nodes if stable and n in cached
                                    and leading[n]>cached[n].get("leading", leading[n])],
            reused_measurements=measured.get("reused", []), reused_bounds=[n for n in nodes if n in reused],
            changed_nodes=[n for n in nodes if n not in scene["preserved"]],
            removed_nodes=[n for n in old if n not in nodes],
            changed_regions=[n for n in nodes if cached.get(n,{}).get("bounds")!=regions[n]["bounds"]])
    scene["_timing"] = dict(leaf_size=t1-t, subtree_bounds=t2-t1, coordinates=t3-t2,
                            geometry_scene=monotonic()-t3)
    return scene
