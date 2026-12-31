"""Build and inspect a Windows offline installer without installing it."""
import argparse, json, os, platform, shutil, subprocess, sys, tempfile, zipfile, zlib
from pathlib import Path
A = Path(__file__).resolve().parent
ROOT = A.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(A))
import build
from restore import validate, require, sha

def inventory(folder):
    return {n:b for n,b in build.files(folder).items() if n != build.SUMS}

def stage(src, archives):
    entries = (ROOT/build.SUMS).read_text('utf8').splitlines()
    names = [line.split('  ',1)[1] for line in entries]
    for item in ROOT.iterdir():
        if item.name == '.git':
            continue
        require(not item.is_symlink() and not item.is_junction(), 'redirect')
        if item.is_dir():
            shutil.copytree(item,src/item.name,symlinks=True,
                            ignore=reject_redirects)
        else:
            shutil.copyfile(item,src/item.name)
    files = inventory(src)
    from preflight import names as check_names, pin
    check_names(files)
    require(not (src/'mcp/cli/engine/runtime').exists(),'runtime in checkout')
    require(sorted(files)==names and build.sums(files)==(src/build.SUMS).read_bytes(),'source manifest')
    spec = json.loads((A/'runtime.lock.json').read_bytes())
    deny = set(spec['files'].values()) | set(spec['excluded'].values()) | {spec['originalRecord']} | {s['sha256'] for s in spec['sources']}
    for n,b in files.items():
        require(not b or (sha(b) not in deny and not b.startswith((b'MZ',b'PK\x03\x04',b'version https://git-lfs')) and not zipfile.is_zipfile(src/n)), 'unexpected binary '+n)
    target = src/'mcp/cli/engine/runtime/windows-x64'
    target.parent.mkdir()
    args = ['--archives',str(archives)] if archives else []
    subprocess.run([sys.executable,'-I','-B',A/'restore.py','--out',target,*args],check=True)
    layers(src)
    pin(build.files(src/"mcp/cli"))
    lock = json.loads((src/'release-lock.json').read_bytes())
    for n,h in lock['inputs'].items():
        require(sha((src/n).read_bytes())==h,'lock input '+n)
    return lock

def reject_redirects(folder,names):
    for n in names:
        p = Path(folder)/n
        require(not p.is_symlink() and not p.is_junction(),'redirect '+n)
    return []

def layers(src):
    cli = src/'mcp/cli'
    engine = cli/'engine'
    validate(build.files(engine/'runtime/windows-x64'),json.loads((A/'runtime.lock.json').read_bytes())['files'])
    for d,count in [(engine,901),(cli,906)]:
        data = inventory(d)
        require(len(data)==count and build.sums(data)==(d/build.SUMS).read_bytes(),'layer '+d.name)
    data = {'cli/'+n:b for n,b in build.files(cli).items()}
    require(len(data)==907 and build.sums(data)==(src/'rules/cli.sha256').read_bytes(),'cli rules')
    print('MATCH 715 901 906 907')

def inspect(src,out,lock):
    require(json.loads((out/'verified-lock.json').read_bytes())==lock,'verified lock')
    media = out/build.MEDIA
    m = out/'media'
    with zipfile.ZipFile(media) as z:
        require(sorted(z.namelist())==sorted(['Setup.exe',build.GUIDE,'许可说明.txt',build.SUMS]),'media members')
        z.extractall(m)
    require(build.sums(inventory(m))==(m/build.SUMS).read_bytes(),'media sums')
    for n,p in [('Setup.exe',out),(build.GUIDE,src)]:
        require((m/n).read_bytes()==(p/n).read_bytes(),n)
    ps = 'pwsh'
    subprocess.run([ps,'-NoProfile','-NonInteractive','-File',A/'resources.ps1',m],check=True)
    for n in ('frozen','tools'):
        raw = (m/n).read_bytes()
        require(raw==(out/lock[n]['name']).read_bytes() and sha(raw)==lock[n]['sha256'],n)
    product = m/'payload'
    with zipfile.ZipFile(m/'frozen') as z:
        require(len(z.namelist())==len(set(z.namelist()))==914,'payload count')
        z.extractall(product)
    require(inventory(product)==build.files(src/'mcp') and build.sums(inventory(product))==(product/build.SUMS).read_bytes(),'payload')
    engine = product/'cli/engine'
    license_paths = ['licenses/Core.txt','runtime/windows-x64/LICENSE.txt',
                     'runtime/windows-x64/vendor/site-packages/pillow-12.2.0.dist-info/licenses/LICENSE']
    notices = '\n\n'.join('payload/cli/engine/'+n+'\n\n'+(engine/n).read_text('utf-8-sig') for n in license_paths)
    require((m/'许可说明.txt').read_text('utf-8-sig')==notices and (engine/license_paths[0]).read_bytes().startswith((src/'LICENSE').read_bytes()),'notices')
    os.environ['PATH'] = str(Path(os.environ['WINDIR'])/'System32')
    tools = build.discover(product,m,lock['identity']['candidate'])
    require(len(tools['tools'])==6 and tools==json.loads((m/'tools').read_bytes()),'MCP')
    print('named resources, payload, notices, embedded MCP initialize + tools/list MATCH', [t['name'] for t in tools['tools']])
    print((out/'built.json').read_text('utf8'))
    return media

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output',type=Path)
    parser.add_argument('--archives',type=Path)
    args = parser.parse_args()
    dest = args.output.resolve()
    require(not dest.exists() and not dest.is_relative_to(ROOT) and dest.parent.is_dir(),'new external output required')
    print(sys.version,platform.machine(),zlib.ZLIB_RUNTIME_VERSION)
    require(sys.version_info[:3]==(3,14,3) and sys.maxsize>2**32 and platform.machine().upper()=='AMD64' and zlib.ZLIB_RUNTIME_VERSION=='1.3.1.zlib-ng','toolchain')
    with tempfile.TemporaryDirectory(dir=dest.parent,prefix='stage-') as temp:
        work = Path(temp)
        src,out = work/'src',work/'out'
        src.mkdir()
        lock = stage(src,args.archives)
        subprocess.run(['pwsh','-NoProfile','-File',src/'build.ps1','-Output',out],check=True)
        media = inspect(src,out,lock)
        ready = work/'verified'
        ready.mkdir()
        target = ready/'visio-diagrams-2.6.0-windows-x64-offline.zip'
        shutil.copyfile(media,target)
        require(target.read_bytes()==media.read_bytes(),'copy')
        (ready/build.SUMS).write_bytes(build.sums(inventory(ready)))
        ready.rename(dest)

if __name__=='__main__':
    main()
