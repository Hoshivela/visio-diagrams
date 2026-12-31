"""Bounded, same-route label recovery on the actual natural drawing page."""
from copy import deepcopy
from math import inf

from .edge_labels import frames, label_obstruction, ownership, ownership_ambiguous, route_tracks
from .geometry import EPS, HALF_STROKE, box_distance
from .page_fit import apply_page
from .scene import text_obstacles
from .text_layout import source_text


def blockers(scene, exclude):
    blocks = list(text_obstacles(scene))
    for group in scene.get('groups', []):
        x, y, w, h = (group[k] for k in ('x', 'y', 'w', 'h'))
        c = .03  # Same permeable group-border clearance as the labeler.
        for border in (y, y+h):
            blocks.append(dict(id=group['id'], x=x-c, y=border-c, w=w+2*c, h=2*c))
        for border in (x, x+w):
            blocks.append(dict(id=group['id'], x=border-c, y=y-c, w=2*c, h=h+2*c))
    for edge in scene['edges']:
        label = edge.get('label') or edge.get('_inlineLabel')
        if label and edge['id'] != exclude:
            blocks.append(dict(label, id='label '+edge['id']))
    return blocks


def audit(scene, checkpoint):
    tracks = route_tracks(scene['edges'], checkpoint)
    problems, rows = [], {}
    for edge in scene['edges']:
        box = edge.get('label') or edge.get('_inlineLabel')
        if not edge.get('text') or not box:
            continue
        checkpoint()
        rows[edge['id']] = ownership(edge, tracks, None, checkpoint)
        obstruction = label_obstruction(box, scene['page'], blockers(scene, edge['id']), tracks, checkpoint)
        clearance = min((box_distance(box, a, b) for _, a, b in tracks), default=inf)
        if obstruction or clearance + EPS < HALF_STROKE:
            problems.append({'edgeId': edge['id'], 'obstruction': obstruction,
                             'strokeClearanceIn': clearance})
    return rows, problems


def toward_own(edge):
    """Move a fraction of the actual gap toward the nearest own segment."""
    box = edge.get('label') or edge.get('_inlineLabel')
    own = list(zip(edge['routePoints'], edge['routePoints'][1:]))
    a, b = min(own, key=lambda segment: box_distance(box, *segment))
    gap = box_distance(box, a, b)
    if gap <= HALF_STROKE + EPS:
        return
    for fraction in (.5, .75, .25):
        amount = min(gap*fraction, gap-HALF_STROKE-2*EPS)
        candidate = dict(box)
        if abs(a[1]-b[1]) < EPS:
            candidate['y'] += amount if box['y']+box['h'] <= a[1] else -amount
        elif abs(a[0]-b[0]) < EPS:
            candidate['x'] += amount if box['x']+box['w'] <= a[0] else -amount
        else:
            continue
        yield candidate


def recover(scene, original, measured, config, placement, *, checkpoint):
    """Evaluate on the page produced by natural fit, then transfer labels only.

    All node and connector coordinates in the search scene remain untouched.
    After each accepted label, fit the page again and audit the whole scene.
    """
    if config.page_policy.source != 'natural_canvas':
        return scene, []
    work = deepcopy(scene)
    fitted_placement = deepcopy(placement)
    first_fit = apply_page(work, original, fitted_placement, config, None)
    authored = {e['id']: e for e in original['edges']}
    tracks = route_tracks(work['edges'], checkpoint)
    rows, problems = audit(work, checkpoint)
    if problems:
        return scene, [{'status': 'PREEXISTING_OBSTRUCTION', 'problems': problems}]
    failures = [e['id'] for e in work['edges'] if e['id'] in rows and ownership_ambiguous(rows[e['id']])]
    if len(failures) > 8:
        return scene, [{'status': 'TOO_MANY_FAILURES_FOR_LOCAL_REPAIR', 'count': len(failures)}]
    report = []
    for edge_id in failures:
        checkpoint()
        edge = next(e for e in work['edges'] if e['id'] == edge_id)
        spec = authored[edge_id]
        row = {'edgeId': edge_id, 'before': rows[edge_id], 'pageSizeIn': [work['page']['width'], work['page']['height']],
               'status': 'NO_CLEAR_POSITION', 'targetedCandidates': 0}
        if spec.get('label') or edge_id not in measured:
            row['status'] = 'FIXED_OR_UNMEASURED'; report.append(row); continue
        key = '_inlineLabel' if '_inlineLabel' in edge and 'label' not in edge else 'label'
        existing = deepcopy(edge[key]); original_text = source_text(spec['text'])
        candidates = ((box, None, 'toward_existing_segment') for box in toward_own(edge))
        def consider(box, variant, method):
            row['targetedCandidates'] += 1
            if label_obstruction(box, work['page'], blockers(work, edge_id), tracks, checkpoint):
                return False
            if min(box_distance(box, a, b) for _, a, b in tracks) + EPS < HALF_STROKE:
                return False
            edge[key] = dict(box)
            current = ownership(edge, tracks, None, checkpoint)
            if ownership_ambiguous(current):
                edge[key] = existing
                return False
            previous_text = {k: edge.get(k) for k in ('text', 'sourceText', '_lineHeight')}
            if variant is not None:
                edge['text'] = variant['text']; edge['_lineHeight'] = variant['lineHeight']
                if variant['text'] != original_text: edge['sourceText'] = original_text
                else: edge.pop('sourceText', None)
            check_rows, check_problems = audit(work, checkpoint)
            if check_problems or any(not ownership_ambiguous(v) and ownership_ambiguous(check_rows[k])
                                     for k, v in rows.items()):
                edge[key] = existing
                for k, v in previous_text.items():
                    if v is None: edge.pop(k, None)
                    else: edge[k] = v
                return False
            row.update(status='MOVED_ON_EXISTING_ROUTE', method=method, after=current,
                       text=edge['text'], box=dict(box))
            return True
        accepted = any(consider(box, variant, method) for box, variant, method in candidates)
        if not accepted:
            # Existing font metrics generate legal wraps; only the near samples
            # around this connector are considered, not a dense page search.
            blocks = blockers(work, edge_id)
            for _, box, variant, _, _ in frames(edge['routePoints'], measured[edge_id], blocks,
                                                 near_only=True, checkpoint=checkpoint):
                if consider(box, variant, 'measured_near_segment'):
                    accepted = True; break
        if accepted:
            # Changes can enlarge the natural page. Refit and check everything
            # in that new final coordinate system before accepting the move.
            apply_page(work, original, fitted_placement, config, None)
            tracks = route_tracks(work['edges'], checkpoint)
            rows, problems = audit(work, checkpoint)
            if problems:
                raise ValueError('Final-page label recovery introduced an obstruction')
            row['recomputedPageSizeIn'] = [work['page']['width'], work['page']['height']]
        report.append(row)
    # Undo only the common page translation when copying accepted label frames.
    anchor = min(scene['nodes'], key=lambda n:n['id'])
    moved = next(n for n in work['nodes'] if n['id'] == anchor['id'])
    dx, dy = moved['x']-anchor['x'], moved['y']-anchor['y']
    updated = deepcopy(scene)
    by_id = {e['id']: e for e in work['edges']}
    for edge in updated['edges']:
        fitted = by_id[edge['id']]
        for key in ('label', '_inlineLabel'):
            if key in fitted:
                edge[key] = dict(fitted[key], x=fitted[key]['x']-dx, y=fitted[key]['y']-dy)
        for key in ('text', 'sourceText', '_lineHeight'):
            if key in fitted: edge[key] = fitted[key]
            else: edge.pop(key, None)
    updated['_labelOwnership'] = rows
    return updated, report
