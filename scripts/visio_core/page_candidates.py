"""Compare only validated, fully routed page candidates in the allowed paper orientations."""
from dataclasses import dataclass

from .delivery_layout import text_runs
from .edge_labels import route_tracks, ownership_ambiguous
from .errors import GenerationError
from .page_fit import TOLERANCE_IN, content_bounds, paper_size
from .routing import route_statistics


MIN_EXTRA_BENDS = 4
BEND_INCREASE_PERCENT = 35
MIN_DETOUR_REDUCTION_PERCENT = 50
SCALE_EPSILON = 1e-12
PAGE_CRITERIA = ["readableWithoutSevereDetour", "oneToOneFit", "portraitWithQualityGuard", "maximumOversizedPrintScale",
                 "totalBends", "abnormalDetours", "extraTextWraps", "attemptOrder"]


def anti_degradation(portrait, landscape):
    """Use integer arithmetic at the strict percentage boundary, including zero bends."""
    delta = {k: portrait[k] - landscape[k] for k in ("total_bends", "abnormal_detours", "crossings")}
    bends, detours = delta["total_bends"], delta["abnormal_detours"]
    guard = {"no_extra_detours": detours >= 0, "no_extra_bends": bends >= 0}
    triggers = {
        "bends": bends >= MIN_EXTRA_BENDS and
                 (landscape["total_bends"] == 0 or 100 * bends > BEND_INCREASE_PERCENT * landscape["total_bends"]),
        # Count only the router's classified detour edges. Require elimination
        # or at least a halving of that count to call the improvement significant.
        "abnormal_detours": detours > 0 and 100 * detours >= MIN_DETOUR_REDUCTION_PERCENT * portrait["abnormal_detours"],
    }
    return {"use_landscape": all(guard.values()) and any(triggers.values()),
            "deltas_portrait_minus_landscape": delta, "triggers": triggers, "protections": guard}


@dataclass
class Candidate:
    result: tuple
    attempt: int
    option: dict
    metrics: dict
    meets_floor: bool = True

    @property
    def delivery_rank(self):
        return (not self.meets_floor, self.metrics.get("severe_detours", 0) if self.meets_floor else 0)

    @property
    def quality(self):
        return (self.metrics["total_bends"], self.metrics["abnormal_detours"],
                self.metrics["extra_text_wraps"], self.attempt)

    def summary(self):
        return {"attempt": self.attempt, **self.option, **self.metrics}


def better(candidate, incumbent):
    if incumbent is None:
        return True
    if candidate.delivery_rank != incumbent.delivery_rank:
        return candidate.delivery_rank < incumbent.delivery_rank
    first, second = candidate.option, incumbent.option
    if (first["tier"] == "OVERSIZED_SCALED") != (second["tier"] == "OVERSIZED_SCALED"):
        return first["tier"] != "OVERSIZED_SCALED"
    gain = first["a4_scale_ratio"] - second["a4_scale_ratio"]
    if abs(gain) > SCALE_EPSILON:
        return gain > 0
    return candidate.quality < incumbent.quality


def a4_route_bounds(work, policy):
    """Optimistic fit for this geometry after removing all connectors and edge labels."""
    left, top, right, bottom = content_bounds(dict(work, edges=[]))
    width, height = right - left, bottom - top
    # A centered box can extend by the sheet-fit tolerance at both ends.
    # Ignoring pins and the drawing-page extent can only raise this upper bound.
    ratios = []
    for orientation in policy.orientations:
        paper_w, paper_h = paper_size(orientation)
        allowance = 2 * (TOLERANCE_IN - policy.margin)
        ratios.append(min(1., (paper_w + allowance) / width, (paper_h + allowance) / height))
    scale = max(ratios)
    smallest = min((pt for _, _, _, pt in text_runs(work)), default=None)
    return {"maxScaleRatio": scale, "maxEffectivePt": smallest * scale if smallest is not None else None}


def metrics(work):
    edges = work["edges"]
    routing = work.get("_routingValidation", {})
    if not {"totalBends", "detourEdges", "crossings"} <= routing.keys():
        routing = route_statistics(edges, {n["id"]: n for n in work["nodes"]}, route_tracks(edges))
    wrapped = 0
    for obj in [work["page"], *work["nodes"], *edges, *work.get("groups", [])]:
        for field, source in (("text", "sourceText"), ("title", "sourceTitle"), ("detail", "sourceDetail")):
            if source in obj:
                wrapped += max(0, obj.get(field, "").count("\n") - obj[source].count("\n"))
    severe = ({"severe_detours": len(routing["routeQuality"]["severeDetours"])}
              if "routeQuality" in routing else {})
    return {**severe, "total_bends": routing["totalBends"], "crossings": routing["crossings"],
            "abnormal_detours": len(routing["detourEdges"]), "detour_edges": routing["detourEdges"],
            "extra_text_wraps": wrapped}


class PageCandidates:
    """Retain the best routed result for each allowed orientation, using bounded memory."""
    def __init__(self, original, config):
        self.original = original
        self.config = config
        self.best = {}
        self.evaluated = {}
        self._retained = {}

    def evaluate(self, work, placement, router, attempt, *, measured_bounds=None):
        from .page_fit import a4_options
        ambiguous = [key for key, value in work.get("_labelOwnership", {}).items() if ownership_ambiguous(value)]
        if ambiguous:
            raise GenerationError("PAGE_FIT_LABEL_OWNERSHIP", "Another connector is tied with or closer to the label.",
                                  "$.edges", edges=ambiguous)
        if placement.get("workflowAlignmentFallback"):
            raise GenerationError("PAGE_FIT_ALIGNMENT", "A relaxed alignment cannot qualify for A4 selection.",
                                  "$.layout")
        options = a4_options(work, self.original, self.config, measured_bounds=measured_bounds)
        if not options:
            raise GenerationError("PAGE_FIT_CONSTRAINT", "No allowed page placement preserves the explicit geometry.",
                                  "$.page")
        quality = metrics(work)
        minimum = self.config.page_policy.minimum if self.config else None
        smallest = min((pt for _, _, _, pt in text_runs(work)), default=None) if minimum is not None else None
        candidates = [Candidate((work, placement, router), attempt, option, quality,
                                smallest is None or smallest * option["a4_scale_ratio"] + 1e-8 >= minimum)
                      for option in options]
        return candidates, {"metrics": quality, "paper_options": options}

    def retain(self, key, candidates):
        """Replace one geometry's accepted local best and rebuild both paper winners."""
        self._retained[key] = candidates
        self.best.clear()
        self.evaluated.clear()
        for candidates in self._retained.values():
            for candidate in candidates:
                direction = candidate.option["orientation"]
                self.evaluated[direction] = self.evaluated.get(direction, 0) + 1
                if better(candidate, self.best.get(direction)):
                    self.best[direction] = candidate

    def consider(self, work, placement, router, attempt, route=None, *, measured_bounds=None):
        candidates, receipt = self.evaluate(work, placement, router, attempt, measured_bounds=measured_bounds)
        self.retain(attempt, candidates)
        return receipt

    def choose(self):
        if not self.best:
            raise GenerationError("PAGE_FIT_NO_CANDIDATE", "No legal routed candidate in this search budget.",
                                  "$.layout")
        portrait = self.best.get("portrait")
        landscape = self.best.get("landscape")
        first = portrait and portrait.option["tier"] == "A4_PORTRAIT"
        second = landscape and landscape.option["tier"] == "A4_LANDSCAPE"
        comparison = {
            "portrait": portrait.summary() if portrait else None,
            "landscape": landscape.summary() if landscape else None,
            "routed_evaluations": dict(self.evaluated),
            "thresholds": {"min_extra_bends": MIN_EXTRA_BENDS,
                           "bend_increase_percent_strictly_above": BEND_INCREASE_PERCENT,
                           "min_detour_reduction_percent": MIN_DETOUR_REDUCTION_PERCENT,
                           "oversized_scale_tolerance": SCALE_EPSILON},
        }
        switched = False
        if portrait and landscape and portrait.delivery_rank != landscape.delivery_rank:
            chosen = min((portrait, landscape), key=lambda item: item.delivery_rank)
            reason = "Selected the allowed page with the better readability and severe-detour result."
            comparison["delivery_rank_selection"] = chosen.option["orientation"]
        elif first and second:
            guard = anti_degradation(portrait.metrics, landscape.metrics)
            comparison.update(guard)
            switched = guard["use_landscape"]
            chosen = landscape if switched else portrait
            reason = ("Both fit 1:1; landscape meets the anti-degradation threshold and protections."
                      if switched else "Both fit 1:1; portrait retains priority.")
        elif first or second:
            chosen = portrait if first else landscape
            reason = ("Portrait fits 1:1." if first else
                      "Landscape fits 1:1; no allowed portrait candidate met the 1:1 conditions in this search.")
        else:
            chosen = portrait or landscape
            if landscape and better(landscape, chosen):
                chosen = landscape
            reason = ("No allowed 1:1 candidate in the search budget. Selected the largest available "
                      "single-sheet scale, breaking ties by route and text quality.")
        decision = {**chosen.option, "selected_attempt": chosen.attempt, "anti_degradation_triggered": switched,
                    "decision_reason": reason, "comparison": comparison}
        return chosen.result, chosen.attempt, decision

