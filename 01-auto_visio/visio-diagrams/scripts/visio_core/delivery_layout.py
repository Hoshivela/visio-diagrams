"""Physical display metrics for resolved geometry. Dimensions in the scene are inches."""
import math

from .errors import GenerationError
from .reading_bands import check_band_order
from .workflow_alignment import workflow_rules


SELECTION_CRITERIA = ["labelOwnership", "worstPointShortfall", "runsBelowMinimum", "aspectPenalty",
                      "sparseNodes", "sparseGroups", "excessLabelWrap", "detours",
                      "spaceOutsideLeaves", "bends", "routeLengthIn"]


def measure_workflow_alignment(scene, original, placement):
    """Measure final frames against peer membership inferred from the input and ranks."""
    tolerance = .001  # Drawing inches; 0.0254 mm, above serialized geometry rounding.
    report = {"status": "NOT_APPLICABLE", "toleranceIn": tolerance, "checks": []}
    layout = original.get("layout", {})
    if "schema" not in original or not isinstance(layout, dict) or layout.get("mode") != "intent":
        return report
    rules = workflow_rules(original, placement["blockRanks"])
    nodes = {node["id"]: node for node in scene["nodes"]}
    horizontal = placement.get("direction", layout.get("direction")) == "right"
    axis, extent, measure = ("y", "h", "centerY") if horizontal else ("x", "w", "centerX")

    def record(kind, members, dimensions):
        spread = {name: max(values) - min(values) for name, values in dimensions.items()}
        status = "FAIL" if any(delta > tolerance for delta in spread.values()) else "PASS"
        report["checks"].append({"kind": kind, "objectIds": members, "spreadIn": spread, "status": status})

    spines = [rules["spine"]]
    if bands := placement.get("readingBands"):
        # A turn starts a new physical center line. Branch columns and equal
        # peer sizes still refer to the complete workflow as supplied.
        spine = set(rules["spine"])
        spines = [[key for rank in band["ranks"] for key in rank if len(rank) == 1 or key in spine]
                  for band in bands]
    for kind, groups in (("spine", spines), ("column", rules["columns"])):
        for members in groups:
            if len(members) >= 2:
                centers = [nodes[k][axis] + nodes[k][extent] / 2 for k in members]
                record(kind, members, {measure: centers})
    if bands:
        turn_axis, turn_extent, turn_measure = ("x", "w", "centerX") if horizontal else ("y", "h", "centerY")
        band_of = {k: i for i, band in enumerate(bands) for row in band["ranks"] for k in row}
        for index, (outgoing, incoming) in enumerate(zip(bands, bands[1:]), 1):
            before, after = outgoing["ranks"][-1], incoming["ranks"][0]
            crossing = [e for e in original["edges"]
                        if (band_of[e["from"]] < index) != (band_of[e["to"]] < index)]
            transfer = [e for e in crossing
                        if e.get("role", "main") == "main" and e["from"] in before and e["to"] in after]
            cut_type = ("singleBridge" if len(crossing) == len(transfer) == len(before) == len(after) == 1
                        else "general")
            cut = incoming.get("cut")
            if cut and (cut_type != cut["type"] or cut["outgoing"] != before or cut["incoming"] != after
                        or set(cut["crossingEdges"]) != {e["id"] for e in crossing}
                        or cut["transferEdges"] != [{k: e[k] for k in ("id", "from", "to")} for e in transfer]):
                report["checks"].append(dict(kind="bandCut", objectIds=before + after,
                                             status="FAIL", reason="BAND_CROSSING_RELATION_MISMATCH"))
            if cut_type == "singleBridge":
                members = [transfer[0]["from"], transfer[0]["to"]]
                record("bandTurn", members, {turn_measure: [
                    nodes[k][turn_axis] + nodes[k][turn_extent] / 2 for k in members]})
            else:
                prior = [nodes[k] for row in outgoing["ranks"] for k in row]
                next_band = [nodes[k] for row in incoming["ranks"] for k in row]
                space = min(n[axis] for n in next_band) - max(n[axis] + n[extent] for n in prior)
                report["checks"].append(dict(kind="bandCut", objectIds=before + after,
                                             crossingEdgeIds=[e["id"] for e in crossing],
                                             mainTransferEdgeIds=[e["id"] for e in transfer],
                                             spaceIn=space, status="PASS" if space >= -tolerance else "FAIL"))
        pairs = [(e["from"], e["to"]) for e in original["edges"] if e.get("role", "main") == "main"]
        pairs.extend((a, b) for order in layout.get("order", []) for a, b in zip(order, order[1:]))
        try:
            check_band_order(nodes, pairs, bands, horizontal)
        except GenerationError as error:
            conflict = error.diagnostic["details"]
            report["checks"].append(dict(kind="bandOrder", objectIds=[conflict["first"], conflict["second"]],
                                         status="FAIL", reason=error.diagnostic["code"]))
        for peers in layout.get("parallel", []):
            record("bandParallel", peers, {turn_measure: [
                nodes[k][turn_axis] + nodes[k][turn_extent] / 2 for k in peers]})
            if (len({band_of[k] for k in peers}) != 1
                    or any(nodes[a][axis] + nodes[a][extent] > nodes[b][axis] + tolerance
                           for a, b in zip(peers, peers[1:]))):
                report["checks"].append(dict(kind="bandParallel", objectIds=peers,
                                             status="FAIL", reason="BAND_PEER_ORDER_MISMATCH"))
    for members in rules["peerSizes"]:
        record("peerSize", members, {"width": [nodes[k]["w"] for k in members],
                                     "height": [nodes[k]["h"] for k in members]})
    if report["checks"]:
        report["status"] = "FAIL" if any(c["status"] == "FAIL" for c in report["checks"]) else "PASS"
    if report["status"] == "FAIL":
        fallback = placement.get("workflowAlignmentFallback", {})
        fixed = {key: original["page"][key] for key in ("width", "height") if key in original.get("page", {})}
        if fixed and fallback.get("reason") == "fixedPage" and fallback.get("failedAlignedAttempts"):
            report.update(status="WARNING", fixedPageIn=fixed, fallback=fallback)
    return report


def check_workflow_alignment(scene, original, placement):
    report = measure_workflow_alignment(scene, original, placement)
    if report["status"] == "FAIL":
        violations = [item for item in report["checks"] if item["status"] == "FAIL"]
        raise GenerationError("WORKFLOW_ALIGNMENT_MISMATCH",
                              "Workflow frame centers or peer dimensions exceed the alignment tolerance.",
                              "$.layout", toleranceIn=report["toleranceIn"], violations=violations)
    return report


def validate_target(config, *, allow_paper=False):
    for field in ("target_width_mm", "target_height_mm", "min_font_pt"):
        value = getattr(config, field)
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value <= 0):
            raise GenerationError("INVALID_DISPLAY_TARGET", "Expected a positive finite number", "$.config." + field)
    if not allow_paper and config.min_font_pt is not None and config.target_width_mm is None and config.target_height_mm is None:
        raise GenerationError("INVALID_DISPLAY_TARGET", "A point-size target requires a display width or height",
                              "$.config.min_font_pt")


def display_bounds(page, config):
    return config.target_width_mm, config.target_height_mm


def page_metrics(page, config):
    w, h = page["width"], page["height"]
    width_mm, height_mm = display_bounds(page, config)
    ratios = [limit / (inches * 25.4) for limit, inches in ((width_mm, w), (height_mm, h)) if limit is not None]
    scale = min(ratios) if ratios else None
    return {"widthIn": w, "heightIn": h, "aspectRatio": w/h, "scale": scale,
            "displayWidthMm": None if scale is None else 25.4*w*scale,
            "displayHeightMm": None if scale is None else 25.4*h*scale}


def text_runs(scene):
    page = scene["page"]
    if page.get("title"):
        yield "page", "diagram_title", "title", page.get("titleFontSize", 16)
    for node in scene["nodes"]:
        if node.get("text"):
            yield "node", node["id"], "text", node.get("fontSize", 11)
        if node.get("detail"):
            yield "node", node["id"], "detail", node.get("detailFontSize", 10)
    for edge in scene["edges"]:
        if edge.get("text"):
            yield "edge", edge["id"], "text", edge.get("fontSize", 10)
    for group in scene.get("groups", []):
        if group.get("title"):
            yield "group", group["id"], "title", group.get("fontSize", 11)
    if scene.get("page_fit", {}).get("source_scope") == "native_swimlanes":
        for lane in scene["swimlanes"]:
            yield "swimlane", lane["id"], "title", lane["headerFontSizePt"]


def area(item):
    return item["w"] * item["h"]


def space_usage(scene, original, font):
    nodes = {n["id"]: n for n in scene["nodes"]}
    authored = {n["id"]: n for n in original["nodes"]}
    leaves = [n for n in nodes.values() if n["kind"] != "container"]
    sparse = []
    for node in leaves:
        if area(node) < 2:
            continue
        # Use the rendered lines and the active font. The inner text frame may
        # fill the whole shape even when its measured text occupies very little.
        ink = 0.
        for field, pt, bold in (("text", node.get("fontSize", 11), node.get("bold", False)),
                                ("detail", node.get("detailFontSize", 10), False)):
            if node.get(field):
                for line in node[field].split("\n"):
                    w, h = font.measure(line, pt, bold)
                    ink += w * h
        ratio = ink / area(node)
        if ratio < .20:
            source = authored[node["id"]]
            size = source.get("size")
            if size is None and "w" in source and "h" in source:
                size = {"width": source["w"], "height": source["h"]}
            retained = source.get("draft", {}).get("size") == {"width": node["w"], "height": node["h"]}
            source_kind = "hardSize" if size else ("softDraft" if retained else "automatic")
            sparse.append({"id": node["id"], "widthIn": node["w"], "heightIn": node["h"],
                           "measuredTextAreaIn2": ink, "textAreaFraction": ratio,
                           "sizeSource": source_kind, "hardSize": size})
    groups = []
    for group in [*scene.get("groups", []), *(n for n in nodes.values() if n["kind"] == "container")]:
        members = group.get("members")
        if members is None:
            members = [n["id"] for n in nodes.values() if n.get("parent") == group["id"]]
        ratio = sum(area(nodes[k]) for k in members) / area(group)
        groups.append({"id": group["id"], "kind": group.get("kind", "visual"), "members": members,
                       "memberAreaFraction": ratio, "sparse": ratio < .35})
    page = scene["page"]
    fraction = sum(area(n) for n in leaves) / (page["width"] * page["height"])
    return {"leafAreaFraction": fraction, "spaceOutsideLeafFramesFraction": 1 - fraction,
            "sparseNodes": sparse, "groups": groups}


def major_drafts(placement, runs, floor):
    result = []
    for entry in placement.get("constraints", []):
        if entry.get("status") != "adjusted":
            continue
        old, new = entry["requested"], entry["selected"]
        if entry["field"] == "size":
            large = any(abs(old[k]-new[k]) >= max(.25, old[k]*.25) for k in old)
        else:
            large = math.dist([old["x"], old["y"]], [new["x"], new["y"]]) >= .5
        if large:
            sizes = [r["effectivePt"] for r in runs if r["kind"] == "node" and r["id"] == entry["node"]
                     and r["effectivePt"] is not None]
            minimum = min(sizes, default=None)
            result.append({**entry, "selectedMinEffectivePt": minimum,
                           "selectedBelowTarget": None if floor is None or minimum is None else minimum < floor})
    return result


def diagnose(scene, original, config, placement, font):
    page = page_metrics(scene["page"], config)
    width_mm, height_mm = display_bounds(scene["page"], config)
    scale, floor = page["scale"], config.min_font_pt
    fit = scene.get("page_fit")
    target_source = "caller" if scale is not None else "none"
    if not fit and getattr(config, "page_policy", None) and config.page_policy.source == "natural_canvas":
        scale, floor = 1., config.page_policy.minimum
        target_source = "natural-canvas"
        width_mm, height_mm = page["widthIn"] * 25.4, page["heightIn"] * 25.4
        page.update(scale=scale, displayWidthMm=width_mm, displayHeightMm=height_mm)
    if fit:
        scale, floor = fit["output_scale_ratio"], config.page_policy.minimum
        page.update(scale=scale, displayWidthMm=page["widthIn"]*25.4*scale, displayHeightMm=page["heightIn"]*25.4*scale)
        if fit["tier"]:
            target_source = "default-a4" if fit["policy_source"] == "default_a4" else "explicit-a4"
            width_mm, height_mm = (d*25.4 for d in fit["paper_size_in"])
        elif width_mm is None and height_mm is None:
            target_source = "natural-canvas" if fit["policy_source"] == "natural_canvas" else "explicit-page"
            width_mm, height_mm = page["widthIn"]*25.4, page["heightIn"]*25.4
    runs = [{"kind": kind, "id": key, "field": field, "originalPt": pt,
             "effectivePt": None if scale is None else pt * scale} for kind, key, field, pt in text_runs(scene)]
    below = [r for r in runs if floor is not None and r["effectivePt"] + 1e-8 < floor]
    minimum = min((r["effectivePt"] for r in runs if scale is not None), default=None)
    space = space_usage(scene, original, font)
    conflicts = []
    if below:
        available = (width_mm, height_mm)
        if fit and fit["tier"] == "OVERSIZED_SCALED":
            available = tuple(value*25.4 for value in fit["safe_area_in"])
        limiting = [axis for axis, target in zip(("width","height"), available)
                    if target and math.isclose(scale, target/(scene["page"][axis]*25.4))]
        fixed = {k: original["page"][k] for k in limiting if k in original["page"]}
        conflicts.append({"code": "EFFECTIVE_FONT_BELOW_TARGET", "minimumPt": floor, "actualMinimumPt": minimum,
                          "affected": below, "limitingDimensions": limiting, "fixedPageIn": fixed,
                          "reason": ("The source text at 1:1 is below the reading minimum." if fit and scale == 1. else
                                     "Fixed sheet dimension limits proportional scale." if fixed else
                                     "Scaling the complete drawing page yields the listed point sizes."),
                          "options": ["Increase display size.", "Rearrange unlocked content within a smaller page."]})
    for node in space["sparseNodes"]:
        if node["hardSize"]:
            conflicts.append({"code": "SPARSE_HARD_SIZE", "node": node["id"], "inputSize": node["hardSize"],
                              "textAreaFraction": node["textAreaFraction"],
                              "reason": "The supplied dimensions reserve this area independently of text demand.",
                              "options": ["Retain the required dimensions.", "Compare an explicitly unlocked variant."]})
    status = "NOT_ASSESSED" if minimum is None else "MEASURED"
    if minimum is not None and floor is not None:
        status = "BELOW_TARGET" if below else "MEETS_TARGET"
    return {"page": page, "targetSource": target_source, "readabilityStatus": status,
            "target": {"widthMm": width_mm, "heightMm": height_mm,
            "minimumPt": floor}, "textRuns": runs, "minimumEffectivePt": minimum, "belowTargetCount": len(below),
            "space": space, "majorDraftChanges": major_drafts(placement, runs, floor), "conflicts": conflicts}


def selection_metrics(report, route):
    page, space = report["page"], report["space"]
    floor, minimum = report["target"]["minimumPt"], report["minimumEffectivePt"]
    target_w, target_h = report["target"]["widthMm"], report["target"]["heightMm"]
    ratio = page["aspectRatio"]
    # With both bounds, reward using the available rectangle. With a single
    # bound, penalize only extreme strips; portrait sheets are legitimate.
    if target_w and target_h:
        aspect = abs(math.log(ratio / (target_w/target_h)))
    else:
        aspect = max(0., math.log(.60/ratio), math.log(ratio/2.0))
    return (route[1], max(0., floor-minimum) if floor is not None and minimum is not None else 0.,
            report["belowTargetCount"], aspect, len(space["sparseNodes"]),
            sum(g["sparse"] for g in space["groups"]), route[2], route[3],
            1-space["leafAreaFraction"], route[4], route[5])
