"""I0.7 isolated reader for the private single-page subset. Called only by pipeline."""
import sys,time,os
start=time.perf_counter()
source,output=sys.argv[1:]
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import runtime07 as rt
clean=rt.norm
src=clean(source);dst=clean(output);here=clean(os.path.dirname(__file__))
rt.setup_worker([here],pillow=True)
guard=rt.ReaderGuard(here,src,dst)
events,denied=guard.events,guard.denied
import math,hashlib,json,io,re,posixpath,zipfile,traceback
from xml.etree import ElementTree as ET
from pathlib import Path as P
def put(name,o):
 with open(os.path.join(dst,name),'x',encoding='utf8',newline='\n') as writer:json.dump(o,writer,ensure_ascii=False,indent=1,allow_nan=False)
def ms():return round(1000*(time.perf_counter()-start),3)
def need(c,s):
 if not c:raise ValueError(s)
def cells(elem):
 if elem is None:return {}
 return {c.get('N'):c.get('V') for c in elem.findall('Cell')}
def number(x):
 a=float(x);need(math.isfinite(a) and abs(a)<10000,'unbounded numeric cell');return a
def unique(items,what):
 need(len(set(items))==len(items) and None not in items,'duplicate or absent '+what)
def package(blob):
 z=zipfile.ZipFile(io.BytesIO(blob))
 names=z.namelist();unique([s.casefold() for s in names],'part')
 need(len(names)<=16 and sum(q.file_size for q in z.infolist())<8_000_000,'package budget')
 parts={};relations=[]
 for n in names:
  need(n.endswith(('.xml','.rels')) and not n.startswith('/') and posixpath.normpath(n)==n and not re.search(r'[:\\%#?]|\.\.',n),'unsafe or foreign part')
  data=z.read(n);data.decode('utf-8')
  need(b'<!' not in data and b'\x00' not in data,'unexpected declarations')
  root=ET.fromstring(data)
  for x in root.iter():
   x.tag=x.tag.split('}')[-1]
   unique([c.get('N') for c in x.findall('Cell')],'cell')
  parts[n]=root
 ct=parts['[Content_Types].xml'];types={v.get('PartName','')[1:]:v.get('ContentType') for v in ct.findall('Override')}
 unique([v.get('PartName') for v in ct.findall('Override')],'part override')
 need(all(n in parts for n in types),'orphan content type')
 defaults={v.get('Extension'):v.get('ContentType') for v in ct.findall('Default')}
 need(defaults.get('rels')=='application/vnd.openxmlformats-package.relationships+xml' and defaults.get('xml')=='application/xml','default types')
 def refs(owner):
  base=posixpath.dirname(owner)
  rel=posixpath.join(base,'_rels',posixpath.basename(owner)+'.rels')
  records=parts[rel].findall('Relationship');unique([r.get('Id') for r in records],'relationship')
  result={}
  for r in records:
   target=r.get('Target');uri=r.get('Type');kind=uri.split('/')[-1]
   need(r.get('TargetMode','Internal')=='Internal' and uri=='http://schemas.microsoft.com/visio/2010/relationships/'+kind,'external or foreign relation')
   need(not re.search(r'[:\\%?#]|\.\.',target) and not target.startswith('/'),'unsafe target')
   leaf=posixpath.normpath(posixpath.join(base,target));need(leaf in parts,'missing part '+leaf)
   mime={'document':'drawing.main','page':'page','pages':'pages','windows':'windows'}[kind]
   need(types.get(leaf)=='application/vnd.ms-visio.'+mime+'+xml','content type '+leaf)
   relations.append(dict(part=rel,id=r.get('Id'),target=leaf,kind=kind))
   need(kind not in result,'multiple relations');result[kind]=(r.get('Id'),leaf)
  return result
 top=refs('');need(set(top)=={'document'},'document relation')
 doc=top['document'][1];dr=refs(doc);need(set(dr)=={'pages','windows'},'document resources')
 pages=dr['pages'][1];pageindex=parts[pages].findall('Page');need(len(pageindex)==1,'single page required')
 page=pageindex[0];pr=refs(pages)
 need(set(pr)=={'page'} and page.find('Rel').get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')==pr['page'][0],'page reference')
 need(set(names)=={'[Content_Types].xml'}|{r[k] for r in relations for k in ['part','target']},'unbound parts')
 pagefile=pr['page'][1];sheet=cells(page.find('PageSheet'))
 budget=rt.page_budget(sheet)
 result['page_budget']=budget
 width=budget['width_in'];height=budget['height_in']
 pageinfo=dict(width=width,height=height,unit='in',origin='bottom-left',part=pagefile,index=pages,sheet=sheet)
 normal=parts[doc].findall('./StyleSheets/StyleSheet')
 unique([s.get('ID') for s in normal],'style')
 styles={s.get('ID'):cells(s) for s in normal}
 return dict(page=pageinfo,relations=relations,types=types,styles=styles,faces=[x.get('NameU') for x in parts[doc].findall('./FaceNames/FaceName')]),parts[pagefile]
issues=[];tol=.001
def issue(code,shape,**data):issues.append(dict(code=code,shape=shape,**data))
def one(elem,z,styles,part):
 i=int(elem.get('ID'));name=elem.get('NameU','')
 need(elem.get('Type')=='Shape' and not elem.get('Master') and elem.find('Shapes') is None,'group/master unsupported')
 raw=cells(elem);values={}
 for key,prefix in [('LineStyle','Line'),('FillStyle','Fill'),('TextStyle','Text')]:
  for k,v in styles[elem.get(key)].items():
   if k.startswith(prefix):values[k]=v
 values.update(raw)
 def get(k,default=0):return number(values.get(k,default))
 px,py=get('PinX'),get('PinY');lx,ly=get('LocPinX'),get('LocPinY');ang=get('Angle')
 def point(x,y):
  u=(x-lx)*(-1 if get('FlipX') else 1);v=(y-ly)*(-1 if get('FlipY') else 1)
  return [px+u*math.cos(ang)-v*math.sin(ang),py+u*math.sin(ang)+v*math.cos(ang)]
 def records(row):
  vs=cells(row)
  x,y=number(vs['X']),number(vs['Y'])
  return dict(row=int(row.get('IX')),local=[x,y],p=point(x,y),data=vs,formula={c.get('N'):c.get('F') for c in row.findall('Cell') if c.get('F')})
 edge='BeginX' in raw
 role='edge' if edge else {'node':'node','label':'label','role':'lane','diagram':'title','group':'group'}.get(name.partition('_')[0],'unknown')
 if role=='unknown':issue('UNKNOWN_ROLE',i)
 paths=[];sections=[];ports=[]
 for sec in elem.findall('Section'):
  key=sec.get('N')
  if key=='Geometry':
   flag=cells(sec);sections.append(flag)
   if flag.get('NoShow')=='1':continue
   path=None
   for row in sec.findall('Row'):
    t=row.get('T');need(t in ('MoveTo','LineTo','ArcTo'),'unhandled geometry '+str(t))
    if t=='MoveTo':path=[];paths.append(path)
    need(path is not None,'missing MoveTo')
    path.append(dict(op=t,bow=number(cells(row).get('A',0)),section=sec.get('IX'),**records(row)))
  elif key=='Connection':ports=[records(r) for r in sec.findall('Row')]
  elif key not in ('Character','Paragraph','User'):issue('UNKNOWN_SECTION',i,section=key)
 if not paths:issue('NO_VISIBLE_GEOMETRY',i)
 text=elem.find('Text');literal=''.join(text.itertext()) if text is not None else ''
 message=literal.removesuffix('\n')
 box=None
 if text is not None:
  need(not ang and not get('TxtAngle'),'rotated text unsupported')
  tw,th=get('TxtWidth'),get('TxtHeight')
  box=point(get('TxtPinX')-get('TxtLocPinX')+tw/2,get('TxtPinY')-get('TxtLocPinY')+th/2)+[tw,th]
 character=cells(elem.find("./Section[@N='Character']/Row"));paragraph=cells(elem.find("./Section[@N='Paragraph']/Row"))
 formulas={c.get('N'):c.get('F') for c in elem.findall('Cell') if c.get('F')}
 user={r.get('N'):cells(r) for r in elem.findall("./Section[@N='User']/Row")}
 rel=formulas.get('Relationships','');refs=[int(x) for x in re.findall(r'Sheet\.(\d+)!SheetRef\(\)',rel)]
 cat=re.search(r'DEPENDSON\((\d+)',rel)
 return dict(id=i,name=name,role=role,z=z,source=part+'#Shape['+str(i)+']',pin=[px,py],origin=[lx,ly],width=get('Width'),height=get('Height'),angle=ang,paths=paths,flags=sections,ports=ports,text=message,literal=literal,box=box,vertical=bool(get('TextDirection')),char=character,para=paragraph,cells=raw,values=values,formula=formulas,user=user,relation=dict(category=int(cat[1]) if cat else None,ids=refs),arrow=[int(get('BeginArrow')),int(get('EndArrow'))])
def analyze(doc,page):
 ss=page.findall('./Shapes/Shape')
 need(0<len(ss)<300,'shape budget')
 shapes=[one(v,k,doc['styles'],doc['page']['part']) for k,v in enumerate(ss)]
 doc['shapes']=shapes
 ids={}
 for s in shapes:ids.setdefault(s['id'],[]).append(s)
 for i,items in ids.items():
  if len(items)!=1:issue('AMBIGUOUS_ID',i,count=len(items))
 by={i:v[0] for i,v in ids.items() if len(v)==1}
 links=[dict(c.attrib) for c in page.findall('./Connects/Connect')];doc['connects']=links
 for c in links:
  for k in ('FromSheet','ToSheet'):
   if int(c[k]) not in by:issue('DANGLING_CONNECT',int(c['FromSheet']),field=k,relationship=c)
 mem=set();owners=set();spans=[];arcs=[]
 for s in shapes:
  i=s['id'];rel=s['relation']
  if rel['category']==1:mem.update((i,k) for k in rel['ids'])
  if rel['category']==4:owners.update((k,i) for k in rel['ids'])
  if rel['category'] not in (1,4,None):issue('UNKNOWN_MEMBERSHIP',i)
  if s['role']!='edge':continue
  s['glue']={}
  for end in ('Begin','End'):
   c=[a for a in links if a['FromSheet']==str(i) and a['FromCell']==end+'X']
   p=[number(s['cells'][end+ax]) for ax in 'XY']
   formulas=[s['formula'].get(end+ax,'') for ax in 'XY']
   target=re.search(r'Sheet\.(\d+)!Connections.X(\d+)',formulas[0])
   v=dict(records=c,cached=p,formulas=formulas,formulaRef=[int(t) for t in target.groups()] if target else None)
   s['glue'][end]=v
   if not c:issue('MISSING_CONNECT',i,end=end,formula=v['formulaRef']);continue
   if len(c)>1:issue('DUPLICATE_CONNECT',i,end=end);continue
   obj=int(c[0]['ToSheet']);idx=int(c[0]['ToCell'].split('X')[-1])
   if v['formulaRef']!=[obj,idx] or any(any(f'Sheet.{obj}!Connections.{ch}{idx}' not in f for ch in 'XY') for f in formulas):
    issue('END_FORMULA',i,end=end)
   if obj not in by:issue('MISSING_OBJECT',obj,edge=i,end=end);continue
   ports=[t for t in by[obj]['ports'] if t['row']==idx-1]
   if len(ports)!=1:issue('MISSING_PORT',i,end=end);continue
   v['port']=ports[0]['p'];v['distance']=math.dist(p,v['port'])
   if v['distance']>tol:issue('PORT_CACHE_CONFLICT',i,end=end,target=obj,distance=v['distance'])
  s['strokes']=[]
  for m,path in enumerate(s['paths']):
   for a,b in zip(path,path[1:]):
    q=dict(id=i,path=m,row=b['row'],op=b['op'],a=a['p'],b=b['p'],bow=b['bow']);s['strokes'].append(q)
    if b['op']=='ArcTo':arcs.append(q)
    else:spans.append(q)
 for a,b in sorted(mem^owners):issue('ONE_SIDED_MEMBER',b,lane=a,missing='member' if (a,b) in mem else 'lane')
 for a,b in mem|owners:
  if a not in by or b not in by:issue('MEMBER_TARGET',b,lane=a)
 doc['membership']={'container':sorted(mem),'member':sorted(owners),'confirmed':sorted(mem&owners)}
 def axis(q):
  for i in (0,1):
   if abs(q['a'][i]-q['b'][i])<1e-7:return i
 def rng(q,i):return sorted((q['a'][i],q['b'][i]))
 events=[]
 for ii,x in enumerate(spans+arcs):
  for y in (spans+arcs)[:ii]:
   if x['id']==y['id']:continue
   k=axis(x);l=axis(y)
   if k is None or l is None:continue
   both=[x['id'],y['id']]
   if k==l:
    if abs(x['a'][k]-y['a'][l])>1e-7:continue
    a,b=rng(x,1-k);c,d=rng(y,1-k);overlap=min(b,d)-max(a,c)
    if overlap>=-1e-7:events.append(dict(ids=both,kind='overlap' if overlap>1e-7 else 'contact',length=max(0,overlap)))
    continue
   p=[0,0];p[k]=x['a'][k];p[l]=y['a'][l]
   a,b=rng(x,l);c,d=rng(y,k)
   gap=min(p[l]-a,b-p[l],p[k]-c,d-p[k])
   if gap>=-1e-7:
    # For a crossing keep both physical stroke rows, ordered by axis. An
    # edge pair can recur with a different horizontal stroke at each point.
    h,v=(x,y) if k==1 else (y,x)
    events.append(dict(ids=both,kind='cross' if gap>1e-7 else 'contact',point=p,
                       horizontal=[h['id'],h['row']],vertical=[v['id'],v['row']],
                       arcs=[q['id'] for q in (x,y) if q['op']=='ArcTo'],
                       logical=any({int(c['FromSheet']),int(c['ToSheet'])}==set(both) for c in links)))
 doc['intersections']=events
 doc['scope']='I0.4 instance subset / V cache; no formula execution; cross uses arc chord; explicit Connect and bilateral membership only'
status='ERROR';timing={};result={}
try:
 import paint,cache,ink
 timing['import_ms']=ms()
 data=P(src).read_bytes()
 result['sha256']=hashlib.sha256(data).hexdigest()
 doc,pg=package(data);analyze(doc,pg)
 import fontset
 need(len(doc['faces'])==1,'ambiguous declaration')
 declared=doc['faces'][0]
 text_shapes=[s for s in doc['shapes'] if s['text']]
 for s in text_shapes:
  if any(s['char'].get(k)!=declared for k in ['Font','AsianFont']):issue('FONT_DECLARATION',s['id'])
 face=fontset.select([s['text'] for s in text_shapes],declared=declared)
 result['font']=face
 result['font_confidence']='substitute' if face['substituted'] else 'local matching family'
 if face['substituted']:issue('FONT_SUBSTITUTED','document',requested=declared,resolved=face['family'])
 result['formulas']=cache.audit(doc,issue)
 timing['parse_ms']=round(ms()-timing['import_ms'],3)
 put('facts.json',doc)
 t=ms();result['render']=paint.draw(doc,dst)
 timing['render_ms']=round(ms()-t,3)
 t=ms()
 result['render']['measured_substitute']=bool(face['substituted'])
 result['bounds']=ink.from_file(doc,result['render'])
 for event in result['bounds']['issues']:
  code=event['code']
  issue(code,event.get('label',event.get('side')),measurement=event)
 timing['bounds_ms']=round(ms()-t,3)
 status='FAIL' if issues else 'UNKNOWN' if result['formulas']['unsupported'] else 'PASS'
except Exception as ex:
 result['failure']=dict(kind=type(ex).__name__,reason=guard.scrub(str(ex)).replace(here,'<reader>').replace(src,'<input>').replace(dst,'<output>'),frames=[[os.path.basename(fr.f_code.co_filename),line] for fr,line in traceback.walk_tb(ex.__traceback__)])
finally:
 result.update(status=status,issues=issues,timing=timing,total_ms=ms(),denied=denied,child_processes=0)
 rss=rt.sample()
 result.update(pid=os.getpid(),parent=os.getppid(),runtime=rt.info(),rss=rss,peak_RSS_MiB=rss.get('MiB'),modules={n:guard.show(m.__file__) for n,m in sys.modules.items() if getattr(m,'__file__',None)})
 put('diagnostics.json',result)
 put('access.json',events)
 print(status,ms(),[r['code'] for r in issues],len(denied),result.get('failure',''))
sys.exit(2 if status=='ERROR' or denied else 0)
