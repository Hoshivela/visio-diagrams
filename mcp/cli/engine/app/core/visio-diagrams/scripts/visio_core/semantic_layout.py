"""Public semantic group layout and its bounded normal-service search."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path

from .errors import GenerationError
from .layout_intent import LayoutIntent, current_intent, experimental_layout

ALIGNMENT_TOLERANCE_IN = .001


def invalid(message, path='$.layout.semantic', **details):
    raise GenerationError('SEMANTIC_LAYOUT_INVALID', message, path, **details)


def keys(item, allowed, path):
    if not isinstance(item,dict):invalid('Expected an object',path)
    unknown=set(item)-set(allowed)
    if unknown:invalid('Unknown semantic fields',path,fields=sorted(unknown))


def array(value, path):
    if not isinstance(value,list):invalid('Expected an array',path)
    return value


def references(value, path):
    rows = array(value, path)
    for index, item in enumerate(rows):
        if not isinstance(item, str) or not item:
            invalid('Expected a nonempty identifier', f'{path}[{index}]')
    return rows


def from_public(raw, layout, node_ids):
    """Convert only caller-declared structure into the existing layout engine."""
    keys(raw,('readingOrder','groupLayouts','relations','regions','equalExtents','alignments'),'$.layout.semantic')
    groups={g['id']:g for g in layout.get('groups',[])}
    order=references(raw.get('readingOrder'),'$.layout.semantic.readingOrder')
    if not groups or len(order)!=len(groups) or len(set(order))!=len(order) or set(order)!=set(groups):
        invalid('Reading order must contain each declared group exactly once','$.layout.semantic.readingOrder')
    assigned=[m for g in groups.values() for m in g['members']]
    if len(assigned)!=len(node_ids) or set(assigned)!=set(node_ids):
        invalid('Semantic group layout requires every node in exactly one group')
    specs=[];seen=set()
    for index,item in enumerate(array(raw.get('groupLayouts'),'$.layout.semantic.groupLayouts')):
        path=f'$.layout.semantic.groupLayouts[{index}]'
        keys(item,('group','arrangement','sequence','direction','foldSteps'),path)
        gid=item.get('group');strategy=item.get('arrangement')
        if not isinstance(gid,str) or gid not in groups or gid in seen:invalid('Unknown or duplicate group',path,group=gid)
        seen.add(gid)
        sequence=references(item.get('sequence'),path+'.sequence')
        if len(sequence)!=len(groups[gid]['members']) or len(set(sequence))!=len(sequence) or set(sequence)!=set(groups[gid]['members']):
            invalid('Sequence must contain every group member once',path)
        if strategy not in ('horizontal_row','vertical_column','folded_chain'):
            invalid('Unknown group arrangement',path)
        spec={'groupId':gid,'layoutStrategy':strategy,'mainSequence':list(sequence),
              'source':'explicit','binding':'hard','confidence':1.}
        if strategy=='folded_chain':
            steps=array(item.get('foldSteps'),path+'.foldSteps')
            if len(steps)!=len(sequence)-1 or any(x not in ('left','right','up','down') for x in steps):
                invalid('Fold steps must describe every consecutive relation',path)
            if 'direction' in item:invalid('Use foldSteps for a folded chain',path)
            spec.update(mainAxis='x/y',foldPolicy={'steps':list(steps)})
        else:
            direction=item.get('direction','right' if strategy=='horizontal_row' else 'down')
            valid=('left','right') if strategy=='horizontal_row' else ('up','down')
            if direction not in valid or 'foldSteps' in item:invalid('Direction does not match arrangement',path)
            spec.update(mainAxis='x' if strategy=='horizontal_row' else 'y',direction=direction)
        specs.append(spec)
    if seen!=set(groups):invalid('Each group requires an arrangement','$.layout.semantic.groupLayouts')
    relations=[]
    for index,item in enumerate(array(raw.get('relations',[]),'$.layout.semantic.relations')):
        path=f'$.layout.semantic.relations[{index}]';keys(item,('first','second','relation'),path)
        a,b,kind=item.get('first'),item.get('second'),item.get('relation')
        if (not isinstance(a,str) or not isinstance(b,str) or a not in groups or b not in groups
                or a==b or kind not in ('left_of','right_of','above','below')):
            invalid('Relation needs two different groups and a supported direction',path)
        # Cross-column routes receive the standard wider macro corridor. The
        # caller provides neither numeric positions nor spacing.
        corridor=1.2 if kind in ('left_of','right_of') else .8
        relations.append({'first':a,'second':b,'relation':kind,'corridor':corridor,
                          'source':'explicit','binding':'hard','confidence':1.})
    regions=[]
    for index,item in enumerate(array(raw.get('regions',[]),'$.layout.semantic.regions')):
        path=f'$.layout.semantic.regions[{index}]';keys(item,('id','groups'),path)
        name=item.get('id');members=references(item.get('groups'),path+'.groups')
        if not isinstance(name,str) or not name or not members or len(members)!=len(set(members)) or not set(members)<=set(groups):
            invalid('Region must identify known, nonrepeated groups',path)
        if any(r['id']==name for r in regions):invalid('Duplicate region id',path+'.id')
        regions.append({'id':name,'groups':list(members)})
    constraints=[]
    for index,item in enumerate(array(raw.get('equalExtents',[]),'$.layout.semantic.equalExtents')):
        path=f'$.layout.semantic.equalExtents[{index}]';keys(item,('axis','regions'),path)
        names=references(item.get('regions'),path+'.regions');axis=item.get('axis')
        if axis not in ('x','y'):invalid('Extent axis must be x or y',path+'.axis')
        if len(names)<2 or len(set(names))!=len(names) or not set(names)<={r['id'] for r in regions}:
            invalid('Expected at least two distinct known regions',path+'.regions')
        constraints.append({'type':'regionExtent','axis':axis,'regions':list(names),'relation':'equal',
                            'binding':'hard','relativeTolerance':.01,'source':'explicit'})
    alignments=[]
    for index,item in enumerate(array(raw.get('alignments',[]),'$.layout.semantic.alignments')):
        path=f'$.layout.semantic.alignments[{index}]';keys(item,('first','second','edge'),path)
        if (not all(isinstance(item.get(key),str) and item[key] in groups for key in ('first','second'))
                or item['first']==item['second'] or item.get('edge') not in ('left','right','top','bottom')):
            invalid('Alignment needs two different known groups and a common edge',path)
        alignments.append(deepcopy(item))
    value={'source':'explicit','confidence':1.,'binding':'soft','protectionMode':'C',
           'overallAspectPreference':'balanced','readingOrder':list(order),'groupIntents':specs,
           'macroRelations':relations,'regions':regions,'spatialConstraints':constraints}
    return LayoutIntent.from_dict(value),alignments


def evaluate(scene, intent, alignments):
    """Check the declared semantic constraints; no external acceptance file."""
    from .region_extent import evaluate as evaluate_regions
    frames={g['id']:g for g in scene.get('groups',[])}
    checks=evaluate_regions(scene.get('groups',[]),intent.regions,intent.region_constraints)
    def edge(group,name):
        g=frames[group]
        return {'left':g['x'],'right':g['x']+g['w'],'top':g['y'],'bottom':g['y']+g['h']}[name]
    aligned=[]
    for row in alignments:
        if row['first'] not in frames or row['second'] not in frames:
            aligned.append({**row,'status':'FAIL','reason':'GROUP_MISSING'});continue
        diff=abs(edge(row['first'],row['edge'])-edge(row['second'],row['edge']))
        aligned.append({**row,'differenceMm':diff*25.4,'toleranceMm':ALIGNMENT_TOLERANCE_IN*25.4,
                        'status':'PASS' if diff<=ALIGNMENT_TOLERANCE_IN+1e-9 else 'FAIL'})
    return {'status':'PASS' if all(c['met'] for c in checks) and all(a['status']=='PASS' for a in aligned) else 'FAIL',
            'regionChecks':checks,'alignments':aligned,'source':'declared semantic input'}


def output_key(output):
    """Use the canonical target path to identify one recoverable task."""
    return os.path.normcase(str(Path(output).resolve()))


def ledger_folder(output, input_identity):
    """Separate independent targets while retaining unfinished legacy tasks."""
    target=output_key(output)
    output_identity=hashlib.sha256(target.encode('utf8')).hexdigest()
    base=Path(output).parent/'.visio-layout-search'/input_identity
    scoped=base/output_identity[:20]
    if (scoped/'candidate-budget.json').is_file():
        return scoped,output_identity,False
    old=base/'candidate-budget.json'
    if old.is_file():
        try:
            history=json.loads(old.read_text(encoding='utf8')).get('publicRuns',[])
            matches=[r for r in history if isinstance(r.get('output'),str) and output_key(r['output'])==target]
        except (OSError,ValueError,TypeError,AttributeError) as error:
            raise GenerationError('SEARCH_LEDGER_INVALID','Cannot inspect the existing search history',str(old)) from error
        if matches and matches[-1].get('status')!='GENERATED':
            return base,output_identity,True
    return scoped,output_identity,False


@contextmanager
def public_scope(description, output, result):
    """Automatically use the existing bounded search for explicit group intent."""
    from .contracts import load, normalize
    source=load(description)
    raw=source.get('layout',{}).get('semantic') if isinstance(source,dict) and isinstance(source.get('layout',{}),dict) else None
    if raw is None:
        yield None
        return
    original,layout,legacy=normalize(deepcopy(source))
    if legacy or layout['mode']!='intent':invalid('Semantic group layout requires intent mode')
    if current_intent() is not None:invalid('Nested layout intent is not supported')
    from .candidate_experiment import Experiment, current, experiment
    if current() is not None:invalid('Nested layout search is not supported')
    intent,alignments=from_public(raw,layout,[n['id'] for n in original['nodes']])
    canonical=json.dumps(source,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf8')
    identity=hashlib.sha256(canonical).hexdigest()
    folder,output_identity,legacy_ledger=ledger_folder(output,identity)
    plans=[{'name':'public','changedGroup':None,'reason':'caller semantic group layout',
            'intentObject':intent,'cross':None}]
    ledger=Experiment(folder,plans,None,batch='run1',family_limits={'strategy_public':12})
    if not legacy_ledger:
        existing=ledger.data.get('outputIdentity')
        if existing is not None and existing!=output_identity:
            invalid('Search ledger output identity collision')
        ledger.data['outputIdentity']=output_identity
    # A failed task may revisit prior geometries once, but not duplicate a
    # geometry again within this invocation.
    ledger.call_geometries=set()
    previous=ledger.data.setdefault('publicRuns',[])
    ledger.batch='run'+str(len(previous)+1)
    same_target=[r for r in previous if isinstance(r.get('output'),str) and output_key(r['output'])==output_key(output)]
    if same_target and same_target[-1].get('status')!='GENERATED':
        ledger.retest_reason='Retry after a recorded unsuccessful public generation'
        ledger.retest_kind='publicRetests'
    ledger.enable_complete_route_budget(12)
    ledger.layer_local_labels=True;ledger.local_route_labels=True;ledger.final_canvas_labels=True
    ledger.spatial_acceptance=lambda scene:evaluate(scene,intent,alignments)
    run={'batch':ledger.batch,'status':'RUNNING','inputIdentity':identity,'outputIdentity':output_identity,'output':str(Path(output).resolve())}
    previous.append(run);ledger.save()
    result['semanticLayout']={'status':'ACTIVE','source':'$.layout.semantic','searchLedger':str(ledger.path),
                              'inputIdentity':identity,'outputIdentity':output_identity,'legacyRecovery':legacy_ledger,
                              'groupCount':len(intent.group_intents),
                              'regionConstraintCount':len(intent.region_constraints),'alignmentCount':len(alignments)}
    try:
        with experiment(ledger),experimental_layout(intent):
            yield ledger
    finally:
        run['status']=result.get('status','FAILED');ledger.save()
        result['semanticLayout'].update(prechecks=len(ledger.data['prechecks']),
            uniqueCompleteRoutes=len(ledger.data['completeRoutes']),algorithmSeconds=ledger.data['routingFeedbackSeconds'],
            limits=ledger.data['limits'])
