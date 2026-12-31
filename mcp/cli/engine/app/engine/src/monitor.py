"""I0.7 stage access monitoring. No COM, native converters, network or broad project roots."""
import sys,os,time,json,hashlib,re
from pathlib import Path as P
sys.path.insert(0,str(P(__file__).resolve().parent/'reader'))
import runtime07 as rt
from runtime07 import norm

def sha(p):return hashlib.sha256(P(p).read_bytes()).hexdigest()
def write(p,x):
 with open(p,'x',encoding='utf8',newline='\n') as stream:json.dump(x,stream,ensure_ascii=False,indent=1,allow_nan=False)
def load(p):return json.loads(P(p).read_bytes())
def raw_modules(transform):
 return {k:transform(m.__file__) for k,m in sorted(sys.modules.items()) if getattr(m,'__file__',None)}

class Audit:
 def __init__(self,kind,roots):
  self.kind=kind;self.t=time.perf_counter();self.events=[];self.bad=[];self.launch=None
  paths=rt.sources()
  if kind=='controller':
   paths[norm(rt.pillow_location())]='PIL'
   paths[norm(P(__file__).resolve().parent.parent/'tests')]='tests'
  paths.update({norm(p):k for k,p in roots.items()})
  self.paths=sorted(paths.items(),key=lambda t:-len(t[0]))
  self.active_temp=None
  sys.addaudithook(self.track)
 def show(self,p):
  return rt.classify(self.paths,p)[1]
 def clean(self,s):
  profiles=[(norm(os.environ[v]),'home') for v in ('USERPROFILE','HOME') if os.environ.get(v)]
  for a,k in self.paths+profiles:
   s=re.sub(re.escape(a),'['+k+']',s,flags=re.I)
   s=re.sub(re.escape(a.replace('\\','/')),'['+k+']',s,flags=re.I)
  return s
 def track(self,key,args):
  ok=True;v='';mode=''
  if key in ('open','os.listdir','os.scandir','os.mkdir','os.remove','os.rename','glob.glob','pathlib.Path.glob','ctypes.dlopen','tempfile.mkdtemp'):
   if not args or isinstance(args[0],int) or args[0] is None:return
   x=os.fsdecode(args[0]) if isinstance(args[0],bytes) else str(args[0])
   role,v=rt.classify(self.paths,x);mode=str(args[1]) if key=='open' else ''
   if x==os.devnull:v='system/null';role='system'
   if key=='ctypes.dlopen':
    v='dll/'+os.path.basename(x).lower()
    ok=rt.approved_dll(x)
   elif role=='fonts':
    ok=rt.font_access(key,x) and not any(c in mode for c in 'wax+')
   elif role=='temp':
    if key=='tempfile.mkdtemp' and self.kind=='controller' and os.path.basename(x).startswith('rd-'):
     self.active_temp=norm(x)
    ok=self.active_temp is not None and rt.nested(norm(x),self.active_temp)
   elif role=='other':
    ok=False
   if key=='pathlib.Path.glob':v+='/'+str(args[1]).lower()
   path=norm(x).replace('\\','/').lower()
   if any(n in path for n in ('microsoft office','visio content','office16','win32com','comtypes')) or v.lower().endswith(('.vssx','.vsdm','.vssm','.vss','.vstx','.vstm','/document.xml','/windows.xml','/pages.xml')):ok=False
   if key=='open':
    writing=any(c in mode for c in 'wax+') or bool(args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC))
    if writing and role not in ('system','batch','job','temp'):ok=False
    if role=='core' and not v.endswith(('.py','.pyc')):ok=False
    if role in ('tests','code') and not v.endswith(('.py','.pyc','.json')):ok=False
    if self.kind=='generate':
     if v.lower().endswith(('.vsdx','.svg','.png')) or 'oracle/' in v:ok=False
     if role=='job' and not (v.startswith('job/scratch/') or v=='job/request.json' or writing):ok=False
  elif key.startswith(('os.exec','os.spawn','os.startfile','socket.','winreg.','subprocess.','os.system','os.fork')):
   ok=bool(self.kind=='controller' and key=='subprocess.Popen' and self.launch is not None and (args[1]==self.launch or args[1]==__import__('subprocess').list2cmdline(self.launch)))
   v='interpreter/'+os.path.basename(sys.executable) if ok else 'external';self.launch=None
  else:return
  row=[round((time.perf_counter()-self.t)*1000,3),key,v,mode,ok]
  self.events.append(row)
  if not ok:
   self.bad.append(row);raise PermissionError('restricted '+key+' '+v)
 def snapshot(self):
  rss=rt.sample()
  return dict(role=self.kind,pid=os.getpid(),parent=os.getppid(),runtime=rt.info(),rss=rss,peak_RSS_MiB=rss['MiB'],events=self.events,denied=self.bad,modules=raw_modules(self.show),seconds=time.perf_counter()-self.t)
