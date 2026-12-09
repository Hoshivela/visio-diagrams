import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from visio_core.candidate_experiment import Experiment,current as current_budget
from visio_core.contracts import load,normalize
from visio_core.errors import GenerationError
from visio_core.layout_intent import current_intent
from visio_core.semantic_layout import evaluate,from_public,public_scope
from visio_core.service import GenerationConfig,generate


def sample():
    return {'schema':'visio.diagram/1.0','page':{},
      'nodes':[{'id':x,'text':x} for x in ('a','b','c','d')],
      'edges':[{'id':'ab','from':'a','to':'b'}],
      'layout':{'mode':'intent','groups':[{'id':'left','title':'Left','members':['a','b']},
                    {'id':'right','title':'Right','members':['c','d']}],
        'semantic':{'readingOrder':['left','right'],
          'groupLayouts':[{'group':'left','arrangement':'vertical_column','sequence':['a','b'],'direction':'down'},
                          {'group':'right','arrangement':'vertical_column','sequence':['c','d'],'direction':'down'}],
          'relations':[{'first':'left','second':'right','relation':'left_of'}],
          'regions':[{'id':'l','groups':['left']},{'id':'r','groups':['right']}],
          'equalExtents':[{'axis':'y','regions':['l','r']}],
          'alignments':[{'first':'left','second':'right','edge':'top'}]}}}


class PublicSemanticLayoutTests(unittest.TestCase):
    def test_distinct_outputs_each_accept_the_same_geometry(self):
        scene={'nodes':[{'id':'n','x':1.,'y':1.,'w':1.,'h':1.}],'groups':[],
               'page':{'width':3.,'height':3.},'edges':[]}
        paths=[]
        def inner(description,output,config,result,execution):
            ledger=current_budget();paths.append(ledger.path)
            accepted=ledger.preflight(scene,{}, {'family':'strategy_public','candidateId':'c01'})
            if not accepted:raise GenerationError('NO_VALID_CANDIDATE','Geometry was incorrectly reused','$.layout')
            result['status']='GENERATED'
        with tempfile.TemporaryDirectory() as folder,patch('visio_core.service._generate',side_effect=inner):
            first=generate(sample(),Path(folder)/'first.vsdx',config=GenerationConfig())
            second=generate(sample(),Path(folder)/'second.vsdx',config=GenerationConfig())
        self.assertEqual((first['status'],second['status']),('GENERATED','GENERATED'))
        self.assertNotEqual(paths[0],paths[1])
        self.assertNotEqual(first['semanticLayout']['outputIdentity'],second['semanticLayout']['outputIdentity'])

    def test_same_target_recovery_keeps_budget_and_deduplicates_within_call(self):
        scene={'nodes':[{'id':'n','x':1.,'y':1.,'w':1.,'h':1.}],'groups':[],
               'page':{'width':3.,'height':3.},'edges':[{'id':'line','routePoints':[[1.,1.],[2.,1.]]}]}
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'drawing.vsdx';first={'status':'FAILED'}
            with public_scope(sample(),output,first) as ledger:
                trial={'family':'strategy_public','candidateId':'c01','routingAttempts':[]}
                self.assertTrue(ledger.preflight(scene,{},trial))
                start=ledger.started(trial);ledger.complete_route_formed(trial,scene);ledger.finished(trial,start)
                ledger.overhead('test',2.0);first_path=ledger.path;seconds=ledger.data['routingFeedbackSeconds']
            second={'status':'FAILED'}
            with public_scope(sample(),output,second) as ledger:
                self.assertEqual(ledger.path,first_path)
                self.assertEqual(len(ledger.data['completeRoutes']),1)
                self.assertGreaterEqual(ledger.data['routingFeedbackSeconds'],seconds)
                self.assertTrue(ledger.preflight(scene,{}, {'family':'strategy_public','candidateId':'c01'}))
                self.assertFalse(ledger.preflight(scene,{}, {'family':'strategy_public','candidateId':'c02'}))
                ledger.overhead('test-again',.5)
                self.assertGreater(ledger.data['routingFeedbackSeconds'],seconds)
                second['status']='GENERATED'
            self.assertEqual(len(ledger.data['publicRetests']),1)
            self.assertEqual([x['status'] for x in ledger.data['publicRuns']],['FAILED','GENERATED'])

    def test_unfinished_legacy_target_is_recovered_but_other_output_is_separate(self):
        data=sample();identity=hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False,
                                 separators=(',',':'),allow_nan=False).encode('utf8')).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'original.vsdx';base=Path(folder)/'.visio-layout-search'/identity
            legacy=Experiment(base,[],None,batch='old')
            legacy.data['publicRuns']=[{'batch':'run1','status':'FAILED','output':str(target.resolve())}]
            legacy.data['routingFeedbackSeconds']=3.25;legacy.save()
            with public_scope(data,target,{'status':'FAILED'}) as restored:
                self.assertEqual(restored.path,legacy.path)
                self.assertEqual(restored.data['routingFeedbackSeconds'],3.25)
                self.assertTrue(restored.retest_reason)
            with public_scope(data,Path(folder)/'other.vsdx',{'status':'FAILED'}) as independent:
                self.assertNotEqual(independent.path,legacy.path)
                self.assertEqual(independent.data['routingFeedbackSeconds'],0)

    def test_existing_output_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'drawing.vsdx';output.write_bytes(b'existing drawing')
            result=generate(sample(),output,config=GenerationConfig())
            self.assertEqual(result['status'],'FAILED')
            self.assertEqual(result['diagnostics'][-1]['code'],'OUTPUT_EXISTS')
            self.assertEqual(output.read_bytes(),b'existing drawing')

    def test_formal_input_activates_current_service_and_internal_budget(self):
        data=sample();original,layout,_=normalize(load(data));intent,alignment=from_public(layout['semantic'],layout,[n['id'] for n in original['nodes']])
        self.assertEqual(intent.group_intents[0]['mainSequence'],['a','b'])
        self.assertEqual(intent.region_constraints[0]['binding'],'hard')
        self.assertEqual(alignment[0]['edge'],'top')
        with tempfile.TemporaryDirectory() as folder:
            result={'status':'FAILED'}
            with public_scope(data,Path(folder)/'drawing.vsdx',result) as ledger:
                self.assertIs(current_intent(),ledger.intents['strategy_public'])
                self.assertIs(current_budget(),ledger)
                self.assertEqual(ledger.data['limits']['uniqueCompleteRoutes'],12)
                self.assertEqual(ledger.data['limits']['prechecks'],16)
                self.assertTrue(ledger.final_canvas_labels)
                result['status']='GENERATED'
            self.assertIsNone(current_intent());self.assertIsNone(current_budget())
            self.assertEqual(ledger.data['publicRuns'][0]['status'],'GENERATED')

    def test_old_input_never_activates_semantic_constraints(self):
        data=sample();data['layout'].pop('semantic');normalize(load(data))
        with tempfile.TemporaryDirectory() as folder:
            with public_scope(data,Path(folder)/'drawing.vsdx',{}) as ledger:
                self.assertIsNone(ledger);self.assertIsNone(current_intent());self.assertIsNone(current_budget())
            self.assertEqual(list(Path(folder).iterdir()),[])

    def test_unknown_group_and_coordinates_are_rejected(self):
        data=sample();data['layout']['semantic']['groupLayouts'][0]['group']='missing'
        with self.assertRaises(GenerationError):normalize(load(data))
        data=sample();data['layout']['semantic']['groupLayouts'][0]['spacing']=1.2
        with self.assertRaises(GenerationError):normalize(load(data))

    def test_equal_height_does_not_mask_shifted_alignment(self):
        data=sample();original,layout,_=normalize(load(data));intent,align=from_public(layout['semantic'],layout,[n['id'] for n in original['nodes']])
        scene={'groups':[{'id':'left','x':0.,'y':0.,'w':1.,'h':5.},
                         {'id':'right','x':3.,'y':.2,'w':1.,'h':5.}]}
        result=evaluate(scene,intent,align)
        self.assertTrue(result['regionChecks'][0]['met'])
        self.assertEqual(result['alignments'][0]['status'],'FAIL')
        self.assertEqual(result['status'],'FAIL')

    def test_context_resets_after_failed_generation(self):
        with tempfile.TemporaryDirectory() as folder:
            result={'status':'FAILED'}
            with self.assertRaisesRegex(RuntimeError,'test'):
                with public_scope(sample(),Path(folder)/'drawing.vsdx',result):raise RuntimeError('test')
            self.assertIsNone(current_intent());self.assertIsNone(current_budget())
            self.assertEqual(result['semanticLayout']['limits']['uniqueCompleteRoutes'],12)

    def test_public_generate_supplies_the_semantic_context(self):
        def inner(description,output,config,result,execution):
            self.assertIsNotNone(current_intent())
            self.assertTrue(current_budget().final_canvas_labels)
            self.assertEqual(len(current_intent().region_constraints),1)
            result['status']='GENERATED'
        with tempfile.TemporaryDirectory() as folder,patch('visio_core.service._generate',side_effect=inner):
            result=generate(sample(),Path(folder)/'drawing.vsdx',config=GenerationConfig())
            self.assertEqual(result['status'],'GENERATED')
            self.assertEqual(result['semanticLayout']['alignmentCount'],1)
            self.assertEqual(result['semanticLayout']['limits']['uniqueCompleteRoutes'],12)


if __name__=='__main__':unittest.main()
