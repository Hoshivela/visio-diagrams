"""One private TASK-19 render. P4 owns every rectangle, P5 owns the sole Y flip."""
from functools import partial
from hashlib import sha256
from itertools import combinations
from math import isfinite
from pathlib import Path
from time import monotonic

from .._layout_model.arch34_intent import TASK19_SHA256
from .._layout_model.budget import BudgetExceeded
from ..errors import GenerationError
from ..geometry import in_page, intersects
from ..text_layout import WindowsFont, fit_text
from .adapter import _adapt_geometry, _box, _contains, serialize
from .pipeline import _generate


def _require(condition, path, message):
    if not condition:
        raise GenerationError("ARCH34_RENDER_MISMATCH", message, path)


def _title(item, authored, points, font, path):
    m = item.measurement
    _require(item.title == authored and item.font_size == points and item.bold and
             m.measured and m.original_text == authored and m.context.bold and
             m.context.font_size_pt == points and m.context.font_family.casefold() ==
             font.casefold(), path, "Title content or measurement differs from source")
    return dict(text=authored, fontSize=points, bold=True)


def _visual_layer(result, scene, normalized, transform, provenance):
    """Validate and add five visual outlines and the independent native title."""
    page = scene["page"]
    source_groups = normalized["layout"]["groups"]
    visuals = {g.id: g for g in result.groups}
    _require(result.complete and result.scene.natural_canvas.bounds == transform.bounds, "$",
             "A complete P4 candidate and its final natural canvas are required")
    _require(len(visuals) == len(result.groups) == len(source_groups) == 5 and
             set(visuals) == {g["id"] for g in source_groups}, "$.layout.groups",
             "Expected exactly the five authored visual groups")
    rects = {o.target.id: o.global_rect for o in result.scene.objects}
    nodes = {n["id"]: n for n in scene["nodes"]}
    _require(len(nodes) == len(scene["nodes"]) == 34 and len(scene["edges"]) == 51 and
             not any(n.get("parent") or n["kind"] == "container" for n in nodes.values()),
             "$", "ARCH34 requires 34 independent leaves and 51 original connections")
    with WindowsFont(scene["fontFamily"]) as font:
        for index, group in enumerate(source_groups):
            path = f"$.layout.groups[{index}]"
            placed = visuals[group["id"]]
            _require(tuple(group["members"]) == placed.members, path, "Changed group order or membership")
            _require(_contains(placed.frame, placed.title_box), path, "Title outside group")
            frame = _box(transform.rectangle(placed.frame))
            title = _box(transform.rectangle(placed.title_box))
            label = _title(placed, group["title"], group.get("fontSize", 11), scene["fontFamily"], path)
            fit_text(font, label, title, path + ".title")
            _require(label["text"] == placed.title and in_page(frame, page) and
                     not any(intersects(title, n) for n in nodes.values()) and
                     all(_contains(placed.frame, rects[m]) for m in placed.members), path,
                     "Invalid group/title bounds, text or member geometry")
            scene["groups"].append(dict(group, **frame, _textFrame=title, **label))
            provenance.append(dict(id=placed.id, kind="visual_group", source=path,
                                   shapeNames=["group_" + placed.id], renderIds=[placed.id],
                                   members=list(placed.members), globalRect=serialize(placed.frame),
                                   titleGlobalRect=serialize(placed.title_box)))
        _require(not any(intersects(a, b) for a, b in combinations(scene["groups"], 2)),
                 "$.layout.groups", "Overlapping visual group outlines")
        source = normalized["page"]
        frame = _box(transform.rectangle(result.page_title.title_box))
        title = _title(result.page_title, source["title"], source.get("titleFontSize", 16),
                       scene["fontFamily"], "$.page.title")
        fit_text(font, title, frame, "$.page.title")
        _require(title["text"] == source["title"] and in_page(frame, page) and
                 not any(intersects(frame, g) for g in scene["groups"]),
                 "$.page.title", "Page title collision or text changed")
        page.update(title=source["title"], titleFontSize=title["fontSize"], _title=dict(frame, **title))
        provenance.append(dict(id="page.title", kind="page_title", source="$.page.title",
                               renderIds=["diagram_title"], shapeNames=["diagram_title"],
                               globalRect=serialize(result.page_title.title_box)))


def adapt_arch34(result, description, *, font_family="Microsoft YaHei", canvas_padding=None,
                 fixed_page=None):
    """Inputs contain both the immutable layout result and the full raw intent view."""
    _require(canvas_padding is None and fixed_page is None, "$.page", "Use the P4 natural canvas")
    return _adapt_geometry(result.scene, description, font_family=font_family, canvas_padding=None,
                           fixed_page=None, decorate=partial(_visual_layer, result))


def render_arch34(intent, result, folder, *, desktop=False, deadline, checkpoint=None,
                  observe=None, attempt=0):
    """Render one global candidate with a shared monotonic deadline. No retries."""
    _require(sha256(intent.original_bytes).hexdigest() == intent.source_sha256 == TASK19_SHA256,
             "$", "Only the frozen TASK-19 source is supported")
    _require(type(deadline) in (int, float) and isfinite(deadline), "$.budget", "Finite deadline required")

    def check():
        if checkpoint is not None:
            checkpoint()
        if monotonic() >= deadline:
            raise BudgetExceeded("ARCH34_TIME_LIMIT", "Shared render deadline reached")

    folder = Path(folder).resolve()
    return _generate(result, intent.original, folder, folder.name, font_family="Microsoft YaHei",
                     canvas_padding=None, fixed_page=None, desktop=desktop, stencil=None,
                     deadline=deadline, adapter=adapt_arch34,
                     routing_options=dict(attempt=attempt, checkpoint=check, observe=observe))
