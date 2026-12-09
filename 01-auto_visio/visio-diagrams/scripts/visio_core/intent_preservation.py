"""Trace and compare layout intent across bounded geometry feedback.

The tolerances below are explicit experimental engineering tolerances, not
statistical confidence thresholds or evidence of author intent.
"""
from copy import deepcopy
from itertools import combinations
from math import hypot, log

from .geometry import EPS, in_page, intersects
from .intent_layout import frame_group
from .intent_metrics import evaluate_intent

POSITION_TOLERANCE = .15        # normalized group-envelope displacement
SPACING_TOLERANCE_IN = .15     # drawing inches
ASPECT_LOG_TOLERANCE = .12     # absolute log ratio change
ORDER_TOLERANCE_IN = .04       # drawing inches


def snapshot(scene):
    keys=('id','x','y','w','h')
    return {'page':{k:scene['page'][k] for k in ('width','height') if k in scene['page']},
            'nodes':[{k:n[k] for k in keys} for n in scene['nodes']],
            'groups':[{k:g[k] for k in keys} for g in scene.get('groups',[])],
            'edges':[{k:e[k] for k in ('id','from','to','role') if k in e} for e in scene['edges']]}


def _envelope(groups):
    left=min(g['x'] for g in groups);top=min(g['y'] for g in groups)
    right=max(g['x']+g['w'] for g in groups);bottom=max(g['y']+g['h'] for g in groups)
    return left,top,max(right-left,EPS),max(bottom-top,EPS)


def _center(item):return item['x']+item['w']/2,item['y']+item['h']/2


def _key(check):
    return tuple(check.get(k) for k in ('kind','subject','first','second','requested','relation'))


def compare(reference,current,intent,*,stage,cause):
    """Each row records reference, actual, deviation, tolerance, provenance and phase."""
    before=snapshot(reference);after=snapshot(current)
    refgroups={g['id']:g for g in before['groups']};newgroups={g['id']:g for g in after['groups']}
    rows=[]
    def add(metric,subject,ref,actual,deviation,tolerance,exceeded,source=None):
        rows.append({'metric':metric,'subject':subject,'reference':ref,'actual':actual,'deviation':deviation,
                     'tolerance':tolerance,'exceeded':bool(exceeded),'source':source or intent.source,
                     'stage':stage,'cause':cause})
    if refgroups and set(refgroups)==set(newgroups):
        rx,ry,rw,rh=_envelope(list(refgroups.values()));ax,ay,aw,ah=_envelope(list(newgroups.values()))
        for gid in refgroups:
            r=_center(refgroups[gid]);a=_center(newgroups[gid]);rp=((r[0]-rx)/rw,(r[1]-ry)/rh);ap=((a[0]-ax)/aw,(a[1]-ay)/ah)
            delta=hypot(ap[0]-rp[0],ap[1]-rp[1])
            add('group_position_deviation',gid,list(rp),list(ap),delta,POSITION_TOLERANCE,delta>POSITION_TOLERANCE)
        rr=rw/rh;ar=aw/ah;diff=abs(log(ar/rr))
        add('aspect_ratio_deviation','group_envelope',rr,ar,diff,ASPECT_LOG_TOLERANCE,diff>ASPECT_LOG_TOLERANCE)
        if all(k in before['page'] and k in after['page'] for k in ('width','height')):
            rr=before['page']['width']/before['page']['height'];ar=after['page']['width']/after['page']['height'];diff=abs(log(ar/rr))
            add('aspect_ratio_deviation','page',rr,ar,diff,ASPECT_LOG_TOLERANCE,diff>ASPECT_LOG_TOLERANCE)
        ordered=[k for k in intent.reading_order if k in refgroups]
        for a,b in combinations(ordered,2):
            for axis in (0,1):
                x=_center(refgroups[b])[axis]-_center(refgroups[a])[axis];y=_center(newgroups[b])[axis]-_center(newgroups[a])[axis]
                changed=abs(x)>ORDER_TOLERANCE_IN and x*y<0 and abs(y)>ORDER_TOLERANCE_IN
                add('reading_order_deviation',a+':'+b+':'+('x' if axis==0 else 'y'),x,y,abs(y-x),ORDER_TOLERANCE_IN,changed)
    refchecks={_key(row):row for row in evaluate_intent(before,intent)['checks']}
    afterchecks={_key(row):row for row in evaluate_intent(after,intent)['checks']}
    names={'axis_order':'axis_order_deviation','main_sequence':'main_sequence_deviation','fold_step':'fold_step_deviation',
           'alignment':'alignment_deviation','macro_relation':'macro_relation_deviation',
           'group_spacing':'group_spacing_deviation','macro_corridor':'group_spacing_deviation'}
    for key,old in refchecks.items():
        if old['kind'] not in names or key not in afterchecks:continue
        new=afterchecks[key];label=old['subject']+(':'+str(old.get('first'))+':'+str(old.get('second')) if old.get('first') else '')
        if old['kind'] in ('group_spacing','macro_corridor'):
            x=old.get('gapIn',0.);y=new.get('gapIn',0.);delta=abs(y-x)
            # Increased or reduced spacing is still a deviation from the
            # initial geometry, even when the minimum clearance is satisfied.
            exceeded=delta>SPACING_TOLERANCE_IN
            add(names[old['kind']],label,x,y,delta,SPACING_TOLERANCE_IN,exceeded,old.get('source'))
        else:
            changed=old['met'] and not new['met']
            add(names[old['kind']],label,old['met'],new['met'],int(changed),0,changed,old.get('source'))
    oldnodes={n['id']:n for n in before['nodes']};newnodes={n['id']:n for n in after['nodes']}
    changes=[]
    for key,n in oldnodes.items():
        if key not in newnodes:continue
        dx=newnodes[key]['x']-n['x'];dy=newnodes[key]['y']-n['y'];distance=hypot(dx,dy)
        if distance>EPS:changes.append({'node':key,'dxIn':dx,'dyIn':dy,'distanceIn':distance})
    counts={}
    for row in rows:
        c=counts.setdefault(row['metric'],{'total':0,'exceeded':0});c['total']+=1;c['exceeded']+=int(row['exceeded'])
    return {'stage':stage,'cause':cause,'metrics':counts,'rows':rows,'nodeChanges':changes,
            'tolerances':{'normalizedGroupPosition':POSITION_TOLERANCE,'spacingIn':SPACING_TOLERANCE_IN,
                          'absoluteLogAspect':ASPECT_LOG_TOLERANCE,'readingOrderIn':ORDER_TOLERANCE_IN}}


def rank(trace):
    """Lexicographic dimensions, not a combined score; geometry is ranked first by search."""
    counts=trace['metrics'];get=lambda k:counts.get(k,{}).get('exceeded',0)
    structure=sum(get(k) for k in ('axis_order_deviation','main_sequence_deviation','fold_step_deviation','alignment_deviation'))
    spatial=sum(get(k) for k in ('group_position_deviation','group_spacing_deviation','macro_relation_deviation'))
    aspects=[r['deviation'] for r in trace['rows'] if r['metric']=='aspect_ratio_deviation' and r['subject']=='group_envelope']
    return (structure,spatial,get('reading_order_deviation'),max(aspects,default=0.),
            len(trace['nodeChanges']),sum(n['distanceIn'] for n in trace['nodeChanges']))


def balanced_expansion(original,scene,font,factor):
    """Move centers uniformly, retain measured sizes, and reroute using the existing engine."""
    if factor<=1 or any(n.get('position') or n.get('fixed') for n in original['nodes']):return None
    if any(any(e.get(k) for k in ('route','fixedRoute','label','fromPort','toPort')) for e in original['edges']):return None
    candidate=deepcopy(scene);nodes={n['id']:n for n in candidate['nodes']}
    for node in nodes.values():
        cx,cy=_center(node);nx=cx*factor-node['w']/2;ny=cy*factor-node['h']/2
        dx,dy=nx-node['x'],ny-node['y'];node['x']=nx;node['y']=ny
        for field in ('_textFrame','_titleFrame','_detailFrame'):
            if field in node:node[field]['x']+=dx;node[field]['y']+=dy
    definitions={g['id']:g for g in original['layout']['groups']}
    candidate['groups']=[frame_group(definitions[g['id']],nodes,font) for g in candidate.get('groups',[])]
    if any(intersects(a,b) for a,b in combinations(candidate['groups'],2)):return None
    if any(intersects(a,b) for a,b in combinations(candidate['nodes'],2)):return None
    page=candidate['page']
    for axis,span,dimension in (('x','w','width'),('y','h','height')):
        if dimension not in original.get('page',{}):
            page[dimension]=max(page[dimension],max(g[axis]+g[span] for g in candidate['groups'])+.8)
    if any(not in_page(g,page) for g in candidate['groups']):return None
    candidate['edges']=deepcopy(original['edges'])
    for key in ('_routingValidation','_labelOwnership','_intentPlacement','page_fit'):
        candidate.pop(key,None)
    return candidate


def expand_group(original,scene,font,intent,group_id,axis,factor):
    """Expand one group's center spacing, reflow frames and reroute normally."""
    if axis not in ('x','y') or factor<=1:return None
    if any(n.get('position') or n.get('fixed') for n in original['nodes']):return None
    if any(any(e.get(k) for k in ('route','fixedRoute','label','fromPort','toPort')) for e in original['edges']):return None
    candidate=deepcopy(scene);nodes={n['id']:n for n in candidate['nodes']}
    definitions={g['id']:g for g in original['layout']['groups']}
    if group_id not in definitions:return None
    selected=[nodes[k] for k in definitions[group_id]['members']]
    coord=0 if axis=='x' else 1;size='w' if axis=='x' else 'h'
    pivot=min(_center(n)[coord] for n in selected)
    def move(node,dx,dy):
        node['x']+=dx;node['y']+=dy
        for field in ('_textFrame','_titleFrame','_detailFrame'):
            if field in node:node[field]['x']+=dx;node[field]['y']+=dy
    for node in selected:
        delta=(_center(node)[coord]-pivot)*(factor-1.)
        move(node,delta if axis=='x' else 0.,delta if axis=='y' else 0.)
    old={g['id']:g for g in scene['groups']};indices={k:i for i,k in enumerate(intent.reading_order)}
    def frames():return {gid:frame_group(definition,nodes,font) for gid,definition in definitions.items()}
    seen=set()
    for _ in range(len(definitions)**2+1):
        current=frames(); collision=next(((a,b) for a,b in combinations(intent.reading_order,2)
                                          if intersects(current[a],current[b])),None)
        if not collision:break
        a,b=collision
        target=(b if a==group_id else a if b==group_id else max((a,b),key=lambda k:indices[k]))
        fixed=a if target==b else b;before=old[target];other_before=old[fixed]
        moving=current[target];other=current[fixed];options=[]
        for coord,span in (('x','w'),('y','h')):
            if before[coord]>=other_before[coord]+other_before[span]-EPS:
                gap=max(.12,before[coord]-other_before[coord]-other_before[span])
                options.append((abs(other[coord]+other[span]+gap-moving[coord]),coord,other[coord]+other[span]+gap-moving[coord]))
            if other_before[coord]>=before[coord]+before[span]-EPS:
                gap=max(.12,other_before[coord]-before[coord]-before[span])
                options.append((abs(other[coord]-gap-moving[coord]-moving[span]),coord,other[coord]-gap-moving[coord]-moving[span]))
        if not options:return None
        _,coord,delta=min(options,key=lambda item:item[0])
        if moving[coord]+delta<0:return None
        state=(target,coord,round(delta,7),round(moving[coord],7))
        if state in seen:return None
        seen.add(state)
        for key in definitions[target]['members']:move(nodes[key],delta if coord=='x' else 0.,delta if coord=='y' else 0.)
    else:return None
    candidate['groups']=[frame_group(definitions[gid],nodes,font) for gid in intent.reading_order]
    if any(intersects(a,b) for a,b in combinations(candidate['groups'],2)):return None
    if any(intersects(a,b) for a,b in combinations(candidate['nodes'],2)):return None
    if any(intersects(g,n) for g in candidate['groups'] for n in candidate['nodes'] if n['id'] not in definitions[g['id']]['members']):return None
    page=candidate['page']
    for axis,span,dimension in (('x','w','width'),('y','h','height')):
        if dimension not in original.get('page',{}):page[dimension]=max(page[dimension],max(g[axis]+g[span] for g in candidate['groups'])+.8)
    if any(not in_page(g,page) for g in candidate['groups']):return None
    candidate['edges']=deepcopy(original['edges'])
    for key in ('_routingValidation','_labelOwnership','_intentPlacement','page_fit'):candidate.pop(key,None)
    return candidate
