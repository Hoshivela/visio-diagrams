"""One centre port and one physical distribution bus per F5 sibling group."""
from itertools import combinations
from time import monotonic

from .. import routing as g4
from ..edge_labels import measure_labels
from ..errors import GenerationError
from ..geometry import EPS
from ..scene import route_checks
from ..text_layout import WindowsFont


def min_span(child_count):
    """Preserve the F5.3.1 layout envelope independently of the glue count."""
    return (child_count + 1) * g4.PORT_SPACING if child_count else 0.


def min_gap(max_children):
    # Retain the original level spacing, including the reserve for large groups.
    return 3 * g4.CLEARANCE + max(0, max_children - 2) * g4.PORT_SPACING


def _fan(parent, children, axis, attempt):
    """Place the bus in the free channel before the nearest child."""
    count = len(children)
    across = 1 - axis
    span = parent["wh"[across]]
    if span + EPS < min_span(count):
        raise GenerationError("TREE_PORT_CAPACITY", "父节点边长小于树形布局的预留宽度",
                              parent["id"], required=min_span(count), available=span)
    start = parent["xy"[axis]] + parent["wh"[axis]]
    stop = min(child["xy"[axis]] for child in children)
    gap = stop - start
    if gap < min_gap(count) - EPS:
        raise GenerationError("TREE_CHANNEL_CAPACITY", "父子层间距不足以容纳正交连接",
                              parent["id"], required=min_gap(count), available=gap)
    # Offer the label solver alternatives without moving nodes or changing
    # the order of taps. Always leave room for the native target arrow.
    ratio = (.5, .4, .6)[attempt]
    if gap * (1 - ratio) < g4.MIN_TARGET_LENGTH - EPS:
        ratio = .5
    track = round(start + ratio * gap, 10)
    for child in children:
        yield child["id"], (track, ratio, count > 1)


def _connect(edge, nodes, axis, track, ratio, shared):
    source, target = ("bottom", "top") if axis else ("right", "left")
    ports = dict(fromPort=source, toPort=target, fromFraction=.5, toFraction=.5)
    if any(k in edge and edge[k] != v for k, v in ports.items()):
        raise GenerationError("TREE_PORT_CONFLICT", "指定端口与父子连接的边中心不一致", edge["id"])
    edge.update(ports)
    a, b = (list(g4.connector_port(edge, end, nodes).xy) for end in ("from", "to"))
    if abs(a[1-axis] - b[1-axis]) <= EPS:
        b[1-axis] = a[1-axis]
        points = [a, b]
        if not shared:
            track = ratio = None
    else:
        if track < a[axis]+g4.CLEARANCE-EPS or track > b[axis]-g4.MIN_TARGET_LENGTH+EPS:
            raise GenerationError("TREE_CHANNEL_CAPACITY", "父子端点之间没有足够的转折空间", edge["id"])
        p, q = a.copy(), b.copy()
        p[axis] = q[axis] = track
        points = [a, p, q, b]
    if any(k in edge and edge[k] != points for k in ("fixedRoute", "route")):
        raise GenerationError("TREE_ROUTE_CONFLICT", "固定路径与父子连接通道不一致", edge["id"])
    edge["routePoints"] = points
    return dict(parent=edge["from"], child=edge["to"], track=track, stem_ratio=ratio, **ports,
                routePoints=[p.copy() for p in points])


def _trunks(connections, axis):
    """Collect disjoint child drops and the single stroke spanning their taps."""
    across = 1 - axis
    groups = {}
    for key, link in connections.items():
        groups.setdefault(link["parent"], []).append(key)
    trunks = []
    pitch = g4.PORT_SPACING
    for parent, ids in groups.items():
        if len(ids) < 2:
            continue
        ids.sort(key=lambda key: connections[key]["routePoints"][-1][across])
        first = connections[ids[0]]
        center = first["track"]
        source = first["routePoints"][0]
        joint = source.copy()
        joint[axis] = center
        left, right = joint.copy(), joint.copy()
        branches, segments = {}, []
        for key in ids:
            link = connections[key]
            child = link["routePoints"][-1]
            tap = child.copy()
            tap[axis] = center
            branches[key] = [tap, child.copy()]
            left[across] = min(left[across], tap[across])
            right[across] = max(right[across], tap[across])
            segments.append(dict(connection_id=key, child=link["child"], projection=tap[across],
                                 start=center, end=child[axis]))
        gaps = [b["projection"] - a["projection"] for a, b in zip(segments, segments[1:])]
        if min(gaps) < pitch - EPS:
            raise GenerationError("TREE_TRUNK_CONFLICT", "同一父节点的子支线投影间距不足", parent)
        start = left[across]
        span = right[across] - start
        band = (dict(x=start, y=center-pitch/2, w=span, h=pitch) if axis else
                dict(x=center-pitch/2, y=start, w=pitch, h=span))
        trunks.append(dict(parent=parent, axis="horizontal" if axis else "vertical",
                           center=center, bounds=band, segments=segments, gaps=gaps,
                           connection_ids=ids, carrier=ids[0], stem_ratio=first["stem_ratio"],
                           stem=[source.copy(), joint], bus=[left, right], branches=branches))
    return sorted(trunks, key=lambda t: (t["center"], t["bounds"]["xy"[across]]))


def strokes(scene):
    """Physical strokes in edge order. Shared ink belongs to the first spatial tap."""
    groups = {t["parent"]: t for t in scene["tree_routing"]["shared_trunks"]}
    rows = []
    for edge in scene["edges"]:
        parent, key = edge["from"], edge["id"]
        trunk = groups.get(parent)
        if trunk is None:
            rows.append(dict(edge, parent=parent, part="direct"))
            continue
        if key == trunk["carrier"]:
            for part in ("stem", "bus"):
                rows.append(dict(edge, parent=parent, part=part, routePoints=trunk[part]))
        rows.append(dict(edge, parent=parent, part="branch", routePoints=trunk["branches"][key]))
    return rows


def junction(a, b, point):
    """Allow only the declared stem tip or a child tap on its own bus."""
    if a["parent"] != b["parent"] or a["part"] == b["part"]:
        return False
    for row in (a, b):
        part = row["part"]
        if part == "bus":
            continue
        if part == "direct" or row["routePoints"][-1 if part == "stem" else 0] != point:
            return False
    # An aligned middle drop and the stem can meet at the very same tap.
    return True


def check_contacts(scene):
    """Reject occupied tracks and stray vertex contacts, allowing real crossings."""
    for a, b in combinations(strokes(scene), 2):
        for p, q in zip(a["routePoints"], a["routePoints"][1:]):
            for r, s in zip(b["routePoints"], b["routePoints"][1:]):
                if g4.overlap(p, q, r, s):
                    raise GenerationError("COLLINEAR_OVERLAP", "树形连接的物理线段重叠", a["id"],
                                          other=b["id"], segments=[(p, q), (r, s)])
                for point, start, end in ((p, r, s), (q, r, s), (r, p, q), (s, p, q)):
                    if g4.on_track(point, start, end) and not junction(a, b, point):
                        raise GenerationError("ROUTE_VERTEX_CONTACT", "树形连接存在未声明的接触点", a["id"],
                                              other=b["id"], point=point)


def _slots(scene, nodes, attempt, checkpoint):
    tree = scene["hierarchy"]
    edges = scene["edges"]
    if len(edges) > 80:
        raise GenerationError("ROUTER_CAPACITY", "树形路由单画布最多 80 条连接")
    if type(attempt) is not int or not 0 <= attempt < 3:
        raise GenerationError("TREE_ROUTE_MISMATCH", "无效的树形路由候选编号")
    axis = {"down":1, "right":0}[tree["direction"]]
    if (len(nodes) != len(scene["nodes"]) or len({e["to"] for e in edges}) != len(edges)
            or any(k not in nodes for k in tree["children"])
            or any(k not in nodes for kids in tree["children"].values() for k in kids)):
        raise GenerationError("TREE_EDGE_MISMATCH", "父子连接必须引用唯一、存在的节点")
    slots = {}
    for parent, child_ids in tree["children"].items():
        checkpoint()
        if child_ids:
            children = [nodes[k] for k in child_ids]
            for key, slot in _fan(nodes[parent], children, axis, attempt):
                slots[parent, key] = slot
    if (len(slots) != len(edges) or len({e["id"] for e in edges}) != len(edges)
            or set(slots) != {(e["from"], e["to"]) for e in edges}
            or ("incoming" in tree and any(tree["incoming"].get(e["to"]) != e["id"] for e in edges))):
        raise GenerationError("TREE_EDGE_MISMATCH", "连接必须与计划中的父子关系逐条对应")
    return axis, slots


def verify(scene):
    """Reconcile the persisted channel report with actual ports, vertices and IDs."""
    report = scene.get("tree_routing", {})
    nodes = {n["id"]:n for n in scene["nodes"]}
    axis, slots = _slots(scene, nodes, report.get("attempt"), g4.ignore_checkpoint)
    checked = {}
    for edge in scene["edges"]:
        key = edge["id"]
        link = _connect(dict(edge), nodes, axis, *slots[edge["from"], edge["to"]])
        if any(edge.get(k) != link[k] for k in ("routePoints","fromPort","fromFraction","toPort","toFraction")):
            raise GenerationError("TREE_ROUTE_MISMATCH", "实际路径与层级端口和通道不一致", key)
        route_checks(edge, nodes, scene["nodes"], scene["page"], check_border=True)
        checked[key] = link
    trunks = _trunks(checked, axis)
    if (report.get("direction") != scene["hierarchy"]["direction"] or report.get("pitch") != g4.PORT_SPACING
            or report.get("connections") != checked or report.get("shared_trunks") != trunks):
        raise GenerationError("TREE_ROUTE_MISMATCH", "树形连接或共享干线记录与实际路径不一致")
    check_contacts(scene)
    return dict(status="PASS", connections=len(checked), shared_trunks=len(trunks))


def route(scene, budget, attempt, checkpoint, log, previous=None):
    nodes = {n["id"]:n for n in scene["nodes"]}
    edges = scene["edges"]
    axis, slots = _slots(scene, nodes, attempt, checkpoint)
    connections = {}
    report = scene["tree_routing"] = log["tree_routing"] = dict(
        direction=scene["hierarchy"]["direction"], pitch=g4.PORT_SPACING, attempt=attempt,
        connections=connections, shared_trunks=[])
    with WindowsFont(scene["fontFamily"]) as font:
        measured = measure_labels(edges, font)
    old = {e["id"]:e for e in (previous or {}).get("edges", ())}
    for i, edge in enumerate(edges):
        checkpoint()
        if i >= budget["router_edges"]:
            raise TimeoutError("router_edges")
        key = edge["id"]
        started = monotonic()
        item = dict(connection_id=key, grid_states=0, reused=False,
                    max_seconds=budget["edge_seconds"], max_states=budget["edge_states"])
        log["edges"].append(item)
        try:
            # One deterministic candidate per edge. Count it against both
            # state budgets, even when the previous route happens to match.
            if not budget["edge_states"] or log["states"] >= budget["batch_states"]:
                raise TimeoutError("grid_states/" + key)
            item["grid_states"] = 1
            log["states"] += 1
            candidate = dict(edge)
            link = _connect(candidate, nodes, axis, *slots[edge["from"], edge["to"]])
            route_checks(candidate, nodes, scene["nodes"], scene["page"], check_border=True)
            checkpoint()
            if monotonic() - started >= budget["edge_seconds"]:
                raise TimeoutError("edge_seconds/" + key)
            edge.update(candidate)
            item["unchanged"] = key in old and all(old[key].get(k) == edge[k] for k in
                                                  ("from", "to", "routePoints", "fromPort", "toPort"))
            connections[key] = link
            log["completed"].append(key)
        finally:
            item["seconds"] = monotonic() - started
    report["shared_trunks"] = _trunks(connections, axis)
    check_contacts(scene)
    checkpoint()
    return measured
