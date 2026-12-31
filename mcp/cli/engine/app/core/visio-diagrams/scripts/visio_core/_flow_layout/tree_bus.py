"""Native tree geometry. MoveTo rows are anchors, never visible lines."""
from collections import defaultdict
from math import dist, isfinite

from ..line_jumps import bridge_rows, logical_vertices
from . import tree_routes


def _formulas(group, sheets):
    """Visio page coordinates are bottom-up. Refer to the live child sheets."""
    down = group["axis"] == "horizontal"
    siblings = ["Sheet." + str(sheets[s["child"]]) + "!" for s in group["segments"]]
    level = "BeginY" if down else "BeginX"
    entries = [ref+"PinY+"+ref+"Height*0.5" if down else ref+"PinX-"+ref+"Width*0.5"
               for ref in siblings]
    near = ("MAX" if down else "MIN") + "(" + ",".join(entries) + ")"
    track = f"({level}+({near}-{level})*{group['stem_ratio']})"
    lateral = ",".join(["BeginX" if down else "BeginY"] +
                       [ref+("PinX" if down else "PinY") for ref in siblings])
    first, last = f"MIN({lateral})", f"MAX({lateral})"
    if down:
        return dict(stem=[None, ("BeginX", track)], bus=[(first, track), (last, track)],
                    branch=[("EndX", track), None])
    return dict(stem=[None, (track, "BeginY")], bus=[(track, last), (track, first)],
                branch=[(track, "EndY"), None])


def _local(pair):
    x, y = pair
    dx, dy = f"({x}-BeginX)", f"({y}-BeginY)"
    return (f"GUARD({dx}*COS(Angle)+{dy}*SIN(Angle))",
            f"GUARD(LocPinY+{dy}*COS(Angle)-{dx}*SIN(Angle))")


def geometry(scene, sheets):
    """Compile visible subpaths once, including one bridge per physical crossing."""
    pieces = tree_routes.strokes(scene)
    jumps = bridge_rows(dict(scene, edges=pieces))
    formulas = {g["parent"]: _formulas(g, sheets) for g in scene["tree_routing"]["shared_trunks"]}
    paths = defaultdict(list)
    for piece in pieces:
        key, part = piece["id"], piece["part"]
        points = piece["routePoints"]
        bindings = formulas.get(piece["parent"], {}).get(part, [None]*len(points))
        path = paths[key]
        if not path and part == "branch":
            anchor = scene["tree_routing"]["connections"][key]["routePoints"][0]
            path.append(("MoveTo", anchor, None, ("0", "LocPinY")))
        for i, point in enumerate(points):
            if i:
                arcs = jumps.get((id(piece), i-1), ())
                for begin, end, bow in sorted(arcs, key=lambda item: dist(points[i-1], item[0])):
                    path.extend([("LineTo", begin, None, None), ("ArcTo", end, bow, None)])
            formula = _local(bindings[i]) if bindings[i] else None
            if not path:
                formula = ("0", "LocPinY")
            elif part in ("branch", "direct") and i == len(points)-1:
                formula = ("Width", "LocPinY")
            path.append(("LineTo" if i else "MoveTo", point, None, formula))
    return paths


def check_rows(key, actual, expected, tolerance=2e-6):
    """Compare actual ink and all non-drawing anchors, including row order."""
    if len(actual) != len(expected):
        raise ValueError(f"{key}: tree Geometry1 row count {len(actual)} != {len(expected)}")
    worst = 0.
    segment = []
    for i, ((kind, xy, arc), (wanted, point, bow, _)) in enumerate(zip(actual, expected), 1):
        delta = dist(xy, point)
        if (kind != wanted or not isfinite(delta) or delta > tolerance or
                (arc is None) != (bow is None) or
                (arc is not None and (not isfinite(arc) or abs(arc-bow) > tolerance))):
            raise ValueError(f"{key}: tree row {i} {kind} {xy} != {wanted} {point}")
        if kind == "MoveTo" and segment:
            logical_vertices(segment, tolerance)
            segment = []
        segment.append((kind, xy, arc))
        worst = max(worst, delta)
    logical_vertices(segment, tolerance)
    return worst


def mapping(page, scene):
    """Resolve relation -> real Glue, carrier and branch identities on the final page."""
    from ..package_check import NS, expect
    shapes = {s.get("NameU"): s.get("ID") for s in page.findall("v:Shapes/v:Shape", NS)}
    links = {(c.get("FromSheet"), c.get("FromCell")): [c.get("ToSheet"), c.get("ToCell")]
             for c in page.findall("v:Connects/v:Connect", NS)}
    groups = {g["parent"]: g for g in scene["tree_routing"]["shared_trunks"]}
    names = {edge["id"]: f"edge_{i}" for i, edge in enumerate(scene["edges"], 1)}
    parents, children, relations = {}, {}, {}
    for edge in scene["edges"]:
        key, source, target = edge["id"], edge["from"], edge["to"]
        shape = names[key]
        sid = shapes[shape]
        start, end = links[sid, "BeginX"], links[sid, "EndX"]
        expect(parents.setdefault(source, start) == start and target not in children,
               "Tree endpoints must use one output and separate input ports", key)
        children[target] = end
        group = groups.get(source)
        link = dict(source=source, target=target, connector=shape, sheet=sid,
                    branch="branch" if group else "direct")
        if group:
            carrier = names[group["carrier"]]
            link.update(sharedConnector=carrier, sharedSheet=shapes[carrier],
                        sharedParts=["stem", "bus"], tap=group["branches"][key][0])
        relations[key] = link
    expect(len(set(map(tuple, children.values()))) == len(children), "Child Glue must be independent", "tree")
    return dict(logicalRelations=len(relations), nativeConnectors=len(names),
                physicalPaths=len(tree_routes.strokes(scene)), parentPorts=parents,
                childPorts=children, relations=relations)


def inspect_moved(page, scene, pins, sizes, parents=None):
    """Read actual Visio Geometry1 after moves. Rebuild expectations from live pins."""
    from ..native_validation import _page_vertex, _shape_value
    height = _shape_value(page.PageSheet, "PageHeight")
    edge_no = {e["id"]: i for i, e in enumerate(scene["edges"], 1)}
    reports = {}
    for g in scene["tree_routing"]["shared_trunks"]:
        parent, carrier = g["parent"], g["carrier"]
        if parents is not None and parent not in parents:
            continue
        axis = int(g["axis"] == "horizontal")
        across = 1-axis

        def port(node, sign):
            x, y = pins[node]
            xy = [x, height-y]
            xy[axis] += sign*sizes[node][axis]/2
            return xy

        start = port(parent, 1)
        ends = {s["connection_id"]: port(s["child"], -1) for s in g["segments"]}
        level = start[axis] + g["stem_ratio"]*(min(p[axis] for p in ends.values())-start[axis])
        spread = [p[across] for p in [start, *ends.values()]]

        def tap(at):
            return [at, level] if axis else [level, at]

        result = dict(carrier=carrier, branches={})
        for key, end in ends.items():
            line = page.Shapes.ItemU(f"edge_{edge_no[key]}")
            if int(line.CellsU("ObjType").ResultIU) != 4 or str(line.CellsU("Comment").ResultStrU(0)) != key:
                raise ValueError(f"{key}: changed routing mode or native relationship ID")
            actual = []
            for i in range(1, int(line.RowCount(10))):
                x, y = _page_vertex(line, i)
                kind = {138: "MoveTo", 139: "LineTo", 140: "ArcTo"}.get(line.RowType(10, i))
                actual.append((kind, [x, height-y], None))
            wanted = [("MoveTo", start)]
            if key == carrier:
                wanted += [("LineTo", tap(start[across])), ("MoveTo", tap(min(spread))),
                           ("LineTo", tap(max(spread)))]
            wanted += [("MoveTo", tap(end[across])), ("LineTo", end)]
            check_rows(key, actual, [(k, xy, None, None) for k, xy in wanted], .0001)
            if key == carrier:
                result["stem"] = [p for _, p, _ in actual[:2]]
                result["bus"] = [p for _, p, _ in actual[2:4]]
            result["branches"][key] = [p for _, p, _ in actual[-2:]]
        reports[parent] = result
    return reports
