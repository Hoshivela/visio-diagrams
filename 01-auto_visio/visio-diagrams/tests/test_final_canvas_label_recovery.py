import unittest
import tempfile
from dataclasses import replace
from copy import deepcopy

from visio_core.edge_labels import frames, measure_labels, ownership, route_tracks
from visio_core.candidate_experiment import Experiment
from visio_core.execution import SearchStop
from visio_core.final_canvas_label_recovery import audit, recover
from visio_core.geometry import EPS, box_distance
from visio_core.page_fit import apply_page, make_policy
from visio_core.resources import DEFAULT_FONT
from visio_core.service import GenerationConfig
from visio_core.text_layout import WindowsFont


class FinalCanvasRecoveryTests(unittest.TestCase):
    def test_twelve_routes_are_recorded_and_thirteenth_cannot_start(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=Experiment(directory,[],None,batch='test');ledger.enable_complete_route_budget(12)
            trial={'candidateId':'c01','experimentIdentity':'test-c01','routingAttempts':[]}
            for i in range(12):
                start=ledger.started(trial);ledger.before_complete_route(trial)
                route={'nodes':[{'id':'n','x':0.,'y':0.}],
                       'edges':[{'id':'line','routePoints':[[0.,0.],[1.+i,1.]]}]}
                ledger.complete_route_formed(trial,route);ledger.finished(trial,start)
            self.assertEqual(len(ledger.data['completeRoutes']),12)
            with self.assertRaises(SearchStop):ledger.before_complete_route(trial)

    def test_environment_retry_reuses_existing_geometry_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=Experiment(directory,[],None,batch='first')
            scene={'nodes':[{'id':'a','x':0.,'y':0.,'w':1.,'h':1.}], 'groups':[],
                   'page':{'width':5.,'height':5.},'edges':[]}
            trial={'candidateId':'c01','family':'f'}
            self.assertTrue(ledger.preflight(scene,{},trial))
            retry={'candidateId':'c02','family':'f'}
            self.assertFalse(ledger.preflight(scene,{},retry))
            ledger.retest_reason='desktop access restored';ledger.retest_kind='environmentRetests'
            self.assertTrue(ledger.preflight(scene,{},retry))
            self.assertEqual(len(ledger.data['geometries']),1)
            self.assertEqual(len(ledger.data['environmentRetests']),1)

    def scene(self, target, adjacent, width):
        node = {'id':'anchor','kind':'rect','x':1.,'y':1.,'w':1.,'h':1.}
        scene = {'nodes':[node], 'groups':[], 'page':{'width':width,'height':8.},
                 'edges':[target,adjacent]}
        original = {'nodes':[{'id':'anchor'}], 'page':{}, 'layout':{},
                    'edges':[{'id':target['id'],'text':target['text'],'fontSize':10},
                             {'id':adjacent['id'],'text':''}]}
        config = GenerationConfig(min_font_pt=8)
        config = replace(config,page_policy=make_policy(original,config))
        tracks = route_tracks(scene['edges'],lambda:None)
        scene['_labelOwnership'] = {target['id']:ownership(target,tracks,None,lambda:None)}
        return scene,original,config

    def test_current_gap_fraction_finds_a_position_smaller_than_fixed_step(self):
        target={'id':'alpha','text':'check scope','fontSize':10,'routePoints':[[1.,4.],[8.,4.]],
                'label':{'x':3.5,'y':3.70,'w':1.,'h':.26}}
        adjacent={'id':'beta','text':'','routePoints':[[1.,3.68],[8.,3.68]]}
        scene,original,config=self.scene(target,adjacent,9.)
        self.assertTrue(scene['_labelOwnership']['alpha']['ambiguous'])
        with WindowsFont(DEFAULT_FONT) as font:
            measured=measure_labels(original['edges'],font)
            old=[box_distance(box,*target['routePoints']) for _,box,_,_,_ in
                 frames(target['routePoints'],measured['alpha'],[],near_only=True,checkpoint=lambda:None)]
            self.assertGreaterEqual(min(old),.04-EPS)
            repaired,report=recover(scene,original,measured,config,{},checkpoint=lambda:None)
        self.assertEqual(report[0]['method'],'toward_existing_segment')
        self.assertFalse(repaired['_labelOwnership']['alpha']['ambiguous'])
        self.assertLess(repaired['_labelOwnership']['alpha']['ownDistanceMm'],.04*25.4)

    def test_final_page_margin_enables_measured_wrap(self):
        target={'id':'gamma','text':'整理数据清单','fontSize':10,'routePoints':[[6.,1.],[6.,7.]],
                'label':{'x':4.9,'y':3.5,'w':1.,'h':.26}}
        adjacent={'id':'delta','text':'','routePoints':[[4.85,1.],[4.85,7.]]}
        scene,original,config=self.scene(target,adjacent,6.16)
        scene['nodes'].append({'id':'barrier','kind':'rect','x':5.915,'y':3.45,'w':.05,'h':.4})
        original['nodes'].append({'id':'barrier'})
        self.assertTrue(scene['_labelOwnership']['gamma']['ambiguous'])
        with WindowsFont(DEFAULT_FONT) as font:
            measured=measure_labels(original['edges'],font)
            minimum=min(v['width']+.02 for v in measured['gamma'])
            self.assertLess(scene['page']['width']-6.,minimum+.04)
            fitted=deepcopy(scene);apply_page(fitted,original,{},config,None)
            shift=fitted['edges'][0]['routePoints'][0][0]-6.
            self.assertGreater(fitted['page']['width']-(6.+shift),minimum+.04)
            repaired,report=recover(scene,original,measured,config,{},checkpoint=lambda:None)
        self.assertEqual(report[0]['method'],'measured_near_segment')
        self.assertEqual(repaired['edges'][0]['text'].replace('\n',''),target['text'])
        self.assertFalse(repaired['_labelOwnership']['gamma']['ambiguous'])
        apply_page(repaired,original,{},config,None)
        _,problems=audit(repaired,lambda:None)
        self.assertFalse(problems)


if __name__=='__main__':unittest.main()
