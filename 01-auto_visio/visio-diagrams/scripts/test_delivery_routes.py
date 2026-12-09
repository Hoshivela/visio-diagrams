"""Regression cases for delivery-aware routing and finite search."""
from contextlib import ExitStack
from copy import deepcopy
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from visio_core.execution import Execution, native_scene_key
from visio_core.geometry import HALF_STROKE
from visio_core.page_candidates import Candidate, better
from visio_core.page_fit import TOLERANCE_IN, PagePolicy, paper_size
from visio_core.routing import detour_review, route_auto
from visio_core.search import solve


def routed_edge(identifier, points, **authored):
    return {"id": identifier, "from": "a", "to": "b", "routePoints": points, **authored}


class DeliveryRouteTests(unittest.TestCase):
    def test_severity_uses_both_strict_thresholds_and_actual_ports(self):
        edges = [routed_edge("long", [(0, 0), (0, 2), (2, 2), (2, 0)]),
                 routed_edge("threshold-length", [(0, 0), (0, 1.5), (1, 1.5), (1, 0)]),
                 routed_edge("threshold-ratio", [(0, 0), (0, 3), (5, 3), (5, 0)])]
        report = detour_review(edges, {e["id"]: e for e in edges})
        self.assertEqual(report["status"], "NEEDS_FIX")
        self.assertEqual(report["severeDetours"], [
            dict(type="SEVERE_DETOUR", id="long", directIn=2., lengthIn=6., ratio=3.)])

    def test_feedback_and_locked_geometry_are_identified_separately(self):
        points = [[0, 0], [0, 2], [2, 2], [2, 0]]
        edges = [routed_edge("explicit", points, fixedRoute=points), routed_edge("feedback", points, role="feedback"),
                 routed_edge("ports", points, fromPort="bottom", toPort="bottom")]
        result = detour_review(edges, {e["id"]: e for e in edges})
        self.assertEqual(result["status"], "PASS")
        self.assertEqual([row["reason"] for row in result["constrainedDetours"]],
                         ["EXPLICIT_ROUTE", "FEEDBACK_ROUTE", "EXPLICIT_PORTS"])

    def test_facing_port_trial_honors_user_side_and_preserves_input(self):
        nodes = [dict(id="a", kind="box", x=1, y=1, w=1, h=1),
                 dict(id="b", kind="box", x=5, y=4, w=1, h=1)]
        edge = {"id":"ab", "from":"a", "to":"b", "fromPort":"bottom"}
        scene = {"page":{"width":8., "height":7.}, "nodes":nodes, "edges":[edge]}
        routed = route_auto(scene, nodes, {}, 1, first_edges={"ab"}, repair_axis=0)["edges"][0]
        self.assertEqual((routed["fromPort"], routed["toPort"]), ("bottom", "left"))
        self.assertNotIn("toPort", edge)

    def test_blocker_revokes_short_window_without_rewriting_first_readable(self):
        now = [0.]
        execution = Execution("replay", clock=lambda: now[0])
        execution.initialize(120, None, ())
        execution.update("first", True)
        self.assertIsNotNone(execution.improvement_deadline)
        now[0] = 1.
        execution.update("blocked", True, blockers=True)
        self.assertIsNone(execution.improvement_deadline)
        self.assertEqual(execution.first_readable, 0.)
        now[0] = 2.
        execution.update("clean", True)
        self.assertEqual(execution.improvement_deadline, 12.)

    def test_clean_readable_candidate_prefers_fewer_turns_across_other_routes(self):
        option = {"tier":"A4_PORTRAIT","a4_scale_ratio":1.}
        def candidate(detours, crossings, bends, meets=True):
            return Candidate((), 1, option, dict(severe_detours=detours, total_bends=bends,
                                                 abnormal_detours=detours, crossings=crossings, extra_text_wraps=0), meets)
        clean = candidate(0, 0, 15)
        self.assertTrue(better(clean, candidate(1, 0, 10)))
        self.assertTrue(better(candidate(0, 1, 13), clean))
        self.assertFalse(better(clean, candidate(0, 1, 15)))
        self.assertFalse(better(candidate(0, 0, 5, False), candidate(1, 0, 10)))

    def test_geometry_bound_prunes_only_strictly_dominated_reroutes(self):
        policy = PagePolicy("default_a4", ("landscape",), .55, 9., (), False, False)
        config = SimpleNamespace(page_policy=policy, target_width_mm=None, target_height_mm=None, color_fill="spec")

        def geometry(span, page_width):
            return {"page": {"width": page_width, "height": 6},
                    "nodes": [dict(id="a", kind="box", x=1, y=1, w=1, h=1, text="A", fontSize=9),
                              dict(id="b", kind="box", x=span, y=1, w=1, h=1)],
                    "edges": [{"id": "ab", "from": "a", "to": "b"}]}

        def trial(work, blockers, route_blockers, measured, order, **kwargs):
            kwargs["order_key"](("ab",))
            ref = work["page"]["width"] == 16
            points = [[1, 1], [1, 2], [work["page"]["width"] - 1, 2], [3, 2]]
            work["edges"][0]["routePoints"] = points
            work["_labelOwnership"] = {}
            work["_routingValidation"] = dict(
                crossings=0, totalBends=2, routeLengthIn=30, crossingEdgePairs=[], searchStates=1,
                detourEdges=[] if ref else ["ab"], routeQuality={"severeDetours": [] if ref else [
                    {"id": "ab", "lengthIn": 30, "directIn": 3}]})
            return work, "checked-test-route"

        def search(span, *, with_text=True):
            cases = (geometry(14, 16), geometry(span, 40))
            if not with_text:
                cases[1]["nodes"][0].pop("text")
            recipes = [({"family": str(i)}, lambda trial, work=work: (work, {})) for i, work in enumerate(cases)]
            with (patch("visio_core.search.prepare_route", return_value=([], [])),
                  patch("visio_core.search.route_trial", side_effect=trial),
                  patch("visio_core.search.scene_checks"),
                  patch("visio_core.search.check_workflow_alignment")):
                _, placement, _ = solve(cases[0], config, {}, SimpleNamespace(family="test"), {}, recipes)
            return placement["attempts"][1]

        dominated = search(25)
        self.assertEqual(dominated["routeRetryPrunedBy"], "c01")
        self.assertEqual(len(dominated["routingAttempts"]), 1)
        # The second route's current page is worse, but an equal attainable
        # scale can still win on bend or crossing count.
        safe_w = paper_size("landscape")[0] - 2 * policy.margin
        equal_span = 16 * (safe_w + 2 * TOLERANCE_IN) / safe_w - 2 * HALF_STROKE
        tied = search(equal_span)
        self.assertAlmostEqual(tied["a4RouteBounds"]["maxScaleRatio"], safe_w / 16)
        self.assertNotIn("routeRetryPrunedBy", tied)
        self.assertFalse(any("detourRepair" in r for r in tied["routingAttempts"]))
        # The outlying connector prevents the current route from fitting, but
        # the small node frames still fit 1:1 and must get targeted port trials.
        possible = search(4)
        self.assertEqual(possible["a4RouteBounds"]["maxEffectivePt"], 9.)
        self.assertTrue(any("detourRepair" in r for r in possible["routingAttempts"]))
        unknown = search(25, with_text=False)
        self.assertIsNone(unknown["a4RouteBounds"]["maxEffectivePt"])
        self.assertNotIn("routeRetryPrunedBy", unknown)

    def test_ambiguous_ownership_requests_a_bounded_geometry_repair(self):
        original = {"nodes":[{"id":"a"},{"id":"b"}],
                    "edges":[{"id":"ab","from":"a","to":"b","text":"link"}], "page":{}}
        measured = {"ab":({"text":"link","width":.5,"height":.2,"lineHeight":.15},)}
        config = SimpleNamespace(page_policy=None, target_width_mm=None, target_height_mm=None, color_fill="spec")
        received = []
        def build(repaired):
            def inner(trial):
                return ({"marker":repaired, "page":{"width":5,"height":5},
                         "nodes":[{"id":"a"},{"id":"b"}],
                         "edges":[{"id":"ab","from":"a","to":"b","text":"link"}]}, {})
            return inner
        def route(work, blockers, route_blockers, variants, order, **kwargs):
            kwargs["order_key"](("ab",))
            work["edges"][0]["routePoints"] = [[1.,1.],[1.,3.]]
            work["_labelOwnership"] = {"ab":{"otherCloser":not work["marker"]}}
            work["_routingValidation"] = {"searchStates":0,"detourEdges":[],"crossings":0,
                                           "routeQuality":{"severeDetours":[]}}
            return work, "test"
        def repair(trial, work, placement, error):
            received.append(error.diagnostic)
            return ({"family":"straight","direction":"down"}, build(True))
        def quality(work, variants, ownership):
            return (0, int(ownership["ab"]["otherCloser"]), 0, 0, 0, 1.)
        recipes = [({"family":"straight","direction":"down"}, build(False))]
        execution = Execution("static-repair")
        execution.initialize(None, None, ())
        execution.probe_first_candidate = True
        with (patch("visio_core.search.prepare_route", return_value=([], [])),
              patch("visio_core.search.route_trial", side_effect=route),
              patch("visio_core.search.improve_label_space", return_value=False),
              patch("visio_core.search.scene_checks"), patch("visio_core.search.check_workflow_alignment"),
              patch("visio_core.search.route_quality", side_effect=quality),
              patch("visio_core.search.diagnose", return_value={"readabilityStatus":"MEETS_TARGET"})):
            result, _, _ = solve(original, config, {}, SimpleNamespace(family="test"), measured, recipes,
                                 repair=repair, execution=execution)
        self.assertTrue(result["marker"])
        self.assertFalse(result["_labelOwnership"]["ab"]["otherCloser"])
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["code"], "LABEL_OWNERSHIP")
        self.assertTrue(received[0]["details"]["completedCandidate"])
        self.assertEqual(received[0]["details"]["edgeId"], "ab")
        self.assertEqual(received[0]["details"]["labelSpace"]["variants"][0]["heightIn"], .22)

    def test_known_blocker_repair_precedes_unrelated_route_retries(self):
        from visio_core.errors import GenerationError
        original = {"nodes":[{"id":"a"},{"id":"b"}],
                    "edges":[{"id":"ab","from":"a","to":"b","text":"link"}], "page":{}}
        measured = {"ab":({"text":"link","width":.5,"height":.2,"lineHeight":.15},)}
        config = SimpleNamespace(page_policy=None, target_width_mm=None, target_height_mm=None, color_fill="spec")
        order = []
        def build(name):
            def make(trial):
                return ({"marker":name, "page":{"width":5,"height":5},
                         "nodes":[{"id":"a"},{"id":"b"}],
                         "edges":[{"id":"ab","from":"a","to":"b","text":"link"}]}, {})
            return make
        def route(work, blockers, route_blockers, variants, route_order, **kwargs):
            kwargs["order_key"](("ab",))
            order.append(work["marker"])
            if work["marker"] != "repaired":
                raise GenerationError("LABEL_NO_SPACE", "blocked", "edge ab.text", edgeId="ab")
            work["_labelOwnership"] = {"ab":{"otherCloser":False}}
            work["_routingValidation"] = {"searchStates":0,"detourEdges":[],"crossings":0,
                                           "routeQuality":{"severeDetours":[]}}
            return work,"test"
        recipes = [({"family":"straight","direction":"down"}, build("blocked")),
                   ({"family":"straight","direction":"down"}, build("unrelated"))]
        def repair(*args):
            return ({"family":"straight","direction":"down"}, build("repaired"))
        with (patch("visio_core.search.prepare_route", return_value=([], [])),
              patch("visio_core.search.route_trial", side_effect=route),
              patch("visio_core.search.scene_checks"), patch("visio_core.search.check_workflow_alignment"),
              patch("visio_core.search.route_quality", return_value=(0,0,0,0,0,1.)),
              patch("visio_core.search.diagnose", return_value={"readabilityStatus":"MEETS_TARGET"})):
            result, _, _ = solve(original,config,{},SimpleNamespace(family="test"),measured,recipes,repair=repair)
        self.assertEqual(order[:2], ["blocked","repaired"])
        self.assertEqual(result["marker"], "repaired")


class NativeFeedbackTests(unittest.TestCase):
    def scene(self, x=1.):
        return {"schema":"visio.diagram/1.0", "page":{"width":8.,"height":5.},
                "fontFamily":"SimSun", "nodes":[{"id":"a","x":x,"y":1.,"w":1.,"h":1.,"text":"A"},
                                                 {"id":"b","x":5.,"y":1.,"w":1.,"h":1.,"text":"B"}],
                "edges":[{"id":"ab","from":"a","to":"b","text":"label","fontSize":10,
                          "role":"main","fromPort":"right","toPort":"left",
                          "routePoints":[[x+1,1.5],[5,1.5]],"label":{"x":3.,"y":1.7,"w":1.,"h":.2}}]}

    def gate(self, status="FAIL", *, native="PASS", digest="a"*64):
        return {"status":status,"deliverable":status=="PASS","sha256":digest,
                "nativeEvidence":{"status":native,"sourceSha256":digest},
                "defects":[{"code":"CROSSING_JUMP_NOT_VISIBLE","location":"ab","status":"FAIL",
                            "observation":{"status":"FAIL","underInkAtCenter":False}}]}

    def test_scene_identity_ignores_repackaging_metadata_and_tracks_render_conditions(self):
        original = self.scene()
        key = native_scene_key(original, {"version":"rc16","minimumPt":8})
        repackaged = deepcopy(original)
        repackaged.update(runId="different", candidateId="c99", _routingValidation={"time":999})
        repackaged["nodes"][0]["timestamp"] = "later"
        self.assertEqual(key, native_scene_key(repackaged, {"minimumPt":8,"version":"rc16"}))
        for field, value in (("fontSize",11),("text","changed"),("role","auxiliary"),
                             ("fromPort","bottom"),("routePoints",[[2,1.5],[2,3],[5,3],[5,1.5]])):
            changed = deepcopy(original)
            changed["edges"][0][field] = value
            self.assertNotEqual(key, native_scene_key(changed, {"version":"rc16","minimumPt":8}))
        self.assertNotEqual(key,native_scene_key(original,{"version":"rc17","minimumPt":8}))
        changed = deepcopy(original)
        changed["edges"][0]["label"]["x"] += .1
        self.assertNotEqual(key,native_scene_key(changed,{"version":"rc16","minimumPt":8}))

    def test_scene_identity_includes_only_effective_page_print_fields(self):
        scene = self.scene()
        scene["page_fit"] = {"tier":"A4_PORTRAIT","orientation":"portrait","margin_in":.2}
        first = native_scene_key(scene)
        scene["page_fit"].update(elapsedSeconds=90, attempts=[{"candidateId":"c03"}], margin_in=.9)
        self.assertEqual(first,native_scene_key(scene))
        scene["page_fit"]["orientation"] = "landscape"
        self.assertNotEqual(first,native_scene_key(scene))
        scene["page_fit"]["tier"] = "OVERSIZED_SCALED"
        scaled = native_scene_key(scene)
        scene["page_fit"]["margin_in"] = .8
        self.assertNotEqual(scaled,native_scene_key(scene))

    def test_bound_failure_repackaging_and_transient_states(self):
        execution = Execution("feedback")
        execution.initialize(90,None,())
        scene = self.scene()
        first = execution.record_native_result(scene,self.gate(),search_key="search",candidate_id="c01")
        self.assertEqual(first["state"],"QUALITY_FAILED")
        repacked = execution.record_native_result(scene,self.gate(digest="b"*64),search_key="search",candidate_id="c99")
        self.assertEqual(first["sceneKey"],repacked["sceneKey"])
        self.assertEqual(repacked["attempts"],2)
        self.assertEqual(repacked["gate"]["sha256"],"b"*64)
        changed = self.scene(2.)
        record = execution.record_native_result(changed,self.gate(),candidate_id="c01")
        self.assertNotEqual(first["sceneKey"],record["sceneKey"])
        for native, status in (("UNKNOWN","UNKNOWN"),("FAIL","FAIL"),("PASS","UNKNOWN")):
            record = execution.record_native_result(scene,self.gate(status,native=native))
            self.assertEqual(record["state"],"INCOMPLETE")
        bad_binding = self.gate()
        bad_binding["nativeEvidence"]["sourceSha256"] = "c"*64
        self.assertEqual(execution.record_native_result(scene,bad_binding)["state"],"INCOMPLETE")
        uncertain = self.gate()
        uncertain["defects"][0]["observation"] = {"status":"UNKNOWN"}
        self.assertEqual(execution.record_native_result(scene,uncertain)["state"],"INCOMPLETE")

    def simulation(self, *, second=True, duplicate=False, reroute_changes=False,
                   scene_factory=None, measured=None, repair=None):
        execution = Execution("production-probe",clock=lambda:0.)
        execution.initialize(90,None,())
        execution.probe_first_candidate = True
        config = SimpleNamespace(page_policy=None,target_width_mm=None,target_height_mm=None,color_fill="spec")
        make_scene=scene_factory or self.scene
        original = make_scene()
        recipes = [({"family":"one"},lambda trial:(make_scene(),{}))]
        if second:
            recipes.append(({"family":"two"},lambda trial:(make_scene(2.),{})))
        calls=[]
        def route(work,*args,**kwargs):
            kwargs["order_key"](("ab",))
            calls.append((work["nodes"][0]["x"],kwargs.get("repair_axis")))
            if duplicate:
                work = self.scene()
            elif reroute_changes and kwargs.get("repair_axis") is not None:
                work["edges"][0]["label"]["x"] += .1
            work["_labelOwnership"] = {"ab":{"otherCloser":False}}
            work["_routingValidation"] = {"searchStates":0,"detourEdges":[],"crossings":1,
                                          "routeQuality":{"severeDetours":[]}}
            return work,"test"
        stack=ExitStack()
        self.addCleanup(stack.close)
        for name, kwargs in (("prepare_route",{"return_value":([],[])}),
                             ("route_trial",{"side_effect":route}),("scene_checks",{}),
                             ("check_workflow_alignment",{}),
                             ("route_quality",{"return_value":(0,0,1,0,2,4.)}),
                             ("diagnose",{"return_value":{"readabilityStatus":"MEETS_TARGET"}})):
            stack.enter_context(patch("visio_core.search."+name,**kwargs))
        def run():
            return solve(original,config,{},SimpleNamespace(family="SimSun"),measured or {},recipes,
                         execution=execution,repair=repair)
        return execution,run,calls

    def test_production_probe_failure_excluded_other_candidate_can_be_selected(self):
        execution,run,calls=self.simulation()
        first,_,_=run()
        self.assertIsNotNone(execution.resume_candidates)
        first_key=execution.selected_search_key
        execution.record_native_result(first,self.gate(),search_key=first_key)
        second,placement,_=run()
        self.assertNotEqual(execution.selected_search_key,first_key)
        self.assertEqual(second["nodes"][0]["x"],2.)
        self.assertEqual(execution.counts["nativeFailedScenesExcluded"],1)
        self.assertEqual(placement["attempts"][0]["nativeValidation"][0]["state"],"QUALITY_FAILED")

    def test_same_candidate_with_improved_scene_is_eligible(self):
        execution,run,calls=self.simulation(second=False,reroute_changes=True)
        first,_,_=run()
        key=execution.selected_search_key
        execution.record_native_result(first,self.gate(),search_key=key)
        # Revisit the same internal candidate with changed route/label contents.
        second,_,_=run()
        if second["nodes"][0]["x"] != 1.:
            execution.record_native_result(second,self.gate(),search_key=execution.selected_search_key)
            second,_,_=run()
        self.assertEqual(second["nodes"][0]["x"],1.)
        self.assertNotEqual(execution.selected_search_key,key)
        self.assertEqual(second["edges"][0]["label"]["x"],3.1)

    def test_duplicate_scenes_leave_no_false_success_candidate(self):
        from visio_core.errors import GenerationError
        execution,run,calls=self.simulation(duplicate=True)
        first,_,_=run()
        execution.record_native_result(first,self.gate(),search_key=execution.selected_search_key)
        with self.assertRaises(GenerationError) as caught:
            run()
        self.assertEqual(caught.exception.diagnostic["code"],"NO_VALID_CANDIDATE")
        self.assertGreater(execution.counts["nativeDuplicateScenesSkipped"],0)
        self.assertEqual(execution.counts["nativeChecks"],1)

    def test_transient_result_does_not_permanently_reject_scene(self):
        execution,run,calls=self.simulation(second=False,duplicate=True)
        first,_,_=run()
        key=execution.selected_search_key
        execution.record_native_result(first,self.gate("UNKNOWN",native="FAIL"),search_key=key)
        recovered,_,_=run()
        self.assertEqual(execution.selected_search_key,key)
        self.assertEqual(execution.counts["nativeFailedScenesExcluded"],0)
        self.assertEqual(recovered["nodes"][0]["x"],1.)
        self.assertEqual(execution.incumbent,"c01")

    def test_unknown_ambiguous_label_uses_actual_geometry_for_repair_without_native_failure_label(self):
        def scene(x=1.):
            work=self.scene(x)
            work["edges"].append({"id":"neighbor","from":"a","to":"b",
                                  "routePoints":[[2.,2.],[5.,2.]]})
            return work
        received=[]
        def repair(trial,work,placement,error):
            received.append(error.diagnostic)
            return None
        measured={"ab":({"text":"label","width":1.,"height":.2,"lineHeight":.15},)}
        execution,run,_=self.simulation(scene_factory=scene,measured=measured,repair=repair)
        first,_,_=run()
        gate=self.gate("UNKNOWN")
        gate["defects"]=[{"code":"AMBIGUOUS_LABEL","status":"UNKNOWN","location":"ab"}]
        record=execution.record_native_result(first,gate,search_key=execution.selected_search_key)
        self.assertEqual(record["state"],"INCOMPLETE")
        run()
        self.assertEqual(execution.counts["staticLabelFeedbacks"],1)
        self.assertEqual(execution.counts["nativeFailedScenesExcluded"],0)
        self.assertEqual(received[0]["code"],"LABEL_NO_SPACE")
        self.assertEqual(received[0]["details"]["edgeId"],"ab")
        self.assertFalse(any(row["code"]=="NATIVE_QUALITY_FAILURE" for row in received))

    def test_native_handoff_and_resume_keep_the_original_absolute_deadline(self):
        execution,run,_=self.simulation()
        now=[52.]
        execution.clock=lambda:now[0]
        first,_,_=run()
        self.assertEqual(execution.native_handoff_reason,"NATIVE_VERIFICATION_WINDOW")
        self.assertEqual((execution.deadline,execution.search_deadline),(90.,85.))
        now[0]=60.
        execution.record_native_result(first,self.gate(),search_key=execution.selected_search_key)
        run()
        self.assertEqual((execution.deadline,execution.search_deadline),(90.,85.))


class LabelSpaceRepairTests(unittest.TestCase):
    def fixture(self):
        scene=NativeFeedbackTests().scene()
        for node in scene['nodes']:
            node['kind']='box'
            node['_textFrame']={k:node[k] for k in ('x','y','w','h')}
        scene['page']['title']='title'
        scene['page']['_title']={'x':1.,'y':.1,'w':5.,'h':.2}
        scene['_labelOwnership']={'ab':{'otherCloser':True}}
        scene['_routingValidation']={}
        original=deepcopy(scene)
        original['page']={'title':'title'}
        for edge in original['edges']:
            for key in ('fromPort','toPort','routePoints','label'):
                edge.pop(key,None)
        return scene,original

    def test_axis_space_adoption_preserves_business_font_and_endpoint_geometry(self):
        from visio_core.scene import improve_label_space,scene_checks
        scene,original=self.fixture()
        before=deepcopy(scene)
        def labels(trial,*args,**kwargs):
            trial['edges'][0]['label']={'x':4.,'y':1.7,'w':1.,'h':.2}
            return {'ab':{'otherCloser':False}}
        with patch('visio_core.scene.measure_labels',return_value={}),patch('visio_core.scene.place_labels',side_effect=labels):
            self.assertTrue(improve_label_space(scene,original,None))
        self.assertEqual(scene['edges'][0]['fontSize'],before['edges'][0]['fontSize'])
        self.assertEqual(scene['edges'][0]['text'],original['edges'][0]['text'])
        self.assertEqual(scene['nodes'][0]['_textFrame']['w'],1.5)
        self.assertEqual(scene['page']['_title']['w'],7.5)
        self.assertEqual(scene['edges'][0]['routePoints'],[[3.,1.5],[7.5,1.5]])
        self.assertNotIn('page_fit',scene)  # final page policy has not been applied yet
        self.assertEqual(scene_checks(scene,original,compatible=False)['status'],'PASS')

    def test_fixed_constraints_skip_the_transform(self):
        from visio_core.scene import improve_label_space
        for target,key,value in (('node','position',{'x':1,'y':1}),('node','size',{'width':1,'height':1}),
                                  ('node','fixed',True),('edge','fromPort','right'),('page','width',8.)):
            scene,original=self.fixture()
            container=original['nodes'][0] if target=='node' else original['edges'][0] if target=='edge' else original['page']
            container[key]=value
            before=deepcopy(scene)
            self.assertFalse(improve_label_space(scene,original,None))
            self.assertEqual(scene,before)

    def test_no_safe_space_leaves_original_geometry_and_reports_attempts(self):
        from visio_core.scene import improve_label_space
        scene,original=self.fixture()
        before=deepcopy(scene)
        with (patch('visio_core.scene.measure_labels',return_value={}),
              patch('visio_core.scene.place_labels',return_value={'ab':{'otherCloser':True}})):
            self.assertFalse(improve_label_space(scene,original,None))
        self.assertEqual(scene['nodes'],before['nodes'])
        self.assertEqual(scene['edges'],before['edges'])
        self.assertEqual(len(scene['_routingValidation']['labelSpaceRepair']['attempts']),3)

    def test_clear_label_does_not_allow_broken_endpoint_geometry(self):
        from visio_core.scene import improve_label_space
        scene,original=self.fixture()
        before=deepcopy(scene)
        def broken(trial,*args,**kwargs):
            trial['edges'][0]['routePoints'][0][0]+=.1
            return {'ab':{'otherCloser':False}}
        with patch('visio_core.scene.measure_labels',return_value={}),patch('visio_core.scene.place_labels',side_effect=broken):
            self.assertFalse(improve_label_space(scene,original,None))
        self.assertEqual(scene['edges'],before['edges'])
        self.assertTrue(all(row['failure']['code']=='ROUTE_PORT_MISMATCH'
                            for row in scene['_routingValidation']['labelSpaceRepair']['attempts'] if 'failure' in row))


if __name__ == "__main__":
    unittest.main()
