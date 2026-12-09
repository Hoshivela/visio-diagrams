"""Fair scheduling of complete geometry and routing attempts for the Python backend."""
from collections import deque
from copy import deepcopy
import hashlib
import json

from .delivery_layout import (SELECTION_CRITERIA, check_workflow_alignment, diagnose,
                              selection_metrics, text_runs)
from .edge_labels import label_space, nearest_track, route_tracks, ownership_ambiguous, ownership_class
from .errors import GenerationError
from .execution import Execution, SearchStop, native_scene_key
from .page_candidates import PAGE_CRITERIA, SCALE_EPSILON, PageCandidates, a4_route_bounds
from .scene import improve_label_space, prepare_route, route_quality, route_trial, scene_checks
from .routing import BEND_COST
from .geometry import EPS

RETRYABLE = {"LABEL_NO_SPACE", "PORT_CAPACITY", "ROUTE_UNAVAILABLE", "ROUTE_SEARCH_LIMIT", "PARALLEL_TRACK_NO_SPACE",
             "PAGE_FIT_LABEL_OWNERSHIP", "PAGE_FIT_CONSTRAINT", "ROUTE_VERTEX_CONTACT"}
STRUCTURAL = {"INTENT_RANK_CYCLE", "INTENT_RANK_CONFLICT", "INTENT_CONTAINMENT_DEPTH",
              "INTENT_GROUP_CONTAINMENT", "LAYOUT_CYCLE"}


class EquivalentOrder(Exception):
    pass


def layer_priority_sets(work):
    """Choose existing Router priority sets from observed attribution defects."""
    records=work.get('_labelOwnership',{})
    ambiguous={edge_id for edge_id,row in records.items() if ownership_ambiguous(row)}
    neighbors={records[edge_id].get('nearestOtherEdge') for edge_id in ambiguous}
    neighbors.discard(None)
    return [x for x in (ambiguous,neighbors) if x]


def scene_key(work, placement, measured, policy, font):
    """Use actual prepared input, including spaces which are not node geometry."""
    rules = {key: placement.get(key) for key in
             ("direction", "readingBands", "blockRanks", "memberRanks", "workflowAlignmentFallback")}
    paper = vars(policy) if policy else None
    # Per-request only. The font choice and fixed algorithm constants remain unchanged here.
    return hashlib.sha256(json.dumps((work, rules, measured, paper, font.family), sort_keys=True,
                                      ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def meets_target(work, original, config, placement, font, decision):
    if decision is None:
        return diagnose(work, original, config, placement, font)["readabilityStatus"] == "MEETS_TARGET"
    floor, scale = config.page_policy.minimum, decision["a4_scale_ratio"]
    points = [pt for _, _, _, pt in text_runs(work)]
    return bool(floor is not None and points and min(points) * scale + 1e-8 >= floor)


def solve(original, config, result, font, measured, recipes, *, execution=None, repair=None,
          recover=None, unavailable=None):
    """Build scenes once, then compare verified routes within each geometry."""
    from .service import set_fill

    if execution is not None and execution.resume_candidates is not None:
        resume = execution.resume_candidates
        execution.resume_candidates = None
        return resume()

    if execution is None:
        execution = Execution(result.get("identity", {}).get("runId"))
        execution.initialize(None, None, ())
    policy = getattr(config, "page_policy", None)
    pool = PageCandidates(original, config) if policy and policy.is_a4 else None
    target = config.target_width_mm is not None or config.target_height_mm is not None
    execution.coverage = {"layout": [], "paper": {
        direction: "NOT_STARTED" for direction in policy.orientations} if pool else {}}
    if unavailable:
        execution.coverage["layout"].extend(unavailable)

    trials, geos, local = [], {}, {}
    from .layout_intent import current_intent
    experimental_intent = current_intent()
    from .candidate_experiment import current as current_experiment
    experiment = current_experiment()
    intent_reference = None
    representatives, repairs, other = deque(), deque(), deque()
    required = {}
    pending_routes = deque()
    pending_local_routes = deque()
    attempted_local = set()
    reason = "COMPLETED"
    last_error = None
    failures = []
    repaired = {}
    selected = None
    rejected_scenes = set()

    def search_key(work):
        return native_scene_key(work, {"font": font.family, "minimumPt": getattr(config, "min_font_pt", None),
                                      "targetWidthMm": config.target_width_mm,
                                      "targetHeightMm": config.target_height_mm,
                                      "colorFill": config.color_fill})

    def enqueue(recipe, *, required_first=False):
        meta, build = recipe
        key = (meta["family"], meta.get("direction"))
        trial = {**meta, "candidateId": f"c{len(trials)+1:02d}"}
        trials.append(trial)
        if required_first and key not in required:
            entry = {"family": key[0], "layoutDirection": key[1], "candidateId": trial["candidateId"],
                     "status": "NOT_STARTED"}
            required[key] = entry
            execution.coverage["layout"].append(entry)
            representatives.append((trial, build, entry))
        else:
            other.append((trial, build, None))
        return trial

    for recipe in recipes:
        enqueue(recipe, required_first=True)
    if not recipes:
        raise GenerationError("NO_LAYOUT_CANDIDATE", "No layout plan was available.", "$.layout")
    execution.counts["candidatesPlanned"] = len(trials)
    started = execution.clock()
    hard_layout = len(recipes) == 1 and recipes[0][0]["family"] == "positioned"
    complex_layout = len(original["edges"]) >= 20

    def attempt_share(mandatory):
        now = execution.clock()
        slots = max(1, len(representatives) + int(mandatory))
        allowance = max(.001, (execution.search_deadline - now) / slots)
        if execution.improvement_deadline is not None and mandatory:
            allowance = min(allowance, max(.001, (execution.improvement_deadline - now) / slots))
        if execution.probe_first_candidate and local:
            # FIX03's measured native gate took roughly 30 seconds. Stop optional
            # route work with 40 seconds left, leaving room for verification and
            # the existing closeout reserve; this does not extend either limit.
            allowance = min(allowance, max(.001, execution.deadline - now - 40.))
        if hard_layout:
            return allowance
        return min(55. if complex_layout else min(18., execution.budget * .45), allowance)

    def chosen():
        if pool:
            return pool.choose() if pool.best else None
        if local:
            item = min(local.values(), key=lambda x: (x.get("nativeState") == "INCOMPLETE", x["score"], x["index"]))
            return item["result"], item["index"], None
        return None

    def remember(state, work, router, quality, index):
        nonlocal selected
        placement = state["placement"]
        receipt = work["_routingValidation"]
        receipt["selectedAttempt"] = state["effective"]
        result_tuple = (work, deepcopy(placement), router)
        identity = search_key(work)
        if identity in rejected_scenes:
            state["trial"].setdefault("nativeRejectedScenes", []).append(identity)
            execution.count("nativeDuplicateScenesSkipped")
            return False
        if pool:
            pages, page_receipt = pool.evaluate(*result_tuple, index)
            state["trial"]["pageCandidate"] = page_receipt
            for page in pages:
                execution.coverage["paper"][page.option["orientation"]] = "EVALUATED"
        else:
            pages = None
        _, ambiguous, wrapped, detoured, bends, length = quality
        # One fewer corner can justify a modest length increase, not an
        # unbounded expansion of the entire diagram to simplify a few edges.
        route_score = (ambiguous, wrapped, detoured, length + BEND_COST * bends, bends, length)
        scoring_intent = state.get("experimentalIntent", experimental_intent)
        scoring_reference = state.get("intentReference", intent_reference)
        if scoring_intent is not None and scoring_intent.protection_mode == "C":
            from .intent_preservation import compare, rank
            trace = compare(scoring_reference, work, scoring_intent, stage="candidate_selection", cause="routed candidate")
            intent_rank = rank(trace)
            route_score = (ambiguous, *intent_rank, wrapped, detoured, length + BEND_COST * bends, bends, length)
            if scoring_intent.region_constraints:
                from .region_extent import evaluate as evaluate_regions
                region_checks=evaluate_regions(work.get('groups',[]),scoring_intent.regions,scoring_intent.region_constraints)
                route_score=(ambiguous,sum(not x['met'] for x in region_checks),
                             max((x['extentDeviation'] for x in region_checks),default=0.),
                             *intent_rank,wrapped,detoured,length+BEND_COST*bends,bends,length)
                state['trial']['regionSelection']={'criteria':['ownership','unmetRegionConstraints','regionDeviation','intent','routeQuality'],
                                                    'checks':region_checks}
            state["trial"]["intentSelection"] = {"order":["ambiguity","structure","space","readingOrder","aspect","movedNodes","movementIn","wrap","detours","routeCost"],
                                                "values":list(route_score),"trace":trace}
        score = route_score
        detours = receipt["routeQuality"]["severeDetours"]
        delivery_rank = (False, len(detours))
        if pool:
            delivery_rank = min(page.delivery_rank for page in pages)
        if not pool and target:
            report = diagnose(work, original, config, placement, font)
            below_target = report["readabilityStatus"] == "BELOW_TARGET"
            delivery_rank = (below_target, 0 if below_target else len(detours))
            score = selection_metrics(report, quality)
            state["trial"].update(displayScore=score, minimumEffectivePt=report["minimumEffectivePt"],
                                  belowTargetCount=report["belowTargetCount"])
        # Only compare fully checked scenes. A diagnosed detour must influence
        # the selected route as well as the decision whether to continue.
        route_rank = (delivery_rank, route_score)
        score = (delivery_rank, score)
        if pool:
            for option in policy.orientations:
                if execution.coverage["paper"][option] == "NOT_STARTED":
                    execution.coverage["paper"][option] = "EVALUATED_NO_OPTION"
        prev = local.get(index)
        if (prev is None or route_rank < prev["routeRank"]
                or prev.get("nativeState") == "INCOMPLETE" and identity != prev["sceneKey"]):
            local[index] = {"result": result_tuple, "quality": quality, "routeRank": route_rank,
                            "score": score, "index": index, "sceneKey": identity, "nativeState": "UNVERIFIED"}
            if pool:
                pool.retain(index, pages)
            state["trial"]["routeQuality"] = quality
            best, best_index, decision = chosen()
            new_selection = (best_index, id(best[0]))
            if selected != new_selection:
                selected = new_selection
                execution.update(trials[best_index - 1]["candidateId"],
                                 meets_target(best[0], original, config, best[1], font, decision),
                                 blockers=bool(best[0]["_routingValidation"]["routeQuality"]["severeDetours"]
                                               or local[best_index]["quality"][1]))
        return True

    def queue_repair(state, error, cause, *, completed=None):
        trial = state["trial"]
        if experiment and getattr(experiment,'local_route_labels',False) and cause=='ambiguous' and completed is not None:
            from .local_route_label import diagnose, actions
            diagnoses=diagnose(completed,original,measured)
            proposals=actions(completed,original,diagnoses)
            trial.setdefault('sharedNodeLabelDiagnostics',[]).append({'diagnoses':diagnoses,'proposalCount':len(proposals)})
            scheduled=[]
            for action in proposals:
                key=(action['localSignature'],action['edge'],action['sharedNode'],action['afterSide'])
                if key in attempted_local:
                    trial.setdefault('duplicateLocalWalks',[]).append(action)
                    continue
                attempted_local.add(key);scheduled.append(action)
                pending_local_routes.append((state,deepcopy(completed),action))
                if len(scheduled)>=6:break
            if scheduled:
                trial.setdefault('scheduledLocalRoutes',[]).extend(scheduled)
                return
        if (experiment and getattr(experiment,'layer_local_labels',False)
                and state.get('layerPriorityPending',0) and cause!='ambiguous'):
            trial.setdefault('deferredRepairReasons',[]).append({'cause':cause,'reason':'Finish diagnosed priority routes before changing geometry'})
            return
        if experiment and getattr(experiment,'layer_local_labels',False) and cause=='ambiguous' and completed is not None:
            if state.get('layerPriorityPending',0):
                trial.setdefault('deferredRepairReasons',[]).append({'cause':cause,'reason':'Evaluate diagnosed same-geometry priority routes first'})
                return
            if not state.get('layerPriorityScheduled'):
                priorities=layer_priority_sets(completed)
                state['layerPriorityScheduled']=True;state['layerPriorityPending']=len(priorities)
                trial['targetedPriorityRoutes']=[sorted(p) for p in priorities]
                for number,first in reversed(list(enumerate(priorities))):
                    pending_routes.appendleft((state,number,first,None))
                if priorities:return
        if (experimental_intent is not None and experimental_intent.protection_mode == "C"
                and trial.get("repair") and repairs):
            trial.setdefault("deferredRepairReasons",[]).append({"cause":cause,"reason":"Evaluate already queued alternatives first"})
            return
        family = (trial["family"], trial.get("direction"), cause)
        limit = 2 if cause in ("PARALLEL_TRACK_NO_SPACE", "LABEL_NO_SPACE") else 1
        if not repair or repaired.get(family, 0) >= limit or "work" not in state:
            return
        revision = repair(trial, completed if completed is not None else state["work"], state["placement"], error)
        if revision is not None:
            repaired[family] = repaired.get(family, 0) + 1
            revisions = revision if isinstance(revision, list) else [revision]
            for item in reversed(revisions):
                enqueue(item)
                repairs.appendleft(other.pop())
                execution.count("repairsPlanned")

    def next_route(state, order, error=None):
        if order >= 3:
            return
        if error is not None and error.diagnostic["code"] not in RETRYABLE:
            return
        route = local.get(state["index"])
        severe = route["result"][0]["_routingValidation"]["routeQuality"]["severeDetours"] if route else []
        if state.get("floorUnreachable"):
            # A shorter route cannot make these fixed frames readable. Keep
            # the normal route-order comparisons without adding port trials.
            severe = []
        if route is not None and not severe and route["quality"][1:4] == (0, 0, 0):
            return
        repair_axis = None
        if severe:
            worst = max(severe, key=lambda issue: issue["lengthIn"] - issue["directIn"])
            first = {worst["id"]}
            if order < 2:
                repair_axis = order
        elif order == 2:
            work = route["result"][0] if route else None
            first = set(work["_routingValidation"]["detourEdges"]) if work else set(state["failedEdges"])
            if not first:
                return
        else:
            first = ()
        pending = (state, order+1, first, repair_axis)
        best = chosen()
        if repair_axis is not None and best is not None and best[1] == state["index"]:
            pending_routes.appendleft(pending)
        else:
            pending_routes.append(pending)

    def dominated_retry(state):
        if not state.get("floorUnreachable") or state["index"] not in local:
            return False
        best = chosen()
        if best is None:
            return False
        _, index, decision = best
        if index == state["index"] or decision["tier"] != "OVERSIZED_SCALED":
            return False
        if any(item[0]["index"] == index for item in pending_routes):
            return False  # The incumbent's route and its paper scale could still change.
        bounds = state["trial"]["a4RouteBounds"]
        if bounds["maxScaleRatio"] + SCALE_EPSILON >= decision["a4_scale_ratio"]:
            return False
        state["trial"]["routeRetryPrunedBy"] = trials[index - 1]["candidateId"]
        execution.count("dominatedRouteRetriesSkipped")
        return True

    def order_callback(state, order, first, repair_axis):
        def register(keys):
            signature = (keys, repair_axis, tuple(sorted(first)) if repair_axis is not None else ())
            if signature in state["orders"]:
                raise EquivalentOrder
            state["orders"].add(signature)
            state["effective"] += 1
            execution.count("effectiveRouteAttempts")
            entry = {"order": order+1, "edgeOrder": list(keys)}
            if first and experiment and getattr(experiment,'layer_local_labels',False):
                entry['prioritizedEdges']=sorted(first)
            if repair_axis is not None:
                entry["detourRepair"] = {"edges": sorted(first), "portAxis": ("horizontal", "vertical")[repair_axis]}
            state["trial"]["routingAttempts"].append(entry)
        return register

    def run_attempt(state, order, first, entry, build=None, repair_axis=None):
        nonlocal last_error, intent_reference
        trial, index = state["trial"], state["index"]
        if first and state.get('layerPriorityPending',0):
            state['layerPriorityPending']-=1
        state["lastOrder"] = order
        route_count_before = len(trial["routingAttempts"])
        stage = "layout" if build else "routing"
        elapsed = execution.clock()
        experiment_started = None
        execution.begin_attempt(trial["candidateId"], f'{trial["candidateId"]}-r{order+1}',
                                share=attempt_share(entry is not None))
        state_key = "attemptsRejected"
        try:
            execution.set_stage(stage)
            if build:
                work, placement = build(trial)
                if experimental_intent is not None:
                    from .intent_preservation import snapshot, compare
                    active_intent = experiment.intent(trial["family"], experimental_intent) if experiment else experimental_intent
                    if experiment:
                        active_reference = placement.get("_intentReference") or snapshot(work)
                        placement["_experimentalIntentFamily"] = trial["family"]
                    else:
                        if intent_reference is None:
                            intent_reference = snapshot(work)
                        active_reference = intent_reference
                    state["experimentalIntent"] = active_intent
                    state["intentReference"] = deepcopy(active_reference)
                    placement["_intentReference"] = deepcopy(active_reference)
                    placement["intentStages"] = {
                        "initial": compare(active_reference,active_reference,active_intent,stage="initial",cause="initial group and macro plan"),
                        "beforeRouter": compare(active_reference,work,active_intent,stage="before_router",cause=trial.get("repair", "initial plan"))}
                work["_routingLayout"] = {k: placement[k] for k in ("readingBands", "direction")
                                          if k in placement and placement[k] is not None}
                set_fill(work, config.color_fill)
                if experiment:
                    experiment_started = experiment.started(trial)
                blockers, route_blockers = prepare_route(work, font, policy)
                key = scene_key(work, placement, measured, policy, font)
                if key in geos:
                    trial["sameGeometryAsAttempt"] = geos[key]
                    if entry:
                        earlier = trials[geos[key]-1]
                        entry["status"] = ("COMPLETE_ACCEPTED" if geos[key] in local
                                           else "ATTEMPT_LIMIT" if earlier.get("stopped")
                                           else "COMPLETE_REJECTED")
                    state_key = "attemptsSkipped"
                    return
                geos[key] = index
                if experiment and not experiment.preflight(work, placement, trial):
                    trial["duplicateExperimentGeometry"] = True
                    if entry: entry["status"] = "COMPLETE_REJECTED"
                    state_key = "attemptsSkipped"
                    return
                state.update(work=work, placement=placement, blockers=blockers, routeBlockers=route_blockers)
                if pool and policy.minimum is not None:
                    bounds = trial["a4RouteBounds"] = a4_route_bounds(work, policy)
                    maximum = bounds["maxEffectivePt"]
                    state["floorUnreachable"] = maximum is not None and maximum + 1e-8 < policy.minimum
                execution.count("geometriesPrepared")
            execution.set_stage("routing")
            if experiment and experiment_started is None:
                experiment_started = experiment.started(trial)
            if experiment:
                experiment.before_complete_route(trial)
            def budget_checkpoint():
                if experiment and experiment.complete_route_budget:
                    experiment.check_time()
                execution.check()
            work, router = route_trial(deepcopy(state["work"]), state["blockers"], state["routeBlockers"], measured,
                                       order % 3, page_policy=policy, first_edges=first, execution=execution,
                                       order_key=order_callback(state, order, first, repair_axis), repair_axis=repair_axis,
                                       on_routed=(lambda routed: experiment.complete_route_formed(trial,routed)) if experiment else None,
                                       budget_checkpoint=budget_checkpoint)
            trial_route = trial["routingAttempts"][-1]
            trial_route["searchStates"] = work["_routingValidation"]["searchStates"]
            execution.set_stage("candidate_checks")
            # On an unconstrained natural page, the existing bounded label-space
            # repair must run before native probing and candidate selection.
            # Its own checks keep fixed inputs, clearance and font sizes intact.
            if not pool and not target:
                prototype_intent = state.get("experimentalIntent", experimental_intent)
                before_feedback = deepcopy(work) if prototype_intent is not None else None
                if prototype_intent is None or prototype_intent.protection_mode == "A":
                    improve_label_space(work, original, font, execution)
                else:
                    work["_routingValidation"]["labelSpaceProtection"] = {"mode":prototype_intent.protection_mode,
                        "action":"preserve geometry and route bounded repair candidates when needed"}
                if prototype_intent is not None:
                    from .intent_metrics import evaluate_intent, movement
                    from .prototype_layout import validate_hard_scene, validate_hard_intent
                    from .intent_preservation import compare
                    validate_hard_scene(work, original, state["placement"]["hardLayout"])
                    validate_hard_intent(work, prototype_intent)
                    trial_route["layoutIntentFeedback"] = {"before":evaluate_intent(before_feedback, prototype_intent),
                        "after":evaluate_intent(work, prototype_intent), "nodeChanges":movement(before_feedback, work)}
                    state["placement"]["intentStages"]["afterLabelFeedback"] = compare(state.get("intentReference",intent_reference),work,prototype_intent,
                        stage="after_label_feedback",cause="global legacy label expansion" if prototype_intent.protection_mode=="A" else "bounded protected feedback")
            if experiment and getattr(experiment,'layer_local_labels',False):
                from .local_label_recovery import recover as recover_local_labels
                work,local_report=recover_local_labels(work,original,measured,checkpoint=budget_checkpoint)
                trial_route['localLabelRecovery']=local_report
            if experiment and getattr(experiment,'final_canvas_labels',False):
                from .final_canvas_label_recovery import recover as recover_final_labels
                work,final_report=recover_final_labels(work,original,measured,config,state['placement'],checkpoint=budget_checkpoint)
                trial_route['finalCanvasLabelRecovery']=final_report
            if experiment and experiment.complete_route_budget:
                experiment.routed(trial, work)
            if experiment and getattr(experiment,'spatial_acceptance',None):
                spatial=experiment.spatial_acceptance(work)
                trial_route['spatialAcceptance']=spatial
                if spatial['status']!='PASS':
                    raise GenerationError('EXPERIMENT_SPATIAL_CONTRACT','Required spans or alignments failed',
                                          '$.experimentalIntent',measurement=spatial)
            scene_checks(work, original, compatible=False)
            check_workflow_alignment(work, original, state["placement"])
            quality = route_quality(work, measured, work["_labelOwnership"])
            if experiment and not experiment.complete_route_budget:
                experiment.routed(trial, work)
            route_check = work["_routingValidation"]
            trial_route["severeDetourEdges"] = [row["id"] for row in route_check["routeQuality"]["severeDetours"]]
            trial_route["crossings"] = route_check["crossings"]
            execution.check()
            retained = remember(state, work, router, quality, index)
            trial_route["status"] = "ACCEPTED" if retained else "NATIVE_REJECTED_DUPLICATE"
            if entry:
                entry["status"] = "COMPLETE_ACCEPTED"
            state_key = "attemptsAccepted" if retained else "attemptsRejected"
            ambiguous = next((key for key, value in work["_labelOwnership"].items()
                              if ownership_ambiguous(value) and key in measured), None)
            if ambiguous:
                edge = next(e for e in work["edges"] if e["id"] == ambiguous)
                authored = next(e for e in original["edges"] if e["id"] == ambiguous)
                fixed = {n["id"] for n in state["work"]["nodes"] if n.get("fixed")}
                details = label_space(edge, authored, fixed, measured[ambiguous], ())
                feedback = GenerationError("LABEL_OWNERSHIP", "A completed candidate needs clearer label ownership",
                                           f"edge {ambiguous}.text", edgeId=ambiguous, labelSpace=details,
                                           qualityReason="OWNERSHIP_AMBIGUITY", completedCandidate=True,
                                           candidateId=trial["candidateId"], routeAttempt=order+1)
                queue_repair(state, feedback, "ambiguous", completed=work)
            next_route(state, order)
        except EquivalentOrder:
            state_key = "attemptsSkipped"
            next_route(state, order)
        except SearchStop as stop:
            state_key = "attemptsStopped"
            trial["stopped"] = stop.reason
            if entry:
                entry["status"] = "ATTEMPT_LIMIT" if stop.reason == "ATTEMPT_LIMIT" else "BUDGET_STOPPED"
            if stop.reason != "ATTEMPT_LIMIT":
                raise
            if "work" in state:
                next_route(state, order)
        except GenerationError as error:
            last_error = error
            trial.update(failure=error.diagnostic, stage=execution.stage)
            if len(trial["routingAttempts"]) > route_count_before:
                trial["routingAttempts"][-1].update(failure=error.diagnostic, stage=execution.stage)
            failures.append(error)
            if entry:
                entry["status"] = "COMPLETE_REJECTED"
            details = error.diagnostic.get("details", {})
            if details.get("edgeId"):
                state["failedEdges"].add(details["edgeId"])
            if details.get("trackConflict"):
                state["failedEdges"].update(details["trackConflict"].get("edges", ()))
            # Geometric repair consumes the same total quota and can be tried once per direction/family.
            queue_repair(state, error, error.diagnostic["code"])
            if "work" in state:
                next_route(state, order, error)
            if error.diagnostic["code"] in STRUCTURAL:
                raise
        finally:
            if experiment:
                experiment.finished(trial, experiment_started)
            trial.setdefault("attemptWallSeconds", []).append(execution.clock() - elapsed)
            execution.end_attempt(state_key)

    def run_geometry(item):
        trial, build, entry = item
        trial["routingAttempts"] = []
        index = trials.index(trial) + 1
        state = {"trial": trial, "index": index, "orders": set(), "effective": 0, "failedEdges": set()}
        # Experimental recipes may choose an existing router ordering as their
        # first bounded trial. Ordinary recipes retain their original order.
        initial_order = trial.get("initialRoutingOrder", 0)
        if type(initial_order) is not int or not 0 <= initial_order <= 2:
            raise GenerationError("ROUTE_ORDER_INVALID", "Initial routing order must be 0, 1 or 2", "$.layout")
        run_attempt(state, initial_order, (), entry, build)
        if "work" in state:
            states[index] = state

    def run_local_route(state, completed, action):
        """Change one diagnosed connector, count its full scene, then relabel globally."""
        nonlocal last_error
        from .edge_labels import place_labels
        from .local_route_label import replan
        from .text_layout import source_text
        trial,index=state['trial'],state['index']
        elapsed=execution.clock();started=None;state_key='attemptsRejected'
        execution.begin_attempt(trial['candidateId'],f"{trial['candidateId']}-local-{len(trial['routingAttempts'])+1}",
                                share=attempt_share(False))
        trial_route={'order':'local','localAction':deepcopy(action)}
        trial['routingAttempts'].append(trial_route)
        state['effective']+=1
        try:
            execution.set_stage('routing')
            if experiment:
                started=experiment.started(trial)
                experiment.before_complete_route(trial)
            def checkpoint():
                if experiment and experiment.complete_route_budget:experiment.check_time()
                execution.check()
            work,detail=replan(completed,original,measured,state['routeBlockers'],action,checkpoint=checkpoint)
            trial_route['localResult']=detail
            if work is None:
                trial_route['status']=detail['status']
                return
            if experiment:
                experiment.complete_route_formed(trial,work)
            execution.set_stage('labels')
            authored={e['id']:e for e in original['edges']}
            for edge in work['edges']:
                spec=authored[edge['id']]
                edge['text']=source_text(spec.get('text',''))
                edge.pop('sourceText',None)
                if not spec.get('label'):
                    edge.pop('label',None);edge.pop('_inlineLabel',None)
            work['_labelOwnership']=place_labels(work,None,state['blockers'],measured,compatible=False,
                authored_edges=original['edges'],checkpoint=checkpoint,observe=execution.count)
            if experiment and getattr(experiment,'layer_local_labels',False):
                from .local_label_recovery import recover as recover_local_labels
                work,local_report=recover_local_labels(work,original,measured,checkpoint=checkpoint)
                trial_route['localLabelRecovery']=local_report
            if experiment and getattr(experiment,'final_canvas_labels',False):
                from .final_canvas_label_recovery import recover as recover_final_labels
                work,final_report=recover_final_labels(work,original,measured,config,state['placement'],checkpoint=checkpoint)
                trial_route['finalCanvasLabelRecovery']=final_report
            if experiment and experiment.complete_route_budget:
                experiment.routed(trial,work)
            if experiment and getattr(experiment,'spatial_acceptance',None):
                spatial=experiment.spatial_acceptance(work);trial_route['spatialAcceptance']=spatial
                if spatial['status']!='PASS':
                    raise GenerationError('EXPERIMENT_SPATIAL_CONTRACT','Required spans or alignments failed',
                                          '$.experimentalIntent',measurement=spatial)
            scene_checks(work,original,compatible=False)
            check_workflow_alignment(work,original,state['placement'])
            quality=route_quality(work,measured,work['_labelOwnership'])
            retained=remember(state,work,'local-shared-node-replan',quality,index)
            trial_route['status']='ACCEPTED' if retained else 'NATIVE_REJECTED_DUPLICATE'
            trial_route['searchStates']=detail.get('gridStates',0)
            trial_route['crossings']=work['_routingValidation']['crossings']
            state_key='attemptsAccepted' if retained else 'attemptsRejected'
            ambiguous=next((k for k,v in work['_labelOwnership'].items() if ownership_ambiguous(v)),None)
            if ambiguous and not pending_local_routes:
                error=GenerationError('LABEL_OWNERSHIP','A completed local route needs clearer label ownership',
                    f'edge {ambiguous}.text',edgeId=ambiguous,qualityReason='OWNERSHIP_AMBIGUITY',completedCandidate=True)
                queue_repair(state,error,'ambiguous',completed=work)
        except SearchStop as stop:
            state_key='attemptsStopped';trial['stopped']=stop.reason
            trial_route.update(status='BUDGET_STOPPED',failure={'code':stop.reason})
            if stop.reason!='ATTEMPT_LIMIT':raise
        except GenerationError as error:
            last_error=error;trial_route.update(status='REJECTED',failure=error.diagnostic)
            failures.append(error)
        finally:
            if experiment:experiment.finished(trial,started)
            trial.setdefault('attemptWallSeconds',[]).append(execution.clock()-elapsed)
            execution.end_attempt(state_key)

    states = {}
    searched_recovery = False

    def native_feedback():
        """Consume the service's complete result before selecting any incumbent."""
        nonlocal selected
        feedback, execution.pending_native_feedback = execution.pending_native_feedback, []
        for record in feedback:
            key = record.get("searchSceneKey")
            matches = [index for index, item in local.items() if item["sceneKey"] == key]
            for index in matches:
                item, state = local[index], states[index]
                item["nativeState"] = record["state"]
                state["trial"].setdefault("nativeValidation", []).append({
                    "searchSceneKey": key, "sceneKey": record["sceneKey"], "state": record["state"],
                    "fileSha256": record.get("fileSha256"), "defects": deepcopy(record["defects"])})
                quality_failed = record["state"] in ("QUALITY_FAILED", "STATIC_FAILED")
                if quality_failed:
                    rejected_scenes.add(key)
                    del local[index]
                    selected = None
                # Early native probes currently apply to natural single-canvas
                # search; keep explicit paper pools coherent if called internally.
                if quality_failed and pool and index in pool._retained:
                    pool._retained.pop(index)
                    pool.best.clear()
                    for kept_index, pages in list(pool._retained.items()):
                        pool.retain(kept_index, pages)
                scene = record["scene"]
                edges = {edge["id"]: edge for edge in scene.get("edges", [])}
                authored = {edge["id"]: edge for edge in original["edges"]}
                affected = set()
                tracks = route_tracks(scene.get("edges", []), checkpoint=lambda:None)
                for defect in record["defects"]:
                    identifier = defect.get("location")
                    if quality_failed and identifier in edges:
                        affected.add(identifier)
                    if quality_failed and defect.get("other") in edges:
                        affected.add(defect["other"])
                    if (defect.get("code") == "AMBIGUOUS_LABEL" and identifier in measured
                            and identifier in edges and identifier in authored):
                        edge = edges[identifier]
                        label = edge.get("label") or edge.get("_inlineLabel")
                        own = [(a,b) for who,a,b in tracks if who == identifier]
                        neighbors = [(a,b) for who,a,b in tracks if who != identifier]
                        if (not label or not own or not neighbors or
                                ownership_class(nearest_track(label,own,lambda:None),
                                                nearest_track(label,neighbors,lambda:None)) == "OWN_CLOSER"):
                            continue
                        affected.add(identifier)
                        fixed = {n["id"] for n in state["work"]["nodes"] if n.get("fixed")}
                        space = label_space(edges[identifier], authored[identifier], fixed, measured[identifier], ())
                        error = GenerationError("LABEL_NO_SPACE", "Sent scene confirms static label ownership ambiguity",
                                                f"edge {identifier}.text", edgeId=identifier, labelSpace=space,
                                                nativeSceneKey=record["sceneKey"], nativeDefect=defect)
                        queue_repair(state, error, "native_label")
                        execution.count("staticLabelFeedbacks")
                if quality_failed:
                    error = GenerationError("SCENE_QUALITY_FAILURE" if record["state"] == "STATIC_FAILED" else
                                            "NATIVE_QUALITY_FAILURE", "Confirmed defects require a changed scene",
                                            "$.layout", nativeScene=scene, nativeDefects=record["defects"],
                                            nativeSceneKey=record["sceneKey"])
                    queue_repair(state, error, "native_quality")
                order = state.get("lastOrder", 0) + 1
                if affected and order <= 3:
                    # A confirmed defect may need a different approach even when
                    # the offline distance/bend score considered the route clean.
                    pending_routes.appendleft((state, order, affected, (order - 1) % 2))
                if quality_failed:
                    execution.count("staticFailedScenesExcluded" if record["state"] == "STATIC_FAILED" else
                                    "nativeFailedScenesExcluded")
        if feedback:
            execution.incumbent = None
            execution.incumbent_meets = False
            execution.improvement_deadline = None
            execution.probe_first_candidate = True

    def checkpoint_eight():
        if not (experiment and getattr(experiment,'final_canvas_labels',False)
                and len(experiment.data.get('completeRoutes',[])) >= 8
                and 'eightRouteCheckpoint' not in experiment.data):
            return
        best = chosen()
        record = {'completeRoutes':8, 'routingFeedbackSeconds':experiment.data['routingFeedbackSeconds'],
                  'nativeStatus':'NOT_RUN_STATIC_FAIL', 'bestCandidate':None}
        if best is not None:
            work, placement, router = best[0]
            key = experiment.complete_route_key(work)
            route = next((r for r in experiment.data['completeRoutes'] if r['sha256']==key), None)
            ownership = work.get('_labelOwnership',{})
            failures = {k:v for k,v in ownership.items() if ownership_ambiguous(v)}
            record.update(bestCandidate=trials[best[1]-1]['candidateId'], bestRouteSha256=key,
                          bestRouteNumber=route['number'] if route else None,
                          ownershipCounts={name:sum(v.get('ownershipClass')==name for v in ownership.values())
                                           for name in ('OWN_CLOSER','TIE','OTHER_CLOSER')},
                          failures=failures, nativeStatus='PENDING' if not failures else 'NOT_RUN_STATIC_FAIL')
            path=experiment.root/'checkpoint-08'/'best.json';path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps({'work':work,'placement':placement,'router':router},ensure_ascii=False,indent=2)+'\n',encoding='utf8')
            record['snapshot']=str(path.relative_to(experiment.root))
        experiment.data['eightRouteCheckpoint']=record
        experiment.save()

    def scheduled():
        nonlocal reason, last_error, searched_recovery
        reason = "COMPLETED"
        try:
            native_feedback()
            execution.start_search()
            while True:
                execution.check()
                if representatives:
                    run_geometry(representatives.popleft())
                elif pending_local_routes:
                    state,completed,action=pending_local_routes.popleft()
                    run_local_route(state,completed,action)
                elif repairs:
                    run_geometry(repairs.popleft())
                elif pending_routes:
                    state, order, first, axis = pending_routes.popleft()
                    if not dominated_retry(state):
                        run_attempt(state, order, first, None, repair_axis=axis)
                    checkpoint_eight()
                    # Give distinct geometries an opportunity between repeated route orders.
                    if other and not (execution.probe_first_candidate and local):
                        run_geometry(other.popleft())
                elif other:
                    run_geometry(other.popleft())
                elif recover and not searched_recovery and not local:
                    searched_recovery = True
                    for recipe in recover(trials):
                        enqueue(recipe)
                else:
                    break
                checkpoint_eight()
                if not (target or pool or representatives) and local:
                    best = chosen()
                    quality = local[best[1]]["quality"]
                    if (not best[0][0]["_routingValidation"]["routeQuality"]["severeDetours"]
                            and quality[1:5] == (0, 0, 0, 0)
                            and not (execution.probe_first_candidate and (repairs or pending_routes or pending_local_routes or other))):
                        break
                # Static ambiguity already has a bounded correction queued; do
                # that work before spending a desktop verification on the defect.
                pending_local=bool(pending_local_routes or (experiment and getattr(experiment,'layer_local_labels',False) and pending_routes))
                known_static_repair = bool((repairs or pending_local) and local and local[chosen()[1]]["quality"][1])
                native_due = bool(local and execution.deadline - execution.clock() <= 40.)
                if (execution.probe_first_candidate and local and (not known_static_repair or native_due)
                        and not (experiment and representatives)
                        and (representatives or repairs or pending_routes or pending_local_routes or other)):
                    execution.probe_first_candidate = False
                    execution.native_handoff_reason = ("NATIVE_VERIFICATION_WINDOW" if native_due else
                                                       "FIRST_STATIC_CLEAN_CANDIDATE")
                    allowance = (None if execution.improvement_deadline is None else
                                 max(0., execution.improvement_deadline - execution.clock()))

                    def resume():
                        # Native verification consumes the total request budget, but
                        # is not an optional layout improvement attempt.
                        if allowance is not None and not execution.pending_native_feedback:
                            execution.improvement_deadline = min(execution.search_deadline,
                                                                 execution.clock() + allowance)
                        return scheduled()

                    execution.resume_candidates = resume
                    reason = "FIRST_CANDIDATE_FOR_GATE"
                    break
        except SearchStop as stop:
            reason = stop.reason
            checkpoint_eight()
        except GenerationError as error:
            last_error = error
        best = chosen()
        if best is None:
            execution.finish_search(reason if reason != "COMPLETED" else "NO_VALID_CANDIDATE")
            attempted = [item for item in trials if "routingAttempts" in item]
            if reason in ("TIME_LIMIT", "IMPROVEMENT_LIMIT"):
                error = GenerationError("TIME_LIMIT", "No fully checked candidate was retained before the search deadline.",
                                        "$.layout")
            elif last_error:
                error = last_error
            else:
                error = GenerationError("NO_VALID_CANDIDATE", "No complete candidate passed within the attempt allowances.",
                                        "$.layout")
            error.diagnostic = {**error.diagnostic, "layoutAttempts": deepcopy(attempted)}
            raise error

        (work, placement, router), index, decision = deepcopy(best) if execution.resume_candidates else best
        execution.selected_search_key = search_key(work)
        execution.incumbent = trials[index-1]["candidateId"]
        execution.finish_search(reason)
        layout_complete = all(entry["status"] not in {"NOT_STARTED", "ATTEMPT_LIMIT", "BUDGET_STOPPED"}
                              for entry in execution.coverage["layout"])
        if pool:
            comparable = ("use_landscape" in decision["comparison"] or
                          "delivery_rank_selection" in decision["comparison"])
            execution.guard = ("EVALUATED" if comparable else "NOT_APPLICABLE"
                               if len(policy.orientations) == 1 or layout_complete and reason == "COMPLETED"
                               else "NOT_EVALUATED")
            placement["pageDecision"] = decision
        else:
            execution.guard = "NOT_APPLICABLE"
        attempts = [item for item in trials if "routingAttempts" in item]
        # Deferred descriptors get no attempted slot and cannot shift earlier indices.
        index_in_attempts = attempts.index(trials[index-1]) + 1
        if execution.resume_candidates:
            attempts = deepcopy(attempts)
        if decision:
            decision["selected_attempt"] = index_in_attempts
            decision["search"] = {"candidate_budget": len(trials), "attempts": len(attempts),
                                  "duplicate_geometries": sum("sameGeometryAsAttempt" in t for t in attempts),
                                  "failures": [{"attempt": i, "stage": t.get("stage"), "code": t["failure"]["code"]}
                                               for i, t in enumerate(attempts, 1) if "failure" in t]}
        placement.update(attempts=attempts, selection={
            "selectedAttempt": index_in_attempts, "attemptCount": len(attempts), "candidateLimit": len(trials),
            "elapsedSeconds": execution.clock()-started,
            "criteria": PAGE_CRITERIA if pool else SELECTION_CRITERIA if target else [
                "severeDetours", "ambiguousLabels", "excessLabelWrap", "detours", "lengthPlusBendCost", "bends", "lengthIn"],
            "method": "Compare only the checked current best from each distinct geometry.",
        })
        receipt = work["_routingValidation"]
        routes = states.get(index, {}).get("trial", {}).get("routingAttempts", [])
        receipt.update(attemptsTried=len(routes), successfulSearchStates=sum(
            route["searchStates"] for route in routes if route.get("status") == "ACCEPTED"),
            attemptFailures=[str(e) for e in failures], attemptDiagnostics=[e.diagnostic for e in failures])
        return work, placement, router

    return scheduled()
