"""I0.4, authored Python primitives, no document templates and no master extracts."""
import fontset
import runtime07 as rt
import math,zipfile,hashlib,io,copy
from xml.etree import ElementTree as E
from pathlib import Path
V="http://schemas.microsoft.com/office/visio/2012/main"
R="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P="http://schemas.openxmlformats.org/package/2006/relationships"
C="http://schemas.openxmlformats.org/package/2006/content-types"
VR="http://schemas.microsoft.com/visio/2010/relationships/"
def n(v):
 return ('%.13g'%v) if isinstance(v,float) else str(v)
def el(p,t,**k):
 return E.SubElement(p,t,{a:n(b) for a,b in k.items()})
def xml(x):return E.tostring(x,encoding='utf-8',xml_declaration=True)
def root(t):return E.Element(t,{'xmlns':V,'xmlns:r':R,'xml:space':'preserve'})
def cell(p,name,value,formula=None,unit=None):
 c=el(p,'Cell',N=name,V=value)
 if formula is not None:c.set('F',formula)
 if unit:c.set('U',unit)
 return c
def cells(p,**d):
 for k,v in d.items():cell(p,k,v)
def section(p,name,**kw):return el(p,'Section',N=name,**kw)
def user(p,key,v):
 u=p.find("Section[@N='User']")
 if u is None:u=section(p,'User')
 row=el(u,'Row',N=key)
 cell(row,'Value',v,'"'+v+'"','STR')
def rels(items):
 x=E.Element('Relationships',xmlns=P)
 for j,(kind,target) in enumerate(items,1):
  el(x,'Relationship',Id='rId'+str(j),Type=VR+kind,Target=target)
 return x
def package(path,parts,types):
 x=E.Element('Types',xmlns=C)
 for ext,mime in [('rels','application/vnd.openxmlformats-package.relationships+xml'),('xml','application/xml')]:el(x,'Default',Extension=ext,ContentType=mime)
 for key,v in types.items():el(x,'Override',PartName='/'+key,ContentType='application/vnd.ms-visio.'+v+'+xml')
 with zipfile.ZipFile(path,'x',zipfile.ZIP_DEFLATED) as z:
  for name,r in {**parts,'[Content_Types].xml':x}.items():
   info=zipfile.ZipInfo(name,(2026,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED
   z.writestr(info,xml(r))
def document():
 doc=root('VisioDocument')
 el(doc,'DocumentSettings',TopPage=0,DefaultLineStyle=0,DefaultFillStyle=0,DefaultTextStyle=0,DefaultGuideStyle=0)
 el(el(doc,'FaceNames'),'FaceName',NameU=fontset.family(),UnicodeRanges='-1 -1 -1 -1',CharSets='0 0')
 st=el(el(doc,'StyleSheets'),'StyleSheet',ID=0,NameU='Normal',Name='Normal')
 cells(st,EnableLineProps=1,EnableFillProps=1,EnableTextProps=1,LinePattern=1,LineWeight=.01,LineColor='#174369',FillForegnd='#FFFFFF',FillPattern=1)
 return doc
def page_sheet(g):
 # Check exactly the strings that will be written to the finished PageSheet.
 sheet=dict(PageWidth=n(g.get('width')),PageHeight=n(g.get('height')),PageScale='1',DrawingScale='1')
 rt.page_budget(sheet)
 return sheet

def pack_drawing(path,page,page_cells):
 pages=root('Pages');item=el(pages,'Page',ID=0,NameU='Diagram',Name='Diagram')
 sheet=el(item,'PageSheet',LineStyle=0,FillStyle=0,TextStyle=0)
 cells(sheet,**page_cells,DrawingSizeType=0,DrawingScaleType=0,LineJumpCode=1,LineJumpStyle=1)
 el(item,'Rel',**{'r:id':'rId1'})
 package(path,{'_rels/.rels':rels([('document','visio/document.xml')]),'visio/document.xml':document(),
 'visio/windows.xml':root('Windows'),'visio/_rels/document.xml.rels':rels([('pages','pages/pages.xml'),('windows','windows.xml')]),'visio/pages/pages.xml':pages,
 'visio/pages/_rels/pages.xml.rels':rels([('page','page1.xml')]),'visio/pages/page1.xml':page},
 {'visio/windows.xml':'windows','visio/document.xml':'drawing.main','visio/pages/pages.xml':'pages','visio/pages/page1.xml':'page'})
def shape(p,i,name):
 return el(p,'Shape',ID=i,NameU=name,Name=name,IsCustomNameU=1,IsCustomName=1,Type='Shape',LineStyle=0,FillStyle=0,TextStyle=0)
def frame(s,x,y,w,h,tw=None,th=None,tx=None,ty=None):
 cells(s,PinX=x,PinY=y,Width=w,Height=h,Angle=0,FlipX=0,FlipY=0)
 for k,val,ratio in [('LocPinX',w/2,'Width*0.5'),('LocPinY',h/2,'Height*0.5'),('TxtWidth',tw or w,'Width*'+n((tw or w)/w)),('TxtHeight',th or h,'Height*'+n((th or h)/h)),('TxtPinX',tx if tx is not None else w/2,'Width*'+n(tx/w if tx is not None else .5)),('TxtPinY',ty if ty is not None else h/2,'Height*'+n(ty/h if ty is not None else .5)),('TxtLocPinX',(tw or w)/2,'TxtWidth*0.5'),('TxtLocPinY',(th or h)/2,'TxtHeight*0.5')]:cell(s,k,val,ratio)
def lettering(s,text,pt,vert=False,bold=False,col='#16344B'):
 cells(s,LeftMargin=.009,RightMargin=.009,TopMargin=.006,BottomMargin=.006,VerticalAlign=1,TextDirection=int(vert))
 row=el(section(s,'Character'),'Row',IX=0)
 cells(row,Font=fontset.family(),AsianFont=fontset.family(),Color=col,Style=int(bold))
 cell(row,'Size',pt/72,unit='PT')
 row=el(section(s,'Paragraph'),'Row',IX=0);cells(row,HorzAlign=1,SpLine=-1)
 t=el(s,'Text');el(t,'cp',IX=0);el(t,'pp',IX=0).tail=text+'\n'
def geom(s,pts,fill=True):
 g=section(s,'Geometry',IX=0);cells(g,NoFill=int(not fill),NoLine=0,NoShow=0)
 for i,(x,y) in enumerate(pts,1):
  rr=el(g,'Row',T='MoveTo' if i==1 else 'LineTo',IX=i)
  cell(rr,'X',x,'Width*'+n(x));cell(rr,'Y',y,'Height*'+n(y))
def primitive(kind):
 s=E.Element('Shape',ID='1',Type='Shape',NameU=kind)
 if kind=='Dynamic connector':
  cells(s,LinePattern=1,LineWeight=.012,LineColor='#315779',BeginArrow=0,EndArrow=4,ConFixedCode=2,ConLineJumpCode=0,ObjType=4)
  return s
 hidden=kind=='Caption';lane=kind=='Lane'
 cells(s,LinePattern=int(not hidden),LineWeight=.012,LineColor='#8BA9BD' if lane or kind=='Group' else '#24628A',FillPattern=1,FillForegnd={'Decision':'#FFF2DA','Terminator':'#D6F1E7','Caption':'#FFFFFF','Lane':'#F5F9FC','Group':'#F7FAFC'}.get(kind,'#E7F2FD'))
 if kind=='Terminator':cell(s,'Rounding',.5,'MIN(Width,Height)*0.5')
 elif kind=='Process':cell(s,'Rounding',.04)
 if lane:
  user(s,'msvStructureType','Container')
  user(s,'msvShapeCategories','I04Lane')
 pts=([(0,.5),(.5,1),(1,.5),(.5,0),(0,.5)] if kind=='Decision' else [(0,0),(1,0),(1,1),(0,1),(0,0)])
 geom(s,pts)
 return s
def library(file,kinds):
 masters=root('Masters');parts={'visio/document.xml':document(),'_rels/.rels':rels([('document','visio/document.xml')]),'visio/_rels/document.xml.rels':rels([('masters','masters/masters.xml')]),'visio/masters/masters.xml':masters}
 types={'visio/document.xml':'stencil.main','visio/masters/masters.xml':'masters'};rr=[]
 for i,kind in enumerate(kinds,1):
  m=el(masters,'Master',ID=i,NameU=kind,Name=kind,IsCustomNameU=1)
  el(m,'Rel',**{'r:id':f'rId{i}'})
  contents=root('MasterContents');s=primitive(kind);frame(s,.5,.5,1.,1.)
  if kind=='Dynamic connector':
   cells(s,BeginX=0,BeginY=.5,EndX=1,EndY=.5);geom(s,[(0,.5),(1,.5)],False)
  el(contents,'Shapes').append(s)
  fn=f'master{i}.xml';parts['visio/masters/'+fn]=contents;types['visio/masters/'+fn]='master';rr.append(('master',fn))
 parts['visio/masters/_rels/masters.xml.rels']=rels(rr)
 package(file,parts,types)
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def library_read(p,digest):
 data=Path(p).read_bytes()
 if hashlib.sha256(data).hexdigest()!=digest:raise ValueError('resource hash mismatch')
 out={}
 with zipfile.ZipFile(io.BytesIO(data)) as z:
  if len(z.namelist())!=len(set(z.namelist())) or z.testzip():raise ValueError('bad package')
  refs={a.get('Id'):a.get('Target') for a in E.fromstring(z.read('visio/masters/_rels/masters.xml.rels')) if not a.get('TargetMode') and a.get('Type')==VR+'master'}
  for m in E.fromstring(z.read('visio/masters/masters.xml')):
   fn=refs[m.find('{*}Rel').get('{'+R+'}id')]
   if '/' in fn or '..' in fn:raise ValueError(fn)
   s=E.fromstring(z.read('visio/masters/'+fn)).find('{*}Shapes/{*}Shape')
   for a in s.iter():a.tag=a.tag.split('}')[-1]
   out[m.get('NameU')]=s
 return out
def apply(s,proto,w,h):
 skip={'PinX','PinY','Width','Height','LocPinX','LocPinY','Angle','FlipX','FlipY','BeginX','EndX','BeginY','EndY'}
 for a in copy.deepcopy(proto):
  if a.tag=='Cell' and (a.get('N') in skip or a.get('N').startswith('Txt')):continue
  if a.get('N')=='Geometry':
   if proto.get('NameU')=='Dynamic connector':continue
   for c in a.findall('Row/Cell'):
    if c.get('N') in ('X','Y'):c.set('V',n(float(c.get('V'))*(w if c.get('N')=='X' else h)))
  if a.get('N')=='Rounding' and proto.get('NameU')=='Terminator':a.set('V',n(min(w,h)/2))
  s.append(a)
def relate(s,category,ids):
 if ids:cell(s,'Relationships',0,'SUM(DEPENDSON('+str(category)+','+','.join(f'Sheet.{i}!SheetRef()' for i in ids)+'))')
def connect(s,cs,i,starts,ends,pts,rows):
 (ax,ay),(bx,by)=pts[0],pts[-1]
 angle=math.atan2(by-ay,bx-ax);w=math.dist(pts[0],pts[-1])
 cell(s,'PinX',(ax+bx)/2,'(BeginX+EndX)/2');cell(s,'PinY',(ay+by)/2,'(BeginY+EndY)/2')
 cell(s,'Width',w,'SQRT((EndX-BeginX)^2+(EndY-BeginY)^2)')
 cell(s,'Height',0);cell(s,'LocPinX',w/2,'Width*0.5');cell(s,'LocPinY',0)
 cell(s,'Angle',angle,'ATAN2(EndY-BeginY,EndX-BeginX)')
 for end,(dst,j),point,part,trig in [('Begin',starts,pts[0],9,'Beg'),('End',ends,pts[-1],12,'End')]:
  f=f'PAR(PNT(Sheet.{dst}!Connections.X{j},Sheet.{dst}!Connections.Y{j}))'
  for k,v in zip('XY',point):cell(s,end+k,v,f)
  cell(s,trig+'Trigger',2,f'_XFTRIGGER(Sheet.{dst}!EventXFMod)')
  el(cs,'Connect',FromSheet=i,FromCell=end+'X',FromPart=part,ToSheet=dst,ToCell=f'Connections.X{j}',ToPart=99+j)
 g=section(s,'Geometry',IX=0);cells(g,NoFill=1,NoLine=0,NoShow=0)
 for j,(typ,(x,y),bow,frm) in enumerate(rows,1):
  dx,dy=x-ax,y-ay
  xx=math.cos(angle)*dx+math.sin(angle)*dy;yy=math.cos(angle)*dy-math.sin(angle)*dx
  row=el(g,'Row',IX=j,T=typ)
  if j==1:frm=('0','LocPinY')
  if j==len(rows):frm=('Width','LocPinY')
  cell(row,'X',xx,frm[0] if frm else None);cell(row,'Y',yy,frm[1] if frm else None)
  if bow is not None:cell(row,'A',bow)

def pathrows(edge,layout,ns,edgeby):
 k=edge['id'];points=layout['edges'][k]
 group=next((g for g in layout['trunks'] if g['parent']==edge['from']),None)
 if not group:
  rows=[('MoveTo',points[0],None,None)]
  for j,b in enumerate(points[1:]):
   for jump in sorted((a for a in layout['bridges'] if a['connection_id']==k and a['segment']==j),key=lambda a:math.dist(a['start'],points[j])):
    rows.extend([('LineTo',jump['start'],None,None),('ArcTo',jump['end'],jump['bow'],None)])
   rows.append(('LineTo',b,None,None))
  return rows
 # Compound ink: only one carrier per parent draws the stem and transverse bar.
 # Each edge has two real glued endpoints. Non-carriers lift the pen until their own branch.
 sons=['Sheet.'+str(ns[edgeby[b]['to']])+'!' for b in group['branches']]
 near='MAX('+','.join(v+'PinY+'+v+'Height/2' for v in sons)+')'
 old=max(layout['nodes'][edgeby[b]['to']]['y']+layout['nodes'][edgeby[b]['to']]['h']/2 for b in group['branches'])
 ratio=(group['stem'][-1][1]-points[0][1])/(old-points[0][1])
 track='(BeginY+('+near+'-BeginY)*'+n(ratio)+')'
 cols=','.join(['BeginX']+[v+'PinX' for v in sons])
 def xy(x,y):
  dx=f'({x}-BeginX)';dy=f'({y}-BeginY)'
  return (f'GUARD({dx}*COS(Angle)+{dy}*SIN(Angle))',f'GUARD({dy}*COS(Angle)-{dx}*SIN(Angle))')
 rows=[('MoveTo',points[0],None,None)]
 if k==group['carrier']:
  rows+= [('LineTo',group['stem'][-1],None,xy('BeginX',track)),('MoveTo',group['bus'][0],None,xy('MIN('+cols+')',track)),('LineTo',group['bus'][-1],None,xy('MAX('+cols+')',track))]
 rows+=[('MoveTo',group['branches'][k][0],None,xy('EndX',track)),('LineTo',points[-1],None,None)]
 return rows

def caption(style,source,grouped):
 # Keep the original request intact. The checked layout carries soft wraps.
 return style['text'] if grouped else source

def build(q,g,path,external=None,*,routable=False):
 page_cells=page_sheet(g)
 data=q['content'];nf=data['nodes'];ef=data['edges'];lf=data.get('lanes',[])
 def proto(kind):return external[kind] if external is not None else primitive(kind)
 p=root('PageContents');ss=el(p,'Shapes');cs=el(p,'Connects')
 maps={'request':q,'nodes':{},'edges':{},'lanes':{},'edge_labels':{},'title':None,'port_rows':{},'types':{}}
 nodes=maps['nodes'];lanes=maps['lanes'];edges=maps['edges']
 for j,l in enumerate(lf,1):lanes[l['id']]=j
 groups={entry['id']:j for j,entry in enumerate(data.get('groups',[]),1)}
 if groups:
  if lf or q['diagram_type']!='architecture':raise ValueError('visual groups require an architecture without lanes')
  maps['groups']=groups
 for j,item in enumerate(nf,len(lf)+len(groups)+1):nodes[item['id']]=j
 def nodebox(i,name,b,kind,head=None):
  s=shape(ss,i,name)
  kw={}
  if head:
   kw=dict(tw=head['w'],th=head['h'],tx=b['w']/2+head['x']-b['x'],ty=b['h']/2+head['y']-b['y'])
  frame(s,b['x'],b['y'],b['w'],b['h'],**kw)
  apply(s,proto(kind),b['w'],b['h'])
  return s
 for k,i in groups.items():
  s=nodebox(i,'group_'+k,g['groups'][k],'Group',g['group_headers'][k])
  st=g['group_style'][k]
  lettering(s,st['text'],st['fontSize'],bold=st['bold'])
 for lane in lf:
  k=lane['id'];s=nodebox(lanes[k],'role_'+k,g['lanes'][k],'Lane',g['headers'][k])
  relate(s,1,[nodes[x['id']] for x in nf if x.get('lane')==k])
  lettering(s,lane['title'],g['lane_style'][k]['headerFontSizePt'],bold=True)
 sockets={k:[] for k in nodes};plugs={}
 for e in ef:
  key=e['id'];pairs=[]
  for end,j in [('from',0),('to',-1)]:
   k=e[end];b=g['nodes'][k];x,y=g['edges'][key][j]
   pos=(round(.5+(x-b['x'])/b['w'],8),round(.5+(y-b['y'])/b['h'],8))
   if pos not in sockets[k]:sockets[k].append(pos)
   pairs.append((nodes[k],1+sockets[k].index(pos)))
  plugs[key]=pairs
 maps['port_rows']=plugs
 for node in nf:
  k=node['id'];kind={'decision':'Decision','start':'Terminator','end':'Terminator'}.get(node.get('kind'),'Process')
  b=g['nodes'][k];s=nodebox(nodes[k],'node_'+k,b,kind);maps['types'][k]=kind
  if node.get('lane'):relate(s,4,[lanes[node['lane']]])
  sec=section(s,'Connection')
  for j,(xx,yy) in enumerate(sockets[k]):
   row=el(sec,'Row',T='Connection',IX=j)
   cell(row,'X',xx*b['w'],'Width*'+n(xx));cell(row,'Y',yy*b['h'],'Height*'+n(yy));cells(row,DirX=0,DirY=0,Type=0,AutoGen=0)
  st=g['node_style'][k]
  lettering(s,st.get('text',node['text']),st.get('fontSize',11),st.get('_verticalText',False),st.get('bold',False))
  if st.get('_letterSpacePt'):cell(s.find("Section[@N='Character']/Row"),'Letterspace',st['_letterSpacePt']/72,unit='PT')
 edgeby={e['id']:e for e in ef}
 for e in ef:
  k=e['id'];i=edges[k]=len(ss)+1
  s=shape(ss,i,'edge_'+k);apply(s,proto('Dynamic connector'),1,1)
  if q['diagram_type']=='tree':s.find("Cell[@N='EndArrow']").set('V','0')
  if routable:
   if q['diagram_type']=='tree':raise ValueError("routable trial excludes compound trunks")
   s.find("Cell[@N='ObjType']").set('V','2')
  connect(s,cs,i,*plugs[k],g['edges'][k],pathrows(e,g,nodes,edgeby))
 for e in ef:
  if not e.get('label'):continue
  k=e['id'];i=maps['edge_labels'][k]=len(ss)+1
  s=nodebox(i,'label_'+k,g['labels'][k],'Caption')
  st=g['label_style'].get(k,{})
  lettering(s,caption(st,e['label'],groups),st.get('fontSize',10),bold=st.get('bold',False) if groups else False,col='#254E6C')
 if data.get('title'):
  i=maps['title']=len(ss)+1
  s=nodebox(i,'diagram_title',g['title'],'Caption')
  st=g['title_style']
  lettering(s,caption(st,data['title'],groups),st['fontSize'],bold=st.get('bold',True) if groups else True)
 maps['expected_crossings']=[[a['horizontal'],a['vertical']] for a in g['crossings']]
 pack_drawing(path,p,page_cells)
 return maps
