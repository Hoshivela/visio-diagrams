"""Local, memory-only, single-document Diagram Tool POC (G3.0-B1).

Eight operations. Only move_node is writable; all public results are copies.
No HTTP/MCP, persistence, Agent decision, or geometry optimization policies.
"""
import functools
import inspect
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid

import session_kernel as kernel


def operation(fn):
    @functools.wraps(fn)
    def call(self, *args, **kwargs):
        with self._lock:
            started = time.perf_counter()
            route_calls_before = self._route_invocations
            before = kernel.fingerprint(self._accepted) if self._accepted is not None else None
            bound = inspect.signature(fn).bind(self, *args, **kwargs)
            bound.apply_defaults()
            request = kernel.clone({k:v for k,v in bound.arguments.items() if k != 'self'})
            wire_digest, cache_new = None, False
            try:
                if self._closed:
                    raise kernel.KernelError('SESSION_LOST', 'closed or expired in-memory session')
                cid = request.get('command_id')
                if cid is not None:
                    if not isinstance(cid,str) or not cid:
                        raise kernel.KernelError('INVALID_COMMAND','nonempty command_id required')
                    wire_digest=kernel.fingerprint({'operation':fn.__name__,'request':request})
                    previous=self._wire_commands.get(cid)
                    if previous and previous['digest']!=wire_digest:
                        raise kernel.KernelError('COMMAND_ID_CONFLICT','command_id reused with different payload')
                    cache_new=not bool(previous)
                result = kernel.clone(previous['result']) if cid is not None and previous else fn(self, *args, **kwargs)
                result.setdefault('status', 'PASS')
                result.setdefault('error_code', None)
            except Exception as exc:
                result = dict(status='FAILED', error_code=getattr(exc, 'code', 'INTERNAL_ERROR'),
                              failure_details={'stage':fn.__name__, 'message':str(exc),
                                               **getattr(exc, 'details', {})})
            after = kernel.fingerprint(self._accepted) if self._accepted is not None else None
            base = dict(operation=fn.__name__, document_id=self.document_id,
                          session_id=self.session_id, accepted_version=self.accepted_version,
                          candidate_id=result.get('candidate_id'), geometry_hash=after,
                          changed_ids=[], validation_summary={}, metrics_summary={},
                          artifact_refs=[])
            base.update(result)
            result = base
            if cache_new:
                self._wire_commands[cid]=dict(digest=wire_digest,result=kernel.clone(result))
            elapsed = (time.perf_counter()-started)*1000
            record = dict(operation=fn.__name__, request=request, response=kernel.clone(result),
                          globalRouterCalls=self._route_invocations-route_calls_before,
                          accepted_hash_before=before, accepted_hash_after=after,
                          elapsedMs=round(elapsed,4), requestBytes=len(json.dumps(request,ensure_ascii=False).encode()),
                          responseBytes=len(json.dumps(result,ensure_ascii=False).encode()))
            self.operation_history.append(record)
            # Logs are observational; a logging error cannot undo/deny a completed
            # in-memory commit. Persistence and crash recovery are not promised.
            try:
                with (self.output_dir/'session-operation-log.jsonl').open('a',encoding='utf-8') as log:
                    log.write(json.dumps(record,ensure_ascii=False)+'\n')
            except OSError as error:
                result['log_warning'] = str(error)
            return kernel.clone(result)
    return call


class DiagramTool:
    def __init__(self, output_dir):
        self.output_dir = Path(output_dir).resolve()
        self.output_dir.mkdir(parents=True,exist_ok=True)
        self.document_id = self.session_id = None
        self.accepted_version = 0
        self._accepted = None
        self._metrics = {}
        self._constraints = {}
        self._semantic = None
        self._business = None
        self._kernel_manifest = None
        self._routing = kernel.clone(kernel.DEFAULT_ROUTING)
        self._candidates = {}
        self._commands = {}
        self._wire_commands = {}
        self._route_invocations = 0
        self.operation_history = []
        self._closed = False
        self._lock = threading.RLock()

    def _ready(self, version=None, *, require_version=False):
        if self._accepted is None:
            raise kernel.KernelError('SESSION_LOST', 'no document created; no automatic recovery')
        if (require_version or version is not None) and (type(version) is not int or version != self.accepted_version):
            raise kernel.KernelError('VERSION_CONFLICT', 'expected_version differs from accepted_version')

    def _command(self, operation_name, command_id, payload):
        if not isinstance(command_id,str) or not command_id:
            raise kernel.KernelError('INVALID_COMMAND', 'nonempty command_id required')
        digest = kernel.fingerprint({'operation':operation_name, 'payload':payload})
        previous = self._commands.get(command_id)
        if previous:
            if previous['digest'] != digest:
                raise kernel.KernelError('COMMAND_ID_CONFLICT','command_id already used with another request')
            return digest, kernel.clone(previous['result'])
        return digest, None

    def _remember(self, command_id, digest, result):
        self._commands[command_id] = dict(digest=digest, result=kernel.clone(result))

    def _candidate(self, candidate_id, expected_version):
        self._ready(expected_version, require_version=True)
        candidate=self._candidates.get(candidate_id)
        if candidate is None:
            raise kernel.KernelError('UNKNOWN_CANDIDATE','candidate absent or resolved')
        if candidate['base_version'] != self.accepted_version:
            raise kernel.KernelError('VERSION_CONFLICT','candidate was created from old version')
        return candidate

    def _path(self, name, suffix):
        if not isinstance(name,str) or Path(name).name != name or '/' in name or '\\' in name or not name.endswith(suffix):
            raise kernel.KernelError('INVALID_PATH','output must be a filename with expected suffix')
        target=self.output_dir/name
        if target.exists():
            raise kernel.KernelError('OUTPUT_EXISTS','refusing overwrite')
        return target

    def _detail(self, candidate):
        path=self.output_dir/(candidate['candidate_id']+'.diagnostics.json')
        path.write_text(json.dumps(candidate,ensure_ascii=False,indent=2),encoding='utf-8')
        return str(path)

    def _route_geometry(self, geometry, semantic, cfg):
        self._route_invocations += 1
        return kernel.reroute(geometry, semantic, cfg)

    @operation
    def create(self, geometry, *, semantic_source=None, effective_constraints=None, routing=None, document_id=None):
        if self._accepted is not None:
            raise kernel.KernelError('DOCUMENT_EXISTS','single document already created')
        work, semantic = kernel.normalize(geometry,semantic_source)
        constraints=kernel.clone(effective_constraints or {})
        unknown=set(constraints)-{'locks','recipe','boundary','zone_memberships','zone_orders','min_port_spacing'}
        if unknown:
            raise kernel.KernelError('UNSUPPORTED','unsupported constraint fields',fields=sorted(unknown))
        constraints.setdefault('locks',{})
        for node in work['nodes']:
            if node.get('fixed'):
                constraints['locks'].setdefault(node['id'],{}).update({a:node[a] for a in ('x','y')})
        if semantic:
            for c in semantic['constraints']+semantic['layoutIntent']['locks']:
                if c['strength']!='hard':continue
                if c['kind']!='position-lock':
                    raise kernel.KernelError('UNSUPPORTED','semantic hard constraint requires a verified adapter',constraintId=c['id'])
                for t in c['targets']:
                    constraints['locks'].setdefault(t,{}).update({a:v for a,v in c.get('params',{}).items() if a in ('x','y')})
            constraints['zone_memberships']={z['id']:[m['entityId'] for m in semantic['entityZoneMembership'] if m['zoneId']==z['id']] for z in semantic['semanticZones']}
            constraints['zone_orders']=kernel.clone(semantic['relativeZoneOrder'])
        cfg=kernel.clone(routing or kernel.DEFAULT_ROUTING)
        allowed=set(kernel.DEFAULT_ROUTING)|{'bendPenalty','crossingPenalty','maxCrossings'}
        if set(cfg)-allowed or type(cfg.get('routeAttempts',1)) is not int or not 1<=cfg.get('routeAttempts',1)<=4:
            raise kernel.KernelError('UNSUPPORTED','routing configuration outside POC budget contract')
        if type(cfg.get('maxStates',80000)) is not int or not 1<=cfg.get('maxStates',80000)<=400000:
            raise kernel.KernelError('BUDGET_EXHAUSTED','maxStates must be an integer in 1..400000')
        business=kernel.immutable_business(work)
        kernel.geometry_check(work,constraints)
        routing_executed=any(not e.get('routePoints') for e in work['edges'])
        if routing_executed:
            work=self._route_geometry(work,semantic,cfg)
        measured=kernel.validate_routes(work,constraints,business)
        kernel.frozen_check(work)
        source_hash=kernel.fingerprint(semantic_source if semantic_source is not None else geometry)
        manifest={name:{'path':str(Path(module.__file__).resolve()),'sha256':__import__('hashlib').sha256(Path(module.__file__).read_bytes()).hexdigest()} for name,module in [('local_layout',kernel.local_layout),('writer',kernel.vsdx_writer)]}
        # No accepted state is set until validation and metadata construction
        # both complete; a manifest I/O failure cannot half-create a session.
        self._accepted,self._semantic,self._constraints,self._business,self._routing=work,semantic,constraints,business,cfg
        self.document_id=document_id or str(uuid.uuid4());self.session_id=str(uuid.uuid4())
        self.accepted_version=1;self._metrics=measured
        self.semantic_source_hash=source_hash
        self._kernel_manifest=manifest
        return dict(validation_summary=self._validation(),metrics_summary=measured,
                    routing_executed=routing_executed,
                    routing_statistics_source='this-call' if routing_executed else 'imported-snapshot',
                    semantic_source_hash=self.semantic_source_hash,capabilities={'directions':['forward'],'executionScope':'global','persistence':'memory-only'})

    def _validation(self):
        return dict(SEMANTIC_PASS=True, ROUTING_PASS=True, STRUCTURAL_PASS='NOT_RUN',
                    NATIVE_EDITABILITY_PASS='NOT_RUN', VISUAL_PASS='NOT_RUN')

    @operation
    def inspect(self, *, entity_id=None, candidate_id=None, expected_version=None):
        self._ready(expected_version)
        c=self._candidates.get(candidate_id) if candidate_id else None
        if candidate_id and c is None:raise kernel.KernelError('UNKNOWN_CANDIDATE','unknown candidate')
        work=c['geometry_snapshot'] if c else self._accepted
        result=dict(metrics_summary=c.get('metrics',{}) if c else self._metrics,
                    candidate_id=candidate_id,candidate_status=c['status'] if c else None,
                    snapshot_hash=kernel.fingerprint(work),effective_constraints=kernel.clone(self._constraints),
                    node_count=len(work['nodes']),relation_count=len(work['edges']),
                    candidate_count=len(self._candidates),kernel_manifest=self._kernel_manifest)
        if entity_id:
            node=next((n for n in work['nodes'] if n['id']==entity_id),None)
            if node is None:raise kernel.KernelError('UNKNOWN_ENTITY','unknown node')
            result['node']=kernel.clone(node)
            result['locked_axes']=sorted(self._constraints['locks'].get(entity_id,{}))
            result['incident_relation_ids']=[e['id'] for e in work['edges'] if entity_id in (e['from'],e['to'])]
        return result

    @operation
    def apply(self, *, entity_id, axis, delta, units, expected_version, command_id):
        payload=dict(entity_id=entity_id,axis=axis,delta=delta,units=units,expected_version=expected_version)
        digest,cached=self._command('apply',command_id,payload)
        if cached:return cached
        self._ready(expected_version, require_version=True)
        if axis not in ('x','y') or units!='in' or not kernel.finite(delta):
            raise kernel.KernelError('INVALID_COMMAND','axis x/y, finite delta and units in required')
        if len(self._candidates)>=2:raise kernel.KernelError('CANDIDATE_LIMIT','at most two live candidates')
        trial=kernel.clone(self._accepted)
        node=next((n for n in trial['nodes'] if n['id']==entity_id),None)
        if node is None:raise kernel.KernelError('UNKNOWN_ENTITY','unknown node')
        if axis in self._constraints['locks'].get(entity_id,{}) and abs(delta)>1e-9:
            raise kernel.KernelError('HARD_CONSTRAINT','requested coordinate is locked',entityId=entity_id,axis=axis)
        node[axis]+=delta
        kernel.refresh_envelopes(trial)
        kernel.geometry_check(trial,self._constraints)
        if kernel.immutable_business(trial)!=self._business:
            raise kernel.KernelError('SEMANTIC_MISMATCH','move changed business or size')
        cid='candidate-'+str(len(self._commands)+1)+'-'+uuid.uuid4().hex[:8]
        # Global scope deliberately conservatively marks every relation dirty.
        # Incident subset remains diagnostic; no incremental routing claim.
        candidate=dict(candidate_id=cid,base_version=self.accepted_version,command_id=command_id,
                       geometry_snapshot=trial,status='ROUTE_DIRTY',validation={},metrics={},
                       changed_nodes=[entity_id],changed_edges=[],failure_details=[],
                       dirty_edges=[e['id'] for e in trial['edges']],
                       incident_edges=[e['id'] for e in trial['edges'] if entity_id in (e['from'],e['to'])])
        ref=self._detail(candidate)  # serialization failure cannot publish a half-candidate
        self._candidates[cid]=candidate
        result=dict(candidate_id=cid,candidate_status='ROUTE_DIRTY',changed_ids=[entity_id],artifact_refs=[ref])
        self._remember(command_id,digest,result)
        return result

    @operation
    def reroute(self, *, candidate_id, expected_version, command_id, budget_ms=10000, max_states=400000):
        payload=dict(candidate_id=candidate_id,expected_version=expected_version,budget_ms=budget_ms,max_states=max_states)
        digest,cached=self._command('reroute',command_id,payload)
        if cached:return cached
        candidate=self._candidate(candidate_id,expected_version)
        if candidate['status']!='ROUTE_DIRTY':raise kernel.KernelError('INVALID_CANDIDATE_STATE','reroute requires dirty candidate')
        if not kernel.finite(budget_ms) or budget_ms<=0 or type(max_states) is not int or not 1<=max_states<=400000:
            raise kernel.KernelError('BUDGET_EXHAUSTED','invalid/exhausted route budget')
        # Fail before a router invocation or candidate mutation if an optional
        # extension became unavailable after this session was created.
        if self._semantic is not None:
            kernel.optional_extensions('semantic_source')
        if self._constraints.get('recipe') is not None:
            kernel.optional_extensions('recipe')
        start=time.perf_counter();cfg=kernel.clone(self._routing);cfg['maxStates']=max_states
        updated=kernel.clone(candidate)
        try:
            routed=self._route_geometry(candidate['geometry_snapshot'],self._semantic,cfg)
            metrics=kernel.validate_routes(routed,self._constraints,self._business)
            elapsed=(time.perf_counter()-start)*1000
            if elapsed>budget_ms:raise kernel.KernelError('BUDGET_EXHAUSTED','soft time budget exceeded after router returned',elapsedMs=elapsed)
            kernel.frozen_check(routed)
            for old,new in zip(self._accepted['nodes'],routed['nodes']):
                expected=next(n for n in candidate['geometry_snapshot']['nodes'] if n['id']==new['id'])
                if new!=expected:raise kernel.KernelError('GEOMETRY_CHANGED','router changed requested node geometry')
            before={e['id']:e for e in self._accepted['edges']}
            changed=[e['id'] for e in routed['edges'] if e!=before[e['id']]]
            updated.update(geometry_snapshot=routed,status='VALIDATED',metrics=metrics,
                           validation=self._validation(),validated_hash=kernel.fingerprint(routed),
                           changed_edges=changed,elapsedMs=round(elapsed,4),executionScope='global')
            result=dict(candidate_id=candidate_id,candidate_status='VALIDATED',changed_ids=updated['changed_nodes']+changed,
                        routing_executed=True,routing_statistics_source='this-call',
                        validation_summary=updated['validation'],metrics_summary=metrics,
                        executionScope='global',candidate_geometry_hash=updated['validated_hash'],elapsedMs=round(elapsed,4))
        except Exception as error:
            message=str(error)
            code=getattr(error,'code', 'LABEL_FAILED' if 'label clearance' in message.lower() else 'BUDGET_EXHAUSTED' if 'budget' in message.lower() else 'ROUTING_FAILED')
            updated.update(status='FAILED',failure_details=[dict(stage='reroute',code=code,message=message)],elapsedMs=round((time.perf_counter()-start)*1000,4))
            result=dict(status='FAILED',candidate_id=candidate_id,candidate_status='FAILED',error_code=code,
                        routing_executed=True,routing_statistics_source='this-call',
                        failure_details=updated['failure_details'],executionScope='global',searchStates='NOT_MEASURABLE')
        ref=self._detail(updated)
        self._candidates[candidate_id]=updated
        result['artifact_refs']=[ref];self._remember(command_id,digest,result)
        return result

    @operation
    def preview(self, *, filename, candidate_id=None, expected_version=None):
        self._ready(expected_version)
        candidate=self._candidate(candidate_id,self.accepted_version) if candidate_id else None
        if candidate and candidate['status']!='VALIDATED':
            raise kernel.KernelError('UNVALIDATED_CANDIDATE','preview requires complete routed candidate')
        work=candidate['geometry_snapshot'] if candidate else self._accepted
        digest=kernel.fingerprint(work);path=self._path(filename,'.svg')
        kernel.write_preview(work,path,self.accepted_version,digest,self.document_id)
        return dict(candidate_id=candidate_id,snapshot_hash=digest,artifact_refs=[str(path)],
                    validation_summary=candidate['validation'] if candidate else self._validation())

    @operation
    def resolve(self, *, candidate_id, action, expected_version, command_id):
        payload=dict(candidate_id=candidate_id,action=action,expected_version=expected_version)
        digest,cached=self._command('resolve',command_id,payload)
        if cached:return cached
        self._ready(expected_version, require_version=True)
        candidate=self._candidates.get(candidate_id)
        if candidate is None:raise kernel.KernelError('UNKNOWN_CANDIDATE','unknown/resolved candidate')
        if action not in ('commit','rollback'):raise kernel.KernelError('INVALID_COMMAND','commit or rollback required')
        if action=='commit':
            if candidate['base_version']!=self.accepted_version:raise kernel.KernelError('VERSION_CONFLICT','old candidate cannot overwrite accepted version')
            if candidate['status']!='VALIDATED':raise kernel.KernelError('UNVALIDATED_CANDIDATE','cannot commit incomplete candidate')
            work=candidate['geometry_snapshot']
            if kernel.fingerprint(work)!=candidate['validated_hash']:raise kernel.KernelError('STALE_VALIDATION','candidate geometry differs from validation')
            metrics=kernel.validate_routes(work,self._constraints,self._business);kernel.frozen_check(work)
            self._accepted=kernel.clone(work);self._metrics=metrics;self.accepted_version+=1
        del self._candidates[candidate_id]
        result=dict(candidate_id=candidate_id,resolution=action,changed_ids=candidate['changed_nodes']+candidate['changed_edges'] if action=='commit' else [],
                    validation_summary=self._validation(),metrics_summary=self._metrics)
        self._remember(command_id,digest,result)
        return result

    @operation
    def export(self, *, filename, expected_version):
        self._ready(expected_version, require_version=True)
        work=kernel.clone(self._accepted);kernel.frozen_check(work)
        metrics=kernel.validate_routes(work,self._constraints,self._business)
        target=self._path(filename,'.vsdx');digest=kernel.fingerprint(work)
        with tempfile.TemporaryDirectory(dir=self.output_dir,prefix='export-') as temp:
            source=Path(temp)/'drawing.vsdx'
            # The experimental session has already inspected and frozen this
            # geometry. Its snapshot contract needs serialization only.
            masters=kernel.vsdx_writer.write_vsdx(work,source)
            writer={'backend':'python','status':'GENERATED','masters':masters}
            check=kernel.check_export(source,work)
            if kernel.fingerprint(work)!=digest or check['status']!='PASS':
                raise kernel.KernelError('FROZEN_STATE_VIOLATION','Writer output does not match accepted snapshot',consistency=check)
            manifest=dict(accepted_version=self.accepted_version,document_id=self.document_id,
                          geometry_hash=digest,semantic_source_hash=self.semantic_source_hash,
                          writer=writer,consistency=check,metrics=metrics,kernel_manifest=self._kernel_manifest)
            for suffix,data in (('.geometry.json',work),('.export-manifest.json',manifest)):
                p=target.with_suffix(suffix)
                if p.exists():raise kernel.KernelError('OUTPUT_EXISTS','companion output already exists')
            # Stage output first; publish manifest last. Exception cleanup removes
            # only files created by this call. Not a crash-atomic durable session.
            published=[]
            try:
                with target.open('xb') as f:published.append(target);f.write(source.read_bytes())
                gp=target.with_suffix('.geometry.json')
                with gp.open('x',encoding='utf-8') as f:published.append(gp);json.dump(work,f,ensure_ascii=False,indent=2)
                mp=target.with_suffix('.export-manifest.json')
                with mp.open('x',encoding='utf-8') as f:published.append(mp);json.dump(manifest,f,ensure_ascii=False,indent=2)
            except OSError:
                for p in published:p.unlink()
                raise
        return dict(artifact_refs=[str(target),str(gp),str(mp)],metrics_summary=metrics,
                    validation_summary={**self._validation(),'STRUCTURAL_PASS':True},consistency=check)

    @operation
    def close(self, *, expected_version):
        self._ready(expected_version, require_version=True)
        dropped=list(self._candidates);self._candidates.clear();self._closed=True
        return dict(discarded_candidate_ids=dropped,persistence='memory-only; no restore API')
