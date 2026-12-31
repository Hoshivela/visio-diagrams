"""F5 native node measurement. No topology mutation or provisional coordinates."""
from collections import Counter, defaultdict
from copy import deepcopy

from ..contracts import KINDS, check_geometry, check_style
from ..errors import GenerationError
from ..layout import port_minimum, size_node
from ..resources import DEFAULT_FONT
from ..text_layout import WindowsFont, fit_node_text, text_frame

# Only names the frozen Writer supports. Ellipse/text use its native geometry.
_MASTERS = {"box": "Process", "diamond": "Decision", "terminator": "Start/End",
            "pin": "On-page reference"}


def _shape(node, intent, ports, font):
    name = node["node_id"]
    attrs = node.get("attributes", {})
    raw_kind = attrs.get("node_type", attrs.get("kind", "PROCESS"))
    kind = {"PROCESS": "box", "DECISION": "diamond"}.get(raw_kind, str(raw_kind).lower())
    if node["kind"] in ("START", "END"):
        kind = "terminator"
    if kind not in KINDS or kind == "container":
        raise GenerationError("UNSUPPORTED_FLOW_SHAPE", "没有可用的流程图原生图形映射", name, kind=raw_kind)
    if attrs.get("master") is not None and attrs["master"] != _MASTERS.get(kind):
        raise GenerationError("FLOW_MASTER_CONFLICT", "指定的 Master 与图形类型不一致", name)
    style = {**attrs, **intent.get("node_styles", {}).get(name, {})}
    item = dict(id=name, kind=kind, text=attrs.get("text", ""),
                fontSize=style.get("fontSize", intent.get("fontSize", 11)))
    for key in ("size", "fill", "bold", "dashed", "pinId"):
        if key in style:
            item[key] = deepcopy(style[key])
    if kind in _MASTERS:
        item["master"] = _MASTERS[kind]
    check_style(item, name)
    check_geometry(item, name)
    if item["fontSize"] < 8:
        raise GenerationError("BELOW_FONT_FLOOR", "流程图节点字号不能小于 8 pt", name)
    size_node(item, font, ports)
    # Physical space for native connection points is checked even for fixed sizes.
    min_w, min_h = port_minimum(kind, ports)
    if item["w"] < min_w or item["h"] < min_h:
        raise GenerationError("FLOW_SIZE_TOO_SMALL", "节点尺寸小于原生形状或端口下限", name,
                              required_width=min_w, required_height=min_h)
    frame = text_frame(dict(item, x=0., y=0.))
    fit_node_text(font, item, frame)
    return item


def measure(plan):
    """Use installed GDI metrics and the same wrapping as the old native path."""
    intent = plan.get("intent", {})
    result = dict(status=plan["status"], nodes=[], diagnostics=[],
                  fontFamily=intent.get("fontFamily", DEFAULT_FONT))
    if plan["status"] != "COMPLETE":
        result["diagnostics"] = deepcopy(plan.get("diagnostics", []))
        return result
    # Jump/closing lines must not change the measured size of otherwise unrelated nodes.
    loads = defaultdict(Counter)
    for edge in plan["edge_intents"]:
        if {"BACKTRACK", "CROSS_SEQUENCE", "CYCLE_CLOSING"}.isdisjoint(edge["roles"]):
            for end in ("source", "target"):
                loads[edge[end]][None] += 1
    try:
        with WindowsFont(result["fontFamily"]) as font:
            result["fontFamily"] = font.family
            for node in plan["nodes"]:
                result["nodes"].append(_shape(node, intent, loads[node["node_id"]], font))
    except (GenerationError, OSError, TypeError, AttributeError) as exc:
        reason = getattr(exc, "diagnostic", dict(code="FLOW_MEASUREMENT_ERROR", message=str(exc)))
        result.update(status="INVALID", diagnostics=[reason])
    return result
