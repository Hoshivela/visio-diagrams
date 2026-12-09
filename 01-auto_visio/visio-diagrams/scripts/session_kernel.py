"""G3.0-B1 boundary adapter. No layout strategy or router changes.

All coordinates are legacy page inches (x right, y down). Experimental
regions are envelopes only; constraint boundaries are separate inputs.
"""
import copy
import hashlib
import html
import importlib
import json
import math
import zipfile
from types import SimpleNamespace
from xml.etree import ElementTree as ET

from visio_core import local_layout, vsdx_writer
from containers import prepare
from plan_routes import overlap, point, segments
EPS = 1e-5
DEFAULT_ROUTING = dict(spreadPorts=True, routeAttempts=4, maxStates=400000,
                       clearance=.12, minPortSpacing=.12, portMargin=.12)


class KernelError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


def optional_extensions(feature):
    """Load only an explicitly requested retired experiment, without hiding broken imports."""
    names = {
        'semantic_source': ('semantic_spec', 'render_plan_adapter'),
        'recipe': ('spatial_constraints', 'spatial_coordination'),
    }[feature]
    loaded, missing = {}, []
    for name in names:
        try:
            loaded[name] = importlib.import_module(name)
        except ModuleNotFoundError as error:
            if error.name != name:
                raise
            missing.append(name)
    if missing:
        raise KernelError('UNSUPPORTED', 'requested experimental extension is unavailable',
                          feature=feature, missingModules=missing)
    return loaded


def clone(value):
    return copy.deepcopy(value)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def intersect(a, b):
    return (min(a['x']+a['w'], b['x']+b['w']) > max(a['x'], b['x'])+1e-8 and
            min(a['y']+a['h'], b['y']+b['h']) > max(a['y'], b['y'])+1e-8)


def envelope(boxes):
    x, y = min(n['x'] for n in boxes), min(n['y'] for n in boxes)
    return dict(x=x, y=y, w=max(n['x']+n['w'] for n in boxes)-x,
                h=max(n['y']+n['h'] for n in boxes)-y)


def normalize(geometry, semantic=None):
    work = clone(geometry)
    if not 1<=len(work['nodes'])<=40 or not len(work['edges'])<=80:
        raise KernelError('UNSUPPORTED', 'POC uses the existing 40-node/80-edge router bound')
    if any(n.get('kind') in ('container', 'text') or n.get('parent') for n in work['nodes']):
        raise KernelError('UNSUPPORTED', 'POC imports independent solid nodes only; no native/container inference')
    if any(e.get('routeGroup') or e.get('fixedRoute') for e in work['edges']):
        raise KernelError('UNSUPPORTED', 'explicit corridors/fixed routes are not imported by this POC')
    if work.get('localLayout', {}).get('adjust') or work.get('localLayout', {}).get('fold'):
        raise KernelError('UNSUPPORTED', 'no implicit node layout at Session boundary')
    sem = None
    if semantic is not None:
        extensions = optional_extensions('semantic_source')
        raw = clone(semantic)
        raw.pop('planning', None)
        raw.get('layoutIntent', {}).pop('modeSource', None)
        sem = extensions['semantic_spec'].validate_semantic_spec(raw)
        if {e['id'] for e in sem['entities']} != {n['id'] for n in work['nodes']}:
            raise KernelError('SEMANTIC_MISMATCH', 'semantic node IDs differ from geometry')
    for index, edge in enumerate(work['edges'], 1):
        if 'id' not in edge:
            edge['id'] = 'legacy-edge-%03d' % index
        # Legacy input already specifies a forward Writer connector by contract.
        # This is an explicit import default, not a conversion of another direction.
        edge.setdefault('direction', 'forward')
        if edge['direction'] != 'forward':
            raise KernelError('UNSUPPORTED', 'Writer supports only forward arrows', edgeId=edge['id'])
    if sem is not None:
        expected = {r['id']: r for r in sem['relations']}
        if set(expected) != {e['id'] for e in work['edges']}:
            raise KernelError('SEMANTIC_MISMATCH', 'relation IDs differ')
        for edge in work['edges']:
            r = expected[edge['id']]
            if r['direction'] != 'forward':
                raise KernelError('UNSUPPORTED', 'unsupported semantic arrow direction', edgeId=r['id'])
            if (edge['from'], edge['to'], edge.get('text', '')) != (
                    r['source']['entityId'], r['target']['entityId'], str(r.get('displayCode', ''))):
                raise KernelError('SEMANTIC_MISMATCH', 'endpoint/number mismatch', edgeId=r['id'])
    work.pop('localLayout', None)
    work.pop('_localLayout', None)
    work['_semanticMap'] = {'entities': {n['id']: 'node_'+n['id'] for n in work['nodes']},
                            'relations': {e['id']: 'edge_'+str(i) for i, e in enumerate(work['edges'], 1)}}
    refresh_envelopes(work)
    return work, sem


def refresh_envelopes(work):
    ns = {n['id']: n for n in work['nodes']}
    for region in work.get('_regions', []):
        members = region.get('members', [])
        if not members or any(t not in ns for t in members):
            raise KernelError('INVALID_REGION', 'active envelope has unknown/empty membership')
        region['bounds'] = envelope([ns[t] for t in members])
        region['geometryStatus'] = 'FINAL_MEMBER_ENVELOPE'
        region['purpose'] = 'diagnostic-envelope'


def immutable_business(work):
    return {
        'nodes': {n['id']: {k: v for k, v in n.items() if k not in ('x', 'y')} for n in work['nodes']},
        'edges': {e['id']: {k: v for k, v in e.items() if k not in
                  ('routePoints', 'label', 'fromPort', 'toPort', 'fromFraction', 'toFraction')}
                  for e in work['edges']},
        'page': work['page'],
    }


def geometry_check(work, constraints):
    vsdx_writer.validate_spec(work)
    nodes = {n['id']: n for n in work['nodes']}
    if len(nodes) != len(work['nodes']) or len({e['id'] for e in work['edges']}) != len(work['edges']):
        raise KernelError('INVALID_INPUT', 'duplicate node/relation IDs')
    for entity, axes in constraints.get('locks', {}).items():
        if entity not in nodes:
            raise KernelError('INVALID_CONSTRAINT', 'unknown locked node', entityId=entity)
        for axis, expected in axes.items():
            if axis not in ('x', 'y') or not finite(expected):
                raise KernelError('INVALID_CONSTRAINT', 'invalid locked coordinate')
            if abs(nodes[entity][axis]-expected) > EPS:
                raise KernelError('HARD_CONSTRAINT', 'position axis lock violated', entityId=entity, axis=axis)
    ids = list(nodes)
    for i, a in enumerate(ids):
        for b in ids[i+1:]:
            if intersect(nodes[a], nodes[b]):
                raise KernelError('NODE_COLLISION', 'node overlap', affectedIds=[a, b])
    recipe = constraints.get('recipe')
    if recipe is not None:
        extensions = optional_extensions('recipe')
        errors = extensions['spatial_constraints'].validate_recipe(recipe, set(nodes))
        if errors:
            raise KernelError('UNSUPPORTED', 'invalid or unsupported spatial recipe', constraints=errors)
        if not all(finite(constraints.get('boundary',{}).get(k)) for k in ('x','y','w','h')):
            raise KernelError('INVALID_CONSTRAINT', 'recipe requires a finite boundary in page coordinates')
        if any(c.get('offset') is not None or c.get('anchor') is not None for c in recipe['constraints']):
            raise KernelError('UNSUPPORTED', 'offset/anchor recipe extensions are not evaluated by this POC')
        records = extensions['spatial_coordination']._errors(nodes, recipe, constraints['boundary'])
        failures = [r for r in records if r['strength'] == 'hard' and not r['satisfied']]
        if failures:
            raise KernelError('HARD_CONSTRAINT', 'spatial recipe violated', constraints=failures)
        # A declared dock order is a constraint, not an ID sorting preference.
        for side in ('LEFT','RIGHT','TOP','BOTTOM'):
            ordered=[c for c in recipe['constraints'] if c['kind']=='dock' and c['strength']=='hard' and c['side'].upper()==side and 'order' in c]
            ordered.sort(key=lambda c:c['order'])
            axis,size=('x','w') if side in ('TOP','BOTTOM') else ('y','h')
            for a,b in zip(ordered,ordered[1:]):
                na,nb=nodes[a['target']],nodes[b['target']]
                required=max(a.get('gap',0),b.get('gap',0))
                if na[axis]+na[size]+required>nb[axis]+EPS:
                    raise KernelError('HARD_CONSTRAINT','declared dock order/gap violated',affectedIds=[a['target'],b['target']])
    membership = constraints.get('zone_memberships', {})
    for order in constraints.get('zone_orders', []):
        if order.get('strength') != 'hard':
            continue
        a, b = (envelope([nodes[t] for t in membership[z]]) for z in (order['beforeZoneId'], order['afterZoneId']))
        direction = order['direction']
        legal = {'left-to-right': a['x']+a['w'] <= b['x']+EPS,
                 'right-to-left': b['x']+b['w'] <= a['x']+EPS,
                 'top-to-bottom': a['y']+a['h'] <= b['y']+EPS,
                 'bottom-to-top': b['y']+b['h'] <= a['y']+EPS}.get(direction)
        if legal is not True:
            raise KernelError('HARD_CONSTRAINT', 'macro region order violated', constraintId=order.get('id'))


def crossed(a, b, c, d):
    return ((a[1] == b[1] and c[0] == d[0] and min(a[0], b[0]) < c[0] < max(a[0], b[0]) and min(c[1], d[1]) < a[1] < max(c[1], d[1])) or
            (a[0] == b[0] and c[1] == d[1] and min(a[1], b[1]) < c[1] < max(a[1], b[1]) and min(c[0], d[0]) < a[0] < max(c[0], d[0])))


def validate_routes(work, constraints, business):
    geometry_check(work, constraints)
    if immutable_business(work) != business:
        raise KernelError('SEMANTIC_MISMATCH', 'node attributes, topology, direction or numbering changed')
    ns = {n['id']: n for n in work['nodes']}
    all_segments, labels, ports = [], [], {}
    bends = 0
    for edge in work['edges']:
        pts = edge.get('routePoints', [])
        if len(pts) < 2:
            raise KernelError('ROUTING_FAILED', 'missing route', edgeId=edge['id'])
        for end, endpoint, adjacent in (('from', pts[0], pts[1]), ('to', pts[-1], pts[-2])):
            side = edge.get(end+'Port')
            if side not in ('left', 'right', 'top', 'bottom'):
                raise KernelError('PORT_INVALID', 'missing/invalid side', edgeId=edge['id'])
            f = edge.get(end+'Fraction', .5)
            target = point(ns[edge[end]], side, f)
            if max(abs(a-b) for a, b in zip(endpoint, target)) > EPS:
                raise KernelError('PORT_INVALID', 'endpoint disagrees with port', edgeId=edge['id'])
            dx, dy = adjacent[0]-endpoint[0], adjacent[1]-endpoint[1]
            if not {'left': dx < 0 and abs(dy)<EPS, 'right': dx > 0 and abs(dy)<EPS,
                    'top': dy < 0 and abs(dx)<EPS, 'bottom': dy > 0 and abs(dx)<EPS}[side]:
                raise KernelError('PORT_INVALID', 'route does not leave endpoint outward', edgeId=edge['id'])
            ports.setdefault((edge[end], side), []).append(f)
        path = list(segments(pts))
        for a, b in path:
            if any(local_layout.crosses_node(a, b, n) for n in ns.values()):
                raise KernelError('ROUTE_COLLISION', 'route crosses node interior', edgeId=edge['id'])
        if any(overlap(a,b,c,d) for i,(a,b) in enumerate(path) for c,d in path[i+1:]):
            raise KernelError('ROUTE_OVERLAP', 'self overlap', edgeId=edge['id'])
        all_segments.append((edge['id'], path))
        bends += max(0, len(pts)-2)
        if edge.get('text'):
            if not edge.get('label'):
                raise KernelError('LABEL_FAILED', 'required label rectangle missing', edgeId=edge['id'])
            labels.append((edge['id'], edge['label']))
    for (node_id, side), values in ports.items():
        length = ns[node_id]['h' if side in ('left','right') else 'w']
        spacing = constraints.get('min_port_spacing', .12)
        if any(abs(a-b)*length < spacing-1e-8 for i,a in enumerate(values) for b in values[i+1:]):
            raise KernelError('PORT_INVALID', 'ports violate minimum spacing', entityId=node_id)
    crossings, total_length = 0, 0.
    for i, (eid, path) in enumerate(all_segments):
        total_length += sum(abs(a[0]-b[0])+abs(a[1]-b[1]) for a,b in path)
        for other, second in all_segments[i+1:]:
            for a,b in path:
                for c,d in second:
                    if overlap(a,b,c,d):
                        raise KernelError('ROUTE_OVERLAP', 'collinear overlap', affectedIds=[eid,other])
                    crossings += int(crossed(a,b,c,d))
    for i,(eid,label) in enumerate(labels):
        if any(intersect(label,n) for n in ns.values()) or any(intersect(label,l) for _,l in labels[i+1:]):
            raise KernelError('LABEL_FAILED', 'label overlaps node or label', edgeId=eid)
        if any(local_layout.crosses_node(a,b,label) for _,path in all_segments for a,b in path):
            raise KernelError('LABEL_FAILED', 'label intersects route', edgeId=eid)
    info = work.get('_routingValidation', {})
    measured = dict(plannedEdges=len(work['edges']), crossings=crossings, overlaps=0,
                    totalBends=bends, totalLength=round(total_length,6), labelsPlaced=len(labels), labelConflicts=0)
    for key in ('plannedEdges','crossings','overlaps','totalBends','labelsPlaced'):
        if key in info and info[key] != measured[key]:
            raise KernelError('METRIC_MISMATCH', 'route statistics disagree', field=key)
    measured['successfulSearchStates'] = info.get('successfulSearchStates', 'NOT_MEASURABLE')
    measured['routeOrders'] = info.get('attemptsTried', 'NOT_MEASURABLE')
    measured['failedSearchStates'] = 'NOT_MEASURABLE' if info.get('attemptFailures') else 0
    return measured


def reroute(work, semantic, cfg):
    trial = clone(work)
    if semantic is not None:
        extensions = optional_extensions('semantic_source')
        edges, _ = extensions['render_plan_adapter'].allocate_ports(semantic, SimpleNamespace(positions={n['id']:n for n in trial['nodes']}), SimpleNamespace(hard_locks=[]))
        by_id = {e['id']:e for e in edges}
        for edge in trial['edges']:
            for end in ('from','to'):
                if not edge.get(end+'FractionLocked'):
                    edge[end+'Port'] = by_id[edge['id']][end+'Port']
    for edge in trial['edges']:
        for key in ('routePoints','label'):
            edge.pop(key, None)
        for end in ('from','to'):
            if not edge.get(end+'FractionLocked'):
                edge.pop(end+'Fraction', None)
    trial.pop('_routingValidation', None)
    trial['localLayout'] = dict(failurePolicy='stop', routing=clone(cfg))
    result = local_layout.solve(trial)
    result.pop('localLayout', None)
    result.pop('_localLayout', None)
    refresh_envelopes(result)
    return result


def frozen_check(work):
    if work.get('localLayout') or any(e.get('routeGroup') for e in work['edges']):
        raise KernelError('FROZEN_STATE_VIOLATION', 'export input could trigger planning')
    if fingerprint(prepare(work)) != fingerprint(work):
        raise KernelError('FROZEN_STATE_VIOLATION', 'prepare changes frozen geometry')


def write_preview(work, path, version, geometry_hash, title):
    esc = lambda s: html.escape(str(s), quote=True)
    scale, top = 60, 55
    width, height = work['page']['width']*scale+40, work['page']['height']*scale+top+30
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L7,3 L0,6" fill="#465269"/></marker></defs>',
             '<rect width="100%" height="100%" fill="white"/>',
             f'<metadata>version={version};geometry_hash={geometry_hash}</metadata>',
             f'<text x="20" y="24" font-family="Microsoft YaHei" font-size="16">{esc(title)} — routed debug preview / native editing NOT_RUN</text>']
    for edge in work['edges']:
        pts = ' '.join(f'{20+x*scale},{top+y*scale}' for x,y in edge['routePoints'])
        parts.append(f'<polyline data-edge="{esc(edge["id"])}" points="{pts}" fill="none" stroke="#465269" stroke-width="1.1" marker-end="url(#arrow)"/>')
    for node in work['nodes']:
        x,y,w,h=20+node['x']*scale,top+node['y']*scale,node['w']*scale,node['h']*scale
        if node.get('kind')=='diamond':
            shape=f'<polygon points="{x+w/2},{y} {x+w},{y+h/2} {x+w/2},{y+h} {x},{y+h/2}"'
        elif node.get('kind')=='ellipse':
            shape=f'<ellipse cx="{x+w/2}" cy="{y+h/2}" rx="{w/2}" ry="{h/2}"'
        else:
            shape=f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{h/2 if node.get("kind")=="terminator" else 0}"'
        parts.append(shape+f' data-node="{esc(node["id"])}" fill="{esc(node.get("fill","#edf3fa"))}" stroke="#495a6b"/>')
        lines = node.get('text','').splitlines() or ['']
        for i,line in enumerate(lines):
            parts.append(f'<text x="{x+w/2}" y="{y+h/2+(i-(len(lines)-1)/2)*13+4}" text-anchor="middle" font-family="Microsoft YaHei" font-size="11">{esc(line)}</text>')
    for edge in work['edges']:
        if edge.get('text'):
            b=edge['label'];x,y=20+b['x']*scale,top+b['y']*scale
            parts.append(f'<rect x="{x}" y="{y}" width="{b["w"]*scale}" height="{b["h"]*scale}" fill="white"/>')
            parts.append(f'<text data-label="{esc(edge["id"])}" x="{x+b["w"]*scale/2}" y="{y+b["h"]*scale/2+4}" text-anchor="middle" font-family="Microsoft YaHei" font-size="11">{esc(edge["text"])}</text>')
    parts.append('</svg>')
    path.write_text('\n'.join(parts), encoding='utf-8')


def check_export(path, work):
    """Read the pinned main Writer's rotated Geometry, glue rows and label boxes."""
    ns={'v':'http://schemas.microsoft.com/office/visio/2012/main'}
    with zipfile.ZipFile(path) as archive:
        page=ET.fromstring(archive.read('visio/pages/page1.xml'))
    shapes={s.get('NameU'):s for s in page.findall('v:Shapes/v:Shape',ns)}
    cells=lambda s:{c.get('N'):float(c.get('V')) for c in s.findall('v:Cell',ns) if c.get('V') and _numeric(c.get('V'))}
    faults=[];ph=work['page']['height'];sheet={}
    for node in work['nodes']:
        s=shapes.get('node_'+node['id'])
        if s is None: faults.append('missing node '+node['id']);continue
        sheet[node['id']]=s.get('ID');c=cells(s)
        actual=dict(x=c['PinX']-c['Width']/2,y=ph-c['PinY']-c['Height']/2,w=c['Width'],h=c['Height'])
        if any(abs(actual[k]-node[k])>EPS for k in actual):faults.append('node geometry '+node['id'])
        text=s.find('v:Text',ns)
        actual_text=''.join(text.itertext()).removesuffix('\n') if text is not None else ''
        if actual_text != node.get('text',''):faults.append('node text '+node['id'])
    connects=page.findall('v:Connects/v:Connect',ns)
    for i,edge in enumerate(work['edges'],1):
        s=shapes.get('edge_'+str(i))
        if s is None:faults.append('missing edge '+edge['id']);continue
        c=cells(s);ca,sa=math.cos(c['Angle']),math.sin(c['Angle'])
        ox=c['PinX']-(c['LocPinX']*ca-c['LocPinY']*sa);oy=c['PinY']-(c['LocPinX']*sa+c['LocPinY']*ca)
        points=[]
        for row in s.findall("v:Section[@N='Geometry']/v:Row",ns):
            if row.get('Del')=='1':continue
            vals={a.get('N'):float(a.get('V')) for a in row.findall('v:Cell',ns) if a.get('V') and _numeric(a.get('V'))}
            points.append([ox+vals['X']*ca-vals['Y']*sa,ph-(oy+vals['X']*sa+vals['Y']*ca)])
        if len(points)!=len(edge['routePoints']) or any(max(abs(a-b) for a,b in zip(p,q))>EPS for p,q in zip(points,edge['routePoints'])):faults.append('route '+edge['id'])
        if c.get('BeginArrow')!=0 or c.get('EndArrow')!=4:faults.append('arrow '+edge['id'])
        for end,cell,endpoint in (('from','BeginX',edge['routePoints'][0]),('to','EndX',edge['routePoints'][-1])):
            links=[a for a in connects if a.get('FromSheet')==s.get('ID') and a.get('FromCell')==cell]
            if len(links)!=1 or links[0].get('ToSheet')!=sheet[edge[end]]:faults.append('glue '+edge['id']);continue
            target=shapes['node_'+edge[end]]
            row_index=links[0].get('ToCell','').removeprefix('Connections.X')
            row=target.find(f"v:Section[@N='Connection']/v:Row[@IX='{int(row_index)-1}']",ns)
            if row is None:faults.append('connection row '+edge['id']);continue
            vals={a.get('N'):float(a.get('V')) for a in row.findall('v:Cell',ns) if a.get('V') and _numeric(a.get('V'))}
            node=next(n for n in work['nodes'] if n['id']==edge[end])
            p=[node['x']+vals['X'], node['y']+node['h']-vals['Y']]
            if max(abs(a-b) for a,b in zip(p,endpoint))>EPS:faults.append('fraction glue '+edge['id'])
        if edge.get('text'):
            label=shapes.get('edge_label_'+str(i))
            if label is None:faults.append('label '+edge['id']);continue
            lc=cells(label);b=edge['label']
            if max(abs(lc['PinX']-b['x']-b['w']/2),abs(ph-lc['PinY']-b['y']-b['h']/2),abs(lc['Width']-b['w']),abs(lc['Height']-b['h']))>EPS:faults.append('label geometry '+edge['id'])
            if ''.join(label.find('v:Text',ns).itertext()).removesuffix('\n')!=edge['text']:faults.append('label text '+edge['id'])
    return {'status':'PASS' if not faults else 'FAILED','toleranceInches':EPS,'failures':faults}


def _numeric(s):
    try:float(s);return True
    except ValueError:return False
