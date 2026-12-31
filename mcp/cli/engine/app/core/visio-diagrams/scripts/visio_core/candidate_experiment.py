"""Scoped candidate plan and durable experiment ledger; ordinary product calls unchanged."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
from pathlib import Path
from time import monotonic
from .execution import SearchStop

_active = ContextVar("cross_group_experiment", default=None)


class Experiment:
    def __init__(self, output, plans, cross, *, batch, family_limits=None):
        self.root=Path(output); self.root.mkdir(parents=True,exist_ok=True)
        self.path=self.root/"candidate-budget.json"; self.batch=batch
        self.plans=plans; self.cross=cross
        self.active_cross=cross
        self.family_limits=family_limits or {}
        self.spatial_fair=bool(family_limits)
        self._routing_active=False
        self._active_started=None
        self._active_complete_route=None
        self.complete_route_budget=False
        self.retest_reason=None
        self.retest_kind='codeRepairRetests'
        self.intents={"strategy_"+p["name"]:p["intentObject"] for p in plans}
        self.meta={"strategy_"+p["name"]:p for p in plans}
        if self.path.exists():
            self.data=json.loads(self.path.read_text(encoding="utf8"))
        else:
            self.data={"limits":{"prechecks":16,"uniqueRouterGeometries":8,"routingFeedbackSeconds":900},
                       "prechecks":[],"geometries":{},"attempts":[],"routingFeedbackSeconds":0.0}
            self.data['budgetDefinition']='layout, constraint solving, routing, label measurement and feedback; native validation excluded'
            self.data['familyGeometries']={}
            self.save()

    def save(self):
        self.path.write_text(json.dumps(self.data,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf8")

    def intent(self, family, default):
        return self.intents.get(family,default)

    @staticmethod
    def geometry_key(work):
        geometry={"nodes":sorted(({k:n[k] for k in ("id","x","y","w","h") if k in n} for n in work["nodes"]),key=lambda n:n["id"]),
                  "groups":sorted(({k:g[k] for k in ("id","x","y","w","h") if k in g} for g in work.get("groups",[])),key=lambda g:g["id"]),
                  "page":{k:work["page"].get(k) for k in ("width","height")}}
        return hashlib.sha256(json.dumps(geometry,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()

    def record_plan(self, name, work):
        key=self.geometry_key(work)
        if not any(x.get("planName")==name and x.get("geometrySha256")==key for x in self.data["prechecks"]):
            if len(self.data["prechecks"]) >= 16:raise SearchStop("EXPERIMENT_PRECHECK_LIMIT")
            self.data["prechecks"].append({"planName":name,"geometrySha256":key,"status":"STATIC_PLANNED"})
            self.save()
        return key

    def preflight(self, work, placement, trial):
        key=self.geometry_key(work)
        identity=self.batch+"-"+trial["candidateId"]
        record={"candidate":identity,"family":trial["family"],"geometrySha256":key}
        planned=next((x for x in self.data["prechecks"] if x.get("geometrySha256")==key),None)
        if planned is None:
            if len(self.data["prechecks"]) >= 16:raise SearchStop("EXPERIMENT_PRECHECK_LIMIT")
            planned=record
            self.data["prechecks"].append(planned)
        else:
            planned.setdefault("actualCandidates",[]).append(identity)
        if self.data['routingFeedbackSeconds'] >= 900:
            planned['status']='BUDGET_STOP';self.save();raise SearchStop('EXPERIMENT_TIME_LIMIT')
        call_geometries=getattr(self,'call_geometries',None)
        if call_geometries is not None and key in call_geometries:
            planned.setdefault('duplicateCandidates',[]).append({'candidate':identity,'reason':'DUPLICATE_WITHIN_CALL'})
            self.save();return False
        if key in self.data["geometries"]:
            if not self.retest_reason:
                planned.setdefault("duplicateCandidates",[]).append({"candidate":identity,"sameAs":self.data["geometries"][key]});self.save();return False
            retest={'candidate':identity,'sameAs':self.data['geometries'][key],
                    'reason':self.retest_reason,'geometrySha256':key}
            self.data.setdefault(self.retest_kind,[]).append(retest)
            planned.setdefault(self.retest_kind,[]).append(retest);self.save()
            path=self.root/'candidates'/identity;path.mkdir(parents=True,exist_ok=True)
            (path/'initial.json').write_text(json.dumps({'scene':work,'placement':placement},ensure_ascii=False,indent=2)+'\n',encoding='utf8')
            trial['experimentIdentity']=identity;trial['experimentGeometrySha256']=key
            trial['codeRepairRetest' if self.retest_kind=='codeRepairRetests' else 'environmentRetest']=retest
            if call_geometries is not None:call_geometries.add(key)
            return True
        family=trial['family'];family_geometries=self.data.setdefault('familyGeometries',{}).setdefault(family,[])
        if family in self.family_limits and len(family_geometries)>=self.family_limits[family]:
            planned['status']='FAMILY_RESERVATION_STOP';self.save();raise SearchStop('EXPERIMENT_FAMILY_LIMIT')
        if len(self.data["geometries"]) >= self.data['limits']['uniqueRouterGeometries'] or self.data["routingFeedbackSeconds"] >= 900:
            planned["status"]="BUDGET_STOP";self.save();raise SearchStop("EXPERIMENT_ROUTER_LIMIT")
        self.data["geometries"][key]=identity;family_geometries.append(key);planned["status"]="ENTERING_ROUTER";self.save()
        if call_geometries is not None:call_geometries.add(key)
        path=self.root/"candidates"/identity;path.mkdir(parents=True,exist_ok=True)
        (path/"initial.json").write_text(json.dumps({"scene":work,"placement":placement},ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        trial["experimentIdentity"]=identity;trial["experimentGeometrySha256"]=key
        return True

    def started(self, trial):
        self._routing_active=True
        self._active_started=monotonic()
        self._active_complete_route=None
        return self._active_started

    def enable_complete_route_budget(self, limit=8):
        """Opt-in experimental limit; the normal generation API is unchanged."""
        if not 1 <= limit <= 12:raise ValueError('Invalid experimental route limit')
        self.complete_route_budget=True
        self.data.setdefault('completeRoutes',[])
        self.data.setdefault('completeRouteAttempts',[])
        self.data['limits']['uniqueCompleteRoutes']=limit
        self.data['limits']['uniqueRouterGeometries']=max(8,limit)
        self.save()

    @staticmethod
    def complete_route_key(work):
        """Translate to the first stable node and hash all directed polylines."""
        if not work.get('nodes') or not work.get('edges'):
            raise ValueError('A complete route needs nodes and edges')
        anchor=min(work['nodes'],key=lambda n:n['id'])
        x0,y0=anchor['x'],anchor['y']
        def quantize(value):
            return round(value,6)
        routes=[]
        for edge in work['edges']:
            points=edge.get('routePoints')
            if not points or len(points)<2:
                raise ValueError('An edge has no complete route: '+str(edge.get('id')))
            routes.append((edge['id'],[[quantize(x-x0),quantize(y-y0)] for x,y in points]))
        routes.sort(key=lambda r:r[0])
        return hashlib.sha256(json.dumps(routes,separators=(',',':')).encode()).hexdigest()

    def check_time(self):
        active=(monotonic()-self._active_started) if self._active_started is not None else 0.
        if self.data['routingFeedbackSeconds']+active >= self.data['limits']['routingFeedbackSeconds']:
            raise SearchStop('EXPERIMENT_TIME_LIMIT')

    def before_complete_route(self, trial):
        if not self.complete_route_budget:return
        self.check_time()
        if len(self.data['completeRoutes']) >= self.data['limits']['uniqueCompleteRoutes']:
            self.data.setdefault('blockedRouteStarts',[]).append({'candidate':trial.get('experimentIdentity',trial.get('candidateId')),
                'reason':'EXPERIMENT_COMPLETE_ROUTE_LIMIT','completeRoutes':len(self.data['completeRoutes'])})
            self.save()
            raise SearchStop('EXPERIMENT_COMPLETE_ROUTE_LIMIT')

    def complete_route_formed(self, trial, work):
        """Persist a complete route before labels can fail or alter its placement."""
        if not self.complete_route_budget:return
        key=self.complete_route_key(work)
        existing=next((r for r in self.data['completeRoutes'] if r['sha256']==key),None)
        if existing is None:
            if len(self.data['completeRoutes']) >= self.data['limits']['uniqueCompleteRoutes']:
                raise SearchStop('EXPERIMENT_COMPLETE_ROUTE_LIMIT')
            number=len(self.data['completeRoutes'])+1
            path=self.root/'routes'/('route-%02d.json'%number)
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(work,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
            existing={'number':number,'sha256':key,'snapshot':str(path.relative_to(self.root)),
                      'edgeCount':len(work['edges']),'firstCandidate':trial.get('experimentIdentity'),
                      'labelStatus':'NOT_RUN'}
            self.data['completeRoutes'].append(existing)
        event={'number':existing['number'],'sha256':key,'candidate':trial.get('experimentIdentity'),
               'attempt':len(trial.get('routingAttempts',[])),'labelStatus':'PENDING',
               'secondsToRoute':monotonic()-self._active_started if self._active_started is not None else 0.}
        self.data['completeRouteAttempts'].append(event)
        self._active_complete_route=event
        trial.setdefault('completeRouteNumbers',[]).append(existing['number'])
        self.save()

    def overhead(self, label, seconds):
        if not self._routing_active:self.data["routingFeedbackSeconds"] += seconds
        self.data["attempts"].append({"candidate":self.batch,"seconds":seconds,
                                     "status":"INCLUDED_IN_ATTEMPT" if self._routing_active else "OVERHEAD","stage":label})
        self.save()
        if self.complete_route_budget:self.check_time()

    def finished(self, trial, start):
        if start is None:return
        self._routing_active=False
        seconds=monotonic()-start; self.data["routingFeedbackSeconds"]+=seconds
        self._active_started=None
        if self._active_complete_route is not None:
            self._active_complete_route['seconds']=seconds
            if self._active_complete_route['labelStatus']=='PENDING':
                self._active_complete_route['labelStatus']='NOT_COMPLETED'
                latest=(trial.get('routingAttempts') or [{}])[-1]
                self._active_complete_route['failure']=latest.get('failure') or trial.get('failure') or trial.get('stopped')
                route=next(r for r in self.data['completeRoutes'] if r['sha256']==self._active_complete_route['sha256'])
                if route['labelStatus']=='NOT_RUN':
                    route['labelStatus']='NOT_COMPLETED'
                    route['failure']=self._active_complete_route['failure']
            self._active_complete_route=None
        self.data["attempts"].append({"candidate":trial.get("experimentIdentity",self.batch+"-"+trial["candidateId"]),
             "seconds":seconds,"status":trial.get("stopped") or ("FAIL" if trial.get("failure") else "COMPLETED"),
             "diagnostic":trial.get("failure")})
        self.save()

    def routed(self, trial, work):
        path=self.root/"candidates"/trial["experimentIdentity"]
        attempt=len(trial.get("routingAttempts",[]))
        (path/("routed-"+str(attempt)+".json")).write_text(json.dumps(work,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        if self.complete_route_budget and self._active_complete_route is not None:
            key=self.complete_route_key(work)
            if key != self._active_complete_route['sha256']:
                raise ValueError('A label-only recovery changed the recorded routing geometry')
            ownership=work.get('_labelOwnership',{})
            ambiguous=[k for k,v in ownership.items() if v.get('ambiguous') or v.get('otherCloser')]
            counts={name:sum(v.get('ownershipClass')==name for v in ownership.values())
                    for name in ('OWN_CLOSER','TIE','OTHER_CLOSER')}
            self._active_complete_route.update(labelStatus='PASS' if not ambiguous else 'FAIL',
                ambiguousLabels=ambiguous,ownershipCounts=counts,
                labelSnapshot=str((path/("routed-"+str(attempt)+".json")).relative_to(self.root)))
            route=next(r for r in self.data['completeRoutes'] if r['sha256']==key)
            route.update(labelStatus=self._active_complete_route['labelStatus'],ambiguousLabels=ambiguous,
                         ownershipCounts=counts,labelSnapshot=self._active_complete_route['labelSnapshot'])
            self.save()


@contextmanager
def experiment(experiment):
    token=_active.set(experiment)
    try:yield
    finally:_active.reset(token)


def current():
    return _active.get()
