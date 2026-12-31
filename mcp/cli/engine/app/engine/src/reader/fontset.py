"""I0.7: deterministic system font selection for the private, single-file workers.

No environment emulation, shell commands, host packages, font writes or font lookup
outside the known system font directories. Pillow is imported only on first use.
"""
import hashlib
import io
import os
import struct
import sys
from functools import lru_cache
from pathlib import Path

class FontError(ValueError):
    def __init__(self, code, message, **details):
        self.code = code
        self.details = details
        super().__init__(code + ': ' + message)

def roots():
    if os.name == 'nt':
        windir = os.environ.get('SystemRoot') or os.environ.get('WINDIR')
        return [os.path.join(windir, 'Fonts')] if windir and os.path.isabs(windir) else []
    platform_dirs=(['/System/Library/Fonts','/Library/Fonts'] if sys.platform=='darwin'
                   else ['/usr/share/fonts','/usr/local/share/fonts'])
    # -S on Python <3.14 can expose the base prefix instead of the active venv.
    env=Path(sys.executable).absolute().parent.parent
    folder=env/'share/fonts/truetype'
    if (env/'pyvenv.cfg').is_file() and folder.is_dir() and folder.resolve()==env.resolve()/'share/fonts/truetype':
        platform_dirs.insert(0,str(folder))
    return platform_dirs

def _names():
    if os.name == 'nt':
        return ('Microsoft YaHei','DengXian','Noto Sans SC','Microsoft YaHei UI','SimHei','SimSun')
    if sys.platform == 'darwin':
        return ('PingFang SC','Hiragino Sans GB','Songti SC','Heiti SC')
    return ('Noto Sans CJK SC','Noto Sans SC','Source Han Sans SC','Source Han Sans CN',
            'WenQuanYi Micro Hei','WenQuanYi Zen Hei','Droid Sans Fallback',
            'Noto Serif CJK SC','Noto Serif SC','AR PL UMing CN')

def _files():
    def walk(folder):
        try:
            with os.scandir(folder) as scan:
                entries = sorted(scan, key=lambda t: (t.name.casefold(),t.name))
        except (FileNotFoundError,PermissionError,NotADirectoryError):
            return
        for entry in entries:
            if entry.is_symlink() or getattr(os.path, 'isjunction', lambda _:False)(entry.path):
                continue
            if entry.is_dir(follow_symlinks=False):
                yield from walk(entry.path)
            elif entry.name.lower().endswith(('.ttc','.otf','.otc','.ttf')) and entry.is_file(follow_symlinks=False):
                yield Path(entry.path)
    for folder in roots():
        if not os.path.islink(folder):
            yield from walk(folder)

def _chunk(src, off, size):
    if off < 0 or not 0 <= size <= 8*1024*1024:
        raise ValueError('font table range')
    src.seek(off)
    value = src.read(size)
    if len(value)!=size:
        raise ValueError('truncated font table')
    return value

def _u16(data, pos):
    return struct.unpack_from('>H',data,pos)[0]

def _u32(data, pos):
    return struct.unpack_from('>I',data,pos)[0]

def _metadata(path):
    # Inspect directories and names, not whole font files, to identify family candidates.
    with path.open('rb') as stream:
        head = _chunk(stream,0,12)
        offsets = [0]
        if head[:4]==b'ttcf':
            count = _u32(head,8)
            if not 0<count<=256:
                return
            offsets = struct.unpack('>'+str(count)+'I',_chunk(stream,12,count*4))
        for index,offset in enumerate(offsets):
            try:
                count = _u16(_chunk(stream,offset,12),4)
                if not 0<count<=512:
                    continue
                tables = {t:(a,b) for t,_,a,b in struct.iter_unpack('>4sIII',_chunk(stream,offset+12,16*count))}
                os2 = _chunk(stream,*tables[b'OS/2'])
                if _u16(os2,62)&1:  # italic
                    continue
                raw = _chunk(stream,*tables[b'name'])
                start = _u16(raw,4)
                names=[]
                for i in range(_u16(raw,2)):
                    platform,encoding,language,key,size,pos=struct.unpack_from('>6H',raw,6+12*i)
                    if platform in (0,3) and key in (1,16):
                        value=raw[start+pos:start+pos+size].decode('utf-16-be').strip()
                        if value and not any(c in value for c in '"\r\n\t\x00'):
                            names.append((key,language!=0x0409,value))
                if not names:
                    continue
                family = min(names)[2]
                # Keep Win32 name ID 1 aliases distinct from typographic groups.
                aliases = {v for k,_,v in names if k==1} or {family}
                axes = []
                if b'fvar' in tables:
                    fv = _chunk(stream,*tables[b'fvar'])
                    base,_,n,step=struct.unpack_from('>4H',fv,4)
                    for i in range(n):
                        tag,lo,normal,hi=struct.unpack_from('>4siii',fv,base+i*step)
                        axes.append((tag,lo/65536,normal/65536,hi/65536))
                yield dict(family=family,aliases=sorted(aliases),index=index,path=path,weight=_u16(os2,4),
                           cmap=tables[b'cmap'],maxp=tables[b'maxp'],axes=axes)
            except (UnicodeError,KeyError,ValueError,struct.error):
                continue

@lru_cache(maxsize=2)
def _catalog(yahei=False):
    result={}
    if yahei:
        paths=(Path(folder)/file for folder in roots() for file in ('msyh.ttc','msyhbd.ttc'))
    else:paths=_files()
    for path in paths:
        if path.is_symlink() or not path.is_file():continue
        try:
            for f in _metadata(path):
                result.setdefault(f['family'],[]).append(f)
        except (OSError,ValueError,struct.error):
            continue
    return result

def _glyph(table, cp):
    fmt=_u16(table,0)
    if fmt in (12,13):
        lo,hi=0,_u32(table,12)
        while lo<hi:
            i=(lo+hi)//2
            a,b,g=struct.unpack_from('>III',table,16+12*i)
            if cp<a:hi=i
            elif cp>b:lo=i+1
            else:return g+cp-a if fmt==12 else g
    if fmt==4 and cp<=65535:
        n=_u16(table,6)//2
        lo,hi=0,n
        while lo<hi:
            i=(lo+hi)//2
            if _u16(table,14+2*i)<cp:lo=i+1
            else:hi=i
        if lo<n:
            start=_u16(table,16+2*n+2*lo)
            if cp<start:return 0
            delta=_u16(table,16+4*n+2*lo)
            k=16+6*n+2*lo
            off=_u16(table,k)
            gid=_u16(table,k+off+2*(cp-start)) if off else cp
            return (gid+delta)&65535 if gid else 0
    return 0

@lru_cache(maxsize=24)
def _charmap(path,cmap,maxp):
    with path.open('rb') as stream:
        raw=_chunk(stream,*cmap)
        limit=_u16(_chunk(stream,*maxp),4)
    choices=[]
    for i in range(_u16(raw,2)):
        platform,enc,pos=struct.unpack_from('>HHI',raw,4+i*8)
        fmt=_u16(raw,pos)
        if fmt in (12,4,13) and (platform==0 or platform==3 and enc in (1,10)):
            choices.append(((12,4,13).index(fmt),platform!=3,pos))
    if not choices:raise ValueError('unsupported Unicode cmap')
    return raw[min(choices)[2]:],limit

def _missing(face,text):
    table,limit=_charmap(face['path'],face['cmap'],face['maxp'])
    for char in dict.fromkeys(text):
        if char not in '\n\r\t' and not 0<_glyph(table,ord(char))<limit:
            return char
    return None

def _styled(face,target):
    axes = [normal for tag,lo,normal,hi in face['axes']]
    for i,(tag,lo,normal,hi) in enumerate(face['axes']):
        if tag==b'wght':
            axes[i]=min(hi,max(lo,target))
            return dict(face,weight=axes[i],variation=axes)
    return dict(face,variation=[])

def _face(rows,target):
    return min((_styled(i,target) for i in rows),key=lambda i:abs(i['weight']-target))

def _load(face,raw,pixels):
    from PIL import ImageFont
    obj=ImageFont.truetype(io.BytesIO(raw),int(pixels),index=face['index'],layout_engine=ImageFont.Layout.BASIC)
    if face['variation']:
        obj.set_variation_by_axes(face['variation'])
    return obj

_active={}
@lru_cache(maxsize=64)
def font(pixels,bold=False):
    if not _active:raise FontError('FONT_MISSING','请先确认所需文字和字体')
    f=_active['faces'][bool(bold)]
    return _load(f,_active['files'][f['path']],pixels)

def missing(text,bold=False):
    if not _active:raise FontError('FONT_MISSING','尚无有效字体')
    return _missing(_active['faces'][bool(bold)],text)

def info():
    if not _active:raise FontError('FONT_MISSING','尚无有效字体')
    return _active['info']

def family():return info()['family']

def _fit(rows,text):
    faces=(_face(rows,400),_face(rows,700))
    for f in faces:
        miss=_missing(f,text)
        if miss:return None,miss
    meta=[];files={}
    for face in faces:
        path=face['path']
        if path not in files:files[path]=path.read_bytes()
        raw=files[path]
        obj=_load(face,raw,24)
        actual,style=obj.getname()
        if actual.casefold() not in {n.casefold() for n in face['aliases']}:
            raise ValueError('family identity mismatch')
        meta.append(dict(family=face['family'],aliases=face['aliases'],index=face['index'],
                         file=path.name,weight=face['weight'],variation=face['variation'],
                         freetype_family=actual,freetype_style=style,bytes=len(raw),
                         sha256=hashlib.sha256(raw).hexdigest()))
    return (faces,files,meta),None

def select(text, explicit=None, declared=None, *, exclude=(), only=()):
    """Explicit lookup fails closed. File-declared fallback remains visible in the receipt."""
    font.cache_clear()
    _active.clear()
    if not isinstance(text,str):text='\n'.join(text)
    for field in (explicit,declared):
        if field is not None and (not isinstance(field,str) or not field.strip() or any(x in field for x in '"\n\r\t\x00')):
            raise FontError('INVALID_FONT','字体家族名无效')
    default=_names()[0]
    requested=(explicit or declared or default).strip()
    allowed={n.casefold() for n in only}
    denied={n.casefold() for n in exclude}
    shortcut=(os.name=='nt' and requested.casefold() in ('microsoft yahei','微软雅黑')
              and not allowed and not denied)
    families=_catalog(shortcut)
    if shortcut and 'Microsoft YaHei' not in families:
        shortcut=False
        families=_catalog()
    def match(name):
        return {v.casefold() for r in families[name] for v in r['aliases']}
    def rank(name):
        keys=match(name)
        priorities=(requested,)+_names()
        return (next((i for i,n in enumerate(priorities) if n.casefold() in keys),len(priorities)),name.casefold(),name)
    rejected=[]
    choices=[]
    for name in sorted(families,key=rank):
        keys=match(name)
        if denied&keys or (allowed and not allowed&keys):continue
        same=requested.casefold() in keys
        if explicit is not None and not same:continue
        try:
            selected,miss=_fit(families[name],text)
        except (OSError,ValueError,struct.error,AttributeError) as err:
            rejected.append(dict(family=name,error=type(err).__name__))
            continue
        if miss:
            rejected.append(dict(family=name,missing=miss,codepoint=f'U+{ord(miss):04X}'))
            continue
        faces,files,meta=selected
        real_bold=meta[1]['weight']>=600 and meta[1]['weight']>meta[0]['weight']
        result=dict(requested=requested,declared=declared,explicit=explicit,
            default=default,family=name,regular=meta[0],bold=meta[1],distinct_bold=real_bold,
            substituted=not same,reason=('matched' if same else 'requested unavailable or missing glyphs'),
            coverage='Unicode cmap',codepoints=len(set(text)-set('\n\r\t')),rejected=rejected[:12])
        # Honor valid explicit/declaration choices and prefer real bold when resolving alternatives.
        if not same and not real_bold:
            if not choices:choices.append((faces,files,result))
            continue
        choices=[(faces,files,result)]
        break
    if not choices and shortcut and explicit is None:
        # A default with insufficient glyphs must not prevent searching other fonts.
        return select(text,declared=declared,exclude=['Microsoft YaHei'])
    if not choices:
        missed=next((r for r in rejected if 'missing' in r),None)
        if missed:
            raise FontError('FONT_GLYPH_MISSING',f"缺少 {missed['missing']} ({missed['codepoint']})，请选择覆盖所需文字的已安装字体",
                            requested=requested,missing=missed['missing'],codepoint=missed['codepoint'],rejected=rejected[:12])
        raise FontError('FONT_MISSING',f'找不到有效的字体家族 {requested}，请指定系统中可用的字体',
                        requested=requested,rejected=rejected[:12])
    faces,files,result=choices[0]
    _active.update(faces=faces,files=files,info=result)
    return result
