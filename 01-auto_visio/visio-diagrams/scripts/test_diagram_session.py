"""Transactional regression and explicit fault injection for G3.0-B1."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from diagram_session import DiagramTool
import session_kernel as kernel

FAULT_RECORDS = []


def fixture(label=True):
    return dict(page=dict(width=8.,height=6.),nodes=[
        dict(id='alpha',x=1.,y=1.,w=1.,h=.6,kind='box',text='Alpha'),
        dict(id='omega',x=4.,y=1.,w=1.,h=.6,kind='box',text='Omega')],
        edges=[dict(id='request',**{'from':'alpha','to':'omega'},fromPort='right',toPort='left',text='1' if label else '')])


class DiagramSessionTests(unittest.TestCase):
    def setUp(self):
        temp_root=Path(__file__).resolve().parents[3]/'analysis/g3.0-b1-diagram-session-poc/test-temp'
        temp_root.mkdir(parents=True,exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=temp_root);self.addCleanup(self.tmp.cleanup)
        self.tool=DiagramTool(self.tmp.name)
        self.assertEqual(self.tool.create(fixture())['status'],'PASS')

    def apply(self, cid='move', delta=.2, axis='y', version=1):
        return self.tool.apply(entity_id='alpha',axis=axis,delta=delta,units='in',expected_version=version,command_id=cid)

    def routed(self,cid='move'):
        a=self.apply(cid)
        self.assertEqual(a['status'],'PASS',a)
        r=self.tool.reroute(candidate_id=a['candidate_id'],expected_version=1,command_id='route-'+cid)
        self.assertEqual(r['status'],'PASS',r)
        return a['candidate_id']

    def fault(self,name,before,response,code):
        self.assertEqual(response['error_code'],code,response)
        self.assertEqual(self.tool._accepted,before)
        self.assertEqual(kernel.fingerprint(self.tool._accepted),kernel.fingerprint(before))
        # A real subsequent transaction (not just rollback=True) must succeed.
        for cid in list(self.tool._candidates):
            self.assertEqual(self.tool.resolve(candidate_id=cid,action='rollback',expected_version=self.tool.accepted_version,command_id='cleanup-'+name+cid)['status'],'PASS')
        free_axis='x' if 'y' in self.tool._constraints.get('locks',{}).get('alpha',{}) else 'y'
        a=self.apply('recover-'+name,version=self.tool.accepted_version,axis=free_axis)
        self.assertEqual(a['status'],'PASS',a)
        r=self.tool.reroute(candidate_id=a['candidate_id'],expected_version=self.tool.accepted_version,command_id='recover-route-'+name)
        self.assertEqual(r['status'],'PASS',r)
        self.tool.resolve(candidate_id=a['candidate_id'],action='rollback',expected_version=self.tool.accepted_version,command_id='recover-drop-'+name)
        FAULT_RECORDS.append(dict(case=name,error_code=code,stage=response['operation'],
             affected_objects=response.get('failure_details'),accepted_hash_before=kernel.fingerprint(before),
             accepted_hash_after=kernel.fingerprint(self.tool._accepted),actual_snapshot_equal=True,
             subsequent_legal_apply_and_reroute='PASS',injection='synthetic/mock where noted in test'))

    def test_apply_isolation_and_returned_query_copy(self):
        before=copy.deepcopy(self.tool._accepted)
        a=self.apply();self.assertEqual(a['status'],'PASS')
        self.assertEqual(self.tool._accepted,before)
        info=self.tool.inspect(entity_id='alpha');info['node']['x']=999
        self.assertEqual(self.tool._accepted,before)

    def test_imported_statistics_are_not_new_search_work(self):
        t=DiagramTool(Path(self.tmp.name)/'import')
        receipt=t.create(copy.deepcopy(self.tool._accepted))
        self.assertFalse(receipt['routing_executed'])
        self.assertEqual(receipt['routing_statistics_source'],'imported-snapshot')
        r=t.operation_history[0]['response']
        self.assertEqual(sum(bool(x.get('routing_executed')) for x in [r]),0)
        self.assertEqual(t.operation_history[0]['globalRouterCalls'],0)

    def test_initial_route_statistics_and_reroute_are_actual_calls(self):
        receipt=self.tool.operation_history[0]['response']
        self.assertTrue(receipt['routing_executed'])
        self.assertEqual(receipt['routing_statistics_source'],'this-call')
        cid=self.routed()
        replay=self.tool.reroute(candidate_id=cid,expected_version=1,command_id='route-move')
        self.assertEqual(replay['status'],'PASS')
        self.assertEqual(self.tool.operation_history[-1]['globalRouterCalls'],0)

    def test_null_version_cannot_bypass_write_guard(self):
        self.assertEqual(self.apply('null-version',version=None)['error_code'],'VERSION_CONFLICT')
        self.assertEqual(self.tool.export(filename='bad.vsdx',expected_version=None)['error_code'],'VERSION_CONFLICT')
        self.assertEqual(self.tool.close(expected_version=None)['error_code'],'VERSION_CONFLICT')

    def test_commit_rollback_and_followup_routing(self):
        cid=self.routed();old=kernel.fingerprint(self.tool._accepted)
        commit=self.tool.resolve(candidate_id=cid,action='commit',expected_version=1,command_id='commit')
        self.assertEqual(commit['accepted_version'],2)
        self.assertNotEqual(commit['geometry_hash'],old)
        before=copy.deepcopy(self.tool._accepted)
        a=self.apply('next',delta=.1,version=2)
        self.tool.resolve(candidate_id=a['candidate_id'],action='rollback',expected_version=2,command_id='drop')
        self.assertEqual(before,self.tool._accepted)
        self.assertEqual(self.apply('after-drop',version=2)['status'],'PASS')

    def test_locked_axis_failure(self):
        self.tool._constraints['locks']={'alpha':{'y':1.}}
        before=copy.deepcopy(self.tool._accepted)
        self.fault('locked-y',before,self.apply('locked'), 'HARD_CONSTRAINT')

    def test_locked_axis_leaves_other_axis_free(self):
        self.tool._constraints['locks']={'alpha':{'x':1.}}
        self.assertEqual(self.apply()['status'],'PASS')

    def test_collision(self):
        before=copy.deepcopy(self.tool._accepted)
        self.fault('collision',before,self.apply('collide',delta=3,axis='x'),'NODE_COLLISION')

    def test_macro_order_failure(self):
        self.tool._constraints.update(zone_memberships={'in':['alpha'],'out':['omega']},zone_orders=[dict(id='order',beforeZoneId='in',afterZoneId='out',direction='left-to-right',strength='hard')])
        before=copy.deepcopy(self.tool._accepted)
        # Same Y, no collision, but reverse confirmed region order.
        self.fault('macro-order',before,self.apply('reverse',delta=5,axis='x'),'HARD_CONSTRAINT')

    def test_route_failure_injection(self):
        before=copy.deepcopy(self.tool._accepted);a=self.apply()
        with patch.object(kernel.local_layout,'solve',side_effect=ValueError('No legal route for alpha -> omega')):
            r=self.tool.reroute(candidate_id=a['candidate_id'],expected_version=1,command_id='route-fail')
        self.fault('route-injected',before,r,'ROUTING_FAILED')

    def test_label_failure_injection(self):
        before=copy.deepcopy(self.tool._accepted);a=self.apply()
        with patch.object(kernel.local_layout,'solve',side_effect=ValueError('No label clearance for 1')):
            r=self.tool.reroute(candidate_id=a['candidate_id'],expected_version=1,command_id='label-fail')
        self.fault('label-injected',before,r,'LABEL_FAILED')

    def test_candidate_construction_exception(self):
        before=copy.deepcopy(self.tool._accepted)
        with patch.object(self.tool,'_detail',side_effect=RuntimeError('candidate write interrupted')):
            r=self.apply()
        self.assertEqual(len(self.tool._candidates),0)
        self.fault('construction-injected',before,r,'INTERNAL_ERROR')

    def test_real_search_budget_exhaustion(self):
        before=copy.deepcopy(self.tool._accepted);a=self.apply()
        r=self.tool.reroute(candidate_id=a['candidate_id'],expected_version=1,command_id='budget',max_states=1)
        self.fault('search-budget-real',before,r,'BUDGET_EXHAUSTED')

    def test_soft_time_budget(self):
        before=copy.deepcopy(self.tool._accepted);a=self.apply()
        r=self.tool.reroute(candidate_id=a['candidate_id'],expected_version=1,command_id='time',budget_ms=.000001)
        self.fault('soft-time-real',before,r,'BUDGET_EXHAUSTED')

    def test_two_candidates_and_cas(self):
        one=self.routed('one');two=self.routed('two')
        self.tool.resolve(candidate_id=one,action='commit',expected_version=1,command_id='accept-one')
        before=copy.deepcopy(self.tool._accepted)
        r=self.tool.resolve(candidate_id=two,action='commit',expected_version=2,command_id='stale-base')
        self.fault('stale-base',before,r,'VERSION_CONFLICT')

    def test_expired_expected_version(self):
        cid=self.routed();self.tool.resolve(candidate_id=cid,action='commit',expected_version=1,command_id='accept')
        before=copy.deepcopy(self.tool._accepted)
        self.fault('stale-version',before,self.apply('old',version=1),'VERSION_CONFLICT')

    def test_idempotency_and_different_payload(self):
        a=self.apply('same');b=self.apply('same')
        self.assertEqual(a,b);self.assertEqual(len(self.tool._candidates),1)
        before=copy.deepcopy(self.tool._accepted)
        self.fault('command-conflict',before,self.apply('same',delta=.4),'COMMAND_ID_CONFLICT')

    def test_failed_request_is_also_idempotent(self):
        a=self.apply('failed-once',delta=3,axis='x')
        b=self.apply('failed-once',delta=3,axis='x')
        self.assertEqual(a,b)
        self.assertEqual(self.apply('failed-once',delta=.1)['error_code'],'COMMAND_ID_CONFLICT')

    def test_commit_replay_returns_original_receipt(self):
        cid=self.routed()
        a=self.tool.resolve(candidate_id=cid,action='commit',expected_version=1,command_id='commit')
        b=self.tool.resolve(candidate_id=cid,action='commit',expected_version=1,command_id='commit')
        self.assertEqual(a,b);self.assertEqual(self.tool.accepted_version,2)

    def test_two_candidate_limit(self):
        self.apply('a');self.apply('b')
        self.assertEqual(self.apply('c')['error_code'],'CANDIDATE_LIMIT')

    def test_cannot_commit_dirty_or_tampered_candidate(self):
        a=self.apply();cid=a['candidate_id']
        r=self.tool.resolve(candidate_id=cid,action='commit',expected_version=1,command_id='dirty')
        self.assertEqual(r['error_code'],'UNVALIDATED_CANDIDATE')
        self.tool.reroute(candidate_id=cid,expected_version=1,command_id='r')
        self.tool._candidates[cid]['geometry_snapshot']['nodes'][0]['y']+=.2
        before=copy.deepcopy(self.tool._accepted)
        r=self.tool.resolve(candidate_id=cid,action='commit',expected_version=1,command_id='tampered')
        self.fault('tampered-validation',before,r,'STALE_VALIDATION')

    def test_direction_gates(self):
        for direction in ('bidirectional','none'):
            with self.subTest(direction=direction):
                g=fixture();g['edges'][0]['direction']=direction
                t=DiagramTool(Path(self.tmp.name)/direction)
                self.assertEqual(t.create(g)['error_code'],'UNSUPPORTED')
                self.assertIsNone(t._accepted)

    def test_frozen_export_blocks_replan(self):
        before=copy.deepcopy(self.tool._accepted)
        self.tool._accepted['localLayout']={'routing':kernel.DEFAULT_ROUTING}
        poisoned=copy.deepcopy(self.tool._accepted)
        with patch.object(kernel.local_layout,'solve',side_effect=AssertionError('must not route during export')):
            r=self.tool.export(filename='forbidden.vsdx',expected_version=1)
        self.assertEqual(r['error_code'],'FROZEN_STATE_VIOLATION')
        self.assertEqual(poisoned,self.tool._accepted)
        self.tool._accepted=before
        self.fault('export-replan-flag',before,r,'FROZEN_STATE_VIOLATION')

    def test_frozen_export_real_writer_no_router(self):
        if not Path(kernel.vsdx_writer.STENCIL).exists():self.skipTest('stencil unavailable')
        before=copy.deepcopy(self.tool._accepted)
        with patch.object(kernel.local_layout,'solve',side_effect=AssertionError('unexpected reroute')):
            r=self.tool.export(filename='test.vsdx',expected_version=1)
        self.assertEqual(r['status'],'PASS',r)
        self.assertEqual(before,self.tool._accepted)
        self.assertEqual(r['consistency']['status'],'PASS')

    def test_close_and_new_instance_no_recovery(self):
        self.apply()
        self.assertEqual(self.tool.close(expected_version=1)['status'],'PASS')
        self.assertEqual(self.tool.inspect()['error_code'],'SESSION_LOST')
        self.assertEqual(DiagramTool(self.tmp.name).inspect()['error_code'],'SESSION_LOST')

    def test_preview_is_bound_to_snapshot(self):
        r=self.tool.preview(filename='preview.svg',expected_version=1)
        self.assertEqual(r['status'],'PASS')
        text=Path(r['artifact_refs'][0]).read_text(encoding='utf-8')
        self.assertIn(r['geometry_hash'],text)
        self.assertIn('data-edge="request"',text)

    def test_unknown_constraints_not_silently_ignored(self):
        t=DiagramTool(Path(self.tmp.name)/'invalid')
        self.assertEqual(t.create(fixture(),effective_constraints={'newUnsupportedRule':True})['error_code'],'UNSUPPORTED')

    def test_create_cannot_bypass_state_budget(self):
        t=DiagramTool(Path(self.tmp.name)/'unbounded')
        cfg=copy.deepcopy(kernel.DEFAULT_ROUTING);cfg['maxStates']=10**12
        self.assertEqual(t.create(fixture(),routing=cfg)['error_code'],'BUDGET_EXHAUSTED')
        self.assertIsNone(t._accepted)

    def test_create_manifest_exception_leaves_session_empty(self):
        t=DiagramTool(Path(self.tmp.name)/'manifest-fail')
        with patch('diagram_session.Path.read_bytes',side_effect=OSError('manifest read failure')):
            response=t.create(fixture())
        self.assertEqual(response['status'],'FAILED')
        self.assertIsNone(t._accepted)
        self.assertEqual(t.accepted_version,0)
        self.assertEqual(t.create(fixture())['status'],'PASS')

    def test_missing_label_and_changed_topology_rejected(self):
        before=copy.deepcopy(self.tool._accepted);work=copy.deepcopy(before)
        work['edges'][0].pop('label')
        with self.assertRaises(kernel.KernelError) as error:kernel.validate_routes(work,{},self.tool._business)
        self.assertEqual(error.exception.code,'LABEL_FAILED')
        work=copy.deepcopy(before);work['edges'][0]['direction']='none'
        with self.assertRaises(kernel.KernelError) as error:kernel.validate_routes(work,{},self.tool._business)
        self.assertEqual(error.exception.code,'SEMANTIC_MISMATCH')


if __name__=='__main__':unittest.main()
