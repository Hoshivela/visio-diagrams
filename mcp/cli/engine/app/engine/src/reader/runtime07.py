"""Interpreter discovery, optional process-local RSS and the private reader policy."""
import os,sys,hashlib,importlib.util,sysconfig
from pathlib import Path

def exception_trace():
    # Do not trigger traceback's implicit source-file lookups under the audit hook.
    import traceback
    kind,exc,tb=sys.exc_info()
    lines=['File %s line %d in %s'%(frame.f_code.co_filename,line,frame.f_code.co_name)
           for frame,line in traceback.walk_tb(tb)]
    return '\n'.join(lines+[kind.__name__+': '+str(exc)])

def norm(p):
    return os.path.normcase(os.path.realpath(os.path.abspath(os.fspath(p))))

def nested(p,base):
    return p==base or p.startswith(base+os.sep)

def libraries():
    # Trust only the selected interpreter's standard library and extension roots.
    paths={}
    for key in ('stdlib','platstdlib'):
        child=sysconfig.get_path(key)
        if child and os.path.isdir(child):paths[norm(child)]='stdlib'
    ext=sysconfig.get_config_var('DESTSHARED')
    if ext and os.path.isdir(ext):paths[norm(ext)]='extensions'
    for p in sys.path:
        if p and os.path.basename(p).lower() in ('lib-dynload','dlls') and os.path.isdir(p) and nested(norm(p),norm(sys.base_prefix)):
            paths[norm(p)]='extensions'
    return paths

def pillow_location():
    # -I controller locates its actual distribution (venv, system or system-site-packages).
    # No site directory is added to the child search path.
    from importlib.util import find_spec
    spec=find_spec('PIL')
    if not spec or not spec.origin:raise RuntimeError('Pillow unavailable in selected isolated interpreter')
    p=Path(spec.origin).resolve().parent
    if p.name!='PIL' or p.parent.name not in ('site-packages','dist-packages') or not (p/'__init__.py').is_file():
        raise RuntimeError('Untrusted Pillow source')
    return str(p)

_libs=None
_pil=None
_sampling=False

def setup_worker(code,pillow):
    global _libs,_pil
    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
        raise RuntimeError('Stage requires -I -B -S')
    _libs=libraries()
    if 'stdlib' not in _libs.values():raise RuntimeError('Interpreter standard library unavailable')
    sys.path[:]=[*map(str,code),*_libs]
    if not pillow:return
    p=Path(os.environ['VD07_PIL']).resolve()
    if p.name!='PIL' or p.parent.name not in ('dist-packages','site-packages') or not (p/'__init__.py').is_file():
        raise RuntimeError('Missing or invalid Pillow distribution')
    _pil=norm(p)
    class SelectedPillow:
        @staticmethod
        def find_spec(fullname,path=None,target=None):
            if fullname=='PIL':
                return importlib.util.spec_from_file_location('PIL',p/'__init__.py',submodule_search_locations=[str(p)])
    sys.meta_path.insert(0,SelectedPillow)

def path_id(p):
    return hashlib.sha256(os.fsencode(os.path.normcase(os.path.abspath(p)))).hexdigest()

def info():
    libs=_libs or libraries()
    return dict(os=sys.platform,python=sys.version.split()[0],implementation=sys.implementation.name,
                interpreter=os.path.basename(sys.executable),interpreter_path_sha256=path_id(sys.executable),
                venv_prefix=sys.prefix!=sys.base_prefix,base_prefix_sha256=path_id(sys.base_prefix),
                isolated=sys.flags.isolated,no_site=sys.flags.no_site,utf8=sys.flags.utf8_mode,
                libraries={name:path_id(p) for p,name in libs.items()},pillow_location_sha256=path_id(_pil) if _pil else None)

def sources():
    import fontset
    roots=dict(_libs or libraries())
    if _pil:roots[_pil]='PIL'
    for p in fontset.roots():
        roots[norm(p)]='fonts'
    return roots

def classify(roots,p):
    loc=norm(p)
    for root,tag in roots:
        if nested(loc,root):
            visible=tag+loc[len(root):].replace(os.sep,'/')
            if tag=='stdlib' and any(v in ('site-packages','dist-packages') for v in visible.lower().split('/')):
                return 'other','other/'+os.path.basename(loc)
            return tag,visible
    return 'other','other/'+os.path.basename(loc)

def sample():
    """Sample this process only. Never use cumulative RUSAGE_CHILDREN."""
    global _sampling
    result=dict(scope='process lifetime through snapshot',status='UNKNOWN',MiB=None)
    if os.environ.get('VD07_NO_SAMPLE')=='1':
        return dict(result,reason='sampling deliberately unavailable for experiment')
    try:
        _sampling=True
        if sys.platform=='win32':
            import ctypes as ct
            from ctypes import wintypes as wt
            class Memory(ct.Structure):
                _fields_=[('cb',wt.DWORD),('faults',wt.DWORD)]+[(k,ct.c_size_t) for k in 'peak working pp p pn n u up'.split()]
            query=ct.WinDLL('psapi',use_last_error=True).GetProcessMemoryInfo
            query.argtypes=(wt.HANDLE,ct.POINTER(Memory),wt.DWORD)
            query.restype=wt.BOOL
            m=Memory();m.cb=ct.sizeof(m)
            if not query(wt.HANDLE(-1),ct.byref(m),m.cb):raise OSError('GetProcessMemoryInfo')
            raw,unit,factor,method=m.peak,'bytes',1,'GetProcessMemoryInfo.PeakWorkingSetSize'
        elif sys.platform in ('linux','darwin'):
            import resource
            raw=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            unit,factor=('bytes',1) if sys.platform=='darwin' else ('KiB',1024)
            method='getrusage(RUSAGE_SELF).ru_maxrss'
        else:
            return dict(result,reason='unsupported resource source')
        if raw<=0:return dict(result,reason='no positive result')
        result.update(status='PASS',raw=raw,unit=unit,bytes_per_unit=factor,
                      MiB=round(raw*factor/(1024**2),3),method=method)
    except (OSError,ImportError,AttributeError,ValueError,TypeError,RuntimeError) as exc:
        result['reason']=type(exc).__name__
    finally:
        _sampling=False
    return result

def approved_dll(value):
    # DLL loads are allowed only for process-local Windows memory measurements.
    return bool(_sampling and sys.platform=='win32' and value.lower() in ('kernel32','psapi','kernel32.dll','psapi.dll'))

def font_access(event,p):
    return event in ('os.listdir','os.scandir') or (event=='open' and p.lower().endswith(('.ttf','.ttc','.otf','.otc')))

class ReaderGuard:
    def __init__(self,code,source,dest):
        self.events=[];self.denied=[];self.src=source
        roots=sources()
        roots.update({code:'reader',source:'input',dest:'output'})
        self.paths=sorted(roots.items(),key=lambda kv:-len(kv[0]))
        sys.addaudithook(self.observe)
    def show(self,p):
        return classify(self.paths,p)[1]
    def scrub(self,s):
        import re
        for p,tag in self.paths:
            s=re.sub(re.escape(p),'<'+tag+'>',s,flags=re.I)
        return re.sub(re.escape(os.getcwd()),'<cwd>',s,flags=re.I)
    def observe(self,event,args):
        if event in ('open','os.listdir','os.scandir','ctypes.dlopen'):
            if not args or isinstance(args[0],int):return
            value=os.fsdecode(args[0] or '.')
            mode=str(args[1]) if event=='open' else ''
            if event=='ctypes.dlopen':
                shown='dll/'+os.path.basename(value).lower();ok=approved_dll(value)
            else:
                tag,shown=classify(self.paths,value)
                writing=event=='open' and (any(c in mode for c in 'wax+') or bool(args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC)))
                ok=tag!='other' and (not writing or tag=='output')
                if tag=='fonts':ok=ok and font_access(event,value)
                if tag=='output' and event=='open':ok=ok and 'r' not in mode and writing
                if tag=='input':ok=ok and norm(value)==self.src and event=='open'
                if value.lower().endswith(('.vsdx','.vssx','.vsdm','.vss','.vssm','.vstx','.vstm')):
                    ok=ok and norm(value)==self.src
            row=[event,shown,mode,ok]
        elif event.startswith(('subprocess.','winreg.','socket.','os.exec','os.spawn','os.system','os.startfile','os.fork',
                               'os.mkdir','os.remove','os.rmdir','os.rename','os.link','os.symlink','os.chdir','os.chmod','os.truncate')):
            row=[event,'blocked','',False];ok=False
        else:return
        self.events.append(row)
        if not ok:
            self.denied.append(row)
            raise PermissionError('isolated reader: '+row[0]+' '+row[1])


# Natural canvas, in inches. Keep the raster calculation in sync with paint.draw.
MAX_SIDE_IN = 45
MAX_OUTPUT_PIXELS = 20_000_000
MAX_INITIAL_PIXELS = 64_000_000


def page_budget(sheet):
    """Validate actual PageSheet cell strings before writing or rendering."""
    import math

    def side(name):
        raw = sheet.get(name)
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f'PAGE_INVALID {name}: missing or nonnumeric') from None
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f'PAGE_INVALID {name}={value}: expected finite and positive')
        if value > MAX_SIDE_IN:
            raise ValueError(f'PAGE_SIDE {name}={value} in, limit={MAX_SIDE_IN} in')
        return value

    width, height = side('PageWidth'), side('PageHeight')
    for key in ('PageScale', 'DrawingScale'):
        if sheet.get(key) != '1':
            raise ValueError(f'PAGE_SCALE {key}={str(sheet.get(key))[:32]!r}, required=1')
    w, h = round(width * 216), round(height * 216)
    if min(w, h) < 1:
        raise ValueError(f'PAGE_INVALID raster={w}x{h}, minimum=1 pixel per side')
    output = w * h
    sample = 2 if output < 16_000_000 else 1
    initial = output * sample * sample
    if output > MAX_OUTPUT_PIXELS or initial > MAX_INITIAL_PIXELS:
        raise ValueError(f'PAGE_BUDGET raster={w}x{h}, output={output}/{MAX_OUTPUT_PIXELS}, '
                         f'sample={sample}, initial={initial}/{MAX_INITIAL_PIXELS}')
    return dict(width_in=width, height_in=height, width_px=w, height_px=h, dpi=216,
                output_pixels=output, sample=sample, initial_pixels=initial)
