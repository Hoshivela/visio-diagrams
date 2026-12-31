"""Draw a common, page-space display list into two independent offline formats."""
from PIL import Image,ImageDraw,ImageFont,PngImagePlugin
from xml.etree import ElementTree as E
import fontset
import math,os,re,functools,io
D=216
def n(x):return f'{x:.5f}'
def points(ps):return ' '.join(n(x)+','+n(y) for x,y in ps)
def color(v):
 if not re.fullmatch('#[0-9a-fA-F]{6}',v):raise ValueError('unsupported color')
 return v
font=fontset.font
def arc(a,b,h):
 dx,dy=b[0]-a[0],b[1]-a[1];length=math.hypot(dx,dy)
 if not length or not h:raise ValueError('degenerate arc')
 radius=length**2/(8*h)+h/2
 cx=(a[0]+b[0])/2-(radius-h)*dy/length;cy=(a[1]+b[1])/2+(radius-h)*dx/length
 theta=math.atan2(a[1]-cy,a[0]-cx);sweep=4*math.atan2(2*h,length)
 return [(cx+abs(radius)*math.cos(theta+sweep*i/32),cy+abs(radius)*math.sin(theta+sweep*i/32)) for i in range(1,33)]
def draw(doc,folder):
 w=doc['page']['width'];h=doc['page']['height']
 W=round(w*D);H=round(h*D);S=2 if W*H<16000000 else 1
 png=Image.new('RGB',(W*S,H*S),'white');g=ImageDraw.Draw(png)
 root=E.Element('svg',xmlns='http://www.w3.org/2000/svg',width=str(W),height=str(H),viewBox='0 0 '+n(w*D)+' '+n(h*D))
 E.SubElement(root,'rect',width='100%',height='100%',fill='#FFFFFF')
 def device(p):return (p[0]*D,(h-p[1])*D)
 def xy(p):return tuple(round(v*S) for v in p)
 metrics=[];fallback=set();arrows=[];bounds=[]
 for s in doc['shapes']:
  parent=E.SubElement(root,'g',id='shape-'+str(s['id']))
  E.SubElement(parent,'title').text=s['name']
  v=s['values'];edge=s['role']=='edge'
  col=color(v['LineColor']);thick=float(v['LineWeight'])*D
  for path in s['paths']:
   cf=s['flags'][0]
   fill=color(v['FillForegnd']) if v.get('FillPattern')=='1' and cf.get('NoFill')!='1' else None
   line=col if v.get('LinePattern')=='1' and cf.get('NoLine')!='1' else None
   ps=[device(path[0]['p'])];a=ps[0];commands='M'+points(ps)
   for row in path[1:]:
    b=device(row['p'])
    if row['op']=='ArcTo':
     # Sheet-local signed sagitta changes sign when page y is inverted.
     hgt=-row['bow']*D;rad=abs(math.dist(a,b)**2/(8*hgt)+hgt/2)
     commands+=f' A {n(rad)} {n(rad)} 0 {int(abs(hgt)>rad)} {int(hgt>0)} '+points([b])
     ps.extend(arc(a,b,hgt))
    else:ps.append(b);commands+=' L'+points([b])
    a=b
   if len(ps)<2:continue
   args={'stroke':line or 'none','fill':fill or 'none','stroke-width':n(thick),'stroke-linejoin':'round'}
   lw=max(1,round(thick*S))
   rr=float(v.get('Rounding',0))*D
   if rr>0 and len(ps)==5 and math.dist(ps[0],ps[-1])<1e-5 and all(min(abs(a[0]-b[0]),abs(a[1]-b[1]))<1e-5 for a,b in zip(ps,ps[1:])):
    xs,ys=zip(*ps);x,y=min(xs),min(ys);ww,hh=max(xs)-x,max(ys)-y
    rr=min(rr,ww/2,hh/2)
    E.SubElement(parent,'rect',x=n(x),y=n(y),width=n(ww),height=n(hh),rx=n(rr),**args)
    m=thick/2 if line else 0
    g.rounded_rectangle([xy((x-m,y-m)),xy((x+ww+m,y+hh+m))],radius=round((rr+m)*S),fill=fill,outline=line,width=lw)
   else:
    E.SubElement(parent,'path',d=commands,**args)
    if fill:g.polygon([xy(p) for p in ps],fill=fill)
    if line:g.line([xy(p) for p in ps],fill=line,width=lw,joint='curve')
   if min(min(x,y,w*D-x,h*D-y) for x,y in ps)<-.001*D:bounds.append(s['id'])
  if edge:
   for side,style in enumerate(s['arrow']):
    if not style:continue
    if style!=4:raise ValueError('unsupported arrow')
    p=next(p for p in (reversed(s['paths']) if side else s['paths']) if len(p)>1)
    tip=device(p[-1 if side else 0]['p']);prev=device(p[-2 if side else 1]['p'])
    angle=math.atan2(tip[1]-prev[1],tip[0]-prev[0])
    u=math.cos(angle);a=math.sin(angle);length=max(6*thick,.09*D);wid=.44*length
    tri=[tip]+[(tip[0]-length*u+f*wid*a,tip[1]-length*a-f*wid*u) for f in (1,-1)]
    E.SubElement(parent,'polygon',points=points(tri),fill=col)
    g.polygon([xy(pt) for pt in tri],fill=col)
    arrows.append(dict(shape=s['id'],side=side,style=style,tip=tip,vector=[u,a]))
  if not s['text']:continue
  ch=s['char'];pt=float(ch['Size'])*72;em=pt*D/72;bold=int(ch.get('Style',0))&1
  family=ch.get('AsianFont',ch.get('Font'))
  if family!=fontset.family():fallback.add(str(family))
  ink=color(ch['Color']);f=font(round(em*S),bold)
  cx,cy,bw,bh=s['box'];x,y=device((cx,cy));vert=s['vertical']
  content=s['text'].split('\n');spacing=float(ch.get('Letterspace',0))*D
  ratio=float(s['para'].get('SpLine',-1));step=em*(-ratio if ratio<0 else 1)+spacing
  coords=[]
  if vert:
   for k,line in enumerate(content):
    for i,t in enumerate(line):coords.append((t,x+((len(content)-1)/2-k)*em*1.18,y+(i-(len(line)-1)/2)*step))
  else:
   for i,t in enumerate(content):coords.append((t,x,y+(i-(len(content)-1)/2)*step*1.18))
  inkboxes=[]
  for t,x1,y1 in coords:
   if not t:continue
   a,b,c,d=f.getbbox(t);X=round(x1*S-(a+c)/2);Y=round(y1*S-(b+d)/2)
   g.text((X,Y),t,fill=ink,font=f)
   inkboxes.append([(X+a)/S,(Y+b)/S,(X+c)/S,(Y+d)/S])
   E.SubElement(parent,'text',x=n(x1),y=n(y1),fill=ink,**{'font-family':fontset.family()+', sans-serif','font-weight':'700' if bold else '400','font-size':n(em),'text-anchor':'middle','dominant-baseline':'central'}).text=t
  if inkboxes:
   box=[min(a[0] for a in inkboxes),min(a[1] for a in inkboxes),max(a[2] for a in inkboxes),max(a[3] for a in inkboxes)]
   metrics.append(dict(id=s['id'],mode='vertical' if vert else 'horizontal',pt=pt,step_px=step,ink_px=box,lines=len(coords),bounds_px=[x-bw*D/2,y-bh*D/2,x+bw*D/2,y+bh*D/2],outside_page=box[0]<0 or box[1]<0 or box[2]>W or box[3]>H,width_gap_in=bw-(box[2]-box[0])/D,height_gap_in=bh-(box[3]-box[1])/D))
 E.ElementTree(root).write(os.path.join(folder,'preview.svg'),encoding='utf-8',xml_declaration=True)
 if S!=1:png=png.resize((W,H),Image.Resampling.LANCZOS)
 png.save(os.path.join(folder,'preview.png'),format='PNG',dpi=(D,D))
 return dict(width=W,height=H,dpi=D,supersample=S,font=fontset.family()+' / FreeType',substitutions=sorted(fallback),glyphs=metrics,arrows=arrows,geometry_outside=sorted(set(bounds)),limits=['cached values','style 0 subset','arrow 4 approximate silhouette','no automatic line wrapping','vertical glyph centers','no Visio recalculation'])
