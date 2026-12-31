"""Private I1.1 runtime exercise. Supports neither VSDX requests nor Office automation."""
import sys, os, time
ENTERED=time.time_ns()
START=time.perf_counter()
from pathlib import Path
import hashlib, importlib.util, json

APP=Path(__file__).resolve().parent
ROOT=APP.parent
RT=ROOT/'runtime'/'windows-x64'
LIB=RT/'Lib'
EXT=RT/'DLLs'
PIL=RT/'vendor'/'site-packages'/'PIL'
EXE=RT/'python.exe'
WIN=Path(os.environ['SystemRoot']).resolve()
FLAGS=['-I','-B','-S','-X','utf8']
def need(ok,text):
    if not ok:raise RuntimeError(text)
def ms():return round((time.perf_counter()-START)*1000,3)
def sha(b):return hashlib.sha256(b).hexdigest()
def identity(p):
    return sha(os.fsencode(os.path.normcase(os.path.abspath(p))))
def label(p):
    p=Path(p).resolve()
    for key,base in [('ROOT',ROOT),('SYSTEM32',WIN/'System32'),('WINSXS',WIN/'WinSxS')]:
        if p.is_relative_to(base):
            return key+'/'+p.relative_to(base).as_posix()
    return 'EXTERNAL/'+p.name
def safe(s):
    s=str(s)
    for k,v in [(ROOT,'<root>'),(os.environ.get('USERPROFILE'),'<user>'),(WIN,'<windows>')]:
        if k:s=s.replace(str(k),v)
    return s
def emit(path,obj):
    with path.open('x',encoding='utf8') as stream:
        json.dump(obj,stream,ensure_ascii=False,indent=1)
def preflight():
    flags=sys.flags
    need(sys.platform=='win32' and sys.maxsize>2**32 and sys.version_info[:3]==(3,14,3) and sys._is_gil_enabled(),'ARCH_OR_VERSION')
    need(flags.isolated and flags.no_site and flags.no_user_site and flags.dont_write_bytecode and flags.utf8_mode and flags.safe_path and flags.ignore_environment,'FLAGS')
    need(Path(sys.executable).resolve()==EXE and Path(sys.prefix).resolve()==RT==Path(sys.base_prefix).resolve(),'RUNTIME_ROOT')
    need('site' not in sys.modules and [Path(p).resolve() for p in sys.path]==[LIB,EXT],'PATH_INITIAL')
    need(not importlib.util.find_spec('PIL'),'UNEXPECTED_PIL')
    sums=(ROOT/'SHA256SUMS.txt').read_bytes()
    checked={}
    for line in sums.decode().splitlines():
        digest,name=line.split('  ',1)
        need(len(digest)==64 and name not in checked and not Path(name).anchor and '..' not in Path(name).parts,'INVALID_MANIFEST')
        checked[name]=digest
    names=set()
    for folder,dirs,items in os.walk(ROOT):
        for n in dirs+items:
            f=Path(folder)/n
            need(not f.is_symlink() and not f.is_junction(),'REPARSE_POINT '+n)
        for n in items:names.add((Path(folder)/n).relative_to(ROOT).as_posix())
    names.discard('SHA256SUMS.txt')
    missing=set(checked)-names
    extra=names-set(checked)
    if missing:raise RuntimeError('MISSING '+sorted(missing)[0]+' count='+str(len(missing)))
    if extra:raise RuntimeError('EXTRA '+sorted(extra)[0])
    for name,h in checked.items():
        need(sha((ROOT/name).read_bytes())==h,'DIGEST '+name)
    return dict(files=len(checked),manifest=sha(sums),ms=ms())

class PrivateImage:
    @staticmethod
    def find_spec(fullname,path=None,target=None):
        if fullname=='PIL':
            return importlib.util.spec_from_file_location('PIL',PIL/'__init__.py',submodule_search_locations=[str(PIL)])
def paths(role):
    import sysconfig
    initial=[label(p) for p in sys.path]
    need(Path(sysconfig.get_path('stdlib')).resolve()==LIB and sysconfig.get_config_var('SOABI')=='cp314-win_amd64','SYSCONFIG')
    sys.path[:]=[str(LIB),str(EXT)]
    passed=os.environ.pop('VD07_PIL',None)
    if role=='image':need(passed and Path(passed).resolve()==PIL,'PIL_HANDOFF')
    if role=='plain':need(not passed,'UNEXPECTED_HANDOFF')
    if role!='plain':sys.meta_path.insert(0,PrivateImage())
    spec=importlib.util.find_spec('PIL')
    if role=='plain':need(not spec,'PIL_LEAK')
    else:need(spec and Path(spec.origin).resolve()==PIL/'__init__.py','PRIVATE_PIL_NOT_FOUND')
    return dict(initial=initial,rebuilt=[label(p) for p in sys.path],stdlib=label(sysconfig.get_path('stdlib')),
                abi=sysconfig.get_config_var('SOABI'),site='site' in sys.modules,
                pil=label(spec.origin) if spec else None,external_vd07_ignored=role=='controller' and passed is not None)
def stdlib(folder):
    late=['zipfile','pyexpat','_lzma','_elementtree','PIL']
    present=[k for k in late if k in sys.modules]
    need(not present,'IMPORT_ALREADY_CACHED '+repr(present))
    import zipfile, pyexpat, ctypes, lzma, zlib, ssl, bz2
    import xml.etree.ElementTree as ET
    data='<消息>文件往返 Ω</消息>'.encode('utf8')
    p=folder/'probe.zip'
    with zipfile.ZipFile(p,'x',compression=zipfile.ZIP_DEFLATED) as z:z.writestr('中文.xml',data)
    with zipfile.ZipFile(p) as z:
        back=z.read('中文.xml');need(z.testzip() is None and data==back and ET.fromstring(back).text=='文件往返 Ω','ZIP_XML')
    need(all(lib.decompress(lib.compress(data))==data for lib in (lzma,zlib,bz2)),'CODECS')
    need(ctypes.windll.kernel32.GetCurrentProcessId()==os.getpid(),'ctypes pid')
    return dict(not_cached=late,sha256=sha(back),ssl=ssl.OPENSSL_VERSION,zlib=zlib.ZLIB_RUNTIME_VERSION,
                expat=pyexpat.EXPAT_VERSION,xml='PASS',file='probe.zip',roundtrip=True)
def font_png(folder,bad):
    loc=APP/'paint11.py'
    spec=importlib.util.spec_from_file_location('paint11',loc)
    mod=importlib.util.module_from_spec(spec);sys.modules['paint11']=mod;spec.loader.exec_module(mod)
    measured=mod.measure(folder,bad)
    need(measured['pillow']=='12.2.0' and measured['png']['equal'] and measured['status']=='PASS','IMAGE_FAIL')
    return measured
def module_snapshot():
    result={}
    for k,m in list(sys.modules.items()):
        spec=getattr(m,'__spec__',None);origin=getattr(spec,'origin',None)
        f=getattr(m,'__file__',None)
        record={'origin':origin if origin in ('built-in','frozen',None) else label(origin),'file':label(f) if f else None}
        for v in record.values():
            if v and v not in ('built-in','frozen'):
                need(v.startswith(('ROOT/runtime/windows-x64/Lib/','ROOT/runtime/windows-x64/DLLs/','ROOT/runtime/windows-x64/vendor/site-packages/PIL/','ROOT/app/')),'MODULE_ESCAPE '+k+' '+v)
        if k=='PIL' or k.startswith('PIL.'):
            need(f and Path(f).resolve().is_relative_to(PIL),'PIL_ESCAPE '+k)
        result[k]=record
    return result
def native_snapshot(role):
    from ctypes import WinDLL,byref,create_unicode_buffer,Structure,sizeof,c_size_t,c_void_p
    from ctypes.wintypes import DWORD,HMODULE,HANDLE
    ps=WinDLL('psapi',use_last_error=True);h=HANDLE(-1)
    class Memory(Structure):
        _fields_=[('cb',DWORD),('fault',DWORD)]+[(s,c_size_t) for s in 'peak ws pp p pnp np file filepeak'.split()]
    metrics=Memory();metrics.cb=sizeof(metrics)
    size=round(metrics.peak/1048576,3) if ps.GetProcessMemoryInfo(h,byref(metrics),metrics.cb) else None
    handles=(HMODULE*1024)();required=DWORD()
    need(ps.EnumProcessModules(h,handles,sizeof(handles),byref(required)) and 0<required.value<=sizeof(handles),'ENUM_DLL')
    loaded={}
    for ptr in handles[:required.value//sizeof(HMODULE)]:
        buf=create_unicode_buffer(32768)
        need(0<ps.GetModuleFileNameExW(h,HMODULE(ptr),buf,len(buf))<len(buf),'DLL_PATH')
        f=Path(buf.value).resolve();tag=label(f)
        need(not tag.startswith('EXTERNAL/'),'DLL_ESCAPE '+tag)
        if f.name.lower() in ('vcruntime140.dll','vcruntime140_1.dll'):
            system=create_unicode_buffer(32768)
            need(WinDLL('kernel32').GetSystemDirectoryW(system,len(system)) and f==Path(system.value)/f.name,'VC_ESCAPE')
            ver=WinDLL('version')
            blob=create_unicode_buffer(ver.GetFileVersionInfoSizeW(str(f),None))
            from ctypes import POINTER,cast
            addr=c_void_p()
            need(ver.GetFileVersionInfoW(str(f),0,len(blob),blob) and ver.VerQueryValueW(blob,chr(92),byref(addr),byref(required)) and required.value>=52,'VC_INFO')
            info=cast(addr,POINTER(DWORD))
            need(info[0]==0xfeef04bd and info[2]>>16==14 and (info[2]&65535,info[3]>>16)>=(44,35211),'VC_VERSION')
        elif f.suffix.lower() in ('.exe','.pyd') or f.name.lower().startswith(('python','libssl','libcrypto','libffi','vcruntime')):
            need(f.is_relative_to(RT),'PRIVATE_DLL_ESCAPE '+tag)
        loaded[tag]=sha(f.read_bytes())
    names={Path(n).name.lower() for n in loaded}
    need({'python.exe','python314.dll','_ctypes.pyd','_elementtree.pyd','pyexpat.pyd','_lzma.pyd'}<=names,'NATIVE_MODULE_MISSING')
    if role!='plain':need({'_imaging.cp314-win_amd64.pyd','_imagingft.cp314-win_amd64.pyd'}<=names,'PIL_NATIVE')
    return loaded,size
def snapshot(role,rec):
    native,peak=native_snapshot(role)
    mods=module_snapshot()
    need(role!='plain' or (not any(m=='PIL' or m.startswith('PIL.') for m in mods) and not importlib.util.find_spec('PIL')),'PIL_VISIBLE')
    rec.update(entered_ns=ENTERED,version=sys.version,arch='x64',executable=label(sys.executable),prefix=label(sys.prefix),
               base_prefix=label(sys.base_prefix),path_id=identity(sys.executable),flags=str(sys.flags),
               executable_sha=sha(EXE.read_bytes()),peak_MiB=peak,native=native,modules=mods,elapsed_ms=ms())
def safe_out(p):
    p=p.resolve()
    need(not p.is_relative_to(ROOT) and not ROOT.is_relative_to(p),'OUTPUT_OVERLAP')
    return p
def worker(role,out,job,action):
    folder=out/role
    rec=dict(role=role,pid=os.getpid(),parent=os.getppid(),id=job)
    stage='preflight'
    try:
        need(role in ('plain','image') and folder.is_dir() and (out/'work').is_dir(),'WORKER_INPUT')
        rec['integrity']=preflight()
        stage='paths';rec['paths']=paths(role)
        if action=='timeout':time.sleep(60)
        if action=='crash':os._exit(73)
        stage='stdlib';rec['standard']=stdlib(folder)
        if role=='image':
            stage='font_png';rec['paint']=font_png(folder,False)
        stage='sources';snapshot(role,rec)
        emit(out/(role+'.json'),dict(rec,status='PASS'))
        print(job,role,'PASS');return 0
    except Exception as exc:
        print('FAIL worker',role,stage,safe(exc));return 31
def child(role,out,job,action):
    import subprocess
    cwd=out/'work';(out/role).mkdir()
    env={n:os.environ[n] for n in ('SystemRoot','WINDIR') if n in os.environ}
    env.update(PATH=str(WIN/'System32'),TEMP=str(cwd),TMP=str(cwd),TMPDIR=str(cwd))
    if role=='image':env['VD07_PIL']=str(PIL)
    cmd=[str(EXE),*FLAGS,str(APP/'check.py'),'--worker',role,str(out),job,action]
    launched_ns=time.time_ns()
    start=time.perf_counter();timeout=2 if action=='timeout' else 45
    p=subprocess.Popen(cmd,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    expired=False
    try:raw=p.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        expired=True;p.kill();raw=p.communicate()[0]
    finally:
        if p.poll() is None:p.kill()
        p.wait()
    return dict(launched_ns=launched_ns,pid=p.pid,role=role,parent=os.getpid(),argv=['ROOT/runtime/windows-x64/python.exe',*FLAGS,'ROOT/app/check.py','--worker',role,'<out>',job,action],
                env_keys=sorted(env),timeout=timeout,expired=expired,reaped=p.returncode is not None,exit=p.returncode,
                stdout=safe(raw.decode('utf8','replace')),wall_ms=round((time.perf_counter()-start)*1000,3))

def main():
    if sys.argv[1:2]==['--worker']:
        return worker(sys.argv[2],safe_out(Path(sys.argv[3])),*sys.argv[4:])
    job=os.urandom(12).hex()
    out=None;work=None;code=10;stage='preflight'
    rec=dict(id=job,role='controller',pid=os.getpid(),parent=os.getppid(),children=[])
    try:
        rec['integrity']=preflight()
        stage='paths';rec['paths']=paths('controller')
        code=12;stage='output'
        args=sys.argv[1:];opts={}
        while args:
            need(len(args)>=2 and args[0] in ('--out','--exercise') and args[0] not in opts and args[1], 'USAGE SelfCheck.cmd --out "new directory"')
            opts[args[0]]=args[1];args=args[2:]
        exercise=opts.get('--exercise','none')
        need(exercise in ('none','font','timeout','crash'),'UNKNOWN_EXERCISE')
        dest=safe_out(Path(opts['--out']) if '--out' in opts else Path(os.environ['LOCALAPPDATA'])/'visio-diagrams'/'I1.1'/job)
        try:dest.mkdir(parents=True,exist_ok=False)
        except FileExistsError:raise RuntimeError('OUTPUT_EXISTS')
        out=dest
        print('Output:',out,flush=True)
        work=out/'work';work.mkdir()
        for k in ('TMP','TEMP','TMPDIR'):os.environ[k]=str(work)
        os.environ['PATH']=str(WIN/'System32')
        code=13;stage='standard'
        folder=out/'controller';folder.mkdir()
        rec['standard']=stdlib(folder)
        import shutil
        code=14;stage='font_png'
        rec['paint']=font_png(folder,exercise=='font')
        stage='native';code=15;snapshot('controller',rec)
        for role in ('plain','image'):
            stage=role;code=16
            action=exercise if role=='image' else 'none'
            c=child(role,out,job,action);rec['children'].append(c)
            if c['expired']:code=17;raise RuntimeError('WORKER_TIMEOUT')
            if c['exit']:code=18;raise RuntimeError('WORKER_EXIT '+str(c['exit'])+' '+c['stdout'][-240:])
            r=json.loads((out/(role+'.json')).read_bytes())
            need(r['id']==job and r['parent']==os.getpid() and r['pid']==c['pid'] and r['status']=='PASS','WORKER_IDENTITY')
            need(r['path_id']==rec['path_id'] and r['integrity']['manifest']==rec['integrity']['manifest'],'SOURCE_CHANGED')
            if role=='image':
                a,b=rec['paint'],r['paint']
                rec['png_comparison']=dict(encoded_equal=a['png']['sha256']==b['png']['sha256'],
                   pixels_equal=a['png']['pixel_sha256']==b['png']['pixel_sha256'],faces_equal=a['faces']==b['faces'])
                need(rec['png_comparison']['pixels_equal'] and rec['png_comparison']['faces_equal'],'GEOMETRY_OR_PIXELS')
        stage='cleanup';code=19
        shutil.rmtree(work);work=None
        rec.update(status='PASS',elapsed_ms=ms(),clean=True)
        stage='receipt'
        emit(out/'controller.json',rec)
        receipt=dict(id=job,status='PASS',timing_ms=ms(),manifest=rec['integrity']['manifest'],
            artifacts={p.relative_to(out).as_posix():sha(p.read_bytes()) for p in out.rglob('*') if p.is_file()})
        emit(out/'SUCCESS.part',receipt)
        (out/'SUCCESS.part').rename(out/'SUCCESS.json')
        print('PASS  CPython 3.14.3 x64 / Pillow 12.2.0 / '+str(rec['paint']['freetype'])+' FreeType')
        print('See SUCCESS.json and controller\\sample.png')
        return 0
    except Exception as e:
        rec.update(stage=stage,status='FAIL',code=code,error=safe(e),elapsed_ms=ms())
        if work and work.is_dir():
            try:
                import shutil
                shutil.rmtree(work)
            except OSError as err:rec['cleanup_error']=safe(err)
        rec['clean']=work is None or not work.exists()
        if out is not None:
            try:emit(out/'FAILURE.json',rec)
            except OSError:pass
        print('FAIL',stage,rec['error'],'exit',code)
        return code
if __name__=='__main__':sys.exit(main())
