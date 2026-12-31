"""Read-only gate for the exact distributable, including its embedded .NET checks."""
import ast, io, json, os, re, subprocess, sys, tempfile, zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
A = Path(__file__).resolve().parent
ROOT = A.parent
sys.path.insert(0,str(ROOT))
import build
from build import check, sha, SUMS

def names(paths):
    seen = set()
    for path in paths:
        check(path.casefold() not in seen and not re.search(r'[\\:\x00-\x1f]',path)
              and all(s and s==s.rstrip(' .') and not os.path.isreserved(s) for s in path.split('/')),
              'unsafe or duplicate '+path)
        seen.add(path.casefold())

def archive(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        names(z.namelist())
        check(all(not i.is_dir() and (i.external_attr>>28)!=10 for i in z.infolist()),'non-file')
        return {n:z.read(n) for n in z.namelist()}

def layer(label,files,manifest):
    names(files)
    expected = build.sums(files)
    check(expected==manifest, f'{label} manifest expected={sha(expected)} actual={sha(manifest)}')

def pin(cli):
    tree = ast.parse(cli['cli.py'].decode('utf-8-sig'))
    pins = [ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign)
            and any(isinstance(t,ast.Name) and t.id=='MANIFEST' for t in n.targets)]
    actual = sha(cli['engine/'+SUMS])
    check(pins==[actual],f'CLI pin expected={pins} actual={actual}')

def verify_payload(data,rules):
    layer('payload',data,data[SUMS])
    cli = {n[4:]:v for n,v in data.items() if n.startswith('cli/')}
    engine = {n[7:]:v for n,v in cli.items() if n.startswith('engine/')}
    layer('rules',{'cli/'+n:v for n,v in cli.items()},rules)
    layer('cli',cli,cli[SUMS])
    layer('engine',engine,engine[SUMS])
    pin(cli)
    check((len(data),len(cli),len(engine))==(914,907,902),'inventory')
    spec = json.loads((A/'runtime.lock.json').read_bytes())
    prefix = 'runtime/windows-x64/'
    check({n[len(prefix):]:sha(v) for n,v in engine.items() if n.startswith(prefix)}==spec['files'],'runtime')
    print('BINDING PASS',sha(engine[SUMS]),'914/907/902/715')

def run_product(folder,data,lock):
    root = folder/'payload'
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith('PYTHON')}
    system = Path(env['SYSTEMROOT'])/'System32'
    env['PATH'] = str(system)
    env['PREFLIGHT_ROOT'] = str(folder)
    env['EXPECTED_BUILD'] = lock['identity']['assembly']
    env['EXPECTED_PRODUCT'] = lock['identity']['candidate']
    # Load only the checked assembly. Never call its installer entry point.
    code = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$d=$env:PREFLIGHT_ROOT
$assembly=[Reflection.Assembly]::LoadFrom("$d\Setup.exe")
$vi=(Get-Item -LiteralPath "$d\Setup.exe").VersionInfo
if($assembly.GetName().Version.ToString() -ne $env:EXPECTED_BUILD -or $vi.FileVersion -ne $env:EXPECTED_BUILD -or $vi.ProductVersion -ne $env:EXPECTED_PRODUCT){throw 'Unexpected Setup version'}
[Console]::WriteLine("Console input preamble bytes "+[Console]::InputEncoding.GetPreamble().Length)
$log=[Action[string]]{param($msg) [Console]::WriteLine($msg)}
[Vc]::SystemCheck("$d\payload",$log)
[void][IO.Directory]::CreateDirectory("$d\work")
$v=[Package]::Test("$d\payload","$d\work","$d\doctor",$log)
[Console]::WriteLine("Package.Test PASS "+$v)
"""
    def same():
        check(build.files(root)==data,'payload changed during execution')
    try:
        subprocess.run([system/'WindowsPowerShell/v1.0/powershell.exe','-NoProfile','-NonInteractive','-Command',code],
                       cwd=folder,env=env,timeout=360,check=True)
        same()
        receipt = json.loads((folder/'doctor/SUCCESS.json').read_bytes())
        check(receipt['status']=='PASS' and receipt['manifest']==sha(data['cli/engine/'+SUMS]),'doctor receipt')
        sample = folder/'flow.json'
        sample.write_bytes(json.dumps(dict(schema='visio.request/0.1-draft',operation='generate',diagram_type='flow',
            content=dict(nodes=[dict(id='n'+str(i),text=t,kind=k) for i,(t,k) in enumerate(
            [('Start','start'),('Check','process'),('End','end')])],
            edges=[dict(id='e0',**{'from':'n0','to':'n1'}),dict(id='e1',**{'from':'n1','to':'n2'})]),
            layout_intent=dict(direction='down'))).encode())
        out = folder/'drawing'
        py = root/'cli/engine/runtime/windows-x64/python.exe'
        r = subprocess.run([py,'-I','-B','-S','-X','utf8',root/'cli/cli.py','generate',sample,'--out',out,'--json'],
                           cwd=root,env=env,capture_output=True,timeout=300)
        check(r.returncode==0 and not r.stderr,'generate '+str((r.returncode,r.stdout[:1000],r.stderr[:200])))
        obj = json.loads(r.stdout)
        check(obj['ok'] is True and obj['command']=='generate' and obj['exit_code']==0 and
              obj['data']['technical']=='PASS' and len(obj['data']['items'])==1,'generate result')
        item = obj['data']['items'][0]
        vsdx = (out/item['artifacts']['vsdx']).resolve()
        check(vsdx.is_relative_to(out) and item['technical']=='PASS' and item['request_sha256']==sha(sample.read_bytes()),'drawing identity')
        with zipfile.ZipFile(vsdx) as z:
            check(not z.testzip(),'VSDX CRC')
            page = ET.fromstring(z.read('visio/pages/page1.xml'))
            check(all(s in ''.join(page.itertext()) for s in ['Start','Check','End']),'VSDX text')
        print('GENERATE PASS',sha(vsdx.read_bytes()),vsdx.stat().st_size)
    finally:
        same()

def main(product):
    raw = product.read_bytes()
    if (product.parent/SUMS).exists():
        layer('distribution',{product.name:raw},(product.parent/SUMS).read_bytes())
    media = archive(raw)
    check(set(media)=={'Setup.exe',SUMS,build.GUIDE,'许可说明.txt'},'media set')
    layer('media',media,media[SUMS])
    lock = json.loads((ROOT/'release-lock.json').read_bytes())
    with tempfile.TemporaryDirectory(dir=product.parent,prefix='pf-') as tmp:
        folder = Path(tmp)
        (folder/'Setup.exe').write_bytes(media['Setup.exe'])
        subprocess.run(['pwsh','-NoProfile','-File',A/'resources.ps1','-Folder',folder],check=True)
        for key in ['frozen','tools']:
            resource = (folder/key).read_bytes()
            check(len(resource)==lock[key]['bytes'] and sha(resource)==lock[key]['sha256'],key+' resource lock')
        data = archive((folder/'frozen').read_bytes())
        verify_payload(data,(ROOT/'rules/cli.sha256').read_bytes())
        check(sha(data[SUMS])==lock['frozen']['manifest_sha256'],'payload seal')
        print('PRODUCT',lock['identity'],sha(raw),'Setup',sha(media['Setup.exe']),flush=True)
        run_product(folder,data,lock)
    check(product.read_bytes()==raw,'product changed')
    print('PREFLIGHT PASS',sha(raw),flush=True)

if __name__=='__main__':
    main(Path(sys.argv[1]).resolve())
