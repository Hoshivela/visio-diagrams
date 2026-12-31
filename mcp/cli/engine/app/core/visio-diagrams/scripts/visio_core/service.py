"""The public generation service shared by CLI, Python and compatibility commands."""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field, replace
import hashlib
import json
import os
import platform
import sys
from uuid import uuid4
from pathlib import Path
import shutil
import tempfile
from time import perf_counter
from xml.etree import ElementTree as ET
import zipfile

from .delivery_layout import check_workflow_alignment, diagnose, validate_target
from .containers import prepare
from .contracts import load, normalize, reject
from .edge_labels import measure_labels, ownership_ambiguous
from .errors import GenerationError
from .execution import Execution, SearchStop, _active, poll
from .layout import place, select_strategy
from .package_check import check_package
from .page_fit import PagePolicy, apply_page, make_policy
from .preview import check_preview, write_preview
from .resources import DEFAULT_FONT, resolve_stencil
from .scene import check_router_capacity, label_excess, route_quality, route_scene, scene_checks
from .text_layout import WindowsFont
from .vsdx_writer import write_vsdx

VERSION = "1.5.0rc16"


@dataclass(frozen=True)
class GenerationConfig:
    stencil: str | Path | None = None
    font_family: str | None = None
    color_fill: str = "spec"
    backend: str = "python"
    target_width_mm: float | None = None
    target_height_mm: float | None = None
    min_font_pt: float | None = None
    paper_orientation: str | None = None
    page_margin_in: float | None = None
    single_sheet: bool = False
    page_policy: PagePolicy | None = field(default=None, repr=False, compare=False)
    time_budget_seconds: float | None = None
    progress_jsonl: str | Path | None = None
    verify_delivery: bool = False


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def publish(staged, *, on_commit=None):
    """Publish the validation receipt last, rolling back only our own files."""
    published = []
    final_committed = False
    transfer = None
    items = list(staged)
    try:
        for index, (src, dest) in enumerate(items):
            poll()
            receipt = index == len(items) - 1
            source_id = src.stat()
            transfer = (dest, source_id)
            try:
                if os.name == "nt":
                    src.rename(dest)  # Windows fails when the destination exists.
                else:
                    os.link(src, dest)
            except PermissionError:
                # Some shared folders allow creation but disallow rename.
                transfer = None
                copied = None
                try:
                    with dest.open("xb") as stream:
                        copied = os.fstat(stream.fileno())
                        published.append((dest, copied))
                        with src.open("rb") as source:
                            while chunk := source.read(1024 * 1024):
                                poll()
                                stream.write(chunk)
                except KeyboardInterrupt:
                    if receipt and copied is not None and stream.closed:
                        try:
                            target_id = dest.stat()
                        except FileNotFoundError:
                            pass
                        else:
                            final_committed = os.path.samestat(copied, target_id) and target_id.st_size == source_id.st_size
                    raise
                final_committed = receipt
            else:
                published.append(transfer)
                final_committed = receipt
                transfer = None
        if on_commit:
            on_commit()
    except BaseException as error:
        if isinstance(error, KeyboardInterrupt):
            # The OS can complete a transfer before Python receives the signal.
            if transfer is not None:
                path, identity = transfer
                try:
                    moved = os.path.samestat(identity, path.stat())
                except FileNotFoundError:
                    moved = False
                if moved:
                    if not published or published[-1] != transfer:
                        published.append(transfer)
                    final_committed = receipt
            if final_committed:
                if on_commit:
                    on_commit()
                return
        for path, identity in reversed(published):
            try:
                if os.path.samestat(identity, path.stat()):
                    path.unlink()
            except FileNotFoundError:
                pass
        raise


def synchronize_execution(result, execution, *, timing_scope):
    if execution.progress_warning and execution.progress_warning not in result["diagnostics"]:
        result["diagnostics"].append(execution.progress_warning)
    result.setdefault("page_fit", {}).setdefault("search", {})["execution"] = execution.summary(timing_scope=timing_scope)


def cancel_before_commit(result, execution):
    if result["status"] == "FAILED":
        if execution:
            execution.finish_search("CANCELLED")
        result["diagnostics"].append({"code": "CANCELLED", "message": "Generation was cancelled before publication."})


def generate(description, output, *, config=None):
    """Return a JSON-serializable result. FAILED results always have empty artifacts."""
    config = config or GenerationConfig()
    run_id = uuid4().hex
    execution = Execution(run_id) if config.backend == "python" else None
    token = _active.set(execution)
    result = {"version": VERSION, "status": "FAILED", "backend": config.backend, "artifacts": {},
              "strategy": None, "checks": {}, "diagnostics": [], "visioAcceptance": "NOT_RUN",
              "visualReview": "NOT_RUN", "png": None,
              "identity": {"runId": run_id, "environment": {"os": platform.system(), "osVersion": platform.version(),
                                                           "python": sys.version.split()[0], "backend": config.backend}}}
    try:
        if execution:
            forbidden = set()
            if config.progress_jsonl is not None:
                output_path = Path(output)
                forbidden = {output_path.resolve(), *(output_path.with_suffix(s).resolve()
                            for s in (".svg", ".png", ".planned.json", ".validation.json"))}
                if isinstance(description, (str, Path)):
                    forbidden.add(Path(description).resolve())
            execution.initialize(config.time_budget_seconds, config.progress_jsonl, forbidden)
        elif config.backend == "com" and (config.time_budget_seconds is not None or config.progress_jsonl is not None):
            reject("EXECUTION_CONTROL_UNSUPPORTED", "The legacy COM backend does not support Python budget or progress options.",
                   "$.config.backend")
        from .semantic_layout import public_scope
        with public_scope(description,output,result):
            _generate(description, output, config, result, execution)
    except SearchStop as error:
        if execution:
            execution.finish_search(error.reason)
        result["diagnostics"].append({"code": error.reason,
                                      "message": "The generation deadline elapsed before a verified file could be published."})
    except KeyboardInterrupt:
        cancel_before_commit(result, execution)
    except GenerationError as error:
        result["diagnostics"].append(error.diagnostic)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError, zipfile.BadZipFile, ET.ParseError) as error:
        result["diagnostics"].append({"code": "GENERATION_FAILED", "message": str(error) or type(error).__name__})
    finally:
        if execution:
            execution.resume_candidates = None
        _active.reset(token)
    if execution:
        if result["status"] == "FAILED":
            if execution.stop_reason not in {"TIME_LIMIT", "CANCELLED", "NO_VALID_CANDIDATE"}:
                if execution.in_search:
                    execution.finish_search("ERROR")
                else:
                    execution.stop_reason = "ERROR"
            execution.incumbent = None
        try:
            try:
                execution.event("FINISH")
            finally:
                execution.close()
        except KeyboardInterrupt:
            cancel_before_commit(result, execution)
    if result["status"] == "FAILED":
        result["artifacts"] = {}
        if result["diagnostics"]:
            diagnostic = result["diagnostics"][-1]
            stage = result.pop("_stage", "input")
            if stage == "routing" and diagnostic["code"].startswith(("LABEL_", "TEXT_", "FONT_")):
                stage = "text"
            diagnostic.setdefault("stage", stage)
            result["page_fit"] = {"tier": None, "orientation": None, "a4_scale_ratio": None,
                                  "source_status": "NOT_PUBLISHED", "page_fit_status": "NO_OUTPUT",
                                  "readability_status": "NOT_ASSESSED", "decision_reason": diagnostic["message"],
                                  "verification": {s:"NOT_RUN" for s in ("native", "print", "pdf")}}
    else:
        result.pop("_stage", None)
    if execution:
        synchronize_execution(result, execution, timing_scope="CALL_TERMINAL")
    return result

def ambiguous_labels(work):
    return [edge_id for edge_id, quality in work["_labelOwnership"].items()
            if ownership_ambiguous(quality)]


def layout_focus(work, measured):
    receipt = work["_routingValidation"]
    constrained = []
    for edge_id in ambiguous_labels(work):
        constrained.extend((edge_id, work["_labelOwnership"][edge_id]["nearestOtherEdge"]))
    constrained.extend(edge["id"] for edge in work["edges"] if label_excess(edge, measured))
    constrained.extend(edge_id for pair in receipt["crossingEdgePairs"] for edge_id in pair)
    constrained.extend(receipt["detourEdges"])
    return list(dict.fromkeys(constrained))


def spacing_candidates(work, placement, focus, measured, strategy, direction, *, failed):
    ranks = placement["layers"]
    edges = {edge["id"]: edge for edge in work["edges"]}
    edge = edges[focus[0]]
    sizes = Counter(ranks.values())
    cross = {}
    if strategy == "layered":
        axis, dim, xy = ("y", "h", 1) if direction == "down" else ("x", "w", 0)
        for edge_id in focus:
            active = edges[edge_id]
            first, last = ranks[active["from"]], ranks[active["to"]]
            points = [p[xy] for p in active.get("routePoints", ())]
            lo, hi = (min(points), max(points)) if points else (float("inf"), -float("inf"))
            for node in work["nodes"]:
                rank = ranks[node["id"]]
                in_span = first <= rank <= last or (node[axis] <= hi and node[axis] + node[dim] >= lo)
                if sizes[rank] > 1 and in_span:
                    cross[rank] = .50
    # An across-layer adjustment can leave the length and position of every
    # unaffected layer interval unchanged.
    if cross and not failed:
        yield {}, cross, None
    yield from approach_spacing(edge, ranks, sizes, measured, strategy, direction)

    if not failed and cross:
        # A crowded, crossing corridor can also benefit from reversing one
        # affected sibling order. Compare at most two of these alternatives.
        last = max(ranks[edges[item]["to"]] for item in focus)
        first = min(ranks[edges[item]["from"]] for item in focus)
        nearby = [e for e in work["edges"] if first <= ranks[e["from"]] < ranks[e["to"]] <= last]
        demanding = max(nearby, key=lambda e: max((m["width"] for m in measured.get(e["id"], ())), default=0))
        gaps, siblings, _ = next(approach_spacing(demanding, ranks, sizes, measured, strategy, direction))
        for rank in sorted(cross)[:2]:
            yield gaps, siblings, rank


def approach_spacing(edge, ranks, sizes, measured, strategy, direction):
    head, tail = ranks[edge["from"]], ranks[edge["to"]]
    variants = measured.get(edge["id"], ())
    counts = [item["text"].count("\n") for item in variants]
    allowed = min(counts, default=0) + 1
    axis = "width" if direction == "right" else "height"
    demand = min((item[axis] for item, count in zip(variants, counts) if count <= allowed), default=.34)
    delta = max(.33, min(.90, demand * .65))
    siblings = {rank: .30 for rank in (head, tail) if strategy == "layered" and sizes[rank] > 1}
    yield {tail - 1: delta}, siblings, None
    yield {tail - 1: delta * 2}, siblings, None


def resolve(original, layout, strategy, compatible, font, config, result, execution=None):
    from .layout import layers
    from .page_candidates import PageCandidates
    from .search import solve

    if strategy == "intent":
        from .layout_intent import current_intent
        intent = current_intent()
        if intent is not None:
            from .prototype_layout import resolve_prototype
            font.avoid_orphans = True
            return resolve_prototype(original, layout, font, config, result, intent, execution=execution)
        from .intent_layout import resolve_intent
        font.avoid_orphans = True
        return resolve_intent(original, layout, font, config, result, execution=execution)
    policy = getattr(config, "page_policy", None)
    if compatible:
        if execution:
            execution.start_search()
            execution.set_stage("layout")
        work = prepare(original)
        set_fill(work, config.color_fill)
        if execution:
            execution.set_stage("routing")
        work, router = route_scene(work, font, compatible=True, page_policy=policy)
        placement = {}
        if policy and policy.is_a4:
            scene_checks(work, original, compatible=True)
            pool = PageCandidates(original, config)
            page = pool.consider(work, placement, router, 1)
            _, _, placement["pageDecision"] = pool.choose()
            placement.update(attempts=[{"pageCandidate": page}],
                             selection={"attemptCount": 1, "selectedAttempt": 1, "candidateLimit": 1})
        if execution:
            execution.check()
            execution.guard = "NOT_APPLICABLE"
            execution.update("c01", False)
            execution.finish_search("COMPLETED")
        return work, placement, router

    movable = layout["mode"] == "auto"
    target = movable and ((policy and policy.is_a4) or config.target_width_mm is not None
                          or config.target_height_mm is not None)
    if execution:
        execution.set_stage("text")
    measured = measure_labels(original["edges"], font)
    columns = layers(original["nodes"], original["edges"])[0] if target else {}
    dirs = [layout["direction"]]
    if policy and policy.is_a4 and movable and not layout.get("_directionExplicit", True) and layout["strategy"] == "auto":
        dirs.append("right" if dirs[0] == "down" else "down")

    def recipe(direction, chosen, main, cross, reverse=None, *, reason=None):
        metadata = {"family": "straight" if movable else "positioned", "direction": direction if movable else None,
                    "extraLayerGapIn": main, "extraSiblingGapIn": cross}
        if reverse is not None:
            metadata["reversedLayer"] = reverse
        if reason:
            metadata["repair"] = reason

        def build(trial):
            work, placement = place(original, dict(layout, direction=direction), chosen, font, measured,
                                    main, cross, reverse)
            if movable:
                placement.update(direction=direction, strategy=chosen)
            return work, placement
        return metadata, build

    pending = []
    for direction in dirs:
        chosen = strategy if direction == layout["direction"] else select_strategy(original, dict(layout, direction=direction))[0]
        pending.append(recipe(direction, chosen, {}, {}))
        if target:
            ranks = {rank: -.35 for rank in range(max(columns))}
            peers = {k: -.4 for k, row in columns.items() if len(row) > 1 and chosen == "layered"}
            if ranks or peers:
                pending.append(recipe(direction, chosen, ranks, peers))

    def repair(trial, work, placement, error):
        key = error.diagnostic.get("details", {}).get("edgeId")
        if not key:
            return None
        direction, chosen = placement["direction"], placement["strategy"]
        gaps = spacing_candidates(work, placement, [key], measured, chosen, direction, failed=True)
        return recipe(direction, chosen, *next(gaps), reason={"reason": error.diagnostic["code"], "edgeId": key})

    work, placement, router = solve(original, config, result, font, measured, pending,
                                    execution=execution, repair=repair if movable else None)
    if movable:
        main, cross = placement["extraLayerGapIn"], placement["extraSiblingGapIn"]
        if main or cross:
            compact = any(v < 0 for v in (*main.values(), *cross.values()))
            result["diagnostics"].append({"code": "AUTO_SPACING_REDUCED" if compact else "AUTO_SPACING_INCREASED",
                                          "severity": "info", "message": "Adjusted the measured spacing.",
                                          "extraLayerGapIn": main, "extraSiblingGapIn": cross})
    return work, placement, router

def _generate(description, output, config, result, execution):
    if config.backend not in ("python", "com"):
        reject("BACKEND_UNKNOWN", "Expected python or the legacy com backend", "$.config.backend")
    poll()
    validate_target(config, allow_paper=True)
    source = load(description, identity=result["identity"])
    original, layout, compatible = normalize(source, legacy_com=config.backend == "com")
    poll()
    requested_count = original.get("page", {}).get("splitCount")
    if config.single_sheet and requested_count is not None and requested_count > 1:
        reject("PAGINATION_POLICY_CONFLICT", "single_sheet conflicts with the requested page count", "$.page.splitCount")
    layout["_directionExplicit"] = "direction" in source.get("layout", {})
    config = replace(config, page_policy=make_policy(original, config))
    from .pagination import can_paginate as _can_pag
    if requested_count is not None and requested_count > 1 and not _can_pag(original, layout, compatible, config):
        reject("PAGINATION_UNSUPPORTED", "The requested page count is incompatible with this layout or fixed geometry.", "$.page.splitCount")
    if not compatible:
        check_router_capacity(original, paginatable=_can_pag(original, layout, compatible, config))
    if config.color_fill not in ("spec", "on", "off"):
        reject("COLOR_MODE_UNKNOWN", "Expected spec, on or off", "$.config.color_fill")
    result["checks"]["input"] = {"status": "PASS", "schema": "legacy-geometry" if compatible else source["schema"]}
    result["_stage"] = "output"
    output = Path(output)
    if output.suffix.lower() != ".vsdx":
        reject("INVALID_OUTPUT", "Output path must end in .vsdx", output)
    # Resolve the parent only, to reject rather than follow an existing target symlink.
    output = output.parent.resolve() / output.name
    preview_suffix = ".png" if config.backend == "com" else ".svg"
    targets = {"vsdx": output, "preview": output.with_suffix(preview_suffix),
               "scene": output.with_suffix(".planned.json"), "report": output.with_suffix(".validation.json")}
    for path in targets.values():
        if os.path.lexists(path):
            reject("OUTPUT_EXISTS", f"Refusing to overwrite {path}", path)
    result["_stage"] = "strategy"
    if layout["mode"] == "intent":
        strategy, rejected = "intent", {}
    else:
        strategy, rejected = ("positioned", {}) if compatible else select_strategy(original, layout)
    result["strategy"] = {"layout": strategy, "direction": None if strategy == "positioned" else layout["direction"],
                          "rejected": rejected}
    result["_stage"] = "resources"
    if execution:
        execution.set_stage("resources")
    family = DEFAULT_FONT if config.font_family is None else config.font_family
    with WindowsFont(family) as font:
        result["resources"] = {"requestedFontFamily": font.requested, "fontFamily": font.family,
                               "fontAliases": list(font.aliases), "measurement": "Windows GDI"}
        if config.backend == "com":
            from .compat import generate_com
            generate_com(original, config, font, targets, result)
            result.pop("_stage", None)
            return
        stencil = resolve_stencil(config.stencil or original["page"].get("stencilPath"))
        result["resources"]["stencil"] = result["stencil"] = str(stencil)
        layout_source = original
        if config.page_policy.is_a4 and config.page_policy.fixed_sheet and not compatible:
            # Exact A4 dimensions constrain the published sheet. Explore natural
            # geometry first, without treating the paper edge as a routing lane.
            layout_source = dict(original, page={k:v for k,v in original["page"].items() if k not in ("width", "height")})
        from .pagination import (
            assess_single_a4_feasibility,
            can_paginate,
            paginate_and_generate,
            single_routed_page_satisfies_a4,
        )
        eligible_split = can_paginate(layout_source, layout, compatible, config)
        if requested_count is not None and requested_count > 1 and not eligible_split:
            reject("PAGINATION_UNSUPPORTED", "The requested page count is incompatible with this layout or fixed geometry.", "$.page.splitCount")
        feasibility = None
        if eligible_split:
            if execution:
                execution.start_search()
                execution.set_stage("text")
            feasibility = assess_single_a4_feasibility(layout_source, layout, font, config)
            if requested_count is not None and requested_count > 1:
                paginate_and_generate(layout_source, layout, output, config, font, result, execution,
                                      trigger_reason="EXPLICIT_PAGE_COUNT", feasibility_evidence=feasibility,
                                      requested_count=requested_count)
                return
            if not feasibility["feasible"]:
                paginate_and_generate(
                    layout_source, layout, output, config, font, result, execution,
                    trigger_reason="SINGLE_A4_CAPACITY_IMPOSSIBLE_AT_MIN_FONT",
                    feasibility_evidence=feasibility,
                )
                return
        # Explicit paper comparison and authorized pagination keep their original
        # scheduling guarantees. Native final-file acceptance applies to the
        # normal single-canvas candidate search only.
        if execution:
            execution.probe_first_candidate = bool(config.verify_delivery and not compatible
                                                    and not eligible_split and not config.page_policy.is_a4)
        initial = deepcopy(result) if execution and execution.probe_first_candidate else None
        while True:
            try:
                work, placement, router = resolve(layout_source, layout, strategy, compatible, font, config, result, execution=execution)
            except GenerationError as err:
                if (eligible_split and feasibility and feasibility["bestRawScaleRatio"] < 1.45
                        and err.diagnostic.get("code") in {"ROUTE_UNAVAILABLE", "LABEL_NO_SPACE", "PORT_CAPACITY"}):
                    if execution:
                        execution.check()
                    paginate_and_generate(
                        layout_source, layout, output, config, font, result, execution,
                        trigger_reason=f"SINGLE_PAGE_{err.diagnostic['code']}",
                        feasibility_evidence=feasibility,
                    )
                    return
                raise
            if eligible_split:
                tentative_decision = placement.get("pageDecision")
                ok_single, post_verdict = single_routed_page_satisfies_a4(
                    work, tentative_decision, layout_source, config
                )
                if not ok_single:
                    paginate_and_generate(
                        layout_source, layout, output, config, font, result, execution,
                        trigger_reason=post_verdict["verdict"],
                        feasibility_evidence={**(feasibility or {}), "routedSinglePage": post_verdict},
                    )
                    return
            try:
                final = _finish_candidate(work, placement, router, source, original, strategy, layout, compatible,
                                          font, config, targets, stencil, result, execution)
            except GenerationError as error:
                if execution and config.verify_delivery and result.get("_stage") == "scene":
                    execution.record_scene_failure(work, error, search_key=execution.selected_search_key,
                                                   candidate_id=execution.incumbent)
                if not execution or not execution.resume_candidates or result.get("_stage") != "scene":
                    raise
                final = False
                result["earlyAcceptance"] = {
                    "mechanism": "EARLY_ACCEPT", "decision": "CONTINUE", "candidateId": execution.incumbent,
                    "gateStatus": "NOT_RUN", "sceneFailure": error.diagnostic,
                }
            if final:
                if execution:
                    execution.resume_candidates = None
                return
            # The candidate was staged privately and failed its real gate. Resume
            # the same search queue inside this font/request lifetime. No failed
            # drawing was published and the original wall-clock deadline remains.
            evidence = result["earlyAcceptance"]
            retained = result.get("diagnosticCandidates", [])
            native_history = result.get("nativeCandidateHistory", [])
            result.clear()
            result.update(initial)
            result["earlyAcceptance"] = evidence
            result["diagnosticCandidates"] = retained
            result["nativeCandidateHistory"] = native_history


def retain_failed_candidate(staged, native_dir, output, scene, gate, scene_key, result, execution):
    """Retain this request's actual failed files without publishing success artifacts."""
    folder = output.parent / (output.stem + ".diagnostics") / result["identity"]["runId"] / scene_key
    if folder.exists():
        if (folder / "gate.json").read_bytes() == json_bytes(gate):
            return
        # A later completed check must not be hidden by an earlier incomplete
        # observation of identical graphics. Preserve its distinct evidence too.
        evidence_key = hashlib.sha256(json_bytes(gate)).hexdigest()[:16]
        folder = folder.with_name(scene_key + "-" + evidence_key)
        if folder.exists():
            return
    folder.mkdir(parents=True)
    files = {}
    try:
        for kind in ("vsdx", "scene", "preview"):
            target = folder / staged[kind].name
            shutil.copy2(staged[kind], target)
            files[kind] = {"file": target.name, "sha256": sha(target)}
        if native_dir.exists():
            shutil.copytree(native_dir, folder / "native")
            for path in sorted((folder / "native").rglob("*")):
                if path.is_file():
                    files[path.relative_to(folder).as_posix()] = {"file": path.relative_to(folder).as_posix(), "sha256": sha(path)}
        (folder / "gate.json").write_bytes(json_bytes(gate))
        native = gate.get("nativeEvidence", {})
        (folder / "native-receipt.json").write_bytes(json_bytes(native))
        manifest = {"status": "DIAGNOSTIC_ONLY_NOT_DELIVERABLE", "sceneKey": scene_key,
                    "runId": result["identity"]["runId"], "candidateId": execution.incumbent if execution else None,
                    "searchSceneKey": execution.selected_search_key if execution else None,
                    "gateStatus": gate["status"], "files": files,
                    "remainingSeconds": max(0., execution.deadline-execution.clock()) if execution else None,
                    "execution": execution.summary(timing_scope="FAILED_CANDIDATE_RETAINED") if execution else None,
                    "nativeEvidenceMissing": not bool(native),
                    "nativePreviewMissing": not any(p.suffix.lower()==".png" for p in folder.rglob("*")),
                    "defects": gate.get("defects", [])}
        (folder / "diagnostic.json").write_bytes(json_bytes(manifest))
        result.setdefault("diagnosticCandidates", []).append({"sceneKey": scene_key, "folder": str(folder),
            "vsdxSha256": files["vsdx"]["sha256"], "gateStatus": gate["status"]})
    except OSError as error:
        result["diagnostics"].append({"code": "DIAGNOSTIC_RETENTION_FAILED", "message": str(error), "folder": str(folder)})


def finish_plan(work, placement, router, original, strategy, layout, compatible,
                font, config, result, execution):
    """Finalize page geometry and checks before either writer consumes the scene."""
    if strategy != "positioned":
        result["strategy"]["direction"] = placement.get("direction", layout["direction"])
        if placement.get("strategy") and placement["strategy"] != strategy:
            final_layout = dict(layout, direction=result["strategy"]["direction"])
            result["strategy"]["layout"], result["strategy"]["rejected"] = select_strategy(original, final_layout)
    result["strategy"]["routing"] = router
    result["_stage"] = "scene"
    if execution:
        execution.set_stage("scene")
    decision = placement.pop("pageDecision", None)
    if work.get("_intentPlacement"):
        work["_intentPlacement"].pop("pageDecision", None)
    from .layout_intent import current_intent
    prototype_intent = current_intent()
    from .candidate_experiment import current as current_experiment
    experiment = current_experiment()
    if experiment and prototype_intent is not None:
        prototype_intent = experiment.intent(placement.get("_experimentalIntentFamily"), prototype_intent)
    before_prototype_feedback = deepcopy(work) if prototype_intent is not None else None
    if (not compatible and config.backend == "python" and not config.page_policy.is_a4
            and config.target_width_mm is None and config.target_height_mm is None
            and (prototype_intent is None or prototype_intent.protection_mode == "A")):
        from .scene import improve_label_space
        improve_label_space(work, original, font, execution)
    if prototype_intent is not None:
        from .intent_metrics import evaluate_intent, movement
        from .prototype_layout import validate_hard_scene, validate_hard_intent
        validate_hard_scene(work, original, layout)
        validate_hard_intent(work, prototype_intent)
        placement["finalFeedback"] = {"before":evaluate_intent(before_prototype_feedback, prototype_intent),
                                      "after":evaluate_intent(work, prototype_intent),
                                      "nodeChanges":movement(before_prototype_feedback, work)}
    work["page_fit"] = apply_page(work, original, placement, config, decision)
    if experiment and getattr(experiment,'spatial_acceptance',None):
        spatial=experiment.spatial_acceptance(work)
        result['checks']['semanticSpatial']=spatial
        if spatial['status']!='PASS':
            raise GenerationError('EXPERIMENT_SPATIAL_CONTRACT','Final page does not satisfy semantic spatial constraints',
                                  '$.layout.semantic',measurement=spatial)
    if experiment and getattr(experiment,'final_canvas_labels',False):
        from .final_canvas_label_recovery import audit as audit_final_labels
        rows, obstructions = audit_final_labels(work, execution.check if execution else lambda:None)
        work['_labelOwnership'] = rows
        result['checks']['finalCanvasLabels'] = {'obstructions':obstructions, 'count':len(rows)}
        if obstructions:
            raise GenerationError('PAGE_FIT_LABEL_OWNERSHIP', 'Final page label clearance failed',
                                  '$.page', obstructions=obstructions)
    if prototype_intent is not None and prototype_intent.region_constraints:
        from .region_extent import evaluate as evaluate_regions
        placement['regionAfterFeedback'] = evaluate_regions(work.get('groups',[]),prototype_intent.regions,prototype_intent.region_constraints)
    if prototype_intent is not None and placement.get("_intentReference"):
        from .intent_preservation import compare
        placement.setdefault("intentStages",{})["finalSelected"] = compare(placement["_intentReference"],work,prototype_intent,
            stage="final_selected",cause="final feedback and natural page fit")
    if not compatible and config.backend == "python":
        from .scene import improve_dashed_crossings
        improve_dashed_crossings(work, original)
    result["checks"]["scene"] = scene_checks(work, original, compatible=compatible)
    alignment = result["checks"]["workflowAlignment"] = check_workflow_alignment(work, original, placement)
    if alignment["status"] == "WARNING":
        result["diagnostics"].append({
            "code": "WORKFLOW_ALIGNMENT_FIXED_PAGE_FALLBACK", "severity": "warning", "stage": "layout",
            "message": "Aligned candidates failed on the fixed sheet. Review the listed frame differences.",
            "details": {"violations": [c for c in alignment["checks"] if c["status"] == "FAIL"],
                        "fixedPageIn": alignment["fixedPageIn"], "toleranceIn": alignment["toleranceIn"]}})
    result["deliveryLayout"] = diagnose(work, original, config, placement, font)
    finish_page_report(work, placement, result)

    if work.get("_routingValidation") and router != "legacy-groups":
        work["_routingValidation"].update(
            labelsPlaced=result["checks"]["scene"]["labels"],
            scope="Resolved orthogonal routes and label rectangles; see checks.scene")
    result["placement"] = placement
    result["layout"] = work.get("_localLayout")
    result["routing"] = work.get("_routingValidation")
    ambiguous = ambiguous_labels(work)
    if ambiguous:
        result["diagnostics"].append({"code": "LABEL_NEAR_OTHER_EDGE", "severity": "warning",
                                      "message": "A label is tied with or closer to a neighboring connector.",
                                      "edgeIds": ambiguous})
    result["unplannedEdges"] = sum(bool(edge.get("_legacySegment")) for edge in work["edges"])
    if result["unplannedEdges"]:
        result["diagnostics"].append({"code": "LEGACY_STRAIGHT_SEGMENTS", "severity": "info",
                                      "message": "Legacy port-to-port segments were retained and checked for crossings through other nodes.",
                                      "count": result["unplannedEdges"]})
    degraded = (result["layout"] or {}).get("status") == "DEGRADED"
    if degraded:
        result["diagnostics"].append({"code": "LAYOUT_PRESERVED", "severity": "warning",
                                      "message": result["layout"]["reason"]})
    return work


def _finish_candidate(work, placement, router, source, original, strategy, layout, compatible,
                      font, config, targets, stencil, result, execution):
    work = finish_plan(work, placement, router, original, strategy, layout, compatible,
                       font, config, result, execution)
    degraded = (result["layout"] or {}).get("status") == "DEGRADED"
    output = targets["vsdx"]
    result["_stage"] = "export"
    if execution:
        execution.set_stage("export")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="visio-core-", dir=output.parent) as directory:
        staged = {key: Path(directory) / target.name for key, target in targets.items()}
        result["masters"] = write_vsdx(work, staged["vsdx"], stencil, style_profile="B1_NATIVE_STABLE_V2")
        result["_stage"] = "package"
        if execution:
            execution.set_stage("package")
        result["structure"] = result["checks"]["vsdx"] = check_package(staged["vsdx"], work)
        candidate_ready = perf_counter()
        if execution:
            execution.set_stage("preview")
            synchronize_execution(result, execution, timing_scope="PRE_COMMIT")
        scene_bytes = json_bytes(work)
        scene_hash = hashlib.sha256(scene_bytes).hexdigest()
        staged["scene"].write_bytes(scene_bytes)
        write_preview(work, staged["preview"], scene_hash)
        result["checks"]["svg"] = check_preview(staged["preview"], work)
        poll()
        result["preview"] = {"kind": "GEOMETRY_SVG", "sceneSha256": scene_hash}
        result["sha256"] = sha(staged["vsdx"])
        result["hashes"] = {"vsdx": result["sha256"], "scene": scene_hash, "preview": sha(staged["preview"])}
        from .delivery_review import review_files
        from .execution import native_scene_key
        conditions = dict(kernelVersion=VERSION, styleProfile="B1_NATIVE_STABLE_V2", fontFamily=font.family,
                          min_font_pt=config.min_font_pt, target_width_mm=config.target_width_mm,
                          target_height_mm=config.target_height_mm, color_fill=config.color_fill,
                          desktop=config.verify_delivery, stencilSha256=sha(stencil))
        scene_key = native_scene_key(work, conditions)
        known = execution.native_results.get(scene_key) if execution else None
        if execution:
            execution.set_stage("native_gate")
        if known and known["state"] == "QUALITY_FAILED":
            result["deliveryGate"] = deepcopy(known["gate"])
            result["deliveryGate"]["deduplicated"] = True
            result["deliveryGate"]["repackagedSha256"] = result["sha256"]
        elif known and known["state"] == "INCOMPLETE" and known["attempts"] >= 2:
            reject("NATIVE_VERIFICATION_INCOMPLETE", "Two incomplete validations of this unchanged scene exhausted its request-local retries.", "$.deliveryGate")
        else:
            options = dict(deadline=execution.deadline, clock=execution.clock) if execution else {}
            result["deliveryGate"] = review_files(staged["vsdx"], source, staged["scene"],
                minimum_pt=config.min_font_pt, target_width_mm=config.target_width_mm,
                target_height_mm=config.target_height_mm, desktop=config.verify_delivery,
                color_fill=config.color_fill, evidence_dir=Path(directory)/"native-evidence", **options)
        gate = result["deliveryGate"]
        if config.verify_delivery and execution:
            if gate.get("deduplicated"):
                execution.pending_native_feedback.append(dict(known, searchSceneKey=execution.selected_search_key))
                execution.count("nativeDuplicateChecksAvoided")
            else:
                execution.record_native_result(work, gate, conditions=conditions,
                    search_key=execution.selected_search_key, candidate_id=execution.incumbent)
            result["nativeCandidateHistory"] = deepcopy(execution.native_history)
        if config.verify_delivery and not gate["deliverable"]:
            retain_failed_candidate(staged, Path(directory)/"native-evidence", output, work, gate,
                                    scene_key, result, execution)
        first_ready = result.get("earlyAcceptance", {}).get("candidateReady", candidate_ready)
        result["deliveryTiming"] = {"clock": "perf_counter", "candidateReady": first_ready,
                                    "gatePassed": perf_counter() if result["deliveryGate"]["deliverable"] else None}
        if execution and execution.resume_candidates is not None:
            gate = result["deliveryGate"]
            groups = {key: row["status"] for key, row in gate["groups"].items()}
            native = gate.get("nativeEvidence") or {}
            passed = (gate["status"] == "PASS" and gate["deliverable"]
                      and groups == dict.fromkeys(("G1", "G2", "G3", "G4", "G5"), "PASS")
                      and native.get("status") == "PASS"
                      and native.get("sourceSha256") == gate["sha256"] == result["sha256"])
            result["earlyAcceptance"] = {
                "mechanism": "EARLY_ACCEPT", "decision": "ACCEPT" if passed else "CONTINUE",
                "candidateId": execution.incumbent, "candidateSha256": gate["sha256"],
                "gateStatus": gate["status"], "groups": groups, "nativeSourceSha256": native.get("sourceSha256"),
                "candidateReady": candidate_ready, "gateFinished": perf_counter(),
                "completedAttemptsAtGate": execution.counts["attemptsStarted"],
                "defectCodes": [item["code"] for item in gate.get("defects", [])],
            }
            if not passed:
                return False
            execution.finish_search("EARLY_ACCEPT")
            synchronize_execution(result, execution, timing_scope="PRE_COMMIT")
        native = result["deliveryGate"].get("nativeEvidence")
        if native:
            result["visioAcceptance"] = (result["deliveryGate"]["groups"]["G5"]["status"]
                                         if native.get("status") != "PASS" else "PASS")
        if config.verify_delivery and not result["deliveryGate"]["deliverable"]:
            reject("DELIVERY_GATE_FAILED", "No candidate passed the complete delivery gate.", "$.deliveryGate",
                   status=result["deliveryGate"]["status"], sceneKey=scene_key)
        result["_stage"] = "publish"
        if execution:
            execution.set_stage("publish")
        artifacts = {key: str(path) for key, path in targets.items()}
        status = "DEGRADED" if degraded else "GENERATED"
        staged["report"].write_bytes(json_bytes({key: value for key, value in result.items() if key != "_stage"}
                                                 | {"status": status, "artifacts": artifacts}))
        def committed():
            result.update(status=status, artifacts=artifacts)

        publish(((staged[key], target) for key, target in targets.items()), on_commit=committed)
        result.pop("_stage", None)
        return True


def finish_page_report(work, placement, result):
    fit, delivery = work["page_fit"], result["deliveryLayout"]
    below = next((c["affected"] for c in delivery["conflicts"] if c["code"] == "EFFECTIVE_FONT_BELOW_TARGET"), [])
    fit.update(minimum_effective_pt=delivery["minimumEffectivePt"], target_font_pt=delivery["target"]["minimumPt"],
               readability_status=delivery["readabilityStatus"], below_target=below)
    attempts = placement.get("attempts", [])
    selection = placement.get("selection", {})
    fit.setdefault("search", {}).update(attempts=len(attempts) or 1, budget=selection.get("candidateLimit", len(attempts) or 1),
                                        failures=[dict(attempt=i, failure=t["failure"]) for i,t in enumerate(attempts,1)
                                                  if "failure" in t])
    result["page_fit"] = fit


def set_fill(work, color_fill):
    use_color = work["page"].get("colorFill", True) if color_fill == "spec" else color_fill == "on"
    if not use_color:
        for node in work["nodes"]:
            node["fill"] = "#FFFFFF"
        for group in work.get("groups", []):
            group["fill"] = "#FFFFFF"


