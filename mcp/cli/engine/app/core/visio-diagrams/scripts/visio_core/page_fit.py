"""Physical paper selection and final drawing coordinates, in drawing inches."""
from dataclasses import dataclass
import math

from .errors import GenerationError
from .geometry import ARROW_HALF_WIDTH, ARROW_LENGTH, HALF_STROKE, MM_PER_INCH

A4_MM = (210., 297.)
DEFAULT_MARGIN_IN = .55
DEFAULT_MINIMUM_PT = 8.
TOLERANCE_IN = 1.e-6  # 0.0254 micrometres, never compare rounded display values.


def paper_size(orientation):
    w, h = (value / MM_PER_INCH for value in A4_MM)
    return (w, h) if orientation == "portrait" else (h, w)


@dataclass(frozen=True)
class PagePolicy:
    source: str
    orientations: tuple
    margin: float
    minimum: float | None
    constraints: tuple
    pinned: bool
    fixed_sheet: bool

    @property
    def is_a4(self):
        return self.source in ("default_a4", "explicit_a4")


def make_policy(original, config):
    page = original["page"]
    declared = page.get("paperOrientation")
    option = config.paper_orientation
    width, height = page.get("width"), page.get("height")
    display = config.target_width_mm is not None or config.target_height_mm is not None
    fixed = width is not None or height is not None
    dimensions_match = next((o for o in ("portrait", "landscape") if fixed and all(
        actual is not None and abs(actual - target) <= TOLERANCE_IN
        for actual, target in zip((width, height), paper_size(o)))), None)
    # An existing non-A4 drawing and an explicit display size describe distinct
    # quantities and can coexist. A new A4 paper lock cannot silently replace either.
    for value in (declared, option):
        if value is not None and value not in ("portrait", "landscape"):
            raise GenerationError("INVALID_PAPER_ORIENTATION", "Use portrait or landscape.", "$.page.paperOrientation")
    choices = [o for o in (declared, option, dimensions_match) if o]
    paper_lock = declared or option
    matches_page = bool(paper_lock and all(
        value is None or abs(value-expected) <= TOLERANCE_IN
        for value, expected in zip((width,height), paper_size(paper_lock))))
    matches_display = bool(paper_lock and all(
        mm is not None and abs(mm/MM_PER_INCH - inch) <= TOLERANCE_IN
        for mm, inch in zip((config.target_width_mm, config.target_height_mm), paper_size(paper_lock))))
    if len(set(choices)) > 1 or (paper_lock and ((display and not matches_display) or (fixed and not matches_page))):
        raise GenerationError("PAGE_TARGET_CONFLICT", "The A4 orientation conflicts with another explicit target.",
                              "$.page", pageOrientation=declared, configOrientation=option,
                              pageSizeIn=[width, height], displayMm=[config.target_width_mm, config.target_height_mm])
    explicit = (display and not matches_display) or (fixed and not (dimensions_match or matches_page))
    margin = DEFAULT_MARGIN_IN if config.page_margin_in is None else config.page_margin_in
    if type(margin) not in (float, int) or not math.isfinite(margin) or not 0 <= margin < min(paper_size("portrait"))/2:
        raise GenerationError("INVALID_PAPER_MARGIN", "Margin must leave positive usable A4 dimensions.",
                              "$.config.page_margin_in", value=str(margin))
    if explicit and config.page_margin_in is not None:
        raise GenerationError("PAGE_TARGET_CONFLICT", "A4 margin and an explicit non-A4/display target were supplied.",
                              "$.config.page_margin_in")
    fields = []
    for key in ("width", "height", "paperOrientation"):
        if key in page:
            fields.append("page." + key)
    for key in ("target_width_mm", "target_height_mm", "paper_orientation", "min_font_pt", "page_margin_in"):
        if getattr(config, key) is not None:
            fields.append("config." + key)
    fields.extend("layout."+key for key in ("direction", "order", "parallel", "groups")
                  if key in original.get("layout", {}))
    pinned = False
    for collection, keys in (("nodes", ("position", "size", "x", "y", "w", "h", "layer", "draft")),
                              ("edges", ("fromPort", "toPort", "fromFraction", "toFraction", "route", "fixedRoute", "label"))):
        for item in original[collection]:
            for key in keys:
                if key in item and item[key] is not None:
                    fields.append(f'{collection}[{item["id"]}].{key}')
                    pinned |= key in ("position", "x", "y", "route", "fixedRoute", "label")
    pagination_requested = page.get("splitPolicy") == "auto" or page.get("splitCount", 1) > 1
    source = ("explicit_target" if explicit else "explicit_a4" if choices else
              "default_a4" if pagination_requested and page.get("splitCount") != 1 else "natural_canvas")
    floor = config.min_font_pt
    if floor is None and (not display or matches_display):
        floor = DEFAULT_MINIMUM_PT
    return PagePolicy(source, tuple(choices[:1] or ("portrait", "landscape")), margin, floor,
                      tuple(fields), pinned, fixed)


def frames(scene):
    if scene["page"].get("_title"):
        yield scene["page"]["_title"], 0.
    for item in (*scene["nodes"], *scene.get("groups", [])):
        yield item, 0. if item.get("kind") == "text" else HALF_STROKE
        for key in ("_textFrame", "_detailFrame", "_titleFrame"):
            if item.get(key):
                yield item[key], 0.
    for edge in scene["edges"]:
        for key in ("label", "_inlineLabel"):
            if edge.get(key):
                yield edge[key], 0.


def content_bounds(scene):
    """Return left, top, right, bottom in top-left scene coordinates."""
    xs, ys = [], []
    for box, extra in frames(scene):
        x, y = box["x"], box["y"]
        xs.extend((x-extra, x+box["w"]+extra))
        ys.extend((y-extra, y+box["h"]+extra))
    for edge in scene["edges"]:
        points = edge.get("routePoints", [])
        if points:
            left, top, right, bottom = connector_bounds(points)
            xs.extend((left, right))
            ys.extend((top, bottom))
    return min(xs), min(ys), max(xs), max(ys)


def connector_bounds(points):
    xs, ys = zip(*points)
    left, right = min(xs)-HALF_STROKE, max(xs)+HALF_STROKE
    top, bottom = min(ys)-HALF_STROKE, max(ys)+HALF_STROKE
    if len(points) >= 2:
        (a, b), (x, y) = points[-2:]
        length = math.hypot(x-a, y-b)
        if length:
            dx, dy = (x-a)/length, (y-b)/length
            for sign in (-1, 1):
                arrow_x = x-ARROW_LENGTH*dx + sign*ARROW_HALF_WIDTH*dy
                arrow_y = y-ARROW_LENGTH*dy - sign*ARROW_HALF_WIDTH*dx
                left, right = min(left, arrow_x), max(right, arrow_x)
                top, bottom = min(top, arrow_y), max(bottom, arrow_y)
    return left, top, right, bottom


def a4_options(work, original, config, *, measured_bounds=None):
    policy = config.page_policy
    left, top, right, bottom = measured_bounds if measured_bounds is not None else content_bounds(work)
    width, height = right-left, bottom-top
    margin = policy.margin
    options = []
    for orientation in policy.orientations:
        paper = paper_size(orientation)
        safe = [side - 2*margin for side in paper]
        dx, dy = ((paper[0]-width)/2-left, (paper[1]-height)/2-top) if not policy.pinned else (0., 0.)
        fits = (left+dx >= margin-TOLERANCE_IN and top+dy >= margin-TOLERANCE_IN
                and right+dx <= paper[0]-margin+TOLERANCE_IN and bottom+dy <= paper[1]-margin+TOLERANCE_IN)
        if fits:
            tier, ratio, page = "A4_" + orientation.upper(), 1., paper
        else:
            if policy.fixed_sheet or (policy.pinned and min(left, top) < -TOLERANCE_IN):
                continue
            dx, dy = (0., 0.) if policy.pinned else (max(0., -left), max(0., -top))
            page = (max(work["page"]["width"]+dx, right+dx), max(work["page"]["height"]+dy, bottom+dy))
            ratio = min(1., *(s/p for s, p in zip(safe, page)))
            if ratio >= 1.:
                continue  # A pinned object violates the safe area. Scaling cannot mask a hard conflict.
            tier = "OVERSIZED_SCALED"
        options.append(dict(orientation=orientation, tier=tier, a4_scale_ratio=ratio, page_size_in=list(page),
                            safe_area_in=safe, paper_size_in=list(paper), content_size_in=[width,height],
                            translation_in=[dx,dy],
                            overflow_x_in=(max(0., margin-left) + max(0., right-paper[0]+margin)
                                           if policy.pinned else max(0., width-safe[0])),
                            overflow_y_in=(max(0., margin-top) + max(0., bottom-paper[1]+margin)
                                           if policy.pinned else max(0., height-safe[1])), margin_in=margin))
    return options


def translate(scene, dx, dy, placement):
    if not (dx or dy):
        return
    seen = set()
    for box, _ in frames(scene):
        if id(box) not in seen:
            box["x"] += dx
            box["y"] += dy
            seen.add(id(box))
    for edge in scene["edges"]:
        edge["routePoints"] = [[x+dx, y+dy] for x,y in edge["routePoints"]]
    for row in placement.get("constraints", []):
        if row["field"] == "position":
            point = row["selected"]
            row["selected"] = dict(x=point["x"]+dx, y=point["y"]+dy)
            if row["status"] == "retained" and row["requested"] != row["selected"]:
                row.update(status="adjusted", reason="Centered the workflow on the selected A4 drawing page.")


def apply_page(work, original, placement, config, decision, *, measured_bounds=None):
    policy = config.page_policy
    if policy.is_a4:
        fit = next(o for o in a4_options(work, original, config, measured_bounds=measured_bounds)
                   if o["orientation"] == decision["orientation"])
        stable = all(math.isclose(a, b, rel_tol=0., abs_tol=TOLERANCE_IN)
                     for key in ("page_size_in", "translation_in", "content_size_in")
                     for a, b in zip(fit[key], decision[key]))
        if (decision["tier"] != fit["tier"] or not stable or
                not math.isclose(decision["a4_scale_ratio"], fit["a4_scale_ratio"], abs_tol=1.e-12)):
            raise GenerationError("PAGE_FIT_MISMATCH", "Final scene differs from selected page candidate.", "$.page")
        translate(work, *fit["translation_in"], placement)
        work["page"]["width"], work["page"]["height"] = fit["page_size_in"]
        fit.update({key: value for key, value in decision.items() if key not in fit})
        fit["output_scale_ratio"] = fit["a4_scale_ratio"]
    elif policy.source == "natural_canvas":
        l, t, r, b = measured_bounds if measured_bounds is not None else content_bounds(work)
        margin = policy.margin
        dx, dy = (0., 0.) if policy.pinned else (margin-l, margin-t)
        translate(work, dx, dy, placement)
        w, h = r+dx+margin, b+dy+margin
        if min(w, h) <= 0:
            raise GenerationError("PAGE_FIT_CONSTRAINT", "Natural canvas has invalid bounds.", "$.page")
        work["page"]["width"], work["page"]["height"] = w, h
        fit = dict(tier=None, orientation=None, page_size_in=[w,h], safe_area_in=None,
                   content_size_in=[r-l,b-t], overflow_x_in=None, overflow_y_in=None,
                   a4_scale_ratio=None, margin_in=margin, output_scale_ratio=1.,
                   display_target_mm=[None,None], anti_degradation_triggered=False, comparison=None,
                   translation_in=[dx,dy], decision_reason="Sized the canvas from routed content and margins.")
    else:
        w, h = work["page"]["width"], work["page"]["height"]
        target = [config.target_width_mm, config.target_height_mm]
        sizes = [mm/(MM_PER_INCH*value) for mm,value in zip(target,(w,h)) if mm is not None]
        l,t,r,b = measured_bounds if measured_bounds is not None else content_bounds(work)
        fit = dict(tier=None, orientation=None, page_size_in=[w,h], safe_area_in=None, content_size_in=[r-l,b-t],
                   overflow_x_in=None, overflow_y_in=None, a4_scale_ratio=None, margin_in=None,
                   output_scale_ratio=min(sizes, default=1.), display_target_mm=target,
                   anti_degradation_triggered=False, comparison=None, translation_in=[0.,0.],
                   decision_reason="Preserved the authored page or display dimensions.")
    bounds = content_bounds(work) if measured_bounds is None else [
        value + fit["translation_in"][i % 2] for i, value in enumerate(measured_bounds)]
    if policy.is_a4:
        scaled = fit["tier"] == "OVERSIZED_SCALED"
        fit.update(print_margin_in=policy.margin if scaled else 0.,
                   printable_area_in=fit["safe_area_in"] if scaled else fit["paper_size_in"],
                   print_scale_ratio=fit["a4_scale_ratio"],
                   scale_model="fit_whole_drawing_page_to_one_sheet" if scaled else "actual_size")
    else:
        fit.update(print_margin_in=None, printable_area_in=None, print_scale_ratio=None,
                   scale_model=("natural_canvas" if policy.source == "natural_canvas" else
                                "explicit_display" if any(v is not None for v in target) else "authored_drawing_size"))
    fit.update(policy_source=policy.source, explicit_override=bool(policy.constraints),
               explicit_constraints=list(policy.constraints), content_bounds_in=list(bounds),
               scaled_object="drawing_page", scaled_object_size_in=fit["page_size_in"],
               source_status="LEGAL", page_fit_status=("FITTED" if policy.is_a4 else
                                                      "NATURAL_CANVAS" if policy.source == "natural_canvas" else "EXPLICIT_TARGET"),
               scale_evidence="CALCULATED", verification={stage:"NOT_RUN" for stage in ("native","print","pdf")})
    return fit
