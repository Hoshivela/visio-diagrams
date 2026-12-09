"""Diagnose and reroute one shared-node connector for a measured label conflict."""
from collections import defaultdict
from copy import deepcopy
import hashlib
import json
import math

from .edge_labels import ownership_ambiguous
from .errors import GenerationError
from .geometry import EPS, box_distance
from .routing import (_SeparatedChannels, connector_port, port_options, route_edge,
                      route_statistics, detour_review, STATE_LIMIT)


def _end_at(edge, node):
    return next((end for end in ('from','to') if edge[end] == node), None)


def _segments(edge):
    for index,(a,b) in enumerate(zip(edge['routePoints'],edge['routePoints'][1:])):
        if abs(a[1]-b[1]) <= EPS and abs(a[0]-b[0]) > EPS:
            yield index,0,a,b
        elif abs(a[0]-b[0]) <= EPS and abs(a[1]-b[1]) > EPS:
            yield index,1,a,b


def diagnose(scene, original, measured):
    """Find ambiguities whose route is crowded by same-side shared-node tracks."""
    authored={e['id']:e for e in original['edges']}
    nodes={n['id']:n for n in scene['nodes']}
    diagnostics=[]
    for edge in scene['edges']:
        prior=scene.get('_labelOwnership',{}).get(edge['id'],{})
        label=edge.get('label') or edge.get('_inlineLabel')
        if not label or not ownership_ambiguous(prior) or edge['id'] not in measured:
            continue
        runs=list(_segments(edge))
        if not runs:continue
        index,axis,a,b=min(runs,key=lambda s:(box_distance(label,s[2],s[3]),-math.dist(s[2],s[3])))
        depth=label['h' if axis==0 else 'w']
        along=label['w' if axis==0 else 'h']
        needed=depth+.08
        lo,hi=sorted((a[axis],b[axis]));shared=[];nearby=[]
        for other in scene['edges']:
            if other['id']==edge['id']:continue
            shared_nodes=set((edge['from'],edge['to'])) & set((other['from'],other['to']))
            for j,other_axis,c,d in _segments(other):
                if other_axis!=axis:continue
                olo,ohi=sorted((c[axis],d[axis]));overlap=min(hi,ohi)-max(lo,olo)
                gap=abs(a[1-axis]-c[1-axis])
                if overlap <= EPS or gap >= needed:continue
                row={'edge':other['id'],'segment':j,'gapIn':gap,'overlapIn':overlap,
                     'sideOfFocus':1 if c[1-axis]>a[1-axis] else -1}
                nearby.append(row)
                for node in shared_nodes:
                    first_end=_end_at(edge,node);other_end=_end_at(other,node)
                    first_side=edge.get(first_end+'Port');other_side=other.get(other_end+'Port')
                    if first_side and first_side==other_side:
                        shared.append({**row,'node':node,'focusEnd':first_end,'neighborEnd':other_end,
                                       'sharedSide':first_side})
        if not shared:continue
        shared.sort(key=lambda x:(x['gapIn'], -x['overlapIn'], x['edge'],x['node']))
        local_node=nodes[shared[0]['node']]
        def normalized(points):
            return [[round(x-local_node['x'],6),round(y-local_node['y'],6)] for x,y in points]
        by_id={e['id']:e for e in scene['edges']}
        signature={'focus':edge['id'],'focusRoute':normalized(edge['routePoints']),
                   'sharedNode':shared[0]['node'],
                   'neighbors':sorted((n['edge'],n['segment'],round(n['gapIn'],6),
                                       normalized(by_id[n['edge']]['routePoints'])) for n in nearby)}
        key=hashlib.sha256(json.dumps(signature,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        diagnostics.append({'edge':edge['id'],'nearestOtherEdge':prior.get('nearestOtherEdge'),
            'deltaMm':prior.get('deltaMm'),'supportSegment':index,'axis':'x' if axis==0 else 'y',
            'supportLengthIn':hi-lo,'labelAlongIn':along,'labelDepthIn':depth,'requiredChannelIn':needed,
            'nearbyParallel':nearby,'sharedSameSide':shared,'localSignature':key,
            'authoredFixedRoute':bool(authored[edge['id']].get('route') or edge.get('fixedRoute'))})
    diagnostics.sort(key=lambda d:(-max((d['requiredChannelIn']-n['gapIn'] for n in d['sharedSameSide']),default=0),
                                   -len(d['sharedSameSide']),d['edge']))
    return diagnostics


def actions(scene, original, diagnostics):
    """Prefer one changed shared-node side; honor authored sides and fixed routes."""
    edges={e['id']:e for e in scene['edges']};authored={e['id']:e for e in original['edges']}
    nodes={n['id']:n for n in scene['nodes']};result=[];seen=set()
    for diagnosis in diagnostics:
        for shared in diagnosis['sharedSameSide']:
            node=shared['node']
            for edge_id in (diagnosis['edge'],shared['edge']):
                edge=edges[edge_id];source=authored[edge_id];end=_end_at(edge,node)
                if source.get('route') or edge.get('fixedRoute') or source.get(end+'Port'):continue
                peer=nodes[edge['to' if end=='from' else 'from']];origin=nodes[node]
                dx=(peer['x']+peer['w']/2)-(origin['x']+origin['w']/2)
                dy=(peer['y']+peer['h']/2)-(origin['y']+origin['h']/2)
                horizontal='right' if dx>=0 else 'left';vertical='bottom' if dy>=0 else 'top'
                current=edge[end+'Port'];order=[horizontal,vertical,'top','right','left','bottom']
                for side in order:
                    identity=(diagnosis['localSignature'],edge_id,node,side)
                    if side==current or identity in seen:continue
                    seen.add(identity)
                    result.append({'focusEdge':diagnosis['edge'],'edge':edge_id,'sharedNode':node,
                                   'sharedEnd':end,'beforeSide':current,'afterSide':side,
                                   'localSignature':diagnosis['localSignature'],
                                   'requiredChannelIn':diagnosis['requiredChannelIn'],
                                   'neighborGapIn':shared['gapIn'],'neighbor':shared['edge']})
    return result


def replan(scene, original, measured, blockers, action, *, checkpoint):
    """Replan a single connector while reserving all other routes and port slots."""
    work=deepcopy(scene);nodes={n['id']:n for n in work['nodes']}
    by_id={e['id']:e for e in work['edges']};edge=by_id[action['edge']]
    authored={e['id']:e for e in original['edges']}[edge['id']]
    if edge.get('fixedRoute') or authored.get('route') or authored.get(action['sharedEnd']+'Port'):
        return None,{'status':'BLOCKED_AUTHORED_CONSTRAINT'}
    used=defaultdict(list)
    for other in work['edges']:
        if other['id']==edge['id']:continue
        for end in ('from','to'):
            port=connector_port(other,end,nodes)
            used[other[end],port.side].append(port.fraction)
    candidate=dict(edge)
    for end in ('from','to'):
        candidate.pop(end+'Fraction',None)
        if authored.get(end+'Port'):candidate[end+'Port']=authored[end+'Port']
        else:candidate.pop(end+'Port',None)
    try:
        sources=port_options(candidate,'from',nodes,used,set(),checkpoint)
        targets=port_options(candidate,'to',nodes,used,set(),checkpoint)
        if action['sharedEnd']=='from':sources=[p for p in sources if p.side==action['afterSide']]
        else:targets=[p for p in targets if p.side==action['afterSide']]
        if not sources or not targets:return None,{'status':'BLOCKED_PORT_CAPACITY'}
        channels=_SeparatedChannels(work,blockers,candidate,checkpoint)
        states=0
        def consume():
            nonlocal states
            states+=1
            return states < STATE_LIMIT
        tested=route_edge(candidate,channels,sources,targets,measured.get(edge['id']),consume)
    except GenerationError as error:
        return None,{'status':'BLOCKED_ROUTER','diagnostic':error.diagnostic}
    if candidate['routePoints']==edge['routePoints']:
        return None,{'status':'UNCHANGED_ROUTE'}
    old={k:edge.get(k) for k in ('fromPort','toPort','fromFraction','toFraction','routePoints')}
    for key in ('fromPort','toPort','fromFraction','toFraction','routePoints'):
        edge.pop(key,None)
        if key in candidate:edge[key]=candidate[key]
    tracks=[(e['id'],a,b) for e in work['edges'] for a,b in zip(e['routePoints'],e['routePoints'][1:])]
    validation=work['_routingValidation']
    validation.update(route_statistics(work['edges'],nodes,tracks,checkpoint=checkpoint),
                      routeQuality=detour_review(work['edges'],{e['id']:e for e in original['edges']}))
    return work,{'status':'ROUTED','edge':edge['id'],'sharedNode':action['sharedNode'],
                 'before':old,'after':{k:edge.get(k) for k in ('fromPort','toPort','fromFraction','toFraction','routePoints')},
                 'localCandidatesTested':tested,'gridStates':states,'unchangedOtherRoutes':len(work['edges'])-1}
