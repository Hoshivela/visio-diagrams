"""Try existing label candidates on already-routed edges without moving nodes."""
from copy import deepcopy
from .edge_labels import ownership,ownership_ambiguous,placements,route_tracks
from .scene import text_obstacles
from .text_layout import source_text


def recover(scene, original, measured, *, checkpoint):
    work=deepcopy(scene);tracks=route_tracks(work['edges'],checkpoint)
    authored={e['id']:e for e in original['edges']};report=[]
    fixed_blocks=list(text_obstacles(work))
    # Match the existing labeler's permeable group-border clearance exactly.
    for group in work.get('groups',[]):
        x,y,w,h=(group[k] for k in ('x','y','w','h'));clearance=.03
        for border in (y,y+h):fixed_blocks.append(dict(id=group['id'],x=x-clearance,y=border-clearance,w=w+2*clearance,h=2*clearance))
        for border in (x,x+w):fixed_blocks.append(dict(id=group['id'],x=border-clearance,y=y-clearance,w=2*clearance,h=h+2*clearance))
    decisions={n['id'] for n in work['nodes'] if n.get('kind')=='diamond'}
    for edge in work['edges']:
        prior=work.get('_labelOwnership',{}).get(edge['id'])
        if not prior or not ownership_ambiguous(prior):continue
        checkpoint();edge_id=edge['id'];spec=authored[edge_id]
        row={'edgeId':edge_id,'priorClass':prior.get('ownershipClass'),'priorDeltaMm':prior.get('deltaMm'),
             'nearestOtherEdge':prior.get('nearestOtherEdge'),'method':'existing same-route candidate and recovery search'}
        if spec.get('label') or edge_id not in measured:
            row.update(status='FIXED_OR_UNMEASURED',clearCandidates=0);report.append(row);continue
        blockers=list(fixed_blocks)
        for other in work['edges']:
            label=other.get('label') or other.get('_inlineLabel')
            if other['id']!=edge_id and label:blockers.append(dict(label,id='label '+other['id']))
        rejected={}
        options=placements(edge,measured[edge_id],work['page'],blockers,tracks,
                           checkpoint=checkpoint,rejected=rejected,branch_label=edge['from'] in decisions)
        clear=[option for option in options if not option.ambiguous]
        row.update(candidates=len(options),clearCandidates=len(clear),blockedSamples=list(rejected.values()))
        if not clear:
            row['status']='NO_NONCOLLIDING_OWN_CLOSER_FRAME';report.append(row);continue
        chosen=clear[0];original_text=source_text(spec['text'])
        if chosen.text['text']!=original_text:edge['sourceText']=original_text
        else:edge.pop('sourceText',None)
        edge['text']=chosen.text['text'];edge['_lineHeight']=chosen.text['lineHeight']
        key='_inlineLabel' if '_inlineLabel' in edge and 'label' not in edge else 'label'
        edge[key]=chosen.box
        work['_labelOwnership'][edge_id]=ownership(edge,tracks,chosen,checkpoint)
        row.update(status='MOVED_ON_EXISTING_ROUTE',segment=chosen.segment,after=work['_labelOwnership'][edge_id])
        report.append(row)
    return work,report
