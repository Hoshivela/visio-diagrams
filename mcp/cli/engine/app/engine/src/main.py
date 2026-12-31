"""Invoke with -I -B; inputs are file(s) or a directory, output must not exist."""
import sys,argparse,time
from pathlib import Path as P
sys.path.insert(0,str(P(__file__).resolve().parent))
from pipeline import setup,Run,elapsed
import pipeline
from monitor import write
def discover(roots):
 files=[]
 for v in roots:
  if v.is_file():files.append(v)
  elif v.is_dir():files+=sorted(v.glob('*.json'))
  else:raise ValueError('missing request')
 if not files:raise ValueError('empty request set')
 return files
def finish(out,entries):
 import report
 t=time.perf_counter()
 report.index(out,entries)
 ms=elapsed(t)
 write(out/'index.json',dict(report_ms=ms,entries=entries,formal='NOT_RUN'))
 write(out/'index-access.json',pipeline.LOGGER.snapshot())
if __name__=='__main__':
 ap=argparse.ArgumentParser()
 ap.add_argument('inputs',nargs='+',type=P);ap.add_argument('--core',type=P,required=True);ap.add_argument('--out',type=P,required=True)
 o=ap.parse_args();out=o.out.resolve();out.mkdir(parents=True)
 files=discover(o.inputs)
 setup(out,o.core,files[0].parent)
 records=[Run(out,o.core,f,f.stem,'复测','independent').execute() for f in files]
 finish(out,records)
 sys.exit(1 if any(x['outcome']=='FAIL' for x in records) else 0)
