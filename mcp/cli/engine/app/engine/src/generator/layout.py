"""Build page geometry with the controlled Core, without invoking its desktop exporter."""
from copy import deepcopy
from hashlib import sha256
from importlib.machinery import PathFinder, SourceFileLoader
from pathlib import Path
import sys,json,fontset
_DERIVED=json.loads(Path(__file__).with_name("adapt.json").read_bytes())
applied={}
from tempfile import mkdtemp


_CHANGES = {
    "visio_core.vsdx_writer": (
        "4a934bb1070b1476a6557cda107e31c042640ca30a363bde6e944652043124a7",
        b'STENCIL = str(discover_stencil() or "BASFLO_M.VSSX")  # compatibility for older imports',
        b"STENCIL = None"),
    "visio_core._layout_model.measurement": (
        "811d3f908bcb758908a0250c901f02e6871524df9a45efdded6b5e432eaa1369",
        b"self._environment = (platform.platform(), platform.python_version(), DPI)",
        b'self._environment = (__import__("sys").platform, platform.python_version(), DPI)')
}


class _NoProbe(SourceFileLoader):
    """Keep both original guards. Bind only the verified in-memory font derivations."""
    def get_code(self, fullname):
        raw = Path(self.path).read_bytes()
        identity=sha256(raw).hexdigest()
        if fullname in _CHANGES:
            digest, old, new = _CHANGES[fullname]
            if identity != digest or raw.count(old) != 1:
                raise ImportError("unexpected Core source, refusing to initialize")
            raw=raw.replace(old,new)
        if fullname in _DERIVED:
            spec=_DERIVED[fullname]
            if identity!=spec['sha256']:raise ImportError('unexpected Core identity '+fullname)
            for old,new in spec['edits']:
                if raw.count(old.encode())!=1:raise ImportError('non-unique change '+fullname)
                raw=raw.replace(old.encode(),new.encode())
            if sha256(raw).hexdigest()!=spec['derived']:raise ImportError('derivation mismatch '+fullname)
        applied[fullname]=dict(source=identity,compiled=sha256(raw).hexdigest())
        return compile(raw, self.path, "exec", dont_inherit=True)


class _Finder:
    @staticmethod
    def find_spec(fullname, path=None, target=None):
        if fullname not in _CHANGES and fullname not in _DERIVED:
            return None
        spec = PathFinder.find_spec(fullname, path)
        if not spec or not spec.origin:
            raise ImportError("missing isolated Core source")
        spec.loader = _NoProbe(fullname, spec.origin)
        return spec


if any(name in sys.modules for name in set(_CHANGES)|set(_DERIVED)):
    raise ImportError("layout must be imported before Core in a fresh experiment process")
sys.meta_path.insert(0, _Finder)
try:
    from visio_core._layout_model import measurement as _measurement
    from visio_core._request import analyze_request, dispatch, p_adapter
    from visio_core._layout_render.adapter import adapt_geometry
    from visio_core._layout_render.routing_adapter import route_render_scene
    from visio_core._flow_layout import geometry, hierarchy, pipeline, plan, render, routes
finally:
    sys.meta_path.remove(_Finder)


def _architecture(analysis):
    payload = p_adapter.prepare(analysis)
    g = p_adapter._geometry(payload["nodes"])
    adapted = adapt_geometry(g, deepcopy(payload), font_family=fontset.family(),
                             canvas_padding=None, fixed_page=None)
    if not adapted.complete:
        raise ValueError(adapted.diagnostics)
    routed = route_render_scene(adapted.scene, font_family=fontset.family())
    if (routed.routing_status, routed.label_status) != ("PASS", "PASS"):
        raise ValueError(routed.diagnostics)
    return routed.scene, routes.jumps(routed.scene), []


def _flow(analysis, scratch):
    payload = dispatch._flow_input(analysis)
    raw, intent = payload["topology"], payload["intent"]
    intent["fontFamily"]=fontset.family()
    budget = plan.limits()
    clock = pipeline.Clock(budget)
    with clock.run("topology"):
        graph = (hierarchy.analyze(raw, intent["hierarchy"], budget["topology_steps"])
                 if "hierarchy" in intent else plan.topology(raw, budget))
    with clock.run("plan"):
        lp = plan.make_plan(graph, intent, budget)
    if lp["status"] != "COMPLETE":
        raise ValueError(lp["diagnostics"])
    tree = lp.get("hierarchy_plan") is not None
    with clock.run("measure"):
        if tree:
            from visio_core._flow_layout.tree_geometry import measure_tree
            measured = measure_tree(lp, {})
        else:
            measured = geometry.measure(lp)
    with clock.run("layout"):
        g = geometry.layout(lp, measured, previous=None)
    if g["status"] != "COMPLETE":
        raise ValueError(g["diagnostics"])
    if tree:
        clock.records[-1]["phases"] = g.pop("_timing", {})
        lp.update(measurements=measured["nodes"], subtrees=g.get("subtrees", {}),
                  hierarchy_id=lp["flow_id"], geometry_status=g["status"],
                  level_offsets=g.get("level_offsets"), size_notes=g.get("size_notes", []),
                  spacing=g.get("strategy"), constraints=g.get("constraints"),
                  geometry_diagnostics=g["diagnostics"])
    with clock.run("plan"):
        _, scene = render.adapt(lp, g)
    state = {"diagnostics": []}
    scratch.mkdir(exist_ok=True, parents=True)
    folder = Path(mkdtemp(prefix="layout-", dir=scratch))
    if not pipeline._route(state, clock, folder, scene, None):
        raise ValueError(state["diagnostics"])
    scene = state["scene"]
    q = analysis["normalized"]
    if q["layout_intent"].get("return_route") == "perimeter":
        for edge in q["content"]["edges"]:
            if edge.get("role") == "return":
                check = dispatch.perimeter(scene, edge["id"], q["layout_intent"]["direction"])
                if not check["passed"]:
                    raise ValueError("perimeter check failed for " + edge["id"])
    return scene, state["routes"]["jumps"], [attempt["status"] for attempt in state["attempts"]]


def _extract(scene, jumps):
    width, height = scene["page"]["width"], scene["page"]["height"]
    def point(p):
        return [p[0], height - p[1]]

    def line(points):
        return [point(p) for p in points]

    def box(n):
        return dict(x=n["x"] + n["w"] / 2, y=height - n["y"] - n["h"] / 2, w=n["w"], h=n["h"])

    def style(n):
        return {k: n[k] for k in ("fontSize", "bold", "text", "sourceText", "_letterSpacePt",
                                   "_verticalText", "headerFontSizePt", "fill", "headerFill") if k in n}

    nodes = {n["id"]: n for n in scene["nodes"]}
    edges = {e["id"]: e for e in scene["edges"]}
    lanes = {r["id"]: r for r in scene.get("swimlanes", [])}
    title = scene["page"].get("_title")
    labels = {k: e.get("label") or e.get("_inlineLabel") for k, e in edges.items() if e.get("text")}
    ports = {k: dict(fromPort=e["fromPort"], toPort=e["toPort"],
                     fromFraction=e.get("fromFraction", .5), toFraction=e.get("toFraction", .5))
             for k, e in edges.items()}
    trunks = [dict(parent=t["parent"], carrier=t["carrier"], stem=line(t["stem"]), bus=line(t["bus"]),
                   branches={k: line(v) for k, v in t["branches"].items()})
              for t in scene.get("tree_routing", {}).get("shared_trunks", [])]
    crossings = [dict(row, point=point(row["point"])) for row in jumps["crossings"]]
    bridges = [dict(row, start=point(row["start"]), end=point(row["end"])) for row in jumps["bridges"]]
    return dict(width=width, height=height, nodes={k: box(n) for k, n in nodes.items()},
                edges={k: line(e["routePoints"]) for k, e in edges.items()}, ports=ports,
                labels={k: box(v) for k, v in labels.items()}, title=box(title) if title else None,
                lanes={k: box(r) for k, r in lanes.items()}, headers={k: box(r["header"]) for k, r in lanes.items()},
                members={k: r["members"] for k, r in lanes.items()}, trunks=trunks,
                bridges=bridges, crossings=crossings, fontFamily=scene.get("fontFamily"),
                node_style={k: style(n) for k, n in nodes.items()}, lane_style={k: style(n) for k, n in lanes.items()},
                title_style=style(title) if title else None,
                label_style={k: style(v) for k, v in labels.items()})


def _regions(scene, geometry, content):
    """Preserve semantic identities and original text separately from displayed lines."""
    height = geometry["height"]

    def center(frame):
        return dict(x=frame["x"] + frame["w"] / 2,
                    y=height - frame["y"] - frame["h"] / 2, w=frame["w"], h=frame["h"])

    def lettering(item, source, size):
        displayed = item["text"]
        if item.get("sourceText", displayed) != source:
            raise ValueError("planned source text mismatch for " + item.get("id", "title"))
        return dict(text=displayed, sourceText=source, fontSize=item.get("fontSize", size),
                    bold=item.get("bold", False))

    groups = {v["id"]: v for v in content["groups"]}
    nodes = {v["id"]: v for v in content["nodes"]}
    edges = {v["id"]: v for v in content["edges"]}
    geometry.update(groups={}, group_headers={}, group_style={})
    for group in scene["groups"]:
        key = group["id"]
        if (key in geometry["groups"] or set(group["members"]) != set(groups[key]["members"])
                or group["title"] != groups[key]["title"]):
            raise ValueError("group identity or members changed: " + key)
        geometry["groups"][key] = center(group)
        geometry["group_headers"][key] = center(group["_textFrame"])
        # A wrapped visual heading may carry its original only in the verified title.
        heading = group if "sourceText" in group else dict(group, sourceText=group["title"])
        geometry["group_style"][key] = lettering(heading, groups[key]["title"], 11)
    if geometry["groups"].keys() != groups.keys():
        raise ValueError("missing visual group")
    if geometry["title"]:
        geometry["title_style"].update(lettering(scene["page"]["_title"], content["title"], 16))
    for node in scene["nodes"]:
        key = node["id"]
        geometry["node_style"][key].update(lettering(node, nodes[key]["text"], 11))
    for edge in scene["edges"]:
        key = edge["id"]
        original = edges[key]
        if (edge["from"] != original["from"] or edge["to"] != original["to"]
                or edge.get("role", "main") != original.get("role", "main")):
            raise ValueError("edge endpoints or role changed: " + key)
        if edge.get("text"):
            style = geometry["label_style"][key]
            style.update(lettering(edge, original["label"], style.get("fontSize", 10)))


def layout(request, scratch: Path):
    """Return inches, bottom-left page origin, box centres and ordered line endpoints."""
    analysis = analyze_request(request)
    receipt = analysis["receipt"]
    if receipt["action"] != "READY_FOR_COMPARE":
        raise ValueError(receipt["reasons"])
    engine = receipt["planned_engine"]
    planning = None
    if engine == "P.intent":
        scene, evidence = dispatch.plan_architecture(analysis, scratch, fontset.family())
        planning = dict(evidence, final=scene)
        jumps, attempts = routes.jumps(scene), []
    elif engine == "P.layout":
        scene, jumps, attempts = _architecture(analysis)
    elif engine in ("F.flow", "F.tree", "F.lanes"):
        scene, jumps, attempts = _flow(analysis, Path(scratch))
    else:
        raise ValueError("outside I0.4")
    result = _extract(scene, jumps)
    if planning is not None:
        _regions(scene, result, request["content"])
    elif "groups" in request["content"] or "semantic" in (request.get("layout_intent") or {}):
        raise ValueError("explicit region layout was not processed")
    for group in ("nodes", "edges", "lanes"):
        rows = request["content"].get(group, [])
        if len(result[group]) != len(rows) or set(result[group]) != {row["id"] for row in rows}:
            raise ValueError("ID mismatch for " + group)
    expected = {row["id"] for row in request["content"]["edges"] if row.get("label")}
    if set(result["labels"]) != expected or bool(result["title"]) != bool(request["content"].get("title")):
        raise ValueError("label or title mismatch")
    for k, points in result["edges"].items():
        if len(points) < 2 or any(min(abs(a[0]-b[0]), abs(a[1]-b[1])) > 1e-7 for a, b in zip(points, points[1:])):
            raise ValueError("non-orthogonal or empty route " + k)
    return dict(result, engine=engine, flow_attempts=attempts), planning

