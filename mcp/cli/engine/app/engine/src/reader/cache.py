"""I0.4 cell patterns only. Recalculate diagnostics without changing any coordinates."""
import math,re,collections
def audit(doc,issue):
 by={s['id']:s for s in doc['shapes']}
 counts=collections.Counter();unhandled=[];worst={};failures=[]
 def tree(f,k):
  x=r'(BeginX|EndX|(?:MIN|MAX)\(BeginX(?:,Sheet\.\d+!PinX)+\))'
  y=r'\(BeginY\+\(MAX\((Sheet\.\d+!PinY\+Sheet\.\d+!Height/2(?:,Sheet\.\d+!PinY\+Sheet\.\d+!Height/2)*)\)-BeginY\)\*0\.5\)'
  if k=='X':pattern=r'GUARD\(\('+x+r'-BeginX\)\*COS\(Angle\)\+\('+y+r'-BeginY\)\*SIN\(Angle\)\)'
  else:pattern=r'GUARD\(\('+y+r'-BeginY\)\*COS\(Angle\)-\('+x+r'-BeginX\)\*SIN\(Angle\)\)'
  match=re.fullmatch(pattern,f)
  if not match:return
  sx,sy=match.groups()[::1 if k=='X' else -1]
  refs=lambda st:[int(n) for n in re.findall(r'Sheet\.(\d+)!',st)]
  col=refs(sx);rows=refs(sy)
  if rows[::2]!=rows[1::2]:return
  xx=(min if sx.startswith('MIN') else max)([V('BeginX')]+[by[u]['pin'][0] for u in col]) if col else V(sx)
  yy=max(by[u]['pin'][1]+by[u]['height']/2 for u in rows[::2])
  dx=xx-V('BeginX');dy=(yy-V('BeginY'))/2
  c=math.cos(V('Angle'));t=math.sin(V('Angle'))
  return dx*c+dy*t if k=='X' else dy*c-dx*t
 for s in doc['shapes']:
  V=lambda n:float(s['values'][n]);i=s['id']
  groups=[('shape',s)]+[('port.'+str(q['row']),q) for q in s['ports']]+[('geometry.'+str(q['row']),q) for path in s['paths'] for q in path]
  for key,r in groups:
   for name,f in r['formula'].items():
    v=None;kind='ratio';pos=f'{i}/{key}/{name}'
    raw=r['data'] if 'data' in r else r['cells']
    if m:=re.fullmatch(r'((?:Txt)?(?:Width|Height)|LocPinY)(?:\*(-?\d+(?:\.\d+)?))?',f):
     v=V(m[1])*float(m[2] or 1)
    elif f=='0':v=0
    elif f=='MIN(Width,Height)*0.5':v=min(V('Width'),V('Height'))*.5
    elif f in ('(BeginX+EndX)/2','(BeginY+EndY)/2'):
     kind='axis';v=(V('Begin'+f[6])+V('End'+f[6]))/2
    elif f=='SQRT((EndX-BeginX)^2+(EndY-BeginY)^2)':kind='length';v=math.hypot(V('EndX')-V('BeginX'),V('EndY')-V('BeginY'))
    elif f=='ATAN2(EndY-BeginY,EndX-BeginX)':kind='angle';v=math.atan2(V('EndY')-V('BeginY'),V('EndX')-V('BeginX'))
    elif m:=re.fullmatch(r'PAR\(PNT\(Sheet\.(\d+)!Connections\.X(\d+),Sheet\.\1!Connections\.Y\2\)\)',f):
     kind='port_value';target=by.get(int(m[1]))
     loc=[a for a in target['ports'] if a['row']==int(m[2])-1] if target else []
     if len(loc)!=1:issue('UNRESOLVED_PORT',i,location=pos);continue
     v=loc[0]['p'][int(name.endswith('Y'))]
    elif f.startswith('GUARD('):kind='tree_projection';v=tree(f,name)
    elif m:=re.fullmatch(r'_XFTRIGGER\(Sheet\.(\d+)!EventXFMod\)',f):
     counts['trigger_ref_only']+=1
     if int(m[1]) not in by:issue('UNRESOLVED_TRIGGER',i,location=pos)
     continue
    elif re.fullmatch(r'SUM\(DEPENDSON\([14](?:,Sheet\.\d+!SheetRef\(\))+\)\)',f):
     counts['membership_ref_only']+=1
     continue
    if v is None:unhandled.append(dict(location=pos,formula=f));continue
    counts[kind]+=1;cached=float(raw[name]);unit='rad' if kind=='angle' else 'in'
    delta=abs(math.remainder(cached-v,2*math.pi)) if kind=='angle' else abs(cached-v)
    rec=dict(location=pos,stored=cached,calculated=v,delta=delta)
    if unit not in worst or worst[unit]['delta']<delta:worst[unit]=rec
    # Validate angles by displacement at the far end, with the same drawing-inch criterion.
    if (2*abs(math.sin(delta/2))*s['width'] if kind=='angle' else delta)>.001:
     failures.append(rec);issue('CACHE_MISMATCH',i,**rec)
 return dict(counts=dict(counts),worst=worst,unsupported=unhandled,conflicts=failures,scope='nonexecuting finite patterns; no trigger execution or relationship formula evaluation')
