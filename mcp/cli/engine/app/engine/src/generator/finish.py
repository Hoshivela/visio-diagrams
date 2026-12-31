"""Apply final ink clearance to the I0.4 page-space scene before autonomous writing."""
from copy import deepcopy
import math
import ink
from ink import MARGIN,SEPARATION,DPI

# Only on a newly placed boundary. Far below one device pixel. Acceptance has no slack.
GUARD=5e-10

def moved_rect(r,x,y):
    return [r[0]+x,r[1]+y,r[2]+x,r[3]+y]

def shifted(i,x,y):
    t=dict(i,rect=moved_rect(i['rect'],x,y))
    for k in ('a','b'):
        if k in i:t[k]=[i[k][0]+x,i[k][1]+y]
    if 'polygon' in i:t['polygon']=[[u+x,v+y] for u,v in i['polygon']]
    return t

def relocate(name,r,items):
    others=[i for i in items if i['name']!=name and i['kind'] not in ('container','group_background')]
    conflicts=[i for i in others if ink.gap(r,i)<SEPARATION]
    if not conflicts:return None
    owner='edge_'+name.removeprefix('label_')
    lines=[i for i in others if i['name']==owner and i['kind']=='stroke']
    if not lines:raise ValueError(('no owner stroke',name))
    cx,cy=(r[0]+r[2])/2,(r[1]+r[3])/2
    near=min(lines,key=lambda i:(ink.gap(r,i),ink.gap([cx,cy,cx,cy],i)))
    # Enumerate nearest obstacle-supporting positions and their Cartesian corners.
    # Preserve the side of the anchor segment. Never send a label to another branch.
    pad=SEPARATION+GUARD
    reach=max(r[3]-r[1],r[2]-r[0])/2+pad
    xs={0.};ys={0.}
    for item in others:
        if ink.rect_gap(r,item['rect'])>reach+pad:continue
        l,b,u,t=item['rect']
        xs.update([l-pad-r[2],u+pad-r[0]])
        ys.update([b-pad-r[3],t+pad-r[1]])
    axis=int(abs(near['a'][0]-near['b'][0])>=abs(near['a'][1]-near['b'][1]))
    def side(v):return (v[axis]+v[axis+2])/2-near['a'][axis]
    candidates=sorted((math.hypot(x,y),abs((x,y)[axis]),x,y) for x in xs for y in ys
                      if 0<math.hypot(x,y)<=reach)
    for i,(_,_,dx,dy) in enumerate(candidates,1):
        q=moved_rect(r,dx,dy)
        if side(q)*side(r)<0:continue
        dist=ink.gap(q,near)
        if dist>max(0,ink.gap(r,near))+(r[3]-r[1])/2+pad:continue
        if any(ink.gap(q,it)<SEPARATION for it in others):continue
        owner_gap=min(ink.gap(q,it) for it in others if it['name']==owner)
        if any(ink.gap(q,it)<owner_gap-GUARD for it in others if it['name']!=owner and it['kind'] in ('stroke','arc','arrow')):continue
        return dict(label=name,dx=dx,dy=dy,rect_before=r,rect_after=q,owner=owner,
                    owner_segment=near.get('row'),examined=i,
                    conflicts=[dict(name=c['name'],kind=c['kind'],gap=ink.gap(r,c)) for c in conflicts])
    raise ValueError(('no clear position near owner',name,[(i['name'],i['kind'],ink.gap(r,i)) for i in conflicts]))

def adjust(items,w,h):
    moves=[]
    for name,r in ink.labels(items).items():
        m=relocate(name,r,items)
        if m:
            moves.append(m)
            items=[shifted(i,m['dx'],m['dy']) if i['name']==name else i for i in items]
    a=ink.audit(items,w,h)
    pads={s:(MARGIN+GUARD-v if v<MARGIN else 0.) for s,v in a['gaps'].items()}
    x=pads['left'];y=pads['bottom']
    out=[shifted(i,x,y) for i in items]
    W=w+x+pads['right'];H=h+y+pads['top']
    check=ink.audit(out,W,H)
    if check['issues']:raise ValueError(('residual conflict',check['issues']))
    return dict(dx=x,dy=y,width=W,height=H,padding=pads,moves=moves,items=out,
                before_page=a['gaps'],gaps=check['gaps'],target=MARGIN,label_target=SEPARATION)

def translate(g,t):
    z=deepcopy(g);x=t['dx'];y=t['dy']
    for m in t['moves']:
        b=z['labels'][m['label'].removeprefix('label_')]
        b['x']+=m['dx'];b['y']+=m['dy']
    box_keys=('nodes','lanes','labels','headers')
    if 'groups' in z:box_keys+=('groups','group_headers')
    for k in box_keys:
        for b in z[k].values():b['x']+=x;b['y']+=y
    if z['title']:z['title']['x']+=x;z['title']['y']+=y
    def point(p):return [p[0]+x,p[1]+y]
    def line(ps):return [point(p) for p in ps]
    for k,ps in z['edges'].items():z['edges'][k]=line(ps)
    for b in z['bridges']:
        for k in ('start','end'):b[k]=point(b[k])
    for c in z['crossings']:c['point']=point(c['point'])
    for tree in z['trunks']:
        for k in ('stem','bus'):tree[k]=line(tree[k])
        for k,ps in tree['branches'].items():tree['branches'][k]=line(ps)
    z.update(width=t['width'],height=t['height'])
    return z

def inventory(q,g):
    # Writer primitives provide styles and pen operations, never a prior page.
    import own,paint
    data=q['content'];items=[]
    def rect(b):
        x=b['x'];y=b['y'];w=b['w']/2;h=b['h']/2
        return [x-w,y-h,x+w,y+h]
    def style(kind):
        cells={v.get('N'):v.get('V') for v in own.primitive(kind).findall('Cell')}
        return float(cells['LineWeight']) if cells['LinePattern']=='1' else 0.
    def text(n,b,msg,pt,bold=False,vert=False,space=0):
        if not msg:raise ValueError('missing glyph source '+n)
        em=pt/72;step=em+space/72
        lines=msg.split('\n');points=[]
        # Bound both raster scales and half a sampling unit for pixel alignment.
        for scale in (DPI,2*DPI):
            f=paint.font(round(em*scale),int(bool(bold)))
            for i,line in enumerate(lines):
                for j,char in enumerate(list(line) if vert else [line]):
                    l,t,r,d=f.getbbox(char)
                    a=(r-l+1)/(2*scale);c=(d-t+1)/(2*scale)
                    x=b['x']+(((len(lines)-1)/2-i)*em*1.18 if vert else 0)
                    y=b['y']+(((len(line)-1)/2-j)*step if vert else ((len(lines)-1)/2-i)*step*1.18)
                    points.extend([[x-a,y-c],[x+a,y+c]])
        items.append(ink.box(n,'text',ink.bounds(points)))
    groups=g.get('groups',{})
    for k,frame in groups.items():
        n='group_'+k
        a,b,c,d=rect(frame)
        items.append(ink.box(n,'group_background',[a,b,c,d]))
        for side in [[a,b,c,b],[a,b,a,d],[c,b,c,d],[a,d,c,d]]:
            items.append(ink.box(n,'group_border',side,style('Group')))
        st=g['group_style'][k]
        text(n,g['group_headers'][k],st['text'],st['fontSize'],st['bold'])
    for lane in data.get('lanes',[]):
        k=lane['id'];n='role_'+k
        a,b,c,d=rect(g['lanes'][k])
        items.append(ink.box(n,'container',[a,b,c,d]))
        for side in [[a,b,c,b],[a,b,a,d],[c,b,c,d],[a,d,c,d]]:
            items.append(ink.box(n,'role_border',side,style('Lane')))
        text(n,g['headers'][k],lane['title'],g['lane_style'][k]['headerFontSizePt'],True)
    ns={}
    for j,node in enumerate(data['nodes'],len(g['lanes'])+len(groups)+1):
        k=node['id'];ns[k]=j;n='node_'+k;b=g['nodes'][k];st=g['node_style'][k]
        kind={'decision':'Decision','start':'Terminator','end':'Terminator'}.get(node.get('kind'),'Process')
        rounding=0 if kind=='Decision' else .04 if kind=='Process' else min(b['w'],b['h'])/2
        items.append(ink.frame(n,'node',rect(b),style(kind),kind=='Decision',rounding))
        text(n,b,st.get('text',node['text']),st.get('fontSize',11),st.get('bold'),st.get('_verticalText'),st.get('_letterSpacePt') or 0)
    edgeby={e['id']:e for e in data['edges']}
    for k,e in edgeby.items():
        n='edge_'+k;width=style('Dynamic connector')
        rows=[(typ,p,h) for typ,p,h,_ in own.pathrows(e,g,ns,edgeby)]
        items.extend(ink.path(n,rows,width))
        if q['diagram_type']!='tree':items.append(ink.arrow(n,rows[-2][1],rows[-1][1],width))
        if e.get('label'):
            name='label_'+k;b=g['labels'][k]
            items.append(ink.box(name,'label',rect(b),style('Caption')))
            st=g['label_style'].get(k,{})
            text(name,b,own.caption(st,e['label'],groups),st.get('fontSize',10),st.get('bold',False) if groups else False)
    if data.get('title'):
        items.append(ink.box('diagram_title','title',rect(g['title']),style('Caption')))
        st=g['title_style']
        text('diagram_title',g['title'],own.caption(st,data['title'],groups),st['fontSize'],st.get('bold',True) if groups else True)
    return items

def finalize(q,g):
    t=adjust(inventory(q,g),g['width'],g['height'])
    z=translate(g,t)
    again=adjust(inventory(q,z),z['width'],z['height'])
    t['second']={k:again[k] for k in ('width','height','dx','dy','moves','gaps','padding')}
    if again['moves'] or any(again['padding'].values()) or z!=translate(z,again):
        raise ValueError('non-idempotent page')
    del t['items']
    return z,t
