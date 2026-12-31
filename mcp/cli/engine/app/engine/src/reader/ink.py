"""Page inches, y up. Geometry only. No engine, layout, input or reference access."""
import math

DPI=216
MARGIN=3/DPI
SEPARATION=2/DPI
SIDES=('left','bottom','right','top')

def bounds(points):
    xs,ys=zip(*points)
    return [min(xs),min(ys),max(xs),max(ys)]

def box(name,kind,rect,width=0):
    a,b,c,d=rect
    if width<0 or c<a or d<b or not all(map(math.isfinite,[a,b,c,d,width])):
        raise ValueError(('invalid bounds',name,rect,width))
    r=width/2
    return dict(name=name,kind=kind,rect=[a-r,b-r,c+r,d+r],width=width)

def stroke(name,a,b,width,bow=0):
    # Both round caps and round joins fit within the offset of the centerline.
    pts=[a,b]
    if bow:
        dx,dy=b[0]-a[0],b[1]-a[1]
        length=math.hypot(dx,dy)
        if not length:raise ValueError('degenerate bridge')
        radius=length**2/(8*bow)+bow/2
        x=(a[0]+b[0])/2-(radius-bow)*dy/length
        y=(a[1]+b[1])/2+(radius-bow)*dx/length
        angle=math.atan2(a[1]-y,a[0]-x)
        sweep=4*math.atan2(2*bow,length)
        for i in range(4):
            phi=i*math.pi/2
            if ((phi-angle)*(1 if sweep>0 else -1))%math.tau <= abs(sweep)+1e-12:
                pts.append([x+abs(radius)*math.cos(phi),y+abs(radius)*math.sin(phi)])
    it=box(name,'arc' if bow else 'stroke',bounds(pts),width)
    it.update(a=list(a),b=list(b),bow=bow)
    return it

def path(name,rows,width):
    result=[];prev=None
    for i,(op,p,h) in enumerate(rows,1):
        if op!='MoveTo':
            if prev is None or op not in ('LineTo','ArcTo') or (op=='ArcTo' and not h):
                raise ValueError(('unsupported geometry',name,i,op))
            item=stroke(name,prev,p,width,h if op=='ArcTo' else 0)
            item['row']=i
            result.append(item)
        prev=p
    return result

def arrow(name,a,b,width):
    # Same explicit style-4 footprint as the offline renderer, in page coordinates.
    l=math.dist(a,b)
    if not l:raise ValueError('zero length arrow')
    x=(b[0]-a[0])/l;y=(b[1]-a[1])/l
    k=max(.09,6*width)
    points=[list(b)]+[[b[0]-k*x+t*y*.44*k,b[1]-k*y-t*x*.44*k] for t in (1,-1)]
    return dict(box(name,'arrow',bounds(points)),polygon=points)

def frame(name,kind,rect,width,diamond=False,radius=0):
    i=box(name,kind,rect,width)
    a,b,c,d=rect
    if diamond:
        i['polygon']=[[(a+c)/2,b],[c,(b+d)/2],[(a+c)/2,d],[a,(b+d)/2]]
    elif radius:i['radius']=min(radius,(c-a)/2,(d-b)/2)+width/2
    return i

def rect_gap(u,v):
    dx=max(u[0]-v[2],v[0]-u[2]);dy=max(u[1]-v[3],v[1]-u[3])
    return math.hypot(dx,dy) if min(dx,dy)>0 else max(dx,dy)

def gap(u,item):
    r=item['rect'];radius=item.get('radius',0)
    if radius:
        return rect_gap(u,[r[0]+radius,r[1]+radius,r[2]-radius,r[3]-radius])-radius
    if 'polygon' not in item:
        return rect_gap(u,r)
    # Convex footprint, separating axes. Positive value is a conservative clear span.
    v=item['polygon'];a,b,c,d=u
    sep=max(a-r[2],r[0]-c,b-r[3],r[1]-d)
    for p,q in zip(v,v[1:]+v[:1]):
        length=math.dist(p,q)
        if not length:raise ValueError('invalid polygon')
        nx,ny=(p[1]-q[1])/length,(q[0]-p[0])/length
        s=[nx*x+ny*y for x,y in [(a,b),(a,d),(c,b),(c,d)]]
        t=[nx*x+ny*y for x,y in v]
        sep=max(sep,max(min(s)-max(t),min(t)-max(s))-item['width']/2)
    return sep

def labels(items):
    # The white backing and text are separate, but move and collide as one label.
    return {i['name']:bounds([p for j in items if j['name']==i['name']
                              for p in (j['rect'][:2],j['rect'][2:])])
            for i in items if i['kind']=='label'}

def pairs_for(name,r,items):
    for j,x in enumerate(items):
        if x['name']==name or x['kind'] in ('container','group_background'):continue
        yield dict(label=name,obstacle=x['name'],kind=x['kind'],index=j,
                   gap=gap(r,x),x_overlap=min(r[2],x['rect'][2])-max(r[0],x['rect'][0]))

def audit(items,w,h):
    if not items or not (0<w<math.inf and 0<h<math.inf):raise ValueError('no measurable page')
    measures=[[a,b,w-c,h-d] for a,b,c,d in (i['rect'] for i in items)]
    gaps={};limits={};bad=[]
    for k,side in enumerate(SIDES):
        least=gaps[side]=min(v[k] for v in measures)
        limits[side]=[dict(index=i,name=items[i]['name'],kind=items[i]['kind'],row=items[i].get('row'))
                      for i,v in enumerate(measures) if abs(v[k]-least)<1e-10]
        if least<MARGIN:bad.append(dict(code='OUTSIDE_PAGE' if least<0 else 'PAGE_CLEARANCE',side=side,gap=least))
    pairs=[]
    for name,r in labels(items).items():
        by={}
        for rec in pairs_for(name,r,items):
            key=rec['obstacle']
            if key not in by or rec['gap']<by[key]['gap']:by[key]=rec
        pairs.extend(by.values())
    for row in pairs:
        if row['gap']<SEPARATION:
            bad.append(dict(row,code='LABEL_OBSTRUCTION' if row['gap']<0 else 'LABEL_CLEARANCE'))
    return dict(status='FAIL' if bad else 'PASS',target=MARGIN,label_target=SEPARATION,
                gaps=gaps,limits=limits,pairs=pairs,issues=bad,items=items,width=w,height=h)

def from_file(doc,render):
    """Build a fresh inventory from file paths and actual pre-clipping glyph metrics."""
    w,h=doc['page']['width'],doc['page']['height']
    glyphs={t['id']:t['ink_px'] for t in render['glyphs']}
    if render['dpi']!=DPI or (render['substitutions'] and not render.get('measured_substitute')):raise ValueError('unknown text footprint')
    items=[]
    for s in doc['shapes']:
        n=s['name'];v=s['values'];role=s['role'];cf=s['flags']
        if len(cf)!=1 or cf[0].get('NoShow')=='1' or role=='unknown':
            raise ValueError('unsupported visibility '+n)
        line=v['LinePattern']=='1' and cf[0].get('NoLine')!='1'
        filled=v.get('FillPattern')=='1' and cf[0].get('NoFill')!='1'
        width=float(v['LineWeight']) if line else 0
        if line and width<=0:raise ValueError('invalid weight '+n)
        if role=='edge':
            if not line or filled:raise ValueError('unsupported connector '+n)
            paths=s['paths']
            for p in paths:
                for j,t in enumerate(p):
                    if t['op']!='MoveTo':
                        if not j or t['op'] not in ('ArcTo','LineTo') or (t['op']=='ArcTo' and not t['bow']):
                            raise ValueError('unknown curve '+n)
                        items.append(dict(stroke(n,p[j-1]['p'],t['p'],width,t['bow'] if t['op']=='ArcTo' else 0),row=t['row']))
            for side,style in enumerate(s['arrow']):
                if not style:continue
                if style!=4:raise ValueError('unknown arrow')
                p=next(t for t in (reversed(paths) if side else paths) if len(t)>1)
                items.append(arrow(n,p[-2 if side else 1]['p'],p[-1 if side else 0]['p'],width))
        else:
            if not filled or not s['paths']:raise ValueError('unknown fill '+n)
            pts=[t['p'] for p in s['paths'] for t in p]
            if any(t['op'] not in ('MoveTo','LineTo') for p in s['paths'] for t in p):
                raise ValueError('unknown contour '+n)
            rect=bounds(pts)
            if role=='group':
                # A visual zone has a background, four active borders and a title.
                # Only the background can underlie labels. Never infer membership.
                if not line or not s['text'] or len(s['paths'])!=1 or len(pts)!=5 or pts[0]!=pts[-1]:
                    raise ValueError('incomplete visual zone '+n)
                if len(set(map(tuple,pts)))!=4 or any((a[0]==b[0])==(a[1]==b[1]) for a,b in zip(pts,pts[1:])):
                    raise ValueError('nonrectangular visual zone '+n)
                if any(t['role'] in ('node','edge','label') and t['z']<s['z'] for t in doc['shapes']):
                    raise ValueError('visual zone not behind content '+n)
                items.append(box(n,'group_background',rect))
                for a,b in zip(pts,pts[1:]):items.append(box(n,'group_border',bounds([a,b]),width))
            elif role=='lane':
                items.append(box(n,'container',rect))
                for a,b in zip(pts,pts[1:]):items.append(box(n,'role_border',bounds([a,b]),width))
            else:
                dia=len(pts)==5 and all(abs(a[0]-b[0])>1e-8 and abs(a[1]-b[1])>1e-8 for a,b in zip(pts,pts[1:]))
                items.append(frame(n,role,rect,width,dia,float(v.get('Rounding',0))))
        if s['text']:
            l,t,r,b=glyphs[s['id']]
            items.append(box(n,'text',[l/DPI,h-b/DPI,r/DPI,h-t/DPI]))
    out=audit(items,w,h)
    out['z_order']={s['name']:s['z'] for s in doc['shapes']}
    return out
