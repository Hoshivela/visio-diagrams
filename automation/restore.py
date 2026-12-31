"""Build-only runtime assembly. Restore the pinned Windows runtime into a new staging directory."""
from pathlib import Path
from urllib.request import urlopen
from urllib.parse import urlparse
import argparse,hashlib,json,zipfile,io,tempfile,os
D=Path(__file__).resolve().parent
sha=lambda b:hashlib.sha256(b).hexdigest()
def require(test,msg):
    if not test:raise ValueError(msg)
def fetch(url,host,limit):
    require(urlparse(url).scheme=='https' and urlparse(url).hostname==host,'wrong origin')
    with urlopen(url,timeout=90) as r:
        u=urlparse(r.geturl())
        require(u.scheme=='https' and u.hostname==host,'unexpected redirect')
        data=r.read(limit+1)
    require(len(data)<=limit,'size')
    return data
def obtain(entry,local):
    name=entry['name']
    require(Path(name).name==name and name not in ('.','..'),'filename')
    if local:
        data=(local/name).read_bytes()
    elif 'metadata' in entry:
        meta=json.loads(fetch(entry['metadata'],'pypi.org',8000000))
        candidates=[s for s in meta['urls'] if s['filename']==name and s['digests']['sha256']==entry['sha256'] and not s.get('yanked')]
        require(len(candidates)==1,'wheel identity')
        data=fetch(candidates[0]['url'],'files.pythonhosted.org',64000000)
    else:
        data=fetch(entry['url'],'www.python.org',64000000)
    require(sha(data)==entry['sha256'],'digest mismatch '+name)
    print(name,sha(data),flush=True)
    return data
def members(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(sum(x.file_size for x in z.infolist())<250000000,'expanded size')
        for item in z.infolist():
            if not item.is_dir():yield item.filename,z.read(item)
def assemble(embed,wheel):
    out={}
    def add(k,b):
        require(k not in out and not any(part in ('','.','..') for part in k.split('/')) and ':' not in k and chr(92) not in k,'unsafe path or duplicate '+k)
        out[k]=b
    for k,v in members(embed):
        if k=='python314.zip':
            for n,b in members(v):add('Lib/'+n,b)
        elif k=='python314._pth':add(k,b'Lib\r\nDLLs\r\n')
        elif k.endswith('.pyd'):add('DLLs/'+k,v)
        else:add(k,v)
    for n,b in members(wheel):add('vendor/site-packages/'+n,b)
    return out
def validate(out,ref):
    diff=sorted(k for k in set(out)|set(ref) if k not in out or sha(out[k])!=ref.get(k))
    require(not diff and len(out)==715 and len({n.casefold() for n in out})==715,'runtime diff '+str(diff[:15]))
def strip_vc(data,spec):
    for name in ('vcruntime140.dll','vcruntime140_1.dll'):
        require([k for k in data if k.split('/')[-1].lower()==name]==[name]
                and sha(data[name])==spec['excluded'][name],'VC input mismatch '+name)
        del data[name]

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--archives',type=Path,help='exact predownloaded inputs, no network fallback')
    a=p.parse_args()
    spec=json.loads((D/'runtime.lock.json').read_bytes())
    require(sha((D/'runtime.lock.json').read_bytes())=='2bc14145506b6fe4f1dbd277f3e6ff4ad84ed67896f5a0aef6d0b72170518d72','unexpected runtime lock')
    source=json.loads((D.parent/'mcp/cli/engine/sources.json').read_bytes())
    require(spec['sources']==source['sources'] and spec['platform']==source['platform']=='windows-x64' and spec['python']=='3.14.3' and spec['pillow']=='12.2.0','source identity')
    out=a.out.resolve()
    require(not out.is_relative_to(D.parent),'stage outside checkout')
    require(not out.exists() and out.parent.is_dir(),'use a new output with an existing parent')
    data=assemble(*(obtain(x,a.archives) for x in spec['sources']))
    target_name = 'vendor/site-packages/PIL/_avif.cp314-win_amd64.pyd'
    record = 'vendor/site-packages/pillow-12.2.0.dist-info/RECORD'
    row = b'PIL/_avif.cp314-win_amd64.pyd,sha256=yTS9VDVXOdr_ABylFvVmzpQs8C52tLFydWigJUJiWhc,7892992\n'
    require(len(data) == 718 and target_name in data and sha(data[target_name]) == spec['excluded'][target_name], 'AVIF input mismatch')
    require(sha(data[record]) == spec['originalRecord'] and data[record].count(row) == 1, 'wheel RECORD mismatch')
    del data[target_name]
    data[record] = data[record].replace(row, b'')
    strip_vc(data,spec)
    validate(data,spec['files'])
    with tempfile.TemporaryDirectory(dir=out.parent) as td:
        tree=Path(td)/'windows-x64';tree.mkdir()
        for n,b in data.items():
            path=tree/n;path.parent.mkdir(parents=True,exist_ok=True)
            with path.open('xb') as f:f.write(b)
        validate({k.relative_to(tree).as_posix():k.read_bytes() for k in tree.rglob('*') if k.is_file()},spec['files'])
        require(not out.exists(),'output exists')
        tree.rename(out)
    print('RUNTIME_MATCH',len(data))
if __name__=='__main__':main()
