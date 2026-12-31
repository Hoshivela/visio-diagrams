"""Offline Windows build. Preparation emits a proposal only. Normal builds never refresh pins."""
import argparse
import hashlib
import json
import queue
import re
import stat
import subprocess
import threading
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent
PAYLOAD = ROOT/'mcp'
INSTALL = ROOT/'installer'
RULES = ROOT/'rules'
UNITS = ['Package.cs', 'Store.cs', 'Hosts.cs', 'Window.cs', 'Vc.cs']
MODULES = {'mcp_server.py', 'direct_draw.py', 'batch_draw.py', 'cli_bridge.py', 'delivery.py', 'README.md'}
GUIDE = '使用说明.txt'
SUMS = 'SHA256SUMS.txt'
MEDIA = 'visio-diagrams-2.6.0-windows-x64-offline.zip'


def check(ok, message):
    if not ok:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def describe(path):
    return dict(name=path.name, bytes=path.stat().st_size, sha256=sha(path.read_bytes()))


def save(path, data):
    with path.open('xb') as f:
        f.write((json.dumps(data, indent=2, ensure_ascii=False)+'\n').encode())


def files(root):
    items = {}
    for p in root.rglob('*'):
        check(not p.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT, 'redirected path')
        if p.is_file():
            items[p.relative_to(root).as_posix()] = p.read_bytes()
    return items


def sums(items):
    return ''.join(sha(items[k])+'  '+k+'\n' for k in sorted(items) if k != SUMS).encode()


def pack(path, data):
    check(SUMS not in data, 'unexpected input manifest')
    data[SUMS] = sums(data)
    with zipfile.ZipFile(path, 'x') as z:
        for k in sorted(data):
            entry = zipfile.ZipInfo(k, (2026,12,24,0,0,0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            z.writestr(entry, data[k], compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(path) as z:
        check(z.namelist() == sorted(data) and all(z.read(k) == v for k,v in data.items()), 'ZIP mismatch')


def discover(product, out, version):
    work = out/'probe'
    work.mkdir()
    argv = [str(product/'cli/engine/runtime/windows-x64/python.exe'), '-I','-B','-S','-X','utf8',
            str(product/'mcp_server.py'), '--workspace', str(work)]
    inbox = queue.Queue()
    with (out/'discovery-stderr.log').open('xb') as log:
        proc = subprocess.Popen(argv, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
        def pump():
            for line in proc.stdout:
                inbox.put(line)
            inbox.put(None)
        threading.Thread(target=pump, daemon=True).start()
        def send(method, params, num=None):
            msg = dict(jsonrpc='2.0', method=method, params=params)
            if num:
                msg['id'] = num
            raw = (json.dumps(msg)+'\n').encode()
            with (out/'requests.jsonl').open('ab') as dst:
                dst.write(raw)
            proc.stdin.write(raw)
            proc.stdin.flush()
            if num:
                answer = inbox.get(timeout=40)
                check(answer, 'MCP closed stdout')
                with (out/'responses.jsonl').open('ab') as dst:
                    dst.write(answer)
                obj = json.loads(answer)
                check(obj['id']==num and obj['jsonrpc']=='2.0', 'MCP id')
                return obj['result']
        try:
            hello = send('initialize', dict(clientInfo=dict(name='build',version=version),
                         capabilities={},protocolVersion='2025-06-18'), 1)
            check(hello['protocolVersion']=='2025-06-18' and
                  hello['serverInfo']==dict(name='visio-diagrams',version=version), 'MCP identity')
            send('notifications/initialized', {})
            tools = send('tools/list', {}, 2)
        finally:
            proc.stdin.close()
            try:
                proc.wait(12)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
    check(proc.returncode==0 and not (out/'discovery-stderr.log').stat().st_size, 'MCP exit or stderr')
    return tools


def descriptions(a,b,path='$'):
    check(type(a)==type(b), 'type '+path)
    if isinstance(a,dict):
        check(a.keys()==b.keys(), 'fields '+path)
        for k in a:
            yield from descriptions(a[k], b[k], path+'.'+k)
    elif isinstance(a,list):
        check(len(a)==len(b), 'length '+path)
        for n,(x,y) in enumerate(zip(a,b)):
            yield from descriptions(x,y,f'{path}[{n}]')
    elif a!=b:
        check(path.endswith('.description') and isinstance(b,str) and b.strip(), 'contract '+path)
        yield dict(path=path, before=a, after=b)


def prepare(out):
    ident = json.loads((ROOT/'version.json').read_bytes())
    v, num = ident['candidate'], ident['assembly']
    check(re.fullmatch(r'2\.6\.0',v) and re.fullmatch(r'2\.6\.0\.4',num),'version format')
    check(ET.parse(INSTALL/'setup.manifest').find('{*}assemblyIdentity').get('version')==num,'manifest version')
    data = files(PAYLOAD)
    cli = {k:raw for k,raw in data.items() if k.startswith('cli/')}
    check(set(data)-cli.keys()==MODULES and len(cli)==907 and sums(cli)==(RULES/'cli.sha256').read_bytes(),
          'payload inventory or frozen files changed')
    check(v.encode() in data['README.md'] and v.encode() in (ROOT/GUIDE).read_bytes(), 'guide version')
    payload = out/(v+'-WINDOWS-X64-MCP.zip')
    pack(payload,data)
    product = out/'payload'
    with zipfile.ZipFile(payload) as z:
        z.extractall(product)
    check(files(product)==data, 'extraction mismatch')
    tools = discover(product,out,v)
    old = json.loads((RULES/'tools-252.json').read_bytes())
    delta = list(descriptions(old,tools))
    check(len(tools['tools'])==6, 'tool count')
    save(out/'descriptions.json',delta)
    decl = out/'tools.json'
    decl.write_bytes(json.dumps(tools, ensure_ascii=False).encode())
    locked = ['version.json','build.py','build.ps1',GUIDE,'rules/cli.sha256','rules/tools-252.json',
              'installer/setup.manifest','automation/restore.py','automation/package.py','automation/preflight.py','automation/regenerate.py','automation/runtime.lock.json','automation/resources.ps1','automation/build-offline.ps1']+['installer/'+f for f in UNITS]
    return dict(identity=ident, frozen=dict(**describe(payload), files=len(data), entries=len(data)-1,
                manifest_sha256=sha(data[SUMS]),cli_files=len(cli)), tools=dict(**describe(decl), count=6),
                inputs={k:sha((ROOT/k).read_bytes()) for k in locked})


def compile_setup(compiler,out,lock):
    frozen, tools = lock['frozen'],lock['tools']
    version = lock['identity']
    pin = out/'Release.g.cs'
    pin.write_bytes(f'''internal static class Release {{
    public const string Display="{version['candidate']}";
    public const string AssemblyNumber="{version['assembly']}";
    public const int Files={frozen['files']};
    public const long PayloadBytes={frozen['bytes']};
    public const string Digest="{frozen['sha256']}";
    public const string ListHash="{frozen['manifest_sha256']}";
    public const long ToolsBytes={tools['bytes']};
    public const string ToolsHash="{tools['sha256']}";
}}
'''.encode())
    exe = out/'Setup.exe'
    refs = ['System.Core','System','Microsoft.CSharp','System.Drawing','System.Windows.Forms',
            'System.Web.Extensions','System.IO.Compression']
    cmd = [compiler,'/nologo','/target:winexe','/platform:x64','/optimize+','/codepage:65001','/warn:4',
           *['/r:'+lib+'.dll' for lib in refs],'/win32manifest:'+str(INSTALL/'setup.manifest'),
           '/resource:'+str(out/frozen['name'])+',frozen','/resource:'+str(out/tools['name'])+',tools',
           '/out:'+str(exe),*[str(INSTALL/k) for k in UNITS],str(pin)]
    for resource in (frozen,tools):
        got = describe(out/resource['name'])
        check(all(got[k]==resource[k] for k in got),'resource pin mismatch')
    subprocess.run(cmd, check=True, cwd=out)
    raw = exe.read_bytes()
    for resource in (frozen,tools):
        check(raw.count((out/resource['name']).read_bytes())==1, 'unexpected embedded resource')
    return exe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('output',type=Path)
    ap.add_argument('--compiler',required=True)
    ap.add_argument('--prepare-lock',action='store_true')
    args = ap.parse_args()
    out = args.output.resolve()
    check(not out.is_relative_to(ROOT), 'use a new output outside the source directory')
    out.mkdir(parents=True,exist_ok=False)
    current = prepare(out)
    if args.prepare_lock:
        save(out/'proposed-lock.json', current)
        print('Review the proposal and descriptions before pinning. No installer compiled.')
        return
    lock = json.loads((ROOT/'release-lock.json').read_bytes())
    check(current==lock,'release-lock mismatch, refusing to compile')
    save(out/'verified-lock.json', lock)
    exe = compile_setup(args.compiler,out,lock)
    licenses = ['licenses/Core.txt','runtime/windows-x64/LICENSE.txt',
                'runtime/windows-x64/vendor/site-packages/pillow-12.2.0.dist-info/licenses/LICENSE']
    notices = '\n\n'.join('payload/cli/engine/'+p+'\n\n'+(PAYLOAD/'cli/engine'/p).read_text('utf-8-sig') for p in licenses)
    media = out/MEDIA
    pack(media, {'Setup.exe':exe.read_bytes(), GUIDE:(ROOT/GUIDE).read_bytes(), '许可说明.txt':notices.encode('utf-8-sig')})
    evidence = dict(identity=lock['identity'],setup=describe(exe),media=describe(media),
                    frozen=lock['frozen'],tools=lock['tools'],compiler=describe(Path(args.compiler)))
    save(out/'built.json', evidence)
    print(json.dumps(evidence,indent=2))


if __name__=='__main__':
    main()

