"""Internal I0.6 post-seal checks. Receives JSON values only; no filesystem or test imports."""
import math
import re
from collections import defaultdict, Counter

TOL = 0.001


def _label_distances(label, connectors):
    # Use the read-back frame and actual centreline strokes (arc chords).
    # In the grouped path all segments are orthogonal modulo serialization.
    x,y = label['pin']
    w,h = label['width']/2,label['height']/2
    def distance(stroke):
        a,b = stroke['a'],stroke['b']
        return math.hypot(max(x-w-max(a[0],b[0]), min(a[0],b[0])-x-w, 0),
                          max(y-h-max(a[1],b[1]), min(a[1],b[1])-y-h, 0))
    return {key:min(map(distance, edge['strokes'])) for key,edge in connectors.items()
            if edge['strokes']}


def _lf(text):
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _soft_wrap(source, display):
    # A line break may be added, but no authored character (including an
    # existing paragraph break, space or punctuation mark) can disappear.
    cursor = 0
    for ch in display:
        if cursor < len(source) and source[cursor] == ch:
            cursor += 1
        elif ch != '\n':
            return False
    return cursor == len(source)


def run(q, g, m, a, diagnostics, original, transform, label_moves):
    """Use only identity columns of m. Derive expectations directly from q and g."""
    stages = {"business": "PASS", "geometry": "PASS", "structure": "PASS"}
    differences, checks, measurements = [], [], []
    details = dict(checks=checks, measurements=measurements, topology=[], members={},
                   endpoint_evidence=[], text_boxes={}, decisions={}, trees=[], ink={},
                   jumps=[], perimeter=[], unavailable=[], node_types={}, tolerance_in=TOL)
    c = q['content']
    tree = q['diagram_type'] == 'tree'
    qnodes = c['nodes']
    qedges = c['edges']
    qlanes = c.get('lanes', [])
    qgroups = c.get('groups', [])
    groups = {v['id']: v for v in qgroups}
    grouped = bool(qgroups)
    nodes = {n['id']: n for n in qnodes}
    edges = {e['id']: e for e in qedges}
    lanes = {l['id']: l for l in qlanes}
    labels = {k: e['label'] for k, e in edges.items() if e.get('label')}
    title = c.get('title') or ''
    intent = q.get('layout_intent', {})

    def check(stage, code, obj, actual, expected, tol=None):
        rec = dict(stage=stage, code=code, object=obj, expected=expected, actual=actual)
        if tol is None:
            good = actual == expected
            checks.append(rec)
        else:
            diff = abs(actual - expected)
            rec['delta_in'] = diff
            good = math.isfinite(diff) and diff <= tol
            measurements.append(rec)
        if not good:
            stages[stage] = 'FAIL'
            differences.append(rec)
        return good

    def b(*args):
        return check('business', *args)

    def display(tag, source, style):
        if not grouped:
            return source
        planned = _lf(style['text'])
        original_text = _lf(source)
        b('SOURCE_TEXT', tag, _lf(style.get('sourceText', planned)), original_text)
        b('WRAP_FIDELITY', tag, _soft_wrap(original_text, planned), True)
        return planned

    def s(*args):
        return check('structure', *args)

    def geom(*args):
        return check('geometry', *args)

    def dim(name, actual, expected):
        return check('geometry', 'GEOMETRY', name, actual, expected, TOL)

    def missing(stage, obj, why):
        details['unavailable'].append(dict(stage=stage, object=obj, reason=why))
        if stages[stage] != 'FAIL':
            stages[stage] = 'UNKNOWN'

    def pair(name, actual, expected):
        if not actual or not expected:
            missing('geometry', name, 'endpoint or expectation unavailable')
            return
        for axis, x, y in zip('xy', actual, expected):
            dim(name + '.' + axis, x, y)

    def box(name, record, ref):
        if not record or not ref:
            geom('MISSING_BOX', name, bool(record), bool(ref))
            return
        for axis, val in zip('xywh', record):
            dim(name + '.' + axis, val, ref[axis])

    def unique(label, items):
        b('DUPLICATES', label, [v for v, n in Counter(items).items() if n > 1], [])

    # 1. Independent business inventory from the original request and physical shape names.
    inventory = defaultdict(list)
    for shape in a['shapes']:
        inventory[shape['id']].append(shape)
    by = {i: x[0] for i, x in inventory.items() if len(x) == 1}
    unique('shape.ID', [t['id'] for t in a['shapes']])
    unique('shape.NameU', [t['name'] for t in a['shapes']])
    requested = {}
    mm = {}
    ids = []
    for field, prefix, role, source in (('nodes', 'node_', 'node', qnodes),
                                        ('edges', 'edge_', 'edge', qedges),
                                        ('edge_labels', 'label_', 'label', [e for e in qedges if e.get('label')]),
                                        ('lanes', 'role_', 'lane', qlanes),
                                        ('groups', 'group_', 'group', qgroups)):
        keys = [n['id'] for n in source]
        unique('request.' + field, keys)
        mm[field] = m.get(field) or {}
        b('MAP_KEYS', field, sorted(mm[field]), sorted(keys))
        for key in keys:
            sid = mm[field].get(key)
            full = prefix + key
            requested[full] = (sid, role)
            ids.append(sid)
    if title:
        ids.append(m.get('title'))
        requested['diagram_title'] = (m.get('title'), 'title')
    b('TITLE_MAPPING', 'title', m.get('title') is not None, bool(title))
    b('TITLE_COUNT', 'page', sum(t['role'] == 'title' for t in a['shapes']), int(bool(title)))
    unique('mapping.ID', ids)
    b('UNEXPECTED_ID', 'page', sorted(set(inventory)-set(ids)), [])
    b('EXTRA_NAME', 'page', sorted({x['name'] for x in a['shapes']}-set(requested)), [])
    matched = {}
    for full, (sid, role) in requested.items():
        if sid not in by:
            b('AMBIGUOUS_ID' if sid in inventory else 'ABSENT_ID', full, len(inventory.get(sid, [])), 1)
            missing('geometry', full, 'no unique file ID')
            continue
        t = by[sid]
        if b('IDENTITY', full, [t['name'], t['role']], [full, role]):
            matched[full] = t
        else:
            missing('geometry', full, 'identity conflict')
    ns = {k: matched['node_'+k] for k in nodes if 'node_'+k in matched}
    es = {k: matched['edge_'+k] for k in edges if 'edge_'+k in matched}
    ls = {k: matched['role_'+k] for k in lanes if 'role_'+k in matched}
    gs = {k: matched['group_'+k] for k in groups if 'group_'+k in matched}
    caps = {k: matched['label_'+k] for k in labels if 'label_'+k in matched}
    nid = {v['id']: k for k, v in ns.items()}
    eid = {v['id']: k for k, v in es.items()}
    child_ids = {e['to'] for e in qedges}
    parents = {e['from'] for e in qedges}
    for k, t in ns.items():
        req = nodes[k]
        kind = req.get('kind', 'process')
        b('NODE_TEXT', k, t['text'], display(t['name'], req['text'], g['node_style'].get(k)))
        corners = [r['local'] for path in t['paths'] for r in path]
        if not corners:
            physical = 'absent'
        elif t['formula'].get('Rounding') == 'MIN(Width,Height)*0.5':
            physical = 'terminator'
        elif all(abs(x-t['width']/2) <= TOL or abs(y-t['height']/2) <= TOL for x, y in corners):
            physical = 'decision'
        else:
            physical = 'process'
        expected_kind = 'terminator' if kind in ('start', 'end') else kind
        b('NODE_TYPE', k, physical, expected_kind)
        details['node_types'][k] = dict(request=kind, observed_outline=physical)
        if kind == 'decision':
            details['decisions'][k] = {e['id']: caps[e['id']]['text'] if e['id'] in caps else None
                                       for e in qedges if e['from'] == k}
        if tree and k not in parents and intent.get('leaf_orientation'):
            b('LEAF_ORIENTATION', k, t['vertical'], intent['leaf_orientation'] == 'vertical')
    for k, t in caps.items():
        b('LABEL_TEXT', k, t['text'], display(t['name'], labels[k], g['label_style'].get(k)))
    if 'diagram_title' in matched:
        b('TITLE', 'diagram_title', matched['diagram_title']['text'],
          display('diagram_title', title, g['title_style']))
    for k, t in ls.items():
        b('HEADER', k, t['text'], lanes[k]['title'])
        b('CONTAINER', k, t['user'].get('msvStructureType', {}).get('Value'), 'Container')
    if grouped:
        b('VISUAL_ARCHITECTURE', 'page', q['diagram_type'], 'architecture')
        b('NO_LANE_SUBSTITUTE', 'page', qlanes, [])
        b('PARTITION_COVER', 'page', sorted(i for v in qgroups for i in v['members']), sorted(nodes))
        details.update(visual_members={}, edge_role_binding={})
    for k,t in gs.items():
        b('GROUP_MODE', k, groups[k].get('mode','visual'), 'visual')
        b('GROUP_HEADER', k, t['text'], display(t['name'], groups[k]['title'], g['group_style'][k]))
        s('VISUAL_ONLY', k, ['msvStructureType' in t['user'], t['relation']['ids']], [False, []])
        # Independently derive full containment from file geometry. Native
        # relationship checks below are separate and must find no lane members.
        inside = sorted(i for i,n in ns.items()
                        if all(abs(n['pin'][axis]-t['pin'][axis]) + n[span]/2 <= t[span]/2 + TOL
                               for axis,span in enumerate(('width','height'))))
        b('VISUAL_MEMBERS', k, inside, sorted(groups[k]['members']))
        details['visual_members'][k] = dict(shape=t['id'], enclosed=inside,
            requested=groups[k]['members'], native_container=False)
    for k, edge in edges.items():
        t = es.get(k)
        if not t:
            continue
        b('ARROWS', k, t['arrow'], [0, 0 if tree else 4])
        if grouped:
            if 'role' in edge:
                b('ROLE_DOMAIN', k, edge['role'] in ('main', 'auxiliary'), True)
            details['edge_role_binding'][k] = dict(request_role=edge.get('role'), shape=t['id'],
                physical_name=t['name'], arrow=t['arrow'], source='external request via verified identity')
        actual = []
        for end, key in [('Begin', 'from'), ('End', 'to')]:
            glue = t['glue'][end]
            rows = glue['records']
            found = [nid.get(int(r['ToSheet'])) for r in rows]
            b('EDGE_TARGET', k+'.'+end, found, [edge[key]])
            actual.append(found[0] if len(found) == 1 else None)
        details['topology'].append([k] + actual)
    b('GLUE_COUNT', 'page', len(a['connects']), 2*len(qedges))
    confirmed = a['membership']['confirmed']
    expected_pairs = sorted([[mm['lanes'].get(n['lane']), mm['nodes'].get(k)] for k, n in nodes.items()
                             if n.get('lane') is not None], key=str)
    for side in ('container', 'member', 'confirmed'):
        b('MEMBER', side, sorted(a['membership'][side], key=str), expected_pairs)
    owners = {}
    for k, t in ls.items():
        member_keys = sorted([nid.get(i, '<unknown>') for lane, i in confirmed if lane == t['id']])
        wanted = sorted(i for i, n in nodes.items() if n.get('lane') == k)
        b('MEMBER', k, member_keys, wanted)
        details['members'][k] = member_keys
        owners.update({v:k for v in member_keys})
    details['cross_lane'] = sorted(k for k, u, v in details['topology']
                                   if u in owners and v in owners and owners[u] != owners[v])
    b('CROSS_LANE', 'page', details['cross_lane'], sorted(k for k, e in edges.items()
      if nodes[e['from']].get('lane') != nodes[e['to']].get('lane')))
    observed_edges = {k: (u,v) for k,u,v in details['topology']}
    actual_src = {u for u,v in observed_edges.values()}
    actual_dst = {v for u,v in observed_edges.values()}
    details['ends'] = sorted(k for k in ns if k not in actual_src)
    details['starts'] = sorted(k for k in ns if k not in actual_dst)
    details['end_paths'] = [[k,u,v] for k,u,v in details['topology'] if v in details['ends']]
    b('TERMINALS', 'page', details['ends'], sorted(set(nodes)-parents))
    b('ENTRIES', 'page', details['starts'], sorted(set(nodes)-child_ids))
    for k, n in nodes.items():
        if n.get('kind') == 'start':
            b('ENTRY_ROLE', k, k in details['starts'], True)
        elif n.get('kind') == 'end':
            b('END_ROLE', k, k in details['ends'], True)

    # 2. Geometry in page inches. Anchors, actual visible paths and texts are independent.
    for key in ('width','height'):
        dim('page.'+key, a['page'][key], g[key])
    for key, goal in [('nodes',nodes),('edges',edges),('lanes',lanes),('labels',labels)]:
        geom('LAYOUT_KEYS', key, sorted(g[key]), sorted(goal))
    geom('LAYOUT_TITLE', 'page', bool(g.get('title')), bool(title))
    if grouped:
        for field, keys in [('groups',groups), ('group_headers',groups), ('group_style',groups),
                            ('ports',edges), ('node_style',nodes), ('label_style',labels)]:
            geom('LAYOUT_KEYS', field, sorted(g.get(field,{})), sorted(keys))
    for objs, key, style in [(ns,'nodes','node_style'),(ls,'lanes','lane_style'),(caps,'labels','label_style'),
                             (gs,'groups','group_style'),
                             ({'title':matched['diagram_title']} if 'diagram_title' in matched else {},'title','title_style')]:
        for k,t in objs.items():
            tag = t['name']
            ref = g['title'] if key=='title' else g[key].get(k)
            fmt = g['title_style'] if key=='title' else g[style].get(k)
            box(tag, t['pin']+[t['width'], t['height']], ref)
            box(tag+'.text', t['box'], g['headers'].get(k) if key=='lanes' else
                g['group_headers'].get(k) if key=='groups' else ref)
            details['text_boxes'][tag]=t['box']
            if grouped:
                # Writer uses %.13g page inches. Check the exact serialized
                # size, including the 8 pt floor, in addition to its original tolerance.
                pt = (fmt or {}).get('fontSize')
                if geom('FONT_SIZE_SPECIFIED', tag, pt is not None, True):
                    geom('FONT_MIN_8PT', tag, pt >= 8, True)
                    geom('FONT_SERIALIZED', tag, float(t['char']['Size']), float('%.13g' % (pt/72)))
                if fmt and 'bold' in fmt:
                    geom('BOLD', tag, bool(int(t['char']['Style']) & 1), bool(fmt['bold']))
            if fmt:
                if 'text' in fmt:
                    geom('LAYOUT_TEXT', tag, t['text'], fmt['text'])
                size = fmt.get('headerFontSizePt' if key=='lanes' else 'fontSize')
                if size is not None:
                    dim(tag+'.size_in', float(t['char']['Size']), size/72)
                geom('VERTICAL', tag, t['vertical'], bool(fmt.get('_verticalText')))
                dim(tag+'.letter_spacing',float(t['char'].get('Letterspace',0)),fmt.get('_letterSpacePt',0)/72)
            if g.get('fontFamily'):
                geom('FONT', tag, t['char'].get('AsianFont'), g['fontFamily'])
            # In this Writer subset a decision traverses side midpoints. Other outlines
            # traverse four bounding corners, with rounding declared separately.
            if ref:
                x,y,w,h=(ref[v] for v in 'xywh')
                if key=='nodes' and nodes[k].get('kind')=='decision':
                    points=[[x-w/2,y],[x,y+h/2],[x+w/2,y],[x,y-h/2]]
                else:
                    points=[[x-w/2,y-h/2],[x+w/2,y-h/2],[x+w/2,y+h/2],[x-w/2,y+h/2]]
                points.append(points[0])
                expected=['MoveTo']+['LineTo']*(len(points)-1)
                geom('OUTLINE_ROWS',tag,[[row['op'] for row in path] for path in t['paths']],[expected])
                if t['paths']:
                    for ix,(row,p) in enumerate(zip(t['paths'][0],points)):
                        pair(tag+'.outline.'+str(ix),row['p'],p)
    for k in lanes:
        geom('LAYOUT_MEMBERS',k,sorted(g['members'].get(k,[])),sorted(details['members'].get(k,[])))
    trunks = {k:t for t in g['trunks'] for k in t['branches']}
    if tree:
        geom('LAYOUT_TRUNK_UNIQUE','page',len(trunks),sum(len(t['branches']) for t in g['trunks']))
    counts, expected_count = 0, 0
    stroke_segments = {}
    arc_centres = {}
    for k,t in es.items():
        if k not in g['edges']:
            missing('geometry',k,'no layout route')
            continue
        planned=g['edges'][k]
        paths=t['paths']
        for end,p in [('Begin',planned[0]),('End',planned[-1])]:
            gl=t['glue'][end]
            pair(k+'.'+end+'.cache',gl['cached'],p)
            pair(k+'.'+end+'.port',gl.get('port'),p)
            if grouped:
                # Use the planner's top-origin fraction with the actual node box,
                # independently of the writer (which derives sockets from points).
                field = 'from' if end == 'Begin' else 'to'
                spec = g['ports'][k]
                side, f = spec[field+'Port'], spec[field+'Fraction']
                node = ns.get(edges[k][field])
                tag = k+'.'+end
                if node and geom('PORT_SPEC',tag,side in ('left','right','top','bottom') and 0 <= f <= 1,True):
                    x,y=node['pin']
                    w,h=node['width'],node['height']
                    u,v=x+(f-.5)*w,y+(.5-f)*h
                    target={'left':[x-w/2,v], 'right':[x+w/2,v],
                            'top':[u,y+h/2], 'bottom':[u,y-h/2]}[side]
                    pair(tag+'.fraction', gl.get('port'), target)
                    pair(tag+'.route', p, target)
        shared=trunks.get(k)
        moves=[]
        row_segments = []
        if shared:
            # For a noncarrier, the initial anchored point leaves no ink before the next MoveTo.
            moves=[('MoveTo',planned[0],0)]
            if k==shared['carrier']:
                stem,bus=shared['stem'],shared['bus']
                pair(k+'.stem.origin',stem[0],planned[0])
                moves += [('LineTo',stem[-1],0),('MoveTo',bus[0],0),('LineTo',bus[-1],0)]
            branch=shared['branches'][k]
            pair(k+'.branch.end',branch[-1],planned[-1])
            moves += [('MoveTo',branch[0],0),('LineTo',branch[-1],0)]
        else:
            moves=[('MoveTo',planned[0],0)]
            for ix,(p1,p2) in enumerate(zip(planned,planned[1:])):
                bridges=sorted((br for br in g['bridges'] if br['connection_id']==k and br['segment']==ix),
                               key=lambda br:math.dist(br['start'],p1))
                for br in bridges:
                    moves += [('LineTo',br['start'],0),('ArcTo',br['end'],br['bow'])]
                moves.append(('LineTo',p2,0))
                if grouped:
                    row_segments.extend([ix] * (2*len(bridges)+1))
        raw=[row for path in paths for row in path]
        geom('TREE_PEN' if shared else 'ROW_SEQUENCE',k,[row['op'] for row in raw],[op for op,p,h in moves])
        geom('BRIDGE',k,sum(r['op']=='ArcTo' for r in raw),sum(op=='ArcTo' for op,p,h in moves))
        expected_count+=sum(op!='MoveTo' for op,p,h in moves)
        counts+=len(t['strokes'])
        details['ink'][k]=dict(pen_runs=[len(path)-1 for path in paths],visible=len(t['strokes']),
                               rows=[dict(path=ix,row=r['row'],op=r['op'],p=r['p']) for ix,path in enumerate(paths) for r in path])
        if grouped:
            geom('SEGMENT_ROWS',k,len(t['strokes']),len(row_segments))
            for stroke,segment in zip(t['strokes'],row_segments):
                identity=(t['id'],stroke['row'])
                geom('UNIQUE_STROKE',k,identity not in stroke_segments,True)
                stroke_segments[identity]=segment
                if stroke['op']=='ArcTo':
                    arc_centres[identity]=[(u+v)/2 for u,v in zip(stroke['a'],stroke['b'])]
        if len(raw)==len(moves):
            for row,(op,p,h) in zip(raw,moves):
                field=k+'.row.'+str(row['row'])
                pair(field,row['p'],p)
                if op=='ArcTo' and row['op']==op:
                    dim(field+'.bow',row['bow'],h)
        if edges[k].get('role')=='return' and intent.get('return_route')=='perimeter' and ns:
            axis=0 if intent.get('direction','down') in ('up','down') else 1
            span='width' if axis==0 else 'height'
            low=min(z['pin'][axis]-z[span]/2 for z in ns.values())
            high=max(z['pin'][axis]+z[span]/2 for z in ns.values())
            points=[r['p'][axis] for r in raw]
            outside=bool(points and (min(points)<low-TOL or max(points)>high+TOL))
            details['perimeter'].append(dict(edge=k,axis=axis,scope=[low,high],vertices=points,outside=outside))
            geom('PERIMETER',k,outside,True)
    geom('TREE_STROKES' if tree else 'STROKES','page',counts,expected_count)
    details['stroke_count']=counts
    crossings=[x for x in a['intersections'] if x['kind']=='cross']
    geom('CROSS_COUNT','page',len(crossings),len(g['crossings']))
    if grouped:
        geom('ARC_BIJECTION','page',sum(r['op']=='ArcTo' for t in es.values() for r in t['strokes']),len(crossings))
        geom('NO_RETRACE','page',[r for r in a['intersections'] if r['kind']=='overlap'],[])
    remaining=list(crossings)
    for x in g['crossings']:
        u,v=x['horizontal'],x['vertical']
        label=u+'/'+v
        candidates=[r for r in remaining if set(r['ids'])=={mm['edges'].get(u),mm['edges'].get(v)}]
        if not geom('CROSS_PAIR',label,bool(candidates),True):
            continue
        hit=min(candidates,key=lambda r:math.dist(r['point'],x['point']))
        remaining.remove(hit)
        pair(label+'.intersection',hit['point'],x['point'])
        geom('JUMP',label,[eid.get(i) for i in hit['arcs']],[u])
        geom('NON_CONNECT',label,hit['logical'],False)
        jump = dict(pair=[u,v],observed=hit)
        if grouped:
            # Match a single physical arc row to a single interior crossing,
            # rather than relying on whole-page counts or unique edge pairs.
            hrow,vrow = tuple(hit['horizontal']),tuple(hit['vertical'])
            geom('CROSS_AXES',label,[eid.get(hrow[0]),eid.get(vrow[0])],[u,v])
            jump['segments']=[stroke_segments.get(row) for row in (hrow,vrow)]
            geom('CROSS_SEGMENTS',label,None not in jump['segments'],True)
            centre = arc_centres.pop(hrow,None)
            if geom('JUMP_ROW',label,centre is not None,True):
                pair(label+'.arc_midpoint',centre,hit['point'])
        details['jumps'].append(jump)
    if grouped:
        geom('EXTRA_CROSSING','page',remaining,[])
        geom('EXTRA_ARC','page',sorted(arc_centres),[])
        details['label_ownership'] = {}
        for key,label in caps.items():
            distances = _label_distances(label, es)
            own = distances.pop(key,None)
            other = min(distances,key=distances.get,default=None)
            nearest = distances.get(other)
            details['label_ownership'][key] = dict(own_in=own,other=other,nearest_in=nearest)
            # Match the planning kernel's tie-aware ownership epsilon, in inches.
            geom('LABEL_OWNERSHIP',key,own is not None and
                 (nearest is None or nearest-own > 1e-7),True)
    details['intersections']=a['intersections']
    if tree:
        inputs=[]; outputs=defaultdict(set)
        for k,t in es.items():
            parent,child=edges[k]['from'],edges[k]['to']
            for r in t['glue']['Begin']['records']:
                outputs[parent].add((int(r['ToSheet']),r['ToCell']))
            for r in t['glue']['End']['records']:
                inputs.append((int(r['ToSheet']),r['ToCell']))
            if child in ns and intent.get('direction','down')=='down':
                target=ns[child]
                pair(k+'.child_top',t['glue']['End'].get('port'),[target['pin'][0],target['pin'][1]+target['height']/2])
        geom('TREE_CHILD_PORTS','page',len(set(inputs)),len(qedges))
        geom('TREE_NO_RETRACE','page',[r for r in a['intersections'] if r['kind']=='overlap' and r['length']>TOL],[])
        for par in sorted(parents):
            group=sorted(k for k,e in edges.items() if e['from']==par)
            geom('TREE_SOCKET',par,len(outputs[par]),1)
            entries=[t for t in g['trunks'] if t['parent']==par]
            if len(group)>1:
                geom('TREE_SHARED',par,[sorted(t['branches']) for t in entries],[group])
            for t in entries:
                geom('TREE_CARRIER',par,t['carrier'] in group,True)
            details['trees'].append(dict(parent=par,outlets=sorted(outputs[par]),edges=group,
                 children=[observed_edges.get(k,(None,None))[1] for k in group],
                 carriers=[t['carrier'] for t in entries]))
        leaves={k:t['height'] for k,t in ns.items() if k not in parents}
        details.update(leaf_heights=leaves,child_ports=inputs)
        if leaves and intent.get('leaf_orientation')=='vertical':
            for k,height in leaves.items():
                dim(k+'.equal_height',height,max(leaves.values()))

    # 3. Physical references, visibility, reader diagnostics and page boundaries.
    for item in diagnostics.get('issues',[]):
        s(item['code'],item.get('shape'),item,None)
    s('ACCESS_DENIED','reader',diagnostics.get('denied'),[])
    if diagnostics.get('status')=='UNKNOWN':
        missing('structure','reader','unhandled formulas or semantics')
    else:
        s('FILE_DIAGNOSTIC','reader',diagnostics.get('status'),'PASS')
    s('ONE_PAGE','package',sum(r['kind']=='page' for r in a['relations']),1)
    s('XML_ONLY','package',all(v.endswith('+xml') for v in a['types'].values()),True)
    s('NO_EXTRA_PARTS','package',sorted(a['types']),sorted(r['target'] for r in a['relations']))
    s('NO_EDGE_TO_EDGE','page',[r for r in a['connects'] if int(r['ToSheet']) in eid],[])
    for t in a['shapes']:
        key=t['name']
        s('VECTOR',key,any(len(p)>1 for p in t['paths']),True)
        if t['role'] in ('edge','node','lane','group'):
            s('VISIBLE_LINE',key,bool(int(t['values'].get('LinePattern',0))) and
              all(flag.get('NoLine')!='1' and flag.get('NoShow')!='1' for flag in t['flags']),True)
        if t['role']!='edge':
            s('EDITABLE_TEXT_RECORD',key,t['box'] is not None and bool(t['char']),True)
    for k,t in es.items():
        s('EDGE_CLASS',k,int(t['cells'].get('ObjType',-1)),4 if tree else 2)
        for end,trig,part in [('Begin','BegTrigger',9),('End','EndTrigger',12)]:
            gl=t['glue'][end];rows=gl['records']
            tag=k+'.'+end
            details['endpoint_evidence'].append(dict(edge=k,end=end,**gl))
            if not s('CONNECT_RECORD',tag,len(rows),1):
                continue
            row=rows[0]
            match=re.fullmatch(r'Connections\.X([1-9]\d*)',row['ToCell'])
            if not s('PORT_NAME',tag,bool(match),True):
                continue
            target=int(row['ToSheet']);port=int(match[1])
            s('PORT_PARTS',tag,[int(row['FromPart']),int(row['ToPart'])],[part,99+port])
            s('PORT_FORMULAS',tag,gl['formulas'],[f'PAR(PNT(Sheet.{target}!Connections.X{port},Sheet.{target}!Connections.Y{port}))']*2)
            s('TRIGGER',tag,t['formula'].get(trig),f'_XFTRIGGER(Sheet.{target}!EventXFMod)')
            s('PORT_RESOLVED',tag,gl.get('port') is not None,True)
    render=diagnostics.get('render') or {}
    s('INK_OFF_PAGE','page',render.get('geometry_outside'),[])
    s('TEXT_OFF_PAGE','page',[w['id'] for w in render.get('glyphs',[]) if w['outside_page']],[])
    if grouped:
        for glyph in render.get('glyphs',[]):
            left,top,right,bottom = glyph['bounds_px']
            l,t,r,d = glyph['ink_px']
            geom('GLYPH_FIT',glyph['id'],left<=l and t>=top and r<=right and d<=bottom,True)
    s('SUBSTITUTIONS','page',render.get('substitutions'),[])
    s('DOCUMENT_FONT','page',a.get('faces'),[g['fontFamily']])
    for key,value in g['fontIdentity'].items():
        s('FONT_IDENTITY',key,diagnostics['font'].get(key),value)
    for item in a['shapes']:
        if item['text']:
            for field in ('Font','AsianFont'):
                s('FONT_DECLARATION',item['name']+'.'+field,item['char'].get(field),g['fontFamily'])
    s('RENDERED_TEXT','page',sorted(w['id'] for w in render.get('glyphs',[])),sorted(t['id'] for t in by.values() if t['text']))
    s('RENDERED_ARROW','page',sorted([[x['shape'],x['side']] for x in render.get('arrows',[])]),
      sorted([[t['id'],1] for t in es.values()] if not tree else []))
    # Reconstruct every changed page coordinate from immutable pre-transform geometry.
    from copy import deepcopy
    replay=deepcopy(original)
    dx=transform['dx'];dy=transform['dy'];pad=transform['padding']
    geom('MOTION','labels',label_moves,transform['moves'])
    geom('TRANSLATION','vector',[dx,dy],[pad['left'],pad['bottom']])
    for side,dist in transform['before_page'].items():
        needed=max(0.,3/216-dist)
        geom('MINIMAL_PAGE',side,0<=pad[side]-needed<=1e-9 if needed else pad[side]==0,True)
    replay['width']+=dx+pad['right'];replay['height']+=dy+pad['top']
    edits={m['label']:(m['dx'],m['dy']) for m in label_moves}
    geom('UNIQUE_MOVES','labels',len(edits),len(label_moves))
    replay_boxes = ('nodes','lanes','headers','labels')
    if grouped:
        replay_boxes += ('groups','group_headers')
    for group in replay_boxes:
        for key,rect in replay[group].items():
            u,v=edits.get('label_'+key,(0.,0.)) if group=='labels' else (0.,0.)
            rect['x']+=u+dx;rect['y']+=v+dy
    if replay['title']:
        replay['title']['x']+=dx;replay['title']['y']+=dy
    def shift(pt):
        pt[0]+=dx;pt[1]+=dy
    paths=list(replay['edges'].values())
    for group in replay['trunks']:
        paths.extend([group['stem'],group['bus'],*group['branches'].values()])
    for route in paths:
        for point in route:shift(point)
    for arc in replay['bridges']:
        shift(arc['start']);shift(arc['end'])
    for crossing in replay['crossings']:shift(crossing['point'])
    remainder=[]
    def compare_replay(x,y,key):
        if isinstance(x,dict) and isinstance(y,dict) and x.keys()==y.keys():
            for k in x:compare_replay(x[k],y[k],key+'.'+k)
        elif isinstance(x,list) and isinstance(y,list) and len(x)==len(y):
            for i,(u,v) in enumerate(zip(x,y)):compare_replay(u,v,key+'.'+str(i))
        elif isinstance(x,(int,float)) and isinstance(y,(int,float)):
            remainder.append((abs(x-y),key))
        elif x!=y:geom('INVARIANT',key,y,x)
    compare_replay(replay,g,'layout')
    details['replay']=dict(max_residual=max(remainder),terms=len(remainder))
    geom('REPLAY_RESIDUAL','layout',max(remainder)[0]<=1e-10,True)
    result=diagnostics['bounds']
    s('VISIBLE_INK','page',result['status'],'PASS')
    for side,clearance in result['gaps'].items():
        s('MARGIN',side,clearance>=3/216,True)
    for row in result['pairs']:
        if row['gap']<2/216:s('LABEL_GAP',row['label']+' vs '+row['obstacle'],row['gap'],'>=2/216')
    geom('FIXED_POINT','padding',any(transform['second']['padding'].values()),False)
    geom('FIXED_POINT','labels',transform['second']['moves'],[])
    # Report separate physical ink excursions. Do not move any line, change geometry or mask missing content.
    warnings=[]
    for key,t in es.items():
        half=float(t['values'].get('LineWeight',0))/2
        for row in t['strokes']:
            if row['op']!='LineTo':continue
            for axis,side,limit in [(0,'left',a['page']['width']),(1,'bottom',a['page']['height'])]:
                u,v=row['a'][axis],row['b'][axis]
                if abs(u-v)>1e-7:continue
                gap=min(u,limit-u)
                if gap<half:
                    warnings.append(dict(edge=key,shape=t['id'],row=row['row'],side=side if u<=limit/2 else ('top' if axis else 'right'),
                      clearance_in=gap,half_width_in=half,outside_in=half-gap,nominal_outside_px=(half-gap)*render['dpi']))
    details['stroke_boundary']=warnings
    details['text_ink']=render.get('glyphs',[])
    details['counts']=dict(nodes=len(ns),edges=len(es),labels=len(caps),lanes=len(ls),groups=len(gs),
                           titles=sum(t['role']=='title' for t in a['shapes']),connects=len(a['connects']))
    max_delta=max(measurements,key=lambda r:r['delta_in'],default=dict(object=None,delta_in=None))
    overall='FAIL' if 'FAIL' in stages.values() else ('UNKNOWN' if 'UNKNOWN' in stages.values() else 'PASS')
    return dict(**stages,overall=overall,differences=differences,max_delta=max_delta,details=details)
