"""Thin launch boundary for the sealed main.py. Does not implement diagram logic."""
import time,sys,os
START=time.perf_counter()
ENTER=time.time_ns()
from pathlib import Path
import json,runpy,hashlib
APP=Path(__file__).resolve().parent
ROOT=APP.parent
MAIN=APP/'engine/src/main.py'
def main():
    for k in list(os.environ):
        if k.upper().startswith(('PYTHON','VD07_','PIP_','VIRTUAL_ENV','CONDA_')):os.environ.pop(k)
    run=os.urandom(12).hex()
    stage='integrity'
    try:
        pre=runpy.run_path(str(APP/'check.py'),run_name='_local_check')
        t=time.perf_counter()
        verified=pre['preflight']()
        verified.update(preflight_ms=round((time.perf_counter()-t)*1000,3),entered_ns=ENTER,
                        startup_ms=round((time.perf_counter()-START)*1000,3),pid=os.getpid(),
                        path_id=pre['identity'](sys.executable),id=run)
        paths=pre['paths']('controller')
        verified['paths']=paths
        print('I12_PREFLIGHT '+json.dumps(verified),flush=True)
        stage='arguments'
        if len(sys.argv)!=4 or sys.argv[2]!='--out' or not sys.argv[1] or not sys.argv[3]:
            raise ValueError('Usage: Draw.cmd "request.json or directory" --out "new directory"')
        req=Path(sys.argv[1]).resolve(strict=True)
        stage='output'
        out=pre['safe_out'](Path(sys.argv[3]))
        if out.exists():raise FileExistsError('OUTPUT_OCCUPIED')
        stage='input'
        if req.is_relative_to(ROOT):raise ValueError('Use an external request')
        files=sorted(req.glob('*.json')) if req.is_dir() else [req]
        if not files:raise ValueError('EMPTY_INPUT no JSON requests')
        for p in files:
            if not p.is_file() or p.suffix.lower()!='.json' or p.is_symlink() or p.resolve().parent!=p.parent:
                raise ValueError('EXPECTED_REQUEST_JSON')
            try:json.loads(p.read_bytes())
            except (ValueError,UnicodeError) as err:raise ValueError('INVALID_JSON '+p.name+' '+str(err)) from err
        stage='engine'
        sys.argv=[str(MAIN),str(req),'--core',str(APP/'core'),'--out',str(out)]
        try:runpy.run_path(str(MAIN),run_name='__main__')
        except SystemExit as ex:
            if ex.code:
                print('FAIL engine exit',ex.code,'Check index.json and job failure.json',flush=True)
                return ex.code
        print('Offline results: '+str(out/'review.html'))
        print('Visual review pending. Native verification and formal delivery NOT_RUN.')
        return 0
    except FileExistsError:
        print('FAIL OUTPUT_OCCUPIED',run,flush=True);return 12
    except Exception as exc:
        detail=str(exc)
        for p,r in [(str(ROOT),'<program>'),(os.environ.get('USERPROFILE'),'<profile>')]:
            if p:detail=detail.replace(p,r)
        print('FAIL',stage,type(exc).__name__,detail,run,flush=True)
        return {'integrity':10,'arguments':11,'input':13,'output':12}.get(stage,14)
if __name__=='__main__':sys.exit(main())
