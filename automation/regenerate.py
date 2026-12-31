"""Explicit maintainer action. CI only reads and checks these generated files."""
import argparse, re, shutil, subprocess, sys, tempfile
from pathlib import Path
A = Path(__file__).resolve().parent
ROOT = A.parent
sys.path.insert(0, str(ROOT))
import build

def refresh(src):
    cli = src/'mcp/cli'
    engine = cli/'engine'
    (engine/build.SUMS).write_bytes(build.sums(build.files(engine)))
    digest = build.sha((engine/build.SUMS).read_bytes())
    path = cli/'cli.py'
    raw, count = re.subn(rb"(?m)^MANIFEST = '[a-f0-9]{64}'(?=\r?$)",
                         ("MANIFEST = '"+digest+"'").encode(), path.read_bytes())
    build.check(count == 1, 'one literal CLI pin required')
    path.write_bytes(raw)
    (cli/build.SUMS).write_bytes(build.sums(build.files(cli)))
    (src/'rules/cli.sha256').write_bytes(build.sums({'cli/'+k:v for k,v in build.files(cli).items()}))
    print('engine pin', digest)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--archives',type=Path,required=True)
    ap.add_argument('--output',type=Path,required=True)
    args = ap.parse_args()
    out = args.output.resolve()
    build.check(not out.exists() and not out.is_relative_to(ROOT),'new output outside source required')
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        src = Path(temp)/'src'
        shutil.copytree(ROOT,src,ignore=shutil.ignore_patterns('.git'),symlinks=True)
        build.files(src)
        rt = src/'mcp/cli/engine/runtime'
        rt.mkdir()
        subprocess.run([sys.executable,'-I','-B',A/'restore.py','--out',rt/'windows-x64','--archives',args.archives],check=True)
        refresh(src)
        subprocess.run(['pwsh','-NoProfile','-File',src/'build.ps1','-Output',out,'-PrepareLock'],check=True)
        shutil.copyfile(out/'proposed-lock.json',src/'release-lock.json')
        shutil.rmtree(rt)
        (src/build.SUMS).write_bytes(build.sums(build.files(src)))
        for n in ['mcp/cli/engine/SHA256SUMS.txt','mcp/cli/cli.py','mcp/cli/SHA256SUMS.txt',
                  'rules/cli.sha256','release-lock.json',build.SUMS]:
            shutil.copyfile(src/n,ROOT/n)

if __name__ == '__main__':
    main()
