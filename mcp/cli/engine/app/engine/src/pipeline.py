"""One isolated request, sealed writer and reader stages, comparison and report."""
import sys,os,time,shutil,subprocess,tempfile,hashlib,json
from pathlib import Path as P
from monitor import Audit,sha,write,load,rt
from contextlib import contextmanager
CODE=P(__file__).resolve().parent
if not __debug__:raise RuntimeError('Run without optimization')
def elapsed(t):return round((time.perf_counter()-t)*1000,3)
def fingerprint():
 return {p.relative_to(CODE).as_posix():sha(p) for p in sorted(CODE.rglob('*')) if p.suffix in ('.py','.json')}
def validate_core(core):
 manifest=load(CODE/'core-hashes.json')
 if not all(sha(core/k)==v for k,v in manifest.items()):raise ValueError('Core mismatch')
def digest(root,names):return {n:sha(root/n) for n in names}
def require(test,why):
 if not test:raise RuntimeError(why)
READER_MODULES=('cache.py','fontset.py','ink.py','paint.py','read.py','runtime07.py')
@contextmanager
def anonymous(task):
 path=None
 try:
  with tempfile.TemporaryDirectory(prefix='rd-') as folder:
   path=P(folder)
   try:yield path
   finally:
    if os.name=='posix':
     # CPython rmtree uses openat(dir_fd, basename); the audit event omits dir_fd.
     # Use absolute paths under this invocation's private temp root for all descendants.
     require(rt.norm(path)==task.audit.active_temp and not path.is_symlink()
             and path.parent.resolve()==P(tempfile.gettempdir()).resolve(),'unknown temp root')
     for parent,dirs,files in os.walk(path,topdown=False,followlinks=False):
      require(rt.nested(rt.norm(parent),task.audit.active_temp),'unexpected temp descendant')
      for entry in files+dirs:
       item=P(parent)/entry
       if entry in dirs and not item.is_symlink():item.rmdir()
       else:item.unlink()
 finally:
  task.audit.active_temp=None
  task.chain['reader_temp_removed']=bool(path and not path.exists())

class Run:
 def __init__(self,root,core,request,case,group,roundname,fixture=None):
  self.root=P(root).resolve();self.core=P(core).resolve();self.request=P(request).resolve()
  self.case=case;self.fixture=fixture
  self.ident=os.urandom(8).hex()
  path=('faults/' if fixture else 'jobs/')+self.ident
  self.job=self.root/path;self.job.mkdir(parents=True)
  self.audit=None;self.tim={};self.children={}
  self.r=dict(path=path,case=case,group=group,round=roundname,run_id=self.ident,generation='NOT_RUN',readback='NOT_RUN',comparison='NOT_RUN',business='NOT_RUN',geometry='NOT_RUN',structure='NOT_RUN',visual='NOT_RUN',outcome='FAIL',note='',error=None,times=self.tim,formal='NOT_RUN',processes=self.children)
  self.chain=dict(run_id=self.ident,production_delivery='NOT_RUN',events=[])
 def event(self,k,**kw):
  self.chain['events'].append(dict(stage=k,ns=time.time_ns(),**kw))
 def child(self,op,cwd,cmd):
  env={k:os.environ[k] for k in ('SystemRoot','WINDIR') if os.name=='nt' and os.environ.get(k)}
  env.update(TEMP=str(cwd),TMP=str(cwd),TMPDIR=str(cwd))
  if op!='compare':env['VD07_PIL']=rt.pillow_location()
  if os.environ.get('VD07_NO_SAMPLE')=='1':env['VD07_NO_SAMPLE']='1'
  argv=[sys.executable,'-I','-B','-S','-X','utf8']+list(map(str,cmd))
  timeout=180
  if op=='reader' and 'VD07_READER_TIMEOUT_MS' in os.environ:
   timeout=max(.001,min(timeout,int(os.environ['VD07_READER_TIMEOUT_MS'])/1000))
  self.audit.launch=argv
  t=time.perf_counter();expired=False
  try:
   with subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as p:
    try:raw=p.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
     expired=True
     p.kill();raw=p.communicate()[0]
  finally:self.audit.launch=None
  wall=elapsed(t)
  msg=self.audit.clean(raw.decode('utf8','replace')).replace(str(cwd),'<worker>')
  self.children[op]=dict(pid=p.pid,peak_RSS_MiB=None,exit=p.returncode,wall_ms=wall,stdout=msg[-1400:],args=[self.audit.clean(x) for x in argv[1:]],environment=list(env),
    interpreter_path_sha256=rt.path_id(sys.executable),rss={'status':'UNKNOWN','reason':'worker did not report'},timed_out=expired,reaped=p.poll() is not None)
  self.tim[op+'_wall_ms']=wall
  self.event(op+'_exit',pid=p.pid,rc=p.returncode)
  if expired:raise RuntimeError(op.upper()+'_TIMEOUT')
  return p.returncode
 def metric(self,op,result):
  row=self.children[op]
  row['self_sample']=row['peak_RSS_MiB']=result.get('peak_RSS_MiB')
  if result.get('rss'):row['rss']=result['rss']
  if result.get('runtime'):
   row['runtime']=result['runtime']
   require(result['runtime']['interpreter_path_sha256']==row['interpreter_path_sha256'],'interpreter changed')
 def stage(self,op):
  args=[CODE/'stage.py',op]+([self.core] if op=='generate' else [])
  code=self.child(op,self.job,args)
  f=self.job/(op+'.json')
  if f.exists():
   x=load(f);self.metric(op,x)
   for k,v in x.items():
    if k.endswith('_ms'):self.tim[k if k not in ('total_ms','import_ms') else op+'_'+k]=v
   require(code==0 and x['status']=='PASS',x.get('error') or str(x.get('rejections',op)))
  else:raise RuntimeError('missing worker record '+self.children[op]['stdout'])
 def isolated(self,f,expected):
  d=self.job;b=d/'read'
  with anonymous(self) as folder:
   w=P(folder);code=w/'engine';code.mkdir();dest=w/'result';dest.mkdir()
   require(sorted(p.name for p in (CODE/'reader').glob('*.py'))==list(READER_MODULES),'reader module allowlist')
   for name in READER_MODULES:shutil.copyfile(CODE/'reader'/name,code/name)
   shutil.copyfile(f,w/'file.vsdx')
   if self.fixture:self.fixture.transfer(self,w)
   inventory=sorted(p.relative_to(w).as_posix() for p in w.rglob('*'))
   require(not list(dest.iterdir()),'nonempty destination')
   if not self.fixture:
    require(inventory==['engine',*['engine/'+n for n in READER_MODULES],'file.vsdx','result'],'unexpected reader contents')
    require(digest(code,READER_MODULES)==digest(CODE/'reader',READER_MODULES),'reader source mismatch')
   got=sha(w/'file.vsdx')
   self.chain.update(anonymous=got,reader_files=inventory,reader_code={p.name:sha(p) for p in code.glob('*.py')})
   self.event('transfer',expected=expected,actual=got)
   require(got==expected,'TRANSFER_MISMATCH')
   status=self.child('reader',w,['engine/read.py','file.vsdx','result'])
   self.chain['copy_after']=sha(w/'file.vsdx')
   require(not b.exists(),'read output occupied')
   shutil.copytree(dest,b)
  diag=load(b/'diagnostics.json') if (b/'diagnostics.json').exists() else {}
  self.chain.update(reader_actual=diag.get('sha256'),source_after_reader=sha(f),original_after_reader=sha(d/'sealed.vsdx'))
  self.tim.update(read_ms=diag.get('timing',{}).get('parse_ms'),reader_import_ms=diag.get('timing',{}).get('import_ms'),render_ms=diag.get('timing',{}).get('render_ms'),bounds_ms=diag.get('timing',{}).get('bounds_ms'))
  self.metric('reader',diag)
  require(status==0,'READER_EXIT_'+str(status))
  require(diag.get('status') in ['PASS','FAIL','UNKNOWN'] and not diag['denied'] and not diag['child_processes'],'reader denied or incomplete')
  require(expected==got==self.chain['copy_after']==self.chain['reader_actual']==self.chain['source_after_reader'],'file identity mismatch')
  names=['facts.json','preview.svg','preview.png','diagnostics.json','access.json']
  seal=digest(b,names);self.chain['read_seal']=seal
  self.event('read_sealed',digest=seal)
  write(d/'read-seal.json',dict(input=expected,files=seal,ns=time.time_ns()))
  self.r.update(readback='PASS',file_check=diag['status'])
  return seal
 def compare(self,gen,rs):
  d=self.job;r=self.r;chain=self.chain
  require(gen==digest(d,gen) and rs==digest(d/'read',rs),'pre-compare mismatch')
  self.stage('compare');c=load(d/'comparison.json')
  r.update(comparison=c['overall'],business=c['business'],geometry=c['geometry'],structure=c['structure'])
  chain['comparison_sha']=sha(d/'comparison.json')
  self.event('comparison_complete')
  require(gen==digest(d,gen) and rs==digest(d/'read',rs),'post-compare mismatch')
  chain['post_comparison']='PASS'
  return c
 def execute(self):
  d=self.job;r=self.r;chain=self.chain
  t=time.perf_counter();active='setup';gen={};rs={}
  self.audit=LOGGER
  self.audit.events.clear();self.audit.bad.clear()
  try:
   version=fingerprint();chain.update(start_ns=time.time_ns(),implementation=version,core_manifest=sha(CODE/'core-hashes.json'))
   req=sha(self.request);shutil.copyfile(self.request,d/'request.json')
   require(req==sha(d/'request.json'),'request copy changed')
   r['request_sha']=req;chain['request']=req
   active='generate';self.stage(active)
   require(not self.audit.bad,'controller rejected access')
   made=sha(d/'draft.part')
   (d/'draft.part').rename(d/'sealed.vsdx')
   gen=digest(d,['request.json','original.json','labels.json','transform.json','geometry.json','prewrite.json','map.json','sealed.vsdx'])
   pre=load(d/'prewrite.json')
   require(pre['sha256']==gen['geometry.json'] and pre['sealed_ns']<=load(d/'generate.json')['writer_start_ns'],'prewrite seal mismatch')
   require(pre['request']==gen['request.json']==req and pre['transform']==gen['transform.json']
           and gen['sealed.vsdx']==made,'seal mismatch')
   if 'groups' in load(d/'request.json')['content']:
    encoded=json.dumps(pre['planning']['final'],ensure_ascii=False,indent=1,allow_nan=False).encode('utf8')
    require(hashlib.sha256(encoded).hexdigest()==pre['plan_sha256'],'terminal plan mismatch')
    chain['plan_sha256']=pre['plan_sha256']
   write(d/'generation-seal.json',dict(files=gen,ns=time.time_ns()))
   chain['generated']=gen;r['generation']='PASS';self.event('generation_sealed',sha256=made)
   active='transfer';f=d/'sealed.vsdx'
   if self.fixture:f=self.fixture.prepare(self,f)
   expected=sha(f);chain.update(transmitted_file=f.name,registered=expected)
   self.event('identity_registered',sha256=expected)
   active='reader';rs=self.isolated(f,expected)
   active='compare'
   c=self.compare(gen,rs)
   active='report';self.stage(active)
   require((d/'review.html').exists() and (d/'focus.png').exists(),'missing review files')
   require(sha(self.request)==req and gen==digest(d,gen) and rs==digest(d/'read',rs) and sha(f)==expected and chain['comparison_sha']==sha(d/'comparison.json'),'post-report mismatch')
   require(not self.audit.bad,'audit violation')
   chain['post_report']='PASS'
   r['visual']='UNKNOWN'
   r['outcome']='UNKNOWN' if c['overall']=='PASS' and r['file_check']=='PASS' else 'FAIL'
  except Exception as exc:
   r['error']=self.audit.clean(str(exc))[-1750:]
   r['failed_stage']='transfer' if 'TRANSFER_MISMATCH' in str(exc) else active
   field={'generate':'generation','reader':'readback','compare':'comparison'}.get(active)
   if field:r[field]='FAIL'
   self.event('failure',phase=r['failed_stage'],error=r['error'])
   write(d/'failure.json',dict(stage=r['failed_stage'],reason=r['error'],trace=self.audit.clean(rt.exception_trace())[-2400:]))
  if gen:chain['original_unchanged']=digest(d,gen)==gen
  if rs:chain['read_unchanged']=digest(d/'read',rs)==rs
  if self.fixture:
   try:self.fixture.assess(self)
   except Exception as exc:
    r.update(outcome='FAIL',error=self.audit.clean('Control verifier: '+str(exc)))
  chain['end_ns']=time.time_ns()
  write(d/'chain.json',chain)
  metrics=self.audit.snapshot();metrics['scope']='controller cumulative RSS; stage window for events'
  if metrics['denied']:r.update(outcome='FAIL',error='controller access rejected')
  write(d/'controller-access.json',metrics)
  self.tim['wall_ms']=elapsed(t)
  samples=[v.get('peak_RSS_MiB') for v in self.children.values()]
  r['peak_RSS_MiB']=max(samples) if samples and None not in samples else None
  r['peak_status']='PASS' if r['peak_RSS_MiB'] is not None else 'UNKNOWN'
  r['metric_scope']='maximum of individual worker self-peaks sampled before exit; controller excluded'
  write(d/'result.json',r)
  print(self.case,self.ident,r['outcome'],r['comparison'],r.get('error','') and r['error'][-330:],r['times']['wall_ms'],flush=True)
  return r
LOGGER=None
def setup(root,core,inputs):
 global LOGGER
 require(LOGGER is None,'one coordinator per process')
 LOGGER=Audit('controller',dict(batch=P(root).resolve(),code=CODE,core=P(core).resolve(),inputs=P(inputs).resolve(),temp=P(tempfile.gettempdir())))
 validate_core(P(core))
