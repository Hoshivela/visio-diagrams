import time
START = time.perf_counter()
import sys, os, json, hashlib, subprocess, re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT/'engine'
MANIFEST = '521faab954fcc2a6651b0f35a4877c47729712e1cd7a815465a685948ae77947'
TYPES = ['architecture','flow','swimlane','tree']
REQUEST = 'visio.request/0.1-draft'
CODES = 'OK - USAGE INPUT OUTPUT RUNTIME ENGINE RESULT INTERNAL'.split()
HELP = """visio-diagrams.cmd --help | version | capabilities | doctor --out DIR | generate INPUT --out DIR
机器调用可追加 --json。示例
visio-diagrams.cmd generate "请求.json" --out "新目录" --json
INPUT 支持文件或目录第一层 JSON。输出 VSDX、PNG、SVG、审核页。
分区架构图同时指定 content.groups 和 layout_intent.semantic，边 role 可用 main 或 auxiliary，详见 README。
0 成功 2 参数 3 输入 4 输出 5 环境 6 引擎 7 结果 8 内部错误"""

class Failure(Exception):
    def __init__(self, code, stage, message, **extra):
        self.code = code
        self.error = dict(code=CODES[code],stage=stage,message=message,**extra)

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def load(p):
    return json.loads(p.read_bytes())

def require(condition, reason):
    if not condition:
        raise ValueError(reason)

def check_partition(kind, content, layout, nodes):
    """Validate the group/intent pair before starting the isolated engine."""
    require(isinstance(layout,dict),'$.layout_intent 须为对象')
    grouped = 'groups' in content
    require(grouped == ('semantic' in layout), '$.content.groups 与 $.layout_intent.semantic 必须同时提供')
    if not grouped:
        for i, edge in enumerate(content['edges']):
            require(edge.get('role') not in ('main','auxiliary'),
                    f'$.content.edges[{i}].role 仅分区架构图可用 main 或 auxiliary')
        return
    require(kind=='architecture','$.content.groups 只用于架构图')
    require(set(layout)=={'semantic'},'$.layout_intent 分区架构图只能使用 semantic')
    semantic = layout['semantic']
    require(isinstance(semantic,dict),'$.layout_intent.semantic 须为对象')
    for name in ('readingOrder','groupLayouts'):
        require(isinstance(semantic.get(name),list) and semantic[name], '$.layout_intent.semantic.'+name+' 须为非空数组')
    groups = content['groups']
    require(isinstance(groups,list) and groups,'$.content.groups 须为非空数组')
    assigned = set()
    for i, g in enumerate(groups):
        at = f'$.content.groups[{i}]'
        require(isinstance(g,dict),at+' 须为对象')
        require(g.get('mode','visual')=='visual',at+'.mode 只支持 visual')
        require(isinstance(g.get('title'),str) and g['title'].strip(),at+'.title 需要分区名称')
        members = g.get('members')
        require(isinstance(members,list) and members,at+'.members 须为非空数组')
        for j, ref in enumerate(members):
            require(isinstance(ref,str) and ref in nodes and ref not in assigned,
                    f'{at}.members[{j}] 须引用未分配的节点 id')
            assigned.add(ref)
    require(assigned==nodes,'$.content.groups 每个节点均须归属一个分区')
    require(content['edges'],'$.content.edges 分区架构图需要连线')
    for i, edge in enumerate(content['edges']):
        require(edge.get('role','main') in ('main','auxiliary'),f'$.content.edges[{i}].role 仅支持 main 或 auxiliary')
        require(edge['from'] != edge['to'],f'$.content.edges[{i}].to 架构连线不能指向自身')

def requests(src):
    files = sorted(src.glob('*.json')) if src.is_dir() else [src]
    if not files:
        raise Failure(3,'discover','目录第一层需要 JSON 文件')
    result = []
    for p in files:
        try:
            require(p.is_file() and p.suffix.lower()=='.json' and not p.is_symlink()
                    and not p.resolve().is_relative_to(ROOT),'请使用程序外的 JSON 文件')
            raw = p.read_bytes()
            d = json.loads(raw,parse_constant=lambda x: require(False,'JSON 数字'))
            require(d['schema']==REQUEST and d['operation']=='generate','检查 schema 和 operation')
            kind = d['diagram_type']
            require(kind in TYPES,'不支持的 diagram_type')
            c = d['content']
            def ids(rows):
                require(isinstance(rows,list),'需要数组')
                keys = [x['id'] for x in rows]
                require(all(isinstance(k,str) and k.strip() for k in keys) and len(set(keys))==len(keys),'检查空或重复 ID')
                return set(keys)
            nodes = ids(c['nodes'])
            require(nodes,'缺少节点')
            ids(c['edges'])
            for e in c['edges']:
                require(e['from'] in nodes and e['to'] in nodes,'检查边端点 '+e['id'])
            lanes = ids(c.get('lanes',[]))
            for n in c['nodes']:
                require(isinstance(n['text'],str),'检查节点文字')
                if kind=='swimlane' or 'lane' in n:
                    require(n.get('lane') in lanes,'检查泳道 '+n['id'])
            check_partition(kind, c, d.get('layout_intent',{}), nodes)
            result.append((p,hashlib.sha256(raw).hexdigest(),kind))
        except (KeyError,TypeError,ValueError,OSError,RecursionError) as ex:
            reason = str(ex) if isinstance(ex,(KeyError,ValueError)) else '检查文件和节点边结构'
            raise Failure(3,'validate',reason[:150],file=p.name)
    return result

def artifact(root,name):
    p = root/name
    require(p.resolve().is_relative_to(root) and p.is_file() and p.stat().st_size,name)
    return p

def verify(out, expected):
    import runpy
    reports = runpy.run_path(str(ROOT/'report_check.py'))
    index = load(artifact(out,'index.json'))
    rows = index['entries']
    require(index['formal']=='NOT_RUN' and len(rows)==len(expected),'批次不完整')
    gate_names = 'generation readback comparison file_check business geometry structure'.split()
    seen = set()
    for r,(p,h,kind) in zip(rows,expected):
        uid = r['run_id']
        require(re.fullmatch('[0-9a-f]{16}',uid) and uid not in seen and r['path']=='jobs/'+uid,'任务路径或标识异常')
        seen.add(uid)
        job = out/r['path']
        require(job.resolve()==job and (job/'read').resolve()==job/'read',r['path']+'/review.html 任务资源目录重定向')
        require(r==load(artifact(job,'result.json')) and r['case']==p.stem and r['request_sha']==h==sha(artifact(job,'request.json'))==sha(p),'请求或索引错配')
        require(all(r[k]=='PASS' for k in gate_names) and r['visual']==r['outcome']=='UNKNOWN' and r['formal']=='NOT_RUN' and not r['error'],'审核状态异常')
        chain = load(artifact(job,'chain.json'))
        require(chain['anonymous']==chain['reader_actual']==chain['registered']==sha(artifact(job,'sealed.vsdx')) and chain['comparison_sha']==sha(artifact(job,'comparison.json')),'封存摘要异常')
        for group,base,seal,count in [('generated',job,'generation',8),('read_seal',job/'read','read',5)]:
            hashes = chain[group]
            require(len(hashes)==count and hashes==load(artifact(job,seal+'-seal.json'))['files'],group)
            for name,value in hashes.items():
                try:
                    require(sha(artifact(base,name))==value,group+' '+name+' 摘要不符')
                except ValueError as ex:
                    raise ValueError(r['path']+'/review.html 封存资源异常 '+str(ex)) from ex

    reports['verify_reports'](out, rows)
    items = []
    for r,(p,h,kind) in zip(rows,expected):
        job = out/r['path']
        gates = {k:r[k] for k in gate_names}
        names = dict(vsdx='sealed.vsdx',png='read/preview.png',svg='read/preview.svg',review_html='review.html')
        paths = {k:artifact(job,v).relative_to(out).as_posix() for k,v in names.items()}
        items.append(dict(input=p.name,request_sha256=h,diagram_type=kind,technical='PASS',audit=gates,
                          artifacts=paths,**{k:r[k] for k in ('visual','formal','outcome','run_id')}))
    return dict(items=items,review_html='review.html',formal=index['formal'],technical='PASS')

def invoke(cmd,src,out):
    args = [ENGINE/('Draw.cmd' if cmd=='generate' else 'SelfCheck.cmd')]
    if src:
        args.append(src)
    args.extend(['--out',out])
    line = ' '.join('"'+str(a)+'"' for a in args)
    proc = subprocess.run('"'+os.environ['SystemRoot']+'\\System32\\cmd.exe" /d /v:off /s /c "'+line+'"',capture_output=True)
    return proc.returncode

def execute(cmd,args,data):
    if cmd=='version' and not args:
        return dict(build='I2.0.1',protocol='visio.cli/1',engine='I1.4',platform='windows-x64')
    if cmd=='capabilities' and not args:
        return dict(operation='generate',diagram_type=TYPES,request_schema=REQUEST,inputs=['file','directory'],
                    outputs=['vsdx','png','svg','html'],
                    architecture=dict(groups='content.groups[]: id,title,members,mode=visual',
                                      semantic='layout_intent.semantic: readingOrder,groupLayouts',
                                      optional=['relations','regions','equalExtents','alignments'],
                                      grouped_edge_roles=['main','auxiliary']),
                    limits='受信任请求，目录仅首层，不导入外部 VSDX，视觉未知，未验证原生编辑')
    if cmd not in ('generate','doctor') or len(args)!=2+(cmd=='generate') or args[-2]!='--out' or any(not a or a.startswith('--') for a in args[: -2]+args[-1:]):
        raise Failure(2,'parse','请检查参数并查看 --help')
    src = None
    if cmd=='generate':
        src = Path(args[0]).resolve()
        expected = requests(src)
    out = Path(args[-1]).resolve()
    if out.is_relative_to(ROOT) or out.exists():
        raise Failure(4,'output','请选择程序外尚不存在的目录')
    for path in (ROOT,src,out):
        if re.search(r'[%!"&|<>^\r\n()]',str(path)):
            raise Failure(3 if path==src else 5 if path==ROOT else 4,'path','请移除路径中的命令特殊字符')
    try:
        actual = sha(ENGINE/'SHA256SUMS.txt')
    except OSError:
        raise Failure(5,'manifest_read','无法读取引擎清单，请核对程序完整性')
    if actual != MANIFEST:
        raise Failure(5,'manifest_mismatch','引擎清单与命令行组件不匹配，请使用同一版本的完整安装包')
    try:
        rc = invoke(cmd,src,out)
    except OSError:
        raise Failure(5,'engine_start','无法启动引擎子进程')
    data.update(engine_exit_code=rc,output_dir=str(out))
    if rc:
        code = 4 if rc==12 else 5 if cmd=='doctor' or rc in (9,10,9009) else 3 if rc==13 else 6
        raise Failure(code,cmd,{4:'请换新输出目录',5:'请复核完整程序',3:'请检查请求',6:'请检查任务 failure.json'}[code],engine_exit_code=rc)
    try:
        if src:
            return verify(out,expected)
        receipt = load(out/'SUCCESS.json')
        require(receipt['status']=='PASS' and receipt['manifest']==MANIFEST and len(receipt['artifacts'])==8,'自检清单')
        for name,h in receipt['artifacts'].items():
            require(sha(artifact(out,name))==h,'自检文件')
        return dict(status='PASS',receipt='SUCCESS.json',manifest=MANIFEST)
    except Exception as ex:
        detail = str(ex)[:100] if type(ex) in (ValueError,KeyError) else type(ex).__name__
        raise Failure(7 if src else 5,'verify','请核查结果 '+detail,engine_exit_code=rc)

def render(r):
    if not r['ok']:
        return (HELP+'\n' if len(sys.argv)==1 else '')+r['error']['message']+' '+r['error'].get('file','')
    d = r['data']
    if 'items' in d:
        return '\n'.join(['技术通过，视觉和最终结论未知，原生未验证，请人工审核',str(Path(d['output_dir'])/d['review_html'])]+[str(Path(d['output_dir'])/i['artifacts']['vsdx']) for i in d['items']])
    return '成功 '+json.dumps(d,ensure_ascii=False)

def main():
    args = sys.argv[1:]
    if args==['--help']:
        print(HELP)
        return 0
    machine = '--json' in args
    if machine:
        args.remove('--json')
    cmd = args.pop(0) if args else ''
    if cmd not in ('version','capabilities','doctor','generate'):
        cmd = 'unknown'
    data,code,error = {},0,None
    try:
        data.update(execute(cmd,args,data))
    except Failure as ex:
        code,error = ex.code,ex.error
    except Exception as ex:
        code,error = 8,dict(code='INTERNAL',stage='cli',message='请反馈 '+type(ex).__name__,line=ex.__traceback__.tb_lineno)
    r = dict(schema='visio.cli/1',command=cmd,request_id=os.urandom(16).hex(),ok=not code,exit_code=code,
             elapsed_ms=round((time.perf_counter()-START)*1000,3),data=data,error=error)
    print(json.dumps(r,ensure_ascii=False) if machine else render(r))
    return code

if __name__=='__main__':
    sys.exit(main())
