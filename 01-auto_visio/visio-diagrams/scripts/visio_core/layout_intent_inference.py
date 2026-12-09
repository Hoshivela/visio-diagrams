"""Infer structural evidence and bounded layout options without reading reference diagrams.

Geometry direction is not identifiable from an arrow alone.  Confidence values
below describe the *layout choice*, not the certainty of observed topology;
they are deliberately conservative and are not calibrated probabilities.
"""
from collections import Counter, defaultdict, deque
from copy import deepcopy
from math import floor, sqrt

from .errors import GenerationError
from .intent_layout import leaf_sizes


def _partition(signatures):
    ranks={signature:index for index,signature in enumerate(sorted(set(signatures.values())))}
    return {node:ranks[signature] for node,signature in signatures.items()}


def _structural_colors(nodes,edges,owner):
    """Partition by directed/role-labelled neighborhoods, never by ID or label."""
    adjacency={key:[] for key in nodes}
    for edge in edges:
        a,b,role=edge['from'],edge['to'],edge.get('role','main')
        adjacency[a].append(('out',role,owner.get(a)==owner.get(b),b))
        adjacency[b].append(('in',role,owner.get(a)==owner.get(b),a))
    initial={key:tuple(sorted(Counter((d,r,local) for d,r,local,_ in items).items())) for key,items in adjacency.items()}
    colors=_partition(initial)
    for _ in range(len(nodes)):
        signatures={key:(colors[key],tuple(sorted((d,r,local,colors[other]) for d,r,local,other in items))) for key,items in adjacency.items()}
        refined=_partition(signatures)
        old_partition={frozenset(k for k in nodes if colors[k]==color) for color in set(colors.values())}
        new_partition={frozenset(k for k in nodes if refined[k]==color) for color in set(refined.values())}
        colors=refined
        if old_partition==new_partition:break
    return colors


def _graph_features(members,edges):
    members=set(members); internal=[e for e in edges if e['from'] in members and e['to'] in members]
    main=[e for e in internal if e.get('role','main')=='main']
    succ=defaultdict(list);pred=defaultdict(list); degree={k:{'in':0,'out':0} for k in members}
    for e in internal:
        degree[e['from']]['out']+=1;degree[e['to']]['in']+=1
    for e in main:succ[e['from']].append(e['to']);pred[e['to']].append(e['from'])
    involved=set(succ)|set(pred)
    roots=[k for k in involved if not pred[k]]
    unique=(bool(involved) and len(roots)==1 and all(len(v)<=1 for v in succ.values())
            and all(len(v)<=1 for v in pred.values()))
    chain=[];cycle=False
    if unique:
        k=roots[0];seen=set()
        while k not in seen:
            seen.add(k);chain.append(k)
            if not succ[k]:break
            k=succ[k][0]
        cycle=bool(succ[chain[-1]]) or seen!=involved
        if cycle:chain=[]
    # Kahn's cycle test is independent of list ordering.
    indegree={k:0 for k in members};nexts=defaultdict(list)
    for e in internal:indegree[e['to']]+=1;nexts[e['from']].append(e['to'])
    todo=deque(k for k,v in indegree.items() if not v);visited=0
    while todo:
        k=todo.popleft();visited+=1
        for target in nexts[k]:
            indegree[target]-=1
            if indegree[target]==0:todo.append(target)
    cycle=cycle or visited<len(members)
    paths=[];pending=[([root],root) for root in roots]
    while pending and len(paths)<32:
        path,last=pending.pop()
        following=[node for node in succ[last] if node not in path]
        if not following:
            paths.append(path)
        else:
            pending.extend((path+[node],node) for node in following)
    external=[e for e in edges if (e['from'] in members)!=(e['to'] in members)]
    return {'nodeCount':len(members),'directedInternalEdges':len(internal),'mainEdges':len(main),
            'auxiliaryEdges':sum(e.get('role','main')!='main' for e in internal),
            'indegreeOutdegree':degree,'mainBranchNodes':sum(len(v)>1 for v in succ.values()),
            'mainMergeNodes':sum(len(v)>1 for v in pred.values()),
            'branchNodesAllRoles':sum(x['out']>1 for x in degree.values()),
            'mergeNodesAllRoles':sum(x['in']>1 for x in degree.values()),
            'hasCycle':cycle,'externalIn':sum(e['to'] in members for e in external),
            'externalOut':sum(e['from'] in members for e in external),
            'uniqueMainChain':chain,'mainChainCandidates':paths,'mainChainCandidatesTruncated':bool(pending),
            'mainChainCoverage':len(chain)/len(members) if members else 0.}


def _fold_steps(count,capacity):
    """Build a bounded serpentine walk; capacity comes from geometry, not IDs."""
    steps=[];direction='right';used=1
    for _ in range(max(0,count-1)):
        if used>=capacity:
            steps.append('down');direction='left' if direction=='right' else 'right';used=1
        else:
            steps.append(direction);used+=1
    return steps


def infer_layout_intent(original,layout,font=None,*,overrides=None,protection_mode='C'):
    """Return a private LayoutIntent dictionary and complete, auditable inference trace.

    Overrides are private caller-confirmed options; the raw-input experiment
    calls this without overrides. Symmetric nodes cannot be uniquely ordered by
    graph structure, so the rendering fallback is reported explicitly.
    """
    if protection_mode not in ('A','B','C'):
        raise GenerationError('INFERENCE_MODE_INVALID','Unknown feedback mode','$.experimentalIntent')
    groups=layout.get('groups',[]);nodes={n['id']:n for n in original['nodes']}
    members=[k for g in groups for k in g['members']]
    if not groups or len(members)!=len(set(members)) or set(members)!=set(nodes):
        raise GenerationError('INFERENCE_GROUP_COVERAGE','Inference requires disjoint groups covering all leaves','$.layout.groups')
    owner={k:g['id'] for g in groups for k in g['members']};edges=original['edges']
    colors=_structural_colors(nodes,edges,owner)
    sized=deepcopy(nodes)
    for n in sized.values():n['_input']={k:n[k] for k in ('size','position','draft') if k in n}
    if font is not None:leaf_sizes(sized,edges,font,2.5,False)
    else:
        for n in sized.values():
            size=n.get('size',{});n['w']=size.get('width',1.2);n['h']=size.get('height',.6)
    override=overrides or {};reports=[];specs=[]
    for group in groups:
        gid=group['id'];members=list(group['members']);feature=_graph_features(members,edges)
        buckets=defaultdict(list)
        for key in members:buckets[colors[key]].append(key)
        ambiguous=[v for v in buckets.values() if len(v)>1]
        canonical=[k for color in sorted(buckets) for k in buckets[color]]
        chain=feature['uniqueMainChain'];explicit=deepcopy(override.get(gid,{}))
        declared=[list(seq) for seq in layout.get('order',[]) if set(seq)==set(members) and len(seq)==len(members)]
        authored_sequence=declared[0] if len(declared)==1 else None
        feature['explicitOrders']=[list(seq) for seq in layout.get('order',[]) if set(seq)<=set(members)]
        feature['parallelGroups']=[list(seq) for seq in layout.get('parallel',[]) if set(seq)<=set(members)]
        span=sum(sized[k]['w'] for k in chain)+max(0,len(chain)-1)*.8
        area=sum(sized[k]['w']*sized[k]['h'] for k in chain)
        budget=max(3.0,2.0*sqrt(area)) if chain else None
        dimension_explicit=bool(layout.get('_directionExplicit'))
        direction=layout.get('direction','down') if dimension_explicit else None
        evidence=['Directed relationships determine connectivity, not physical direction.']
        rejected=[];strategy=None;sequence=chain or canonical;confidence=.25;source='default';binding='soft'
        if explicit.get('layoutStrategy'):
            strategy=explicit['layoutStrategy'];source='explicit';binding=explicit.get('binding','hard');confidence=1.0
            sequence=list(explicit.get('mainSequence') or sequence);evidence.append('Confirmed private strategy overrides automatic options.')
        elif direction:
            strategy='horizontal_row' if direction=='right' else 'vertical_column'
            source='explicit';binding='hard';confidence=1.0
            evidence.append('The original input explicitly specifies the global physical direction.')
        elif authored_sequence is not None:
            strategy='vertical_column';sequence=authored_sequence
            evidence.append('The full explicit member order is preserved along the product default direction; that direction was not author-confirmed.')
        elif chain and len(chain)==len(members) and span>budget:
            strategy='folded_chain';evidence.append('A unique main chain exceeds a content-derived compactness budget; folding is a default preference, not an authored fact.')
        elif chain and len(chain)==len(members):
            strategy='vertical_column';evidence.append('A unique main chain has no physical direction; vertical is the conservative default.')
        else:
            strategy='horizontal_row';evidence.append('No unique spanning main chain; row is a safe default, not a direction inference.')
            rejected.append({'strategy':'folded_chain','reason':'No unique spanning directed main chain.'})
        if authored_sequence is not None and not explicit.get('mainSequence'):
            sequence=authored_sequence
        spec={'groupId':gid,'layoutStrategy':strategy,'mainSequence':sequence,'source':source,
              'confidence':confidence,'binding':binding,'spacing':.8}
        if strategy=='folded_chain':
            if not chain or sequence!=chain:
                raise GenerationError('INFERENCE_CHAIN_REQUIRED','Folded strategy needs a unique or explicitly supported main chain','$.experimentalIntent',group=gid)
            average=span/max(1,len(chain));capacity=max(2,min(len(chain),floor((budget+.8)/max(.1,average))))
            spec['foldPolicy']={'steps':_fold_steps(len(chain),capacity)}
            spec['mainAxis']='x/y'
        else:
            spec['direction']='right' if strategy=='horizontal_row' else 'down'
            spec['mainAxis']='x' if strategy=='horizontal_row' else 'y'
        for key in ('mainAxis','alignment','spacing','direction','foldPolicy','branchOrder'):
            if key in explicit:spec[key]=explicit[key]
        alternatives=[{'strategy':s,'status':'SELECTED' if s==strategy else 'REJECTED' if s=='folded_chain' and not (chain and len(chain)==len(members)) else 'COMPATIBLE_UNRESOLVED',
                       'basis':'geometry direction is not determined by the graph'}
                      for s in ('horizontal_row','vertical_column','folded_chain')]
        if ambiguous and not chain:
            evidence.append('Structurally indistinguishable members have no unique identity-preserving order; the fallback uses their supplied membership order only for rendering.')
        if not direction and not explicit:
            evidence.append('No author-confirmed geometric direction, fold position, or reading order was supplied.')
        reports.append({'groupId':gid,'selectedStrategy':strategy,'confidence':confidence,'source':source,'binding':binding,
                        'confidenceCalibration':'UNCALIBRATED_NOT_A_PROBABILITY','alternativeStrategies':alternatives,
                        'evidence':evidence,'rejectedReasons':rejected,'features':feature,
                        'symmetricMemberClasses':ambiguous,'renderOrderStatus':'EXPLICIT_ORDER' if explicit.get('mainSequence') or authored_sequence is not None else 'AMBIGUOUS_DEFAULT' if ambiguous and not chain else 'STRUCTURALLY_ORDERED',
                        'estimatedStraightWidthIn':span if chain else None,'compactnessBudgetIn':budget})
        specs.append(spec)
    # Topological group order from actual main links. Equal structural keys use
    # input membership order only as an explicitly reported rendering fallback.
    features={r['groupId']:r['features'] for r in reports}
    keys={g['id']:(features[g['id']]['externalIn'],features[g['id']]['externalOut'],
                   features[g['id']]['directedInternalEdges'],features[g['id']]['nodeCount'],
                   tuple(sorted(colors[k] for k in g['members']))) for g in groups}
    group_ids=[g['id'] for g in groups];incoming={k:set() for k in group_ids};outgoing={k:set() for k in group_ids}
    for e in edges:
        a,b=owner[e['from']],owner[e['to']]
        if a!=b and e.get('role','main')=='main':outgoing[a].add(b);incoming[b].add(a)
    order=[];ambiguous_groups=[]
    while len(order)<len(groups):
        ready=[k for k in group_ids if k not in order and incoming[k]<=set(order)]
        if not ready:
            ready=[k for k in group_ids if k not in order]
        ready.sort(key=lambda k:keys[k])
        tied=[k for k in ready if keys[k]==keys[ready[0]]]
        if len(tied)>1:ambiguous_groups.append(tied)
        order.append(ready[0])
    order_rank={k:i for i,k in enumerate(order)}
    pairs={(owner[e['from']],owner[e['to']]) for e in edges if e.get('role','main')=='main' and owner[e['from']]!=owner[e['to']]}
    relations=[{'first':a,'second':b,'relation':'left_of' if direction=='right' else 'above',
                'source':'explicit' if direction else 'default','confidence':1. if direction else .25,
                'binding':'hard' if direction else 'soft','corridor':.8}
               for a,b in sorted(pairs,key=lambda pair:(order_rank[pair[0]],order_rank[pair[1]]))]
    data={'source':'default','confidence':.25,'binding':'soft','readingOrder':order,
          'overallAspectPreference':'balanced','groupIntents':specs,'macroRelations':relations,'protectionMode':protection_mode}
    trace={'schema':'visio.layout-inference/experimental-1','inputBasis':'business structure, explicit constraints, measured node sizes; no manual reference',
           'confidenceCalibration':'UNCALIBRATED','globalDirectionEvidence':'explicit' if direction else 'ABSENT_DEFAULT_DOWN',
           'aspectEvidence':'ABSENT_ENGINEERING_DEFAULT_BALANCED_NOT_AUTHOR_INTENT','groupOrder':order,'ambiguousGroupTies':ambiguous_groups,
           'groups':reports,'warnings':['Equivalent graph vertices cannot have a unique ID-independent order without additional input.'] if any(r['symmetricMemberClasses'] for r in reports) else []}
    return data,trace
