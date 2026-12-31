"""P5 adapter over the unchanged orthogonal router and label placer.

Input coordinates are already top-left page inches. This module performs no
layout, page fitting, Block-boundary calculation or coordinate conversion.
"""
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
import json
import math

from ..edge_labels import fit_fixed_label, measure_labels, place_labels
from ..contracts import check_route
from ..containers import obstacles as container_obstacles
from ..errors import GenerationError
from ..execution import SearchStop
from ..line_jumps import bridge_rows, intersections
from ..routing import route_auto
from ..scene import check_track_contacts, route_checks
from ..text_layout import WindowsFont
from .._layout_model.budget import BudgetExceeded


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class RoutingDiagnostic:
    code: str
    object_id: str
    message: str
    stage: str
    status: str = "FAIL"
    details_json: str = "{}"

    @property
    def details(self):
        return json.loads(self.details_json)


@dataclass(frozen=True)
class RoutingResult:
    scene_json: str
    routing_status: str
    label_status: str
    diagnostics: tuple[RoutingDiagnostic, ...]
    evidence_json: str

    @property
    def scene(self):
        return json.loads(self.scene_json)

    @property
    def evidence(self):
        return json.loads(self.evidence_json)


def _finite(value, *, positive=False):
    return type(value) in (int, float) and math.isfinite(value) and (not positive or value > 0)


def _rect(item):
    return {key: item[key] for key in ("x", "y", "w", "h")}


def _valid_rect(item):
    return isinstance(item, dict) and all(_finite(item.get(k), positive=k in ("w", "h"))
                                          for k in ("x", "y", "w", "h"))


def routing_obstacles(scene):
    """Existing container header strips plus exact text frames, not solid Blocks.

    The unchanged gates reserve the full-width header even for an empty border
    shape. Reuse that exact rule, then add P5's independent title text frames.
    All remaining Block area and its border stay permeable to connections.
    """
    blockers = []
    for node in scene["nodes"]:
        if node.get("kind") == "container":
            blockers.extend(container_obstacles({"nodes":[node]}))
            frame = node.get("_textFrame")
            if node.get("text") and frame:
                blockers.append(dict(frame, id="block-title:" + node["id"], kind="text"))
        elif node.get("kind") == "text":
            frame = node.get("_textFrame") or node
            blockers.append(dict(_rect(frame), id=node["id"], kind="text"))
        else:
            blockers.append(dict(node))
    for group in scene.get("groups", ()):
        if group.get("_textFrame"):
            blockers.append(dict(group["_textFrame"], id="group-title:" + group["id"], kind="text"))
    if scene["page"].get("_title"):
        blockers.append(dict(scene["page"]["_title"], id="diagram_title", kind="text"))
    return blockers


def _label_obstacles(scene, blockers):
    """Apply the old visual-outline label clearance to explicit P5 Blocks."""
    result = list(blockers)
    for node in scene["nodes"]:
        if node.get("kind") != "container":
            continue
        x, y, w, h = (node[k] for k in ("x", "y", "w", "h"))
        clearance = .03  # Same existing rule as edge_labels.place_labels.
        for border in (y, y + h):
            result.append(dict(id="block-border:" + node["id"], x=x-clearance,
                               y=border-clearance, w=w+2*clearance, h=2*clearance))
        for border in (x, x + w):
            result.append(dict(id="block-border:" + node["id"], x=border-clearance,
                               y=y-clearance, w=2*clearance, h=h+2*clearance))
    return result


def route_render_scene(scene, *, font_family, attempt=0, checkpoint=None, observe=None,
                       first_edges=(), forbidden=(), organize=None):
    """Route an isolated Render Scene and preserve completed stages on failure.

    No-edge inputs are valid. The legacy router capacity stays 40 total render
    nodes / 80 edges, including containers and text decorations in that node
    count. Business-node count is evidence only. No pagination capacity is borrowed.
    Caller-provided fixedRoute/label coordinates must already use this page.
    """
    original_json = _json(scene)
    work = deepcopy(scene)
    diagnostics = []
    routing_status = label_status = "NOT_RUN"
    evidence = {"coordinate_system": "top_left_y_down", "unit": "in",
                "routing_algorithm": "existing visio_core.routing.route_auto",
                "label_algorithm": "existing visio_core.edge_labels.place_labels",
                "source_geometry_mutated": False, "attempt": attempt,
                "completed_stages": [], "connection_sources": [], "label_sources": []}

    def issue(code, object_id, message, stage, *, details=None, status="FAIL"):
        diagnostics.append(RoutingDiagnostic(code, str(object_id), message, stage, status, _json(details or {})))

    def finish():
        evidence["source_geometry_mutated"] = _json(scene) != original_json
        return RoutingResult(_json(work), routing_status, label_status, tuple(diagnostics), _json(evidence))

    def failure(error, stage):
        if isinstance(error, GenerationError):
            raw = error.diagnostic
            detail = raw.get("details", {})
            path = raw.get("path", "")
            path_edge = next((e["id"] for e in work.get("edges", ()) if isinstance(e, dict)
                              and isinstance(e.get("id"), str) and path.startswith("edge " + e["id"] + ".")), None)
            object_id = detail.get("edgeId") or detail.get("nodeId") or path_edge or path or "scene"
            issue(raw["code"], object_id, raw["message"], stage, details=raw)
        else:
            issue(getattr(error, "code", "EXECUTION_BUDGET_EXHAUSTED"), "scene",
                  getattr(error, "reason", str(error)), stage, status="UNKNOWN")

    page, nodes, edges = work.get("page"), work.get("nodes"), work.get("edges")
    if not isinstance(page, dict) or not all(_finite(page.get(k), positive=True) for k in ("width", "height")):
        issue("INVALID_RENDER_PAGE", "page", "Supply the final positive page width/height in inches", "routing")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        issue("INVALID_RENDER_COLLECTION", "scene", "Render nodes and edges must be explicit lists", "routing")
    if diagnostics:
        routing_status = "FAILED"
        return finish()
    if attempt not in (0, 1, 2) or type(attempt) is not int:
        issue("INVALID_ROUTING_ATTEMPT", "scene", "Use one existing router ordering: 0, 1 or 2", "routing")
    node_table = {}
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"] or node["id"] in node_table:
            issue("INVALID_RENDER_NODE_ID", str(node.get("id") if isinstance(node, dict) else None),
                  "Render node IDs must be nonempty and unique", "routing")
            continue
        node_table[node["id"]] = node
        if not _valid_rect(node):
            issue("INVALID_RENDER_RECTANGLE", node["id"], "Node needs a finite positioned rectangle", "routing")
        if node.get("_textFrame") is not None and not _valid_rect(node["_textFrame"]):
            issue("INVALID_RENDER_TEXT_FRAME", node["id"], "Prepared title/text frame must be a finite rectangle", "routing")
        if node.get("kind")=="container" and not _finite(node.get("headerHeight"), positive=True):
            issue("INVALID_CONTAINER_HEADER", node["id"], "Existing container routing/gates require a positive headerHeight", "routing")
    business = [n for n in nodes if isinstance(n, dict) and n.get("kind") not in ("container", "text")]
    evidence["capacity"] = {"business_nodes": len(business), "render_nodes": len(nodes), "edges": len(edges),
                            "max_render_nodes": 40, "max_edges": 80, "pagination_used": False}
    if len(nodes) > 40 or len(edges) > 80:
        issue("ROUTER_CAPACITY", "scene", "Existing automatic routing capacity is 40 total render nodes and 80 edges",
              "routing", details=evidence["capacity"])
    edge_ids = set()
    label_preflight_failed = False
    for index, edge in enumerate(edges):
        if not isinstance(edge, dict) or not isinstance(edge.get("id"), str) or not edge["id"] or edge["id"] in edge_ids:
            issue("INVALID_CONNECTION_ID", str(index), "Every connection needs a unique stable source ID", "routing")
            continue
        key = edge["id"]
        edge_ids.add(key)
        evidence["connection_sources"].append({"id": key, "from": edge.get("from"), "to": edge.get("to"),
                                                "input_index": index, "fixed_route": bool(edge.get("fixedRoute"))})
        for end in ("from", "to"):
            endpoint = node_table.get(edge.get(end))
            if endpoint is None:
                issue("UNMAPPED_CONNECTION_ENDPOINT", key, f"{end} endpoint {edge.get(end)!r} has no Render Scene element",
                      "routing", details={"end": end, "node_id": edge.get(end)})
            elif endpoint.get("kind") in ("container", "text"):
                issue("INVALID_ENDPOINT_SHAPE", key, f"{end} must connect to an actual business element boundary", "routing")
            if edge.get(end + "Port") not in (None, "top", "bottom", "left", "right"):
                issue("INVALID_PORT", key, f"Unsupported {end}Port", "routing")
            if end + "Fraction" in edge:
                fraction = edge[end + "Fraction"]
                if not _finite(fraction) or not 0 <= fraction <= 1:
                    issue("INVALID_PORT_FRACTION", key, f"{end}Fraction must be in [0,1]", "routing")
                elif not edge.get("fixedRoute"):
                    issue("UNSUPPORTED_FIXED_PORT_FRACTION", key,
                          "The existing free router locks the side, not an authored fractional anchor; provide a validated fixedRoute",
                          "routing", details={"end": end, "fraction": fraction})
            if edge.get("fixedRoute") and not edge.get(end + "Port"):
                issue("FIXED_ROUTE_PORT_REQUIRED", key, "A fixed route needs both explicit endpoint sides", "routing")
        if edge.get("route") is not None:
            issue("UNADAPTED_ROUTE_COORDINATES", key, "Public route input must be converted explicitly to internal fixedRoute", "routing")
        if edge.get("fixedRoute") is not None:
            try:
                check_route(edge["fixedRoute"], f"edge {key}.fixedRoute")
            except GenerationError as error:
                failure(error, "routing")
        if edge.get("text"):
            points = edge.get("fontSize", 10)
            if not _finite(points, positive=True) or points < 8:
                issue("LABEL_FONT_BELOW_MINIMUM", key, "Connection labels require at least the existing 8pt minimum", "labels")
                label_preflight_failed = True
            if edge.get("label") is not None and not _valid_rect(edge["label"]):
                issue("INVALID_LABEL_RECTANGLE", key, "Fixed label needs an explicit finite rectangle", "labels")
                label_preflight_failed = True
    if any(d.stage == "routing" for d in diagnostics):
        routing_status = "FAILED"
        return finish()
    if not edges:
        routing_status = label_status = "PASS"
        evidence.update(completed_stages=["routing", "labels"], routing={"plannedEdges": 0}, labels={"count": 0})
        return finish()

    blockers = routing_obstacles(work) + list(forbidden)
    label_blockers = _label_obstacles(work, blockers)
    evidence["routing_obstacles"] = [{"id": b.get("id"), **_rect(b)} for b in blockers]
    evidence["label_outline_obstacles"] = [{"id": b.get("id"), **_rect(b)} for b in label_blockers[len(blockers):]]
    labelled = [e for e in edges if e.get("text")]
    measured = {}
    font = None
    font_context = nullcontext(None)
    font_entered = False
    # Failure to measure labels does not discard valid endpoints/connections.
    try:
        if labelled and not label_preflight_failed:
            font_context = WindowsFont(font_family)
        font = font_context.__enter__()
        font_entered = True
        if font is not None:
            work["fontFamily"], work["fontAliases"] = font.family, list(font.aliases)
            for edge in labelled:
                if edge.get("label"):
                    fit_fixed_label(font, edge)
            measured = measure_labels(edges, font)
            evidence["label_measurements"] = deepcopy(measured)
            evidence["font"] = {"requested": font_family, "resolved": font.family, "aliases": list(font.aliases),
                                "backend": "existing Windows GDI"}
    except (GenerationError, SearchStop, BudgetExceeded) as error:
        failure(error, "labels")
        label_preflight_failed = True
        # A failed __enter__ cleans its own context. If only measurement failed,
        # the successfully entered font remains owned until the final cleanup.
    try:
        fixed = [dict(edge, routePoints=edge["fixedRoute"]) for edge in edges if edge.get("fixedRoute")]
        for edge in fixed:
            route_checks(edge, node_table, blockers, page)
        check_track_contacts(fixed)
        route_blockers = blockers + [dict(edge["label"], id=None) for edge in edges if _valid_rect(edge.get("label"))]
        options = {"first_edges": first_edges} if first_edges else {}
        work = route_auto(work, route_blockers, measured, attempt, checkpoint=checkpoint, observe=observe, **options)
        if organize is not None:
            organize(work, route_blockers)
        for edge in work["edges"]:
            route_checks(edge, node_table, blockers, page)
        check_track_contacts(work["edges"])
        routing_status = "PASS"
        evidence["completed_stages"].append("routing")
        evidence["routing"] = deepcopy(work["_routingValidation"])
        evidence["resolved_connections"] = [{"id": edge["id"], "from": edge["from"], "to": edge["to"],
            "from_port": edge["fromPort"], "to_port": edge["toPort"],
            "from_fraction": edge.get("fromFraction", .5), "to_fraction": edge.get("toFraction", .5),
            "route_points": deepcopy(edge["routePoints"])} for edge in work["edges"]]
    except (GenerationError, SearchStop, BudgetExceeded) as error:
        failure(error, "routing")
        routing_status = "FAILED"
        label_status = "FAILED" if label_preflight_failed else "NOT_RUN"
        evidence["partial_route_available"] = False
        if font_entered:
            font_context.__exit__(None, None, None)
        return finish()

    try:
        if label_preflight_failed:
            label_status = "FAILED"
        else:
            # Keep a completed route snapshot even when assignment throws after
            # measuring or considering an early label candidate.
            before_labels = deepcopy(work)
            try:
                work["_labelOwnership"] = place_labels(work, font, label_blockers, measured, compatible=False,
                    authored_edges=edges, checkpoint=checkpoint, observe=observe)
                label_status = "PASS"
                evidence["completed_stages"].append("labels")
            except (GenerationError, SearchStop, BudgetExceeded) as error:
                work = before_labels
                failure(error, "labels")
                label_status = "FAILED"
        evidence["label_sources"] = [{"connection_id": edge["id"], "source_text": edge.get("sourceText", edge.get("text", "")),
            "rendered_text": edge.get("text", ""), "font_size_pt": edge.get("fontSize", 10),
            "status": "PLACED_AND_CHECKED" if label_status == "PASS" else "UNVERIFIED",
            "frame": deepcopy(edge.get("label")), "ownership": deepcopy(work.get("_labelOwnership", {}).get(edge["id"]))}
            for edge in work["edges"] if edge.get("text")]
        evidence["labels"] = {"count": len(labelled),
                              "frames_present": sum(bool(e.get("label")) for e in work["edges"] if e.get("text")),
                              "validated_count": len(labelled) if label_status == "PASS" else 0,
                              "unresolved_ids": [e["id"] for e in work["edges"] if e.get("text")
                                                 and (label_status != "PASS" or not e.get("label"))]}
        crossing_rows = intersections(work["edges"])
        bridges = bridge_rows(work)
        bridge_evidence = []
        for edge in work["edges"]:
            for index in range(len(edge["routePoints"]) - 1):
                for start, end, bow in bridges.get((id(edge), index), ()):
                    bridge_evidence.append({"connection_id": edge["id"], "segment": index, "start": start, "end": end, "bow": bow})
        evidence["line_jumps"] = {"geometric_crossings": len(crossing_rows), "bridge_candidates": bridge_evidence,
                                  "native_visibility": "NOT_VERIFIED"}
        if len(bridge_evidence) < len(crossing_rows):
            issue("LINE_JUMP_SPACE_UNRESOLVED", "connections", "Existing bridge placement could not express every geometric crossing",
                  "line_jumps", details={"crossings": len(crossing_rows), "bridges": len(bridge_evidence)}, status="UNKNOWN")
    finally:
        if font_entered:
            font_context.__exit__(None, None, None)
    return finish()
