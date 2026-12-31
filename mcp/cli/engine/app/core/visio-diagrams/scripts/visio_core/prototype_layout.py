"""Experimental group-first scene builder, feeding the existing search and router."""
from copy import deepcopy
from itertools import combinations
from .containers import prepare
from .edge_labels import measure_labels
from .errors import GenerationError
from .geometry import in_page, intersects
from .group_layout import plan_group
from .intent_layout import frame_group, leaf_sizes
from .intent_metrics import evaluate_intent
from .macro_layout import plan_macro
from .search import solve
from .text_layout import minimum_wrap_width, wrap_text


def validate_hard_intent(scene,intent):
    violations=[row for row in evaluate_intent(scene,intent)["unmet"] if row.get("binding") == "hard"]
    if violations:
        raise GenerationError("GROUP_HARD_INTENT_CONFLICT", "Hard experimental intent is not satisfied", "$.experimentalIntent", violations=violations)


def validate_hard_scene(scene, original, layout):
    nodes = {n["id"]:n for n in scene["nodes"]}
    for n in original["nodes"]:
        if n.get("position"):
            for key in ("x","y"):
                if abs(nodes[n["id"]][key]-n["position"][key]) > 1e-7:
                    raise GenerationError("GROUP_FIXED_CONFLICT", "Fixed position changed", "node "+n["id"])
    horizontal = layout["direction"] == "right"
    ax, dim, cross, cd = ("x","w","y","h") if horizontal else ("y","h","x","w")
    pairs = [pair for seq in layout.get("order", []) for pair in zip(seq,seq[1:])]
    if layout.get("_directionExplicit"):
        pairs += [(e["from"],e["to"]) for e in original["edges"] if e.get("role","main") == "main"]
    for a,b in pairs:
        if nodes[a][ax]+nodes[a][dim] > nodes[b][ax]+1e-7:
            raise GenerationError("GROUP_ORDER_CONFLICT", "Experimental placement conflicts with explicit direction or order", "$.layout", first=a, second=b)
    for peers in layout.get("parallel", []):
        for a,b in zip(peers,peers[1:]):
            if abs(nodes[a][ax]+nodes[a][dim]/2-nodes[b][ax]-nodes[b][dim]/2)>1e-7 or nodes[a][cross]+nodes[a][cd]>nodes[b][cross]+1e-7:
                raise GenerationError("GROUP_PARALLEL_CONFLICT", "Experimental placement conflicts with explicit parallel constraints", "$.layout.parallel", first=a, second=b)


def place_prototype(original, layout, font, intent, scale=1.0):
    from time import monotonic
    from .candidate_experiment import current
    experiment=current();started=monotonic()
    try:
        return _place_prototype(original,layout,font,intent,scale)
    finally:
        if experiment:experiment.overhead('layout_and_constraint_solve',monotonic()-started)


def _place_prototype(original, layout, font, intent, scale=1.0):
    from .candidate_experiment import current
    experiment = current()
    scene = deepcopy(original)
    if any(n["kind"] == "container" for n in scene["nodes"]):
        raise GenerationError("GROUP_CONTAINER_UNSUPPORTED", "Prototype supports visual groups and flat nodes only", "$.layout.groups")
    nodes = {n["id"]:n for n in scene["nodes"]}
    for n in nodes.values():
        n["_input"] = {k:n[k] for k in ("size","position","draft") if k in n}
    leaf_sizes(nodes, scene["edges"], font, 2.5, False)
    specs = {g["groupId"]:g for g in intent.group_intents}
    groups = {g["id"]:g for g in layout.get("groups", [])}
    all_members = [m for g in groups.values() for m in g["members"]]
    if set(specs) != set(groups) or set(all_members) != set(nodes) or len(all_members) != len(nodes):
        raise GenerationError("GROUP_INTENT_COVERAGE", "Prototype needs one intent per disjoint group and every node assigned", "$.experimentalIntent")
    affinities = experiment.active_cross.get("groupPairs",[]) if experiment and experiment.active_cross else None
    budgets={gid:{} for gid in groups}; region_steps=[]; initial_regions=None; region_rejections=[]
    from .region_extent import evaluate as evaluate_regions
    for iteration in range(17):
        blocks, traces, local_frames = {}, {}, {}
        for gid in intent.reading_order:
            group = groups[gid]; subset={k:nodes[k] for k in group["members"]}
            local, trace = plan_group(subset, scene["edges"], specs[gid], scale, budgets[gid])
            for key, rect in local.items():nodes[key].update(x=rect["x"], y=rect["y"])
            frame = frame_group(group, nodes, font)
            local_frames[gid] = frame
            origin = trace.pop("fixedOrigin")
            blocks[gid] = {"w":frame["w"],"h":frame["h"],
                           "fixedOrigin":(origin[0]+frame["x"],origin[1]+frame["y"]) if origin is not None else None}
            traces[gid] = trace
        macro_decisions=[]
        placements, violations = plan_macro(blocks, intent.macro_relations, intent.reading_order,
                                            gap=.8*scale, corridor=.65*scale, aspect_preference=intent.overall_aspect_preference,
                                            affinities=affinities, decision_trace=macro_decisions if experiment else None)
        frames=[dict(id=gid,**p) for gid,p in placements.items()]
        checks=evaluate_regions(frames,intent.regions,intent.region_constraints)
        if initial_regions is None:initial_regions=deepcopy(checks)
        unmet=next((row for row in checks if not row['met']),None)
        if not unmet:break
        if iteration == 16:
            region_rejections.append({'reason':'ITERATION_LIMIT','constraint':unmet});break
        field='extentXIn' if unmet['axis']=='x' else 'extentYIn'
        right='rightIn' if unmet['axis']=='x' else 'bottomIn'
        axis=unmet['axis'];dim='w' if axis=='x' else 'h'
        common=max(v/r for v,r in zip(unmet['extentsIn'],unmet['ratios']))
        requests=[]
        for rid,current,ratio in zip(unmet['regions'],unmet['extentsIn'],unmet['ratios']):
            deficit=common*ratio-current
            if deficit<=1e-8:continue
            bound=unmet['bounds'][rid];desired_end=bound[right]+deficit
            for gid in bound['groups']:
                members=[nodes[n] for n in groups[gid]['members']]
                span=max(n[axis]+n[dim] for n in members)-min(n[axis] for n in members)
                centers=[n[axis]+n[dim]/2 for n in members]
                if max(centers)-min(centers)<1e-9:
                    continue
                end=placements[gid][axis]+placements[gid][dim]
                needed=max(0.,desired_end-end)
                requests.append((needed,gid,rid,span+needed))
        applied=False
        for needed,gid,rid,target in sorted(requests,key=lambda x:x[0]):
            proposed=deepcopy(budgets[gid]);proposed[axis]=max(proposed.get(axis,0.),target)
            try:
                plan_group({k:nodes[k] for k in groups[gid]['members']},scene['edges'],specs[gid],scale,proposed)
            except GenerationError as error:
                region_rejections.append({'region':rid,'group':gid,'axis':axis,'reason':error.diagnostic});continue
            budgets[gid]=proposed
            region_steps.append({'iteration':iteration+1,'region':rid,'group':gid,'axis':axis,
                                 'requestedNodeExtentIn':target,'addedIn':needed,
                                 'constraintDeviationBefore':unmet['extentDeviation'],'commonUnitIn':common})
            applied=True;break
        if not applied:
            region_rejections.append({'reason':'NO_MOVABLE_GROUP_AXIS','constraint':unmet});break
    remaining=[row for row in evaluate_regions([dict(id=gid,**p) for gid,p in placements.items()],intent.regions,intent.region_constraints) if not row['met']]
    hard=[row for row in remaining if row['binding']=='hard']
    if hard:
        raise GenerationError('REGION_EXTENT_INFEASIBLE','Hard region extent cannot be met without violating fixed geometry or group structure',
                              '$.experimentalIntent.spatialConstraints',constraints=hard,rejections=region_rejections)
    anchored = any(b["fixedOrigin"] is not None for b in blocks.values())
    page = scene["page"]
    maxw = max(p["x"]+p["w"] for p in placements.values())
    maxh = max(p["y"]+p["h"] for p in placements.values())
    title_h = 0.
    if page.get("title"):
        minw = minimum_wrap_width(font,page["title"],page.get("titleFontSize",16),True)+.6
        page_width = page.get("width", max(3.5,maxw+.36,minw))
        title_h = max(.38, wrap_text(font,page["title"],page.get("titleFontSize",16),True,max(.5,page_width-.6),"$.page.title")["height"])
        page["_titleHeight"] = title_h
    dx,dy = (0.,0.) if anchored else (.32, title_h+.35 if title_h else .32)
    constraints = []
    for gid in intent.reading_order:
        p,frame=placements[gid],local_frames[gid]
        for key in groups[gid]["members"]:
            node=nodes[key]
            node["x"] += p["x"]-frame["x"]+dx
            node["y"] += p["y"]-frame["y"]+dy
            source=node.pop("_input")
            for field in ("position","size"):
                if field in source:
                    constraints.append({"node":key,"field":field,"status":"locked","value":source[field]})
            node.pop("draft",None)
            if "position" in node:
                node.pop("position");node["fixed"]=True
    for edge in scene["edges"]:
        for key in ("fromPort","toPort","route","label"):
            if edge.get(key) is not None:
                constraints.append({"edge":edge["id"],"field":key,"status":"locked","value":edge[key]})
        route=edge.pop("route",None)
        if route is not None:
            edge["fixedRoute"]=route
        if edge.get("label") is None:
            edge.pop("label",None)
    scene=prepare(scene,font=font)
    scene["groups"]=[frame_group(groups[k],nodes,font) for k in intent.reading_order]
    page=scene["page"]
    page.setdefault("width",max(3.5,maxw+dx+.32))
    page.setdefault("height",max(2.2,maxh+dy+.32))
    for box in [*scene["nodes"],*scene["groups"]]:
        if not in_page(box,page) or (title_h and box["y"] < title_h+.10):
            raise GenerationError("GROUP_PAGE_CONFLICT", "Group layout exceeds fixed page or title area", "object "+box["id"])
    for collection in (scene["nodes"],scene["groups"]):
        for a,b in combinations(collection,2):
            if intersects(a,b):
                raise GenerationError("GROUP_OVERLAP", "Objects overlap", "object "+a["id"],other=b["id"])
    validate_hard_scene(scene,original,layout)
    validate_hard_intent(scene,intent)
    return scene, {"direction":None,"blockRanks":[],"memberRanks":{},"constraints":constraints,"groupLayout":traces,"hardLayout":deepcopy(layout),
                   "macroViolations":violations,"macroEvidence":affinities,"macroDecisions":macro_decisions,
                   "regionPlanning":{"initialMinimum":initial_regions,"allocations":region_steps,"groupBudgets":budgets,
                                     "final":evaluate_regions(scene['groups'],intent.regions,intent.region_constraints),"rejections":region_rejections},
                   "intentBeforeRouting":evaluate_intent(scene,intent)}


def resolve_prototype(original, layout, font, config, result, intent, execution=None):
    from .candidate_experiment import current
    experiment=current()
    from time import monotonic
    measurement_start=monotonic()
    measured=measure_labels(original["edges"],font)
    if experiment:
        experiment.overhead("label_measurement",monotonic()-measurement_start)
    def recipe(scale):
        def build(_):
            return place_prototype(original,layout,font,intent,scale)
        return {"family":"group_prototype","direction":None,"gapScale":scale,
                "initialRoutingOrder":1 if len(original["edges"]) >= 20 else 0},build
    # Both are general spacing variants. The wider one is attempted first to
    # reserve room for measured connector labels on dense grouped diagrams.
    recipes=[recipe(1.35),recipe(1.0)]
    if experiment:
        recipes=[]
        for plan in experiment.plans:
            candidate_intent=plan["intentObject"]
            def build(_, candidate_intent=candidate_intent, plan=plan):
                previous=experiment.active_cross
                experiment.active_cross=plan.get("cross",experiment.cross)
                try:
                    return place_prototype(original,layout,font,candidate_intent,1.35)
                finally:
                    experiment.active_cross=previous
            recipes.append(({"family":"strategy_"+plan["name"],"direction":None,"gapScale":1.35,
                "strategyCandidate":{"name":plan["name"],"changedGroup":plan["changedGroup"],"reason":plan["reason"]},
                "initialRoutingOrder":1 if len(original["edges"]) >= 20 else 0},build))
    def repair(trial,work,placement,error):
        intent = experiment.intent(trial["family"],intent_default) if experiment else intent_default
        details=error.diagnostic.get("details",{})
        mode=intent.protection_mode
        code=error.diagnostic["code"]
        if experiment and experiment.spatial_fair and code in ('LABEL_OWNERSHIP','LABEL_NO_SPACE',
                'ROUTE_UNAVAILABLE','PARALLEL_TRACK_NO_SPACE','ROUTE_SEARCH_LIMIT'):
            # Keep a bounded opportunity for each experimental arm. Replanning
            # uses the same explicit strategy and recomputes any region budget;
            # a failed route is not treated as proof that a constraint is invalid.
            from .intent_preservation import compare,rank
            from .region_extent import evaluate as evaluate_regions
            remaining=max(0,16-len(experiment.data['prechecks']))
            if not remaining:return None
            reference=placement.get('_intentReference') or work
            choices=[]
            audit={'failureCode':code,'edgeId':details.get('edgeId'),
                   'labelSpace':details.get('labelSpace'),'trackConflict':details.get('trackConflict'),
                   'sameRouteLabelSearch':(trial.get('routingAttempts') or [{}])[-1].get('localLabelRecovery',[]),
                   'localAttempts':[]}
            if code == 'LABEL_OWNERSHIP' and details.get('completedCandidate'):
                from .ownership_repair import repair_ownership
                local=repair_ownership(original,work,font,measured,checkpoint=execution.check if execution else lambda:None)
                if local:
                    revised,changes=local;key=experiment.geometry_key(revised)
                    if key not in experiment.data['geometries']:
                        experiment.record_plan('repair-'+key,revised)
                        try:
                            validate_hard_scene(revised,original,layout);validate_hard_intent(revised,intent)
                            checks=evaluate_regions(revised.get('groups',[]),intent.regions,intent.region_constraints)
                            trace=compare(reference,revised,intent,stage='repair_proposal',cause=code)
                            if not rank(trace)[0] and all(row['met'] for row in checks):
                                audit['localAttempts'].append({'kind':'ownership_node_adjustment','status':'VIABLE'})
                                prior=deepcopy(placement)
                                meta={'family':trial['family'],'direction':None,
                                      'initialRoutingOrder':0 if trial.get('initialRoutingOrder',0)==1 else 1,
                                      'repair':{'reason':code,'strategy':'local_ownership',
                                                'changes':changes,'regionChecks':checks,'intentDeviation':trace}}
                                def build_local(_,scene=revised,prior=prior):return deepcopy(scene),deepcopy(prior)
                                choices.append((meta,build_local))
                            else:
                                audit['localAttempts'].append({'kind':'ownership_node_adjustment','status':'REJECTED_INTENT_OR_EXTENT','regionChecks':checks})
                        except GenerationError as exc:
                            audit['localAttempts'].append({'kind':'ownership_node_adjustment','status':'REJECTED_HARD_CONSTRAINT','diagnostic':exc.diagnostic})
                    else:audit['localAttempts'].append({'kind':'ownership_node_adjustment','status':'DUPLICATE_GEOMETRY'})
                else:audit['localAttempts'].append({'kind':'ownership_node_adjustment','status':'NO_LEGAL_LOCAL_PROPOSAL'})
                remaining=max(0,16-len(experiment.data['prechecks']))
            elif getattr(experiment,'layer_local_labels',False):
                # With an incomplete route, try a bounded group-corridor change
                # at the diagnosed edge before proposing a global replan.
                from .intent_preservation import expand_group
                edge=next((e for e in original['edges'] if e['id']==details.get('edgeId')),None)
                owners={m:g['id'] for g in original['layout']['groups'] for m in g['members']}
                related=[] if edge is None else list(dict.fromkeys(owners[n] for n in (edge['from'],edge['to']) if n in owners))
                if not related:audit['localAttempts'].append({'kind':'group_corridor','status':'NO_EDGE_LOCALIZATION'})
                for gid in related[:1]:
                    for axis in ('x','y'):
                        if remaining<=0 or len(choices)>=2:break
                        revised=expand_group(original,work,font,intent,gid,axis,1.2)
                        if revised is None:
                            audit['localAttempts'].append({'kind':'group_corridor','group':gid,'axis':axis,'status':'NO_LEGAL_LOCAL_PROPOSAL'});continue
                        key=experiment.geometry_key(revised)
                        if key in experiment.data['geometries']:
                            audit['localAttempts'].append({'kind':'group_corridor','group':gid,'axis':axis,'status':'DUPLICATE_GEOMETRY'});continue
                        experiment.record_plan('repair-'+key,revised)
                        remaining=max(0,16-len(experiment.data['prechecks']))
                        try:
                            validate_hard_scene(revised,original,layout);validate_hard_intent(revised,intent)
                            checks=evaluate_regions(revised.get('groups',[]),intent.regions,intent.region_constraints)
                            trace=compare(reference,revised,intent,stage='repair_proposal',cause=code)
                            if rank(trace)[0] or any(not row['met'] for row in checks):
                                audit['localAttempts'].append({'kind':'group_corridor','group':gid,'axis':axis,'status':'REJECTED_INTENT_OR_EXTENT','regionChecks':checks});continue
                        except GenerationError as exc:
                            audit['localAttempts'].append({'kind':'group_corridor','group':gid,'axis':axis,'status':'REJECTED_HARD_CONSTRAINT','diagnostic':exc.diagnostic});continue
                        audit['localAttempts'].append({'kind':'group_corridor','group':gid,'axis':axis,'status':'VIABLE'})
                        prior=deepcopy(placement)
                        meta={'family':trial['family'],'direction':None,'initialRoutingOrder':0 if trial.get('initialRoutingOrder',0)==1 else 1,
                              'repair':{'reason':code,'strategy':'local_group_corridor','group':gid,'axis':axis,'factor':1.2,'regionChecks':checks}}
                        def build_corridor(_,scene=revised,prior=prior):return deepcopy(scene),deepcopy(prior)
                        choices.append((meta,build_corridor))
            trial.setdefault('localFeedbackDiagnostics',[]).append(audit)
            for factor in (1.6,1.25):
                if len(choices)>=2 or remaining<=0:break
                try:
                    revised,prior=place_prototype(original,layout,font,intent,1.35*factor)
                    validate_hard_scene(revised,original,layout);validate_hard_intent(revised,intent)
                except GenerationError:
                    continue
                key=experiment.geometry_key(revised)
                if key in experiment.data['geometries']:continue
                name='repair-'+key
                experiment.record_plan(name,revised)
                remaining=max(0,16-len(experiment.data['prechecks']))
                if placement.get('_intentReference'):prior['_intentReference']=deepcopy(placement['_intentReference'])
                trace=compare(reference,revised,intent,stage='repair_proposal',cause=code)
                if rank(trace)[0]:continue
                checks=evaluate_regions(revised.get('groups',[]),intent.regions,intent.region_constraints)
                meta={'family':trial['family'],'direction':None,
                      'initialRoutingOrder':0 if trial.get('initialRoutingOrder',0)==1 else 1,
                      'repair':{'reason':code,'strategy':'bounded_region_replan' if intent.region_constraints else 'bounded_replan',
                                'factor':factor,'regionChecks':checks,'intentDeviation':trace,'localDiagnosis':deepcopy(audit)}}
                def build(_,scene=revised,prior=prior):return deepcopy(scene),deepcopy(prior)
                choices.append((meta,build))
            return choices or None
        if mode == "A" and code == "LABEL_OWNERSHIP" and details.get("completedCandidate"):
            from .ownership_repair import repair_ownership
            revised=repair_ownership(original,work,font,measured,checkpoint=execution.check if execution else lambda:None)
            if revised:
                adjusted,changes=revised
                def build(_):
                    validate_hard_scene(adjusted,original,layout)
                    return deepcopy(adjusted),deepcopy(placement)
                return {"family":trial["family"],"direction":None,"repair":{"reason":"completed_ownership","changes":changes}},build
        if mode not in ("B","C") or code not in ("LABEL_OWNERSHIP","LABEL_NO_SPACE"):
            return None
        from .intent_preservation import balanced_expansion, expand_group, compare, rank
        from .ownership_repair import repair_ownership
        reference=placement.get("_intentReference") or work
        options=[];rejections=[];replanned={}
        if code == "LABEL_OWNERSHIP" and details.get("completedCandidate"):
            local=repair_ownership(original,work,font,measured,checkpoint=execution.check if execution else lambda:None)
            if local:
                options.append(("local",local[0],{"changes":local[1]}))
            else:
                rejections.append({"kind":"local","reason":"Existing local repair found no legal candidate."})
        if mode == "C":
            owners={m:g["id"] for g in original["layout"]["groups"] for m in g["members"]}
            related=[]
            issue_ids=[details.get("edgeId")]
            if work.get("_labelOwnership"):
                from .edge_labels import ownership_ambiguous
                issue_ids += [key for key,value in work["_labelOwnership"].items() if ownership_ambiguous(value)]
            by_id={e["id"]:e for e in original["edges"]}
            for edge_id in issue_ids:
                edge=by_id.get(edge_id)
                if edge:
                    for node in (edge["from"],edge["to"]):
                        gid=owners.get(node)
                        if gid and gid not in related:related.append(gid)
            for gid in related[:1 if experiment and experiment.spatial_fair else 2]:
                for axis in ("x","y"):
                    adjusted=expand_group(original,work,font,intent,gid,axis,1.35)
                    if adjusted:options.append(("group_spacing",adjusted,{"group":gid,"axis":axis,"factor":1.35}))
                    else:rejections.append({"kind":"group_spacing","group":gid,"axis":axis,"reason":"Locked or overlapping geometry."})
            for factor in (1.25,1.6):
                adjusted=balanced_expansion(original,work,font,factor)
                if adjusted:
                    options.append(("balanced",adjusted,{"factor":factor}))
                else:
                    rejections.append({"kind":"balanced","factor":factor,"reason":"Locked or overlapping geometry."})
            if intent.region_constraints:
                # Rebuild from the same explicit strategy and a larger measured
                # spacing budget. This re-solves region extents after a genuine
                # router/label failure; it never edits only the group frames.
                try:
                    adjusted,new_placement=place_prototype(original,layout,font,intent,1.35*1.6)
                    replanned[id(adjusted)]=new_placement
                    options.append(('region_replan',adjusted,{'factor':1.6,'cause':code,
                        'regionPlanning':new_placement.get('regionPlanning')}))
                except GenerationError as exc:
                    rejections.append({'kind':'region_replan','reason':exc.diagnostic})
        viable=[]
        for kind,adjusted,detail in options:
            if experiment and experiment.spatial_fair:
                experiment.record_plan('repair-'+experiment.geometry_key(adjusted),adjusted)
            trace=compare(reference,adjusted,intent,stage="repair_proposal",cause=code)
            try:
                validate_hard_scene(adjusted,original,layout);validate_hard_intent(adjusted,intent)
            except GenerationError as exc:
                rejections.append({"kind":kind,"reason":"HARD_CONSTRAINT","diagnostic":exc.diagnostic});continue
            if mode == "C" and rank(trace)[0]:
                rejections.append({"kind":kind,"reason":"STRUCTURAL_INTENT_DEVIATION","rank":list(rank(trace))});continue
            from .region_extent import evaluate as evaluate_regions
            region_checks=evaluate_regions(adjusted.get('groups',[]),intent.regions,intent.region_constraints)
            region_rank=(sum(not row['met'] for row in region_checks),max((row['extentDeviation'] for row in region_checks),default=0.))
            detail['regionChecks']=region_checks
            priority=(*region_rank,*rank(trace)) if intent.region_constraints else rank(trace)
            viable.append((priority,kind,adjusted,detail,trace))
        viable.sort(key=lambda item:item[0])
        if experiment and experiment.spatial_fair:viable=viable[:2]
        all_options=[{"kind":kind,"rank":list(key),"details":detail} for key,kind,_,detail,_ in viable]
        recipes=[]
        for key,kind,adjusted,detail,trace in viable:
            metadata={"family":trial["family"],"direction":None,
                      "initialRoutingOrder":0 if trial.get("initialRoutingOrder",0)==1 else 1,
                      "repair":{"reason":code,"strategy":kind,"details":detail,"rank":list(key),
                                "candidateOptions":all_options,"rejectedOptions":rejections,"intentDeviation":trace}}
            prior=deepcopy(replanned.get(id(adjusted),placement))
            if placement.get('_intentReference'):prior['_intentReference']=deepcopy(placement['_intentReference'])
            def build(_,scene=adjusted,prior=prior):
                return deepcopy(scene),deepcopy(prior)
            recipes.append((metadata,build))
        return recipes or None
    intent_default=intent
    work,placement,router=solve(original,config,result,font,measured,recipes,execution=execution,repair=repair)
    work["_intentPlacement"]=deepcopy(placement)
    return work,placement,router
