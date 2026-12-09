"""Internal extent constraints over group envelopes, not visible diagram objects."""
from math import isfinite
from .errors import GenerationError


def invalid(message, **details):
    raise GenerationError('REGION_CONSTRAINT_INVALID',message,'$.experimentalIntent.spatialConstraints',**details)


def validate_definitions(regions, constraints):
    if not isinstance(regions,list) or not isinstance(constraints,list):invalid('Regions and constraints must be lists')
    ids=[]
    for region in regions:
        if not isinstance(region,dict) or not isinstance(region.get('id'),str) or not region['id'] or not isinstance(region.get('groups'),list) or not region['groups']:
            invalid('Every region needs an id and at least one group')
        if len(set(region['groups'])) != len(region['groups']):invalid('Duplicate group in a region',region=region['id'])
        ids.append(region['id'])
    if len(ids)!=len(set(ids)):invalid('Duplicate region id')
    for c in constraints:
        if not isinstance(c,dict) or c.get('type')!='regionExtent' or c.get('axis') not in ('x','y') or c.get('relation') not in ('equal','ratio'):
            invalid('Only x/y equal or ratio region extents are supported')
        regions_used=c.get('regions')
        if not isinstance(regions_used,list) or len(regions_used)<2 or len(set(regions_used))!=len(regions_used) or not set(regions_used)<=set(ids):
            invalid('Constraint must name at least two distinct known regions')
        if c.get('binding','soft') not in ('hard','soft'):invalid('Unknown binding')
        tolerance=c.get('relativeTolerance',.01)
        if not isinstance(tolerance,(int,float)) or isinstance(tolerance,bool) or not isfinite(tolerance) or not 0<=tolerance<1:invalid('Invalid relative tolerance')
        ratios=c.get('ratios',[1.]*len(regions_used))
        if c['relation']=='ratio' and (not isinstance(ratios,list) or len(ratios)!=len(regions_used) or any(isinstance(x,bool) or not isinstance(x,(int,float)) or not isfinite(x) or x<=0 for x in ratios)):
            invalid('Ratio needs a positive finite weight per region')


def envelopes(frames, regions):
    byid={g['id']:g for g in frames};result={}
    for r in regions:
        missing=[g for g in r['groups'] if g not in byid]
        if missing:invalid('Region references missing groups',region=r['id'],groups=missing)
        boxes=[byid[g] for g in r['groups']]
        left=min(b['x'] for b in boxes);top=min(b['y'] for b in boxes)
        right=max(b['x']+b['w'] for b in boxes);bottom=max(b['y']+b['h'] for b in boxes)
        result[r['id']]={'groups':list(r['groups']),'leftIn':left,'rightIn':right,'topIn':top,'bottomIn':bottom,
                         'extentXIn':right-left,'extentYIn':bottom-top}
    return result


def evaluate(frames, regions, constraints):
    if not constraints:return []
    bounds=envelopes(frames,regions);checks=[]
    for index,c in enumerate(constraints):
        axis=c['axis'];field='extentXIn' if axis=='x' else 'extentYIn'
        values=[bounds[k][field] for k in c['regions']]
        ratios=[1.]*len(values) if c['relation']=='equal' else [float(v) for v in c['ratios']]
        normalized=[v/r for v,r in zip(values,ratios)]
        maximum=max(normalized);deviation=(maximum-min(normalized))/maximum if maximum>0 else 0.
        tolerance=float(c.get('relativeTolerance',.01))
        checks.append({'kind':'region_extent','subject':str(index),'met':deviation<=tolerance+1e-9,
                       'binding':c.get('binding','soft'),'source':c.get('source','explicit'),
                       'axis':axis,'relation':c['relation'],'regions':list(c['regions']),'ratios':ratios,
                       'extentsIn':values,'extentDeviation':deviation,'relativeTolerance':tolerance,
                       'maxDifferenceMm':(max(values)-min(values))*25.4,
                       'bounds':{r:bounds[r] for r in c['regions']}})
    return checks
