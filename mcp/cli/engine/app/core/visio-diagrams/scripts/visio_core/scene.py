"""Resolve routes and text frames, then inspect the scene used by both exporters."""
from itertools import combinations
from collections import Counter
from copy import deepcopy
import math
from time import monotonic

from . import local_layout, plan_routes
from .containers import hierarchy, obstacles, related
from .contracts import reject
from .edge_labels import fit_fixed_label, measure_labels, ownership, ownership_ambiguous, place_labels
from .errors import GenerationError
from .execution import SearchStop, observe, poll
from .geometry import (ARROW_LENGTH, EPS, MIN_VISIBLE_CLEARANCE, MM_PER_INCH, NORMALS, STROKE_WIDTH,
                       TARGET_PADDING, crosses_box, effective_route, in_page, intersects, overlaps_box_side,
                       parallel_clearance)
from .routing import _legal_shifts, detour_review, route_auto, route_statistics, shared_glued_endpoint
from .text_layout import fit_node_text, fit_text, source_text, text_frame


def route_legacy(work):
    poll()
    if work.get("localLayout"):
        return local_layout.solve(work, position_labels=False), "legacy-local"
    if any(edge.get("routeGroup") for edge in work["edges"]):
        return plan_routes.plan(work), "legacy-groups"
    return work, "legacy-ports"


def check_router_capacity(work, *, paginatable=False):
    nodes, edges = len(work["nodes"]), len(work["edges"])
    max_nodes, max_edges = (200, 400) if paginatable else (40, 80)
    if nodes > max_nodes or edges > max_edges:
        reject("ROUTER_CAPACITY", f"The bounded automatic router supports up to {max_nodes} nodes and {max_edges} edges",
               "$.nodes" if nodes > max_nodes else "$.edges", nodeCount=nodes, edgeCount=edges,
               maxNodes=max_nodes, maxEdges=max_edges)


def route_scene(work, font, *, compatible, measured=None, page_policy=None):
    if compatible:
        work, name = route_legacy(work)
        nodes = {node["id"]: node for node in work["nodes"]}
        for edge in work["edges"]:
            poll()
            for end, default in (("from", "bottom"), ("to", "top")):
                edge.setdefault(end + "Port", default)
            if not edge.get("routePoints"):
                edge["routePoints"] = [
                    plan_routes.point(nodes[edge[end]], edge[end + "Port"], edge.get(end + "Fraction", .5))
                    for end in ("from", "to")
                ]
                edge["_legacySegment"] = True
        prepare_text(work, font, compatible=True, page_policy=page_policy)
        work["_labelOwnership"] = place_labels(work, font, text_obstacles(work), measure_labels(work["edges"], font),
                                               compatible=True, observe=observe)
        return work, name

    blockers, route_blockers = prepare_route(work, font, page_policy)
    measured = measure_labels(work["edges"], font) if measured is None else measured
    return route_trial(work, blockers, route_blockers, measured, 0, page_policy=page_policy)


def prepare_route(work, font, page_policy):
    prepare_text(work, font, compatible=False, page_policy=page_policy)
    blockers = text_obstacles(work)
    nodes = {node["id"]: node for node in work["nodes"]}
    fixed = []
    for edge in work["edges"]:
        poll()
        if edge.get("label") and edge.get("text"):
            fit_fixed_label(font, edge)
        if edge.get("fixedRoute"):
            resolved = dict(edge, routePoints=edge["fixedRoute"])
            route_checks(resolved, nodes, blockers, work["page"])
            fixed.append(resolved)
    check_track_contacts(fixed)
    return blockers, blockers + [dict(edge["label"], id=None) for edge in work["edges"] if edge.get("label")]


def route_trial(work, blockers, route_blockers, measured, order, *, page_policy=None,
                first_edges=(), execution=None, order_key=None, repair_axis=None, on_routed=None,
                budget_checkpoint=None):
    kwargs = dict(first_edges=first_edges, page_policy=page_policy, order_key=order_key, repair_axis=repair_axis)
    if execution:
        kwargs.update(checkpoint=budget_checkpoint or execution.check, observe=execution.count)
    candidate = route_auto(work, route_blockers, measured, order, **kwargs)
    if on_routed:
        on_routed(candidate)
    if execution:
        execution.set_stage("labels")
    candidate["_labelOwnership"] = place_labels(
        candidate, None, blockers, measured, compatible=False, authored_edges=work["edges"],
        checkpoint=(budget_checkpoint or execution.check) if execution else None, observe=execution.count if execution else None)
    return candidate, "orthogonal-grid"

def label_excess(edge, measured):
    variants = measured.get(edge["id"])
    if not variants:
        return 0
    readable = 1 + min(item["text"].count("\n") for item in variants)
    return max(0, edge["text"].count("\n") - readable)


def improve_label_space(scene, original, font, execution=None):
    """Use bounded extra horizontal space for an unlocked natural scene.

    The fixed route topology and font sizes survive an axis transform. Every
    label is placed again against all transformed objects and tracks. A trial
    is adopted only when it removes all ownership ambiguities and passes the
    complete scene/spacing checks; otherwise the incoming geometry survives.
    """
    ambiguous = [key for key,value in scene.get("_labelOwnership", {}).items() if ownership_ambiguous(value)]
    if not ambiguous or scene.get("swimlanes"):
        return False
    page = original.get("page", {})
    locked = (any(key in page for key in ("width", "height", "paper", "paperSize", "paperOrientation", "splitCount"))
              or any(n.get("fixed") or n.get("position") or n.get("size") for n in original["nodes"])
              or any(any(e.get(key) for key in ("route", "fixedRoute", "label", "fromPort", "toPort"))
                     for e in original["edges"]))
    if locked:
        return False
    clock = execution.clock if execution else monotonic
    started = clock()
    available = min(8., execution.deadline-started-35.) if execution else 8.
    if available <= 0:
        return False
    deadline = started + available
    attempts = []
    authored = {edge["id"]:edge for edge in original["edges"]}

    def checkpoint():
        if execution:
            execution.check()
        if clock() >= deadline:
            raise SearchStop("LABEL_SPACE_REPAIR_LIMIT")

    def transform(frame, factor):
        if "x" in frame:
            frame["x"] *= factor
        if "w" in frame:
            frame["w"] *= factor
        for name in ("_textFrame", "_detailFrame", "_title"):
            if frame.get(name):
                transform(frame[name], factor)

    measured = measure_labels(original["edges"], font)
    for factor in (1.5, 2., 3.):
        try:
            checkpoint()
            trial = deepcopy(scene)
            for frame in trial["nodes"] + trial.get("groups", []):
                transform(frame, factor)
            transform(trial["page"], factor)
            trial["page"]["width"] *= factor
            for edge in trial["edges"]:
                edge["routePoints"] = [[x*factor,y] for x,y in edge["routePoints"]]
                edge["text"] = source_text(authored[edge["id"]].get("text", ""))
                edge.pop("sourceText", None)
                edge.pop("label", None)
                edge.pop("_inlineLabel", None)
            trial["_labelOwnership"] = place_labels(trial, font, text_obstacles(trial), measured,
                compatible=False, authored_edges=original["edges"], checkpoint=checkpoint)
            remaining = [key for key,value in trial["_labelOwnership"].items() if ownership_ambiguous(value)]
            attempt = {"horizontalFactor": factor, "ambiguousLabels": remaining}
            attempts.append(attempt)
            if remaining:
                continue
            temporary_fit = "page_fit" not in trial
            if temporary_fit:
                trial["page_fit"] = {"output_scale_ratio":1.}
            checks = scene_checks(trial, original, compatible=False)
            spacing = visual_spacing(trial, authored)
            checkpoint()
            attempt.update(sceneStatus=checks["status"], spacingStatus=spacing["status"])
            if spacing["status"] != "PASS":
                continue
            nodes = {node["id"]:node for node in trial["nodes"]}
            tracks = [(e["id"],a,b) for e in trial["edges"] for a,b in zip(e["routePoints"],e["routePoints"][1:])]
            trial["_routingValidation"].update(route_statistics(trial["edges"],nodes,tracks,checkpoint=checkpoint),
                                                routeQuality=detour_review(trial["edges"],authored))
            trial["_routingValidation"]["labelSpaceRepair"] = {
                "reason":"No clear label position in the existing occupied channels",
                "beforeAmbiguous":ambiguous,"afterAmbiguous":[],"axis":"x",
                "horizontalFactor":factor,"attempts":attempts,"seconds":clock()-started,
                "fontSizesChanged":False,"routeVertexCountsChanged":False,
                "sceneStatus":"PASS","spacingStatus":"PASS"}
            if temporary_fit:
                trial.pop("page_fit")
            scene.clear()
            scene.update(trial)
            return True
        except GenerationError as error:
            attempts.append({"horizontalFactor":factor,"failure":error.diagnostic})
        except SearchStop as stop:
            if stop.reason != "LABEL_SPACE_REPAIR_LIMIT":
                raise
            break
    scene["_routingValidation"]["labelSpaceRepair"] = {
        "reason":"No verified axis expansion adopted", "beforeAmbiguous":ambiguous,
        "attempts":attempts,"seconds":clock()-started,"adopted":False}
    return False


def _dash_shift_candidates(scene, affected, faults, authored):
    # Six pen widths are half one native pattern-2 cycle. An internal shift
    # changes either the crossing position or the length accumulated to it.
    steps = {STROKE_WIDTH*k for k in range(1, 7)}
    for issue in faults:
        if issue["reason"] == "UNDER_STRAND_DASH_GAP_AT_CROSSING":
            phase = issue["phaseIn"]
            nearest = min(abs(phase-7*STROKE_WIDTH), abs(12*STROKE_WIDTH-phase)) + STROKE_WIDTH/8
            steps.update((nearest, nearest/2))
    for delta in (sign*step for step in sorted(steps) for sign in (1,-1)):
        for slot, edge in enumerate(scene["edges"]):
            if (edge["id"] not in affected or edge.get("fixedRoute") or authored[edge["id"]].get("route")
                    or edge.get("label") or edge.get("_inlineLabel")):
                continue
            points = edge["routePoints"]
            for segment in range(1, len(points)-2):
                axis = int(points[segment][0] != points[segment+1][0])
                position = points[segment][axis] + delta
                runs = [list(point) for point in points]
                runs[segment][axis] = runs[segment+1][axis] = position
                edges = scene["edges"][:]
                edges[slot] = dict(edge, routePoints=runs)
                yield dict(scene, edges=edges), edge["id"], segment, axis, position, delta


def improve_dashed_crossings(scene, original):
    """Shift at most two automatic internal tracks on the final canvas to expose dashed crossings."""
    from .line_jumps import dash_visibility_problems, intersections
    from .page_fit import content_bounds

    edges = scene["edges"]
    dashed = {e["id"] for e in edges if e.get("dashed")}
    if len(dashed) < 2:
        return
    faults = dash_visibility_problems(scene)
    if not any(dashed.issuperset(issue["edges"]) for issue in faults):
        return
    authored = {edge["id"]:edge for edge in original["edges"]}
    nodes = {node["id"]:node for node in scene["nodes"]}
    blockers = text_obstacles(scene) + [dict(e["label"], id=None) for e in edges if e.get("label")]
    minimum = scene.get("routing", {}).get("minSpacing", .12)
    bounds = content_bounds(scene)

    def crossing_runs(trial):
        return Counter((h[0]["id"],h[1],v[0]["id"],v[1]) for h,v,_ in intersections(trial["edges"]))

    def failure_pairs(issues):
        return Counter((tuple(issue["edges"]),issue["reason"]) for issue in issues)

    initial_crossings = crossing_runs(scene)
    trial, repairs, attempts = scene, [], 0
    for _ in range(2):
        affected = {key for issue in faults if dashed.issuperset(issue["edges"]) for key in issue["edges"]}
        candidates = _dash_shift_candidates(trial, affected, faults, authored)
        for proposed, edge_id, segment, axis, position, delta in candidates:
            poll()
            attempts += 1
            if attempts > 256:
                return
            if (crossing_runs(proposed) != initial_crossings or
                    any(abs(x-y)>EPS for x,y in zip(bounds,content_bounds(proposed)))):
                continue
            gaps = dash_visibility_problems(proposed)
            if len(gaps) >= len(faults) or failure_pairs(gaps)-failure_pairs(faults):
                continue
            if not _legal_shifts(trial, blockers, nodes, {(edge_id,segment):position}, axis, minimum, poll):
                continue
            if visual_spacing(proposed, authored)["status"] != "PASS":
                continue
            items = proposed["edges"]
            tracks = [(e["id"],a,b) for e in items for a,b in zip(e["routePoints"],e["routePoints"][1:])]
            labels = {}
            for edge in items:
                if edge.get("label") or edge.get("_inlineLabel"):
                    old = scene["_labelOwnership"][edge["id"]]
                    labels[edge["id"]] = dict(ownership(edge,tracks,None), supportSegment=old.get("supportSegment"))
            if any(ownership_ambiguous(value) and not ownership_ambiguous(scene["_labelOwnership"][key])
                   for key,value in labels.items()):
                continue
            repairs.append({"edge":edge_id, "segment":segment, "axis":"xy"[axis], "displacementIn":delta})
            if not gaps:
                scene.update(edges=items, _labelOwnership=labels)
                scene["_routingValidation"].update(route_statistics(items,nodes,tracks,checkpoint=poll),
                                                   routeQuality=detour_review(items,authored),
                                                   dashTrackAdjustments=repairs)
                return
            trial, faults = proposed, gaps
            break
        else:
            return


def route_quality(scene, measured, labels):
    receipt = scene["_routingValidation"]
    return (receipt["crossings"],
            sum(ownership_ambiguous(item) for edge_id, item in labels.items() if edge_id in measured),
            sum(label_excess(edge, measured) for edge in scene["edges"]),
            len(receipt["detourEdges"]), receipt["totalBends"], receipt["routeLengthIn"])


def text_obstacles(scene):
    boxes = obstacles(scene)
    boxes.extend(dict(group["_textFrame"], id="group title " + group["id"])
                 for group in scene.get("groups", ()))
    if "_title" in scene["page"]:
        boxes.append(dict(scene["page"]["_title"], id="diagram_title"))
    return boxes


def prepare_text(scene, font, *, compatible, page_policy=None):
    page = scene["page"]
    scene["fontFamily"] = font.family
    scene["fontAliases"] = font.aliases
    if page.get("title"):
        title = {"text": page["title"], "fontSize": page.get("titleFontSize", 16), "bold": True}
        frame = {"x": .3, "y": .1, "w": page["width"] - .6, "h": page.get("_titleHeight", .45)}
        fit_text(font, title, frame, "$.page.title")
        if page_policy and page_policy.is_a4 and page_policy.pinned:
            # Nodes stay fixed. The title has no authored position; reserve its
            # measured text frame inside the margin before routing connectors.
            from .text_layout import TEXT_MARGIN
            width = min(frame["w"], max(font.measure(line, title["fontSize"], True)[0]
                                        for line in title["text"].split("\n")) + 2*TEXT_MARGIN + .01)
            safe = page_policy.margin
            proposed = dict(frame, x=max(safe, frame["x"] + (frame["w"]-width)/2),
                            y=max(safe, frame["y"]), w=width)
            if in_page(proposed, page) and all(not intersects(proposed, n) for n in scene["nodes"]):
                frame = proposed
        page["title"] = title["text"]
        if "sourceText" in title:
            page["sourceTitle"] = title["sourceText"]
        page["_title"] = {**frame, **title}
    for node in scene["nodes"]:
        poll()
        frame = text_frame(node, compat=compatible)
        fit_node_text(font, node, frame)
        if node.get("text"):
            node["_textFrame"] = frame

def scene_checks(scene, original, *, compatible):
    nodes, _, _, ancestors = hierarchy(scene)
    original_nodes = {node["id"]: node for node in original["nodes"]}
    original_edges = {edge["id"]: edge for edge in original["edges"]}
    if set(nodes) != set(original_nodes) or set(original_edges) != {e["id"] for e in scene["edges"]}:
        reject("SCENE_CONTENT_CHANGED", "The scene must preserve every node and edge", "$")
    page = scene["page"]
    authored_groups = original.get("layout", {}).get("groups", []) if not compatible else []
    groups = scene.get("groups", [])
    if authored_groups or groups:
        wanted = {g["id"]: g for g in authored_groups}
        if len(wanted) != len(groups) or set(wanted) != {g["id"] for g in groups}:
            reject("SCENE_CONTENT_CHANGED", "Visual group IDs changed", "$.layout.groups")
        for group in groups:
            path = f"group {group['id']}"
            authored = wanted[group["id"]]
            if (group["members"] != authored["members"] or group["title"] != authored["title"]
                    or group["fontSize"] != authored.get("fontSize", 11)
                    or group["text"].replace("\n", "") != source_text(authored["title"]).replace("\n", "")):
                reject("SCENE_CONTENT_CHANGED", "Visual group membership or title changed", path)
            if not in_page(group, page):
                reject("GROUP_OUTSIDE_PAGE", "Visual group exceeds the page", path)
            for member in [group["_textFrame"], *(nodes[key] for key in group["members"])]:
                for pos, span in (("x", "w"), ("y", "h")):
                    if (member[pos] < group[pos] - EPS
                            or member[pos] + member[span] > group[pos] + group[span] + EPS):
                        reject("GROUP_BOUNDS", "Title or member exceeds its visual group", path,
                               member=member.get("id", "title"))
    if (page.get("sourceTitle", page.get("title", "")) != source_text(original["page"].get("title", ""))
            or page.get("titleFontSize", 16) != original["page"].get("titleFontSize", 16)):
        reject("SCENE_CONTENT_CHANGED", "Page title content or font size changed", "$.page.title")
    for node in nodes.values():
        authored = original_nodes[node["id"]]
        check_content(authored, node, "node", 11, ("kind", "parent", "bold", "dashed", "master"))
        if authored.get("detail"):
            expected = source_text(authored["detail"])
            if (node.get("sourceDetail", node.get("detail")) != expected
                    or expected.replace("\n", "") != node["detail"].replace("\n", "")
                    or authored.get("detailFontSize", 10) != node.get("detailFontSize", 10)):
                reject("SCENE_CONTENT_CHANGED", "Node detail or its font size changed", f"node {node['id']}.detail")
        if authored.get("size") and (node["w"], node["h"]) != (authored["size"]["width"], authored["size"]["height"]):
            reject("SIZE_CONSTRAINT_CHANGED", "Fixed node size was changed", f"node {node['id']}.size")
        fixed = authored.get("position") or (authored if authored.get("fixed") else None)
        if fixed and (node["x"], node["y"]) != (fixed["x"], fixed["y"]):
            reject("POSITION_CONSTRAINT_CHANGED", "Fixed node position was changed", f"node {node['id']}.position")
        if not in_page(node, page):
            reject("NODE_OUTSIDE_PAGE", f"Node {node['id']!r} exceeds the page", f"node {node['id']}")
    for a, b in combinations(nodes.values(), 2):
        if not related(a, b, ancestors) and intersects(a, b):
            reject("NODE_OVERLAP", f"Unrelated nodes {a['id']!r} and {b['id']!r} overlap", f"node {a['id']}", other=b["id"])
    if page.get("_title"):
        for node in nodes.values():
            if intersects(page["_title"], node):
                reject("TITLE_COLLISION", f"Page title overlaps node {node['id']!r}", "$.page.title")
    blockers = text_obstacles(scene)
    for edge in scene["edges"]:
        poll()
        authored = original_edges[edge["id"]]
        check_content(authored, edge, "edge", 10, ("from", "to", "dashed", "bold", "role", "lineColor"))
        if authored.get("label") and authored["label"] != edge.get("label"):
            reject("LABEL_CONSTRAINT_CHANGED", "Fixed label rectangle was changed", f"edge {edge['id']}.label")
        if not compatible and authored.get("route") and authored["route"] != edge["routePoints"]:
            reject("ROUTE_CONSTRAINT_CHANGED", "Fixed route vertices were changed", f"edge {edge['id']}.route")
        for end in ("from", "to"):
            port = end + "Port"
            if authored.get(port) and authored[port] != edge[port]:
                # Fold changes the approach of its one bridge; caller opted into that re-layout.
                if not (compatible and original.get("localLayout", {}).get("fold")):
                    reject("PORT_CONSTRAINT_CHANGED", "Authored port side changed", f"edge {edge['id']}.{port}")
        route_checks(edge, nodes, blockers, page, check_border=not compatible and not authored.get("route"))
    if not compatible:
        if "hierarchy" in scene and "tree_routing" in scene:
            from ._flow_layout import tree_routes
            tree_routes.verify(scene)
        else:
            check_track_contacts(scene["edges"])
    receipt = {"status": "PASS", "nodes": len(nodes), "edges": len(scene["edges"]),
               "labels": sum(bool(edge.get("text")) for edge in scene["edges"]),
               "routeVertices": sum(len(edge["routePoints"]) for edge in scene["edges"]),
               "labelOwnership": scene["_labelOwnership"],
               "textFit": "WINDOWS_FONT_METRICS", "scope": "Scene geometry and content"}
    if not compatible and "page_fit" in scene:
        receipt["visualSpacing"] = visual_spacing(scene, original_edges)
        receipt["routeQuality"] = detour_review(scene["edges"], original_edges)
    return receipt


def visual_spacing(scene, original_edges):
    """Record rendered spacing at final output scale without changing legality."""
    scale = scene["page_fit"]["output_scale_ratio"]
    source_minimum = STROKE_WIDTH * scale + MIN_VISIBLE_CLEARANCE
    target_minimum = ARROW_LENGTH * scale + TARGET_PADDING
    outlines = [node for node in scene["nodes"] if node.get("kind") not in ("text", "container")]
    issues = []
    for edge in scene["edges"]:
        poll()
        authored = original_edges[edge["id"]]
        fixed = authored.get("route")
        points = effective_route(edge["routePoints"])
        runs = list(zip(points, points[1:]))
        # An unbroken direct connector has one run, assessed as an arrow approach.
        for index, (a, b) in enumerate(runs):
            poll()
            entry = {"edgeId": edge["id"], "segmentIndex": index, "segmentIn": [a, b],
                     "automaticRoute": not bool(fixed),
                     "result": "CONSTRAINED" if fixed else "NOT_IMPROVED",
                     "reason": "EXPLICIT_ROUTE_LOCK" if fixed else "AUTOMATIC_ROUTE_BELOW_TARGET"}
            if fixed:
                entry["lockedGeometry"] = {"edgeId": edge["id"], "field": "route",
                                           "allowedRouteIn": fixed, "fromPort": authored.get("fromPort"),
                                           "toPort": authored.get("toPort")}

            def measure(kind, node_id, actual, required):
                if required - actual > EPS:
                    issues.append(dict(entry, nodeId=node_id, type=kind, unit="mm",
                                       measured=actual * MM_PER_INCH, required=required * MM_PER_INCH))

            if index == 0 and len(runs) > 1:
                measure("SHORT_DEPARTURE", edge["from"], math.dist(a, b) * scale, source_minimum)
            if index == len(runs) - 1:
                measure("SHORT_ARROW_APPROACH", edge["to"], math.dist(a, b) * scale, target_minimum)
            for node in outlines:
                # The outward leg can touch its own glue point; all other runs
                # still take that node's visible outline into account.
                node_id = node["id"]
                if (index == 0 and node_id == edge["from"]) or (index == len(runs) - 1 and node_id == edge["to"]):
                    continue
                gap = parallel_clearance(a, b, node)
                if gap is not None:
                    measure("NEAR_PARALLEL_OUTLINE", node_id, max(0., gap - STROKE_WIDTH) * scale,
                            MIN_VISIBLE_CLEARANCE)
    return {"status": "WARN" if issues else "PASS", "outputScaleRatio": scale, "distanceUnit": "mm",
            "coordinateUnit": "drawing inches", "parallelRequiredMm": MIN_VISIBLE_CLEARANCE * MM_PER_INCH,
            "departureRequiredMm": source_minimum * MM_PER_INCH,
            "arrowApproachRequiredMm": target_minimum * MM_PER_INCH,
            "arrowBasis": "Conservative 0.16 in basic-flow arrow envelope at drawing scale",
            "issues": issues}


def check_track_contacts(edges):
    for a, b in combinations(edges, 2):
        for p,q in zip(a["routePoints"], a["routePoints"][1:]):
            for r,s in zip(b["routePoints"], b["routePoints"][1:]):
                if plan_routes.overlap(p,q,r,s):
                    reject("COLLINEAR_OVERLAP", "Distinct connectors occupy a common track",
                           f"edge {a['id']}.route", other=b["id"], segments=[(p,q),(r,s)])
        for first, second in ((a, b), (b, a)):
            points = first["routePoints"]
            track = second["routePoints"]
            for point in points:
                if (any(plan_routes.on_track(point, start, end) for start, end in zip(track, track[1:]))
                        and not shared_glued_endpoint(first, second, point)):
                    reject("ROUTE_VERTEX_CONTACT", "A connector vertex touches another connector",
                           f"edge {first['id']}.route", other=second["id"], point=point)


def check_content(original, resolved, kind, font_size, fields):
    text = source_text(original.get("text", ""))
    wrapped = resolved.get("text", "")
    if (resolved.get("sourceText", wrapped) != text or text.replace("\n", "") != wrapped.replace("\n", "")
            or original.get("fontSize", font_size) != resolved.get("fontSize", font_size)
            or any(original.get(key) != resolved.get(key) for key in fields)):
        reject("SCENE_CONTENT_CHANGED", f"{kind.title()} content or a style constraint changed", f"{kind} {resolved['id']}")


def route_checks(edge, nodes, blockers, page, *, check_border=False):
    route = edge["routePoints"]
    name = f"edge {edge['id']}"
    pairs = list(zip(route, route[1:]))
    for end, first, second in (("from", 0, 1), ("to", -1, -2)):
        node, side = nodes[edge[end]], edge[end + "Port"]
        fraction = edge.get(end + "Fraction", .5)
        if node["kind"] in ("ellipse", "diamond", "terminator") and abs(.5 - fraction) > EPS:
            reject("INVALID_AXIAL_PORT", f"Shape {node['kind']!r} requires an axis endpoint", f"{name}.{end}Port")
        expect = plan_routes.point(node, side, fraction)
        if math.dist(route[first], expect) > EPS:
            reject("ROUTE_PORT_MISMATCH", "Route does not meet the selected connection point", f"{name}.{end}Port",
                   expected=expect, actual=route[first])
        normal = NORMALS[side]
        outward = sum((route[second][i] - route[first][i]) * normal[i] for i in range(2))
        if outward <= EPS and not edge.get("_legacySegment"):
            reject("ROUTE_PORT_DIRECTION", "Route must leave the selected port outward", f"{name}.{end}Port")
    for index, (a, b) in enumerate(pairs):
        if math.dist(a, b) <= EPS or any(not (-EPS <= p[0] <= page["width"] + EPS
                                               and -EPS <= p[1] <= page["height"] + EPS) for p in (a, b)):
            reject("INVALID_RESOLVED_ROUTE", "Route has a zero segment or lies outside the page", f"{name}.route[{index}]")
        if not edge.get("_legacySegment") and abs(a[0]-b[0]) > EPS and abs(a[1]-b[1]) > EPS:
            reject("ROUTE_NOT_ORTHOGONAL", "Resolved routes must be orthogonal", f"{name}.route[{index}]")
        for obstacle in blockers:
            if check_border and overlaps_box_side(a, b, obstacle):
                reject("ROUTE_BORDER_OVERLAP", "An automatic route runs along a shape boundary",
                       f"{name}.route[{index}]", obstacle=obstacle["id"])
            if edge.get("_legacySegment") and obstacle["id"] in (edge["from"], edge["to"]):
                continue
            if crosses_box(a, b, obstacle):
                reject("ROUTE_NODE_CROSSING", f"Route crosses {obstacle['id']!r}", f"{name}.route[{index}]",
                       obstacle=obstacle["id"])


