"""Internal isolated workers. Inputs chosen by coordinator. No diagrams supplied to layout."""
import sys,time,os
start=time.perf_counter()
from pathlib import Path as P
code=P(__file__).resolve().parent
sys.path[:0]=[str(code),str(code/'reader')]
import runtime07 as rt
rt.setup_worker([code,code/'reader'],pillow=sys.argv[1] in ('generate','report'))
from monitor import Audit,sha,write,load
job=P.cwd();op=sys.argv[1];paths={'job':job,'code':code}
if op=='generate':paths['core']=P(sys.argv[2]).resolve()
log=Audit(op,paths)
def ms(t):return round(1000*(time.perf_counter()-t),3)
def generate():
 scripts=paths['core']/'visio-diagrams/scripts'
 sys.path[:0]=[str(code/'generator'),str(scripts)]
 import portable,fontset
 q=load('request.json')
 record['phase']='font'
 t=time.perf_counter()
 record['font']=portable.choose(q)
 record['font_ms']=ms(t)
 import layout,own
 record['backend']='Pillow/FreeType'
 record['derived']=layout.applied
 record['measurements']=portable.calls
 if set(layout.applied)!=set(layout._CHANGES)|set(layout._DERIVED):raise RuntimeError('missing protected module')
 import visio_core.vsdx_writer as old
 if old.STENCIL is not None:raise RuntimeError('probe guard missing')
 record['guard']={n:dict(file=log.show(sys.modules[n].__file__),sha256=sha(sys.modules[n].__file__),required=h,pattern=a.decode(),replacement=b.decode(),loader=type(sys.modules[n].__loader__).__name__) for n,(h,a,b) in layout._CHANGES.items()}
 if any(x['loader']!='_NoProbe' or x['sha256']!=x['required'] for x in record['guard'].values()):raise ValueError('probe version')
 record['import_ms']=ms(start)
 record.update(input_sha=sha('request.json'),delivery=q.get('delivery'),phase='layout')
 t=time.perf_counter()
 try:g,planning=layout.layout(q,job/'scratch')
 finally:record['layout_ms']=ms(t)
 import json,hashlib
 if g['fontFamily']!=fontset.family() or not portable.calls['measure']:raise RuntimeError('unexpected backend')
 g['fontIdentity']={k:fontset.info()[k] for k in ('family','regular','bold','distinct_bold')}
 record['vertical_pitch']=portable.check_vertical(g)
 write('original.json',g)
 record['phase']='finalize';t=time.perf_counter()
 import finish
 g,transform=finish.finalize(q,g)
 write('labels.json',transform['moves'])
 write('transform.json',transform)
 write('geometry.json',g)
 def digest(value):
  encoded=json.dumps(value,ensure_ascii=False,indent=1,allow_nan=False).encode('utf8')
  return hashlib.sha256(encoded).hexdigest()
 pre=dict(sha256=digest(g),request=record['input_sha'],transform=digest(transform))
 if planning is not None:
  if not portable.calls['glyph_check'] or not planning.get('checks'):
   raise RuntimeError('missing terminal planning evidence')
  pre.update(planning=planning,plan_sha256=digest(planning['final']))
 pre['sealed_ns']=time.time_ns()
 write('prewrite.json',pre)
 record['finish_ms']=ms(t)
 record.update(engine=g['engine'],layout_saved_ns=time.time_ns(),phase='write')
 t=time.perf_counter()
 record['writer_start_ns']=time.time_ns()
 try:m=own.build(q,g,job/'draft.part',external=None,routable=q['diagram_type']!='tree')
 finally:record['write_ms']=ms(t)
 record['closed_ns']=time.time_ns()
 if digest(g)!=pre['sha256'] or m['request']!=q:raise RuntimeError('writer changed its input')
 write('map.json',m)
def compare_files():
 import compare
 record['import_ms']=ms(start);t=time.perf_counter()
 result=compare.run(*[load(n+'.json') for n in ['request','geometry','map','read/facts','read/diagnostics','original','transform','labels']])
 write('comparison.json',result)
 record['compare_ms']=ms(t)
def report_files():
 import report
 record['import_ms']=ms(start);t=time.perf_counter()
 report.make(job);record['report_ms']=ms(t)
 import fontset
 record['font']=fontset.info()
record=dict(stage=op,phase='import',status='FAIL',start_ns=time.time_ns())
try:
 {'generate':generate,'compare':compare_files,'report':report_files}[op]()
 record.update(status='PASS',phase='finished')
except Exception:
 record['error']=log.clean(rt.exception_trace())[-3500:]
finally:
 metrics=log.snapshot()
 if log.bad:record.update(status='FAIL',rejections=log.bad)
 record.update(total_ms=ms(start),peak_RSS_MiB=metrics['peak_RSS_MiB'],rss=metrics['rss'],runtime=metrics['runtime'],pid=os.getpid(),end_ns=time.time_ns())
 write(op+'-access.json',metrics);write(op+'.json',record)
 print(record['status'],record.get('error','')[-300:])
sys.exit(0 if record['status']=='PASS' else 1)
