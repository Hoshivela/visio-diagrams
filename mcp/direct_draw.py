"""Single-diagram adapter. Only the published input subset is forwarded."""
import hashlib
import json
import os
from pathlib import Path
import re

import cli_bridge as bridge
from cli_bridge import bounded
import delivery


def record(required, **fields):
    return dict(type='object', required=required.split(), properties=fields, additionalProperties=False)


def choices(values, description):
    return dict(type='string', enum=values.split(), description=description)


ID = dict(type='string', minLength=1, pattern=r'^\S+$',
          description='不含空白的标识。节点、边和泳道的 id 全图唯一。')
TEXT = dict(type='string', minLength=1, pattern=r'\S', description='保留业务原文，禁止用换行、空格或隐形字符造型。')
NODE = record('id text', id=ID, text=TEXT, lane=dict(ID, description='泳道图必填，对应 lanes 中的 id。'),
              kind=choices('start process decision end', '仅用于流程和泳道。“不另加起止节点”仍须在已有起点标 start、终点标 end。普通步骤默认 process，判断用 decision。'))
EDGE = record('id from to', id=ID, **{'from':dict(ID, description='起点节点 id'), 'to':dict(ID, description='终点节点 id')},
              label=dict(type='string', description='边文字。判断的各条出边需写不同的分支条件。'),
              role=choices('return', '仅流程或泳道中的明确退回边使用 return，其他边省略。不在边上写 kind。'))
LANE = record('id title', id=ID, title=TEXT)
LAYOUT = record('', direction=choices('down right', '流程、泳道或树的展开方向。架构图省略布局。'),
                leaf_orientation=choices('vertical horizontal', '仅树形。竖框竖排用 vertical，direction 设 down。默认 horizontal。'))
CONTENT = record('nodes edges', nodes=dict(type='array', items=NODE, minItems=1),
                 edges=dict(type='array', items=EDGE, description='按实际流向，树按父到子，不虚构中继节点。'),
                 lanes=dict(type='array', items=LANE, minItems=1, description='仅泳道图必填，按业务顺序排列。'))
# The batch endpoint retains its published model. Only the single-diagram
# contract admits visual architecture groups and their spatial constraints.
BATCH_ITEM = record('diagram_type content', diagram_type=choices('architecture flow swimlane tree', '架构、流程、泳道、树形'),
                    content=CONTENT, layout_intent=LAYOUT)
REF = dict(ID, description='引用已声明的 id。')
MEMBERS = dict(type='array', minItems=1, items=REF, uniqueItems=True)
GROUP = record('id title members', id=dict(ID, description='分区 id，与节点和边 id 全图唯一。'), title=TEXT, members=MEMBERS,
               mode=choices('visual', '默认 visual，平层视觉分区，无原生容器关系。'))
GROUP_LAYOUT = record('group arrangement sequence', group=REF,
                      arrangement=choices('horizontal_row vertical_column folded_chain', '单行、单列或折返。'),
                      sequence=dict(MEMBERS, description='按业务顺序列出本分区每个节点一次。'),
                      direction=choices('left right up down', '行用 left/right，默认 right；列用 up/down，默认 down。'),
                      foldSteps=dict(type='array', items=choices('left right up down', '相邻节点的方位。'),
                                     description='仅折返必填。每对相邻节点一步，不传 direction。'))
RELATION = record('first second relation', first=REF, second=REF,
                  relation=choices('left_of right_of above below', 'first 分区相对 second 分区的方向。'))
REGION = record('id groups', id=ID, groups=dict(MEMBERS, description='按分区 ID 定义计算跨度的范围，允许多个范围共享分区。'))
EXTENT = record('axis regions', axis=choices('x y', 'x 比较总宽，y 比较总高，包含内部间距。'),
                regions=dict(MEMBERS, minItems=2, description='至少两个不同范围的 ID。'))
ALIGNMENT = record('first second edge', first=REF, second=REF,
                   edge=choices('left right top bottom', '两个分区要对齐的同侧边界。'))
SEMANTIC = record('readingOrder groupLayouts',
                  readingOrder=dict(MEMBERS, description='按阅读顺序列出每个分区的 ID 一次。'),
                  groupLayouts=dict(type='array', minItems=1, items=GROUP_LAYOUT, description='逐分区指定排列。'),
                  relations=dict(type='array', items=RELATION), regions=dict(type='array', items=REGION),
                  equalExtents=dict(type='array', items=EXTENT), alignments=dict(type='array', items=ALIGNMENT))
DRAW_EDGE = record('id from to', **dict(EDGE['properties'],
                   role=choices('return main auxiliary', '流程及泳道退回边用 return。分区架构边用 main（默认）或 auxiliary，其他边省略。')))
DRAW_CONTENT = record('nodes edges', **dict(CONTENT['properties'],
                      edges=dict(CONTENT['properties']['edges'], items=DRAW_EDGE),
                      title=dict(TEXT, description='仅单图泳道或分区架构可选。泳道总题独立于各道名称，省略时不生成总题。'),
                      groups=dict(type='array', items=GROUP, minItems=1,
                                  description='仅分区架构图。每个节点恰好属于一个分区，配合 layout_intent.semantic。')))
DRAW_LAYOUT = record('', direction=choices('down right', '仅流程、泳道或树的展开方向。'),
                     return_route=choices('perimeter', '仅单图 flow。要求全部明确标为 role=return 的边从外围退回，至少一条。省略时不强制外围。'),
                     leaf_orientation=LAYOUT['properties']['leaf_orientation'], semantic=SEMANTIC)
SCHEMA = record('diagram_type content', diagram_type=BATCH_ITEM['properties']['diagram_type'],
                content=DRAW_CONTENT, layout_intent=DRAW_LAYOUT)
ENDPOINT_GUIDE = (
    '流程图和泳道图中，“从某步开始”默认把该步标为 kind=start，“完成某步并结束”或“某步完成后结束”默认把该步标为 kind=end。'
    '保留业务原文，不追加同义的“开始”或“结束”框。明确要求独立的开始框或结束框时，单独建框并连接，相邻业务步骤保留原角色。'
    '起止不清时先确认。')
DESCRIPTION = (
    'visio-diagrams MCP 单图入口。以连接器调用记录确认来源，不要改用旧 Skill。'
    '传 diagram_type 和 content，无需查询、读写文件或指定路径。节点用 id,text，边用 id,from,to。' + ENDPOINT_GUIDE +
    '判断用 decision 和分支 label，'
    '流程或泳道退回边标 role=return。仅单图 flow 明确要求外围退回时加 layout_intent.return_route=perimeter，'
    '作用于全部退回边，至少标明一条。仅要求退回时省略 return_route。'
    '泳道按 lanes 顺序用 lane 引用，lanes[].title 填道名，单图 swimlane 的独立总题用 content.title。'
    '批量不支持指定外围或总题。无法表达的要求请说明，勿擅自省略。'
    '架构图默认不分区；如需分区，同时传 content.groups 和 layout_intent.semantic，可加 content.title 和边 role=main 或 auxiliary。'
    '按 readingOrder 和 groupLayouts 指定顺序和排列，relations 指定方位，regions 与 equalExtents 指定组合跨度，alignments 指定对齐。'
    '树从父到子，竖向叶框用 '
    'layout_intent.direction=down 和 leaf_orientation=vertical。保留原文，不用补字、换行或空格模拟版式，'
    '未列版式不保证。' + delivery.GUIDE +
    '技术通过仍需视觉审核，未验证原生编辑。失败看 diagnostic，不自动重试。新建多图用 visio_draw_batch，已有文件或目录用 visio_generate。')


class ParameterError(bridge.InvalidArgument):
    def __init__(self, path, hint, code='INVALID_ARGUMENT'):
        super().__init__(path + ' ' + hint)
        self.detail = dict(code=code, path=path, hint=hint)


def validate(value, spec=SCHEMA, path='$'):
    kind = spec['type']
    if kind == 'object':
        if not isinstance(value, dict):
            raise ParameterError(path, '请提供对象')
        fields = spec['properties']
        for name in value:
            if name not in fields:
                pos = path + '.' + name if re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]{0,63}', name) else path
                raise ParameterError(pos, '移除未支持的字段。允许 ' + '、'.join(fields), 'UNKNOWN_FIELD')
        for name in spec['required']:
            if name not in value:
                raise ParameterError(path+'.'+name, '请补齐必填字段 '+name, 'MISSING_FIELD')
        for name, item in value.items():
            validate(item, fields[name], path+'.'+name)
    elif kind == 'array':
        if not isinstance(value, list) or len(value) < spec.get('minItems', 0):
            raise ParameterError(path, '请提供数组，最少元素数 '+str(spec.get('minItems', 0)))
        for i, item in enumerate(value):
            validate(item, spec['items'], f'{path}[{i}]')
        if spec.get('uniqueItems') and len(set(value)) != len(value):
            raise ParameterError(path, '请勿重复引用同一标识')
    elif not isinstance(value, str):
        raise ParameterError(path, '请使用字符串')
    elif 'enum' in spec and value not in spec['enum']:
        raise ParameterError(path, '允许 '+ '、'.join(spec['enum']))
    elif spec.get('pattern') == ID['pattern'] and not re.fullmatch(spec['pattern'], value):
        raise ParameterError(path, '标识不能为空或含空白')
    elif spec.get('pattern') == TEXT['pattern'] and not value.strip():
        raise ParameterError(path, '请提供非空原文')


def check_groups(content, semantic, nodes):
    members = {}
    assigned = set()
    for i, group in enumerate(content['groups']):
        for j, node in enumerate(group['members']):
            if node not in nodes or node in assigned:
                raise ParameterError(f'$.content.groups[{i}].members[{j}]', '请引用未重复分配的节点 id')
            assigned.add(node)
        members[group['id']] = set(group['members'])
    if assigned != nodes:
        raise ParameterError('$.content.groups', '所有节点必须且只能分配到一个分区')
    if not content['edges']:
        raise ParameterError('$.content.edges', '分区架构图需要提供业务连线')
    path = '$.layout_intent.semantic'
    if set(semantic['readingOrder']) != members.keys():
        raise ParameterError(path+'.readingOrder', '请列出全部分区 id，各一次')
    layouts = set()
    for i, row in enumerate(semantic['groupLayouts']):
        key, seq = row['group'], row['sequence']
        at = f'{path}.groupLayouts[{i}]'
        if key not in members or key in layouts:
            raise ParameterError(at+'.group', '请指定已声明且未重复排列的分区')
        layouts.add(key)
        if set(seq) != members[key]:
            raise ParameterError(at+'.sequence', '请列出本分区的全部节点，各一次')
        if row['arrangement'] == 'folded_chain':
            if 'direction' in row:
                raise ParameterError(at+'.direction', '折返只使用 foldSteps')
            if 'foldSteps' not in row or len(row['foldSteps']) != len(seq)-1:
                raise ParameterError(at+'.foldSteps', '每对相邻节点都需填写一步方向')
        else:
            if 'foldSteps' in row:
                raise ParameterError(at+'.foldSteps', '仅折返排列可指定 foldSteps')
            allowed = ('left','right') if row['arrangement']=='horizontal_row' else ('up','down')
            if 'direction' in row and row['direction'] not in allowed:
                raise ParameterError(at+'.direction', '方向须与行或列匹配')
    if layouts != members.keys():
        raise ParameterError(path+'.groupLayouts', '每个分区均须指定排列')
    for name in ('relations', 'alignments'):
        for i, row in enumerate(semantic.get(name, [])):
            if row['first']==row['second'] or not {row['first'],row['second']} <= members.keys():
                raise ParameterError(f'{path}.{name}[{i}]', '请引用两个不同的已声明分区')
    regions = set()
    for i, item in enumerate(semantic.get('regions', [])):
        if item['id'] in regions:
            raise ParameterError(f'{path}.regions[{i}].id', '范围 id 不能重复')
        regions.add(item['id'])
        if not set(item['groups']) <= members.keys():
            raise ParameterError(f'{path}.regions[{i}].groups', '请引用已声明的分区')
    for i, rule in enumerate(semantic.get('equalExtents', [])):
        if not set(rule['regions']) <= regions:
            raise ParameterError(f'{path}.equalExtents[{i}].regions', '请引用已声明的范围')


def check(args, schema=SCHEMA):
    validate(args, schema)
    kind, content = args['diagram_type'], args['content']
    layout = args.get('layout_intent', {})
    flow = kind in ('flow', 'swimlane')
    grouped = 'groups' in content
    if grouped and kind != 'architecture':
        raise ParameterError('$.content.groups', '仅架构图可声明分区')
    if grouped != ('semantic' in layout):
        missing = '$.layout_intent.semantic' if grouped else '$.content.groups'
        raise ParameterError(missing, '请同时提供 content.groups 与 layout_intent.semantic')
    if 'title' in content and kind != 'swimlane' and not grouped:
        raise ParameterError('$.content.title', '页题仅用于单图泳道或分区架构')
    if 'return_route' in layout:
        if kind != 'flow':
            raise ParameterError('$.layout_intent.return_route', '外围退回仅用于单图流程图（flow）')
        if not any(edge.get('role') == 'return' for edge in content['edges']):
            raise ParameterError('$.layout_intent.return_route', '外围退回需要至少一条标为 role=return 的退回边')
    if kind == 'architecture' and 'direction' in layout:
        raise ParameterError('$.layout_intent.direction', '架构图请在 semantic.groupLayouts 中逐区指定方向')
    if 'leaf_orientation' in layout and kind != 'tree':
        raise ParameterError('$.layout_intent.leaf_orientation', '该字段只用于树形图')
    if layout.get('direction') == 'right' and layout.get('leaf_orientation') == 'vertical':
        raise ParameterError('$.layout_intent.direction', '竖向叶节点需使用 down')
    if ('lanes' in content) != (kind == 'swimlane'):
        raise ParameterError('$.content.lanes', '泳道图必须提供 lanes，其他图型请省略')
    seen = set()
    for field in ('nodes','edges','lanes','groups'):
        for i, obj in enumerate(content.get(field, [])):
            if obj['id'] in seen:
                raise ParameterError(f'$.content.{field}[{i}].id', '请使用全图唯一标识', 'DUPLICATE_ID')
            seen.add(obj['id'])
    lanes = {v['id'] for v in content.get('lanes', [])}
    nodes = {v['id'] for v in content['nodes']}
    if grouped:
        check_groups(content, layout['semantic'], nodes)
    for i, node in enumerate(content['nodes']):
        path = f'$.content.nodes[{i}]'
        if 'kind' in node and not flow:
            raise ParameterError(path+'.kind', '架构和树形节点请省略 kind')
        if 'lane' in node or lanes:
            if node.get('lane') not in lanes:
                raise ParameterError(path+'.lane', '仅泳道图需要逐节点引用已声明的泳道 id', 'UNKNOWN_LANE')
    for i, edge in enumerate(content['edges']):
        path = f'$.content.edges[{i}]'
        if 'role' in edge:
            if grouped and edge['role'] not in ('main','auxiliary'):
                raise ParameterError(path+'.role', '分区架构图仅支持 main 或 auxiliary')
            if not grouped and not (flow and edge['role']=='return'):
                raise ParameterError(path+'.role', '流程和泳道退回边可用 return，其他非分区边请省略 role')
        if grouped and edge['from']==edge['to']:
            raise ParameterError(path+'.to', '架构连线不能指向自身')
        for key in ('from','to'):
            if edge[key] not in nodes:
                raise ParameterError(path+'.'+key, '请引用 nodes 中的节点 id', 'UNKNOWN_ENDPOINT')


HINTS = {
    'AMBIGUOUS_CYCLE': ('edges', '请确认循环语义。若明确退回先前步骤，在对应边设置 role=return，不要写 kind。'),
    'MISSING_SUCCESSOR': ('nodes', '有步骤没有后继且未标为终点。若业务确实在此结束，请在原步骤标 kind=end，无需另加节点。若遗漏了后续步骤或连线，请补全真实关系。'),
    'UNCLEAR_CONDITIONS': ('edges', '请确认判断节点的不同分支条件，逐条填写 label。'),
    'INVALID_RETURN_TARGET': ('edges', '退回边应指向正常路径上的先前业务步骤，不能指向开始或结束节点。'),
    'AMBIGUOUS_CONTINUATION': ('edges', '请确认判断后通常继续的步骤和其他分支去向。'),
}
# The frozen controller serializes a short Python representation into a string.
# Accept only a complete, known diagnostic shape. No interpreter or log prose is used.
DETAIL = re.compile(
    r"ValueError: \[\{'code': '([A-Z_]+)', 'path': '\$\.content\.(nodes|edges)(\[\d+\]\.role)?', "
    r"'reason': '[^'\r\n]+', 'ids': \[([^\[\]\r\n]*)\], 'level': '(?:PARTIAL|INVALID)'\}\]\Z")


def job_diagnostic(out, row, raw, case):
    def load(name, size=65536):
        return bridge.strict_json(bounded(out, name, size))
    uid = row['run_id']
    job = 'jobs/'+uid+'/'
    bridge.require(re.fullmatch(r'[0-9a-f]{16}', uid) and row['path']+'/'==job and row['case']==case
                   and row['generation']=='FAIL' and row['failed_stage']=='generate'
                   and row['request_sha']==hashlib.sha256(raw).hexdigest()
                   and row==load(job+'result.json', 262144)
                   and raw==bounded(out, job+'request.json', len(raw)), '任务错配')
    fail = load(job+'failure.json', 16384)
    reason = fail['reason']
    bridge.require(fail['stage']=='generate' and reason==row['error'] and isinstance(reason,str), '失败记录错配')
    match = DETAIL.fullmatch(reason.split('\n')[-1])
    if not match:
        return None
    code, section, suffix, ids = match.groups()
    group, hint = HINTS.get(code, (None, None))
    if group != section or bool(suffix) != (code=='INVALID_RETURN_TARGET'):
        return None
    # Only return short identifiers from the submitted records, never arbitrary error text.
    request = bridge.strict_json(raw)
    records = request['content']
    if code == 'MISSING_SUCCESSOR':
        # Confirm the engine's reported IDs without inferring or changing any endpoint.
        sources = {edge['from'] for edge in records['edges']}
        missing = [n['id'] for n in records['nodes'] if n['id'] not in sources and n.get('kind') != 'end']
        if request['diagram_type'] not in ('flow', 'swimlane') or not missing or ids != repr(missing)[1:-1]:
            return None
    if suffix:
        pos = int(suffix[1:suffix.index(']')])
        if pos >= len(records['edges']) or suffix != f'[{pos}].role':
            return None
        edge = records['edges'][pos]
        if edge.get('role') != 'return' or ids != repr([edge['id'], edge['from'], edge['to']])[1:-1]:
            return None
    known = {item['id'] for k in ('nodes','edges') for item in records[k]}
    keys = re.findall(r"'([\w.-]{1,64})'", ids)
    diag = dict(code=code, path='$.content.'+section+(suffix or ''), hint=hint, located=True)
    if keys and set(keys)<=known and ', '.join(map(repr,keys))==ids:
        diag['ids'] = keys[:16]
        if code == 'MISSING_SUCCESSOR':
            names = {n['id']: n['text'] for n in records['nodes']}
            labels = []
            for key in diag['ids'][:3]:
                name = ' '.join(names[key].split())
                name = re.sub(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]', '', name)
                if name:
                    labels.append((name[:32]+'…' if len(name)>32 else name)+'（'+key+'）')
            if labels:
                diag['hint'] = '、'.join(labels)+'没有后继且未标为终点。'+hint.split('。', 1)[1]
    return diag


def diagnostic(base, out, raw, obj):
    original = dict(code=obj['error']['code'], path='$', located=False,
                    hint='未定位具体字段。保留原错误码，请核对输入与本次任务状态。')
    try:
        if obj.get('exit_code') != 6 or obj['error']['stage'] != 'generate' or obj['data']['engine_exit_code']==0:
            return original
        bridge.require(bridge.local_path(base, str(out.relative_to(base))) == out == Path(obj['data']['output_dir']), '输出错配')
        row, = bridge.strict_json(bounded(out, 'index.json', 262144))['entries']
        return job_diagnostic(out, row, raw, 'request') or original
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RuntimeError, OverflowError):
        return original


def request_bytes(args):
    return json.dumps(dict(schema='visio.request/0.1-draft', operation='generate', **args),
                     ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')


def draw(base, args):
    check(args)
    raw = request_bytes(args)
    try:
        if bridge.workspace(str(base)) != base:
            raise bridge.InvalidArgument('工作区已重定向')
        parent = bridge.local_path(base, 'draws')
        parent.mkdir(exist_ok=True)
        name = 'draws/'+os.urandom(12).hex()
        work = bridge.local_path(base, name)
        work.mkdir(exist_ok=False)
        identity = work.lstat()
        src = bridge.local_path(base, name+'/request.json')
        out = bridge.local_path(base, name+'/result')
        with src.open('xb') as file:
            file.write(raw)
        bridge.require(not out.exists() and src.read_bytes()==raw, '请求或输出目录异常')
    except (OSError, RuntimeError, ValueError):
        return bridge.failure('WORKSPACE', '无法独占创建调用目录，请检查工作区的权限、目录类型与重定向。')
    obj = bridge.call(base, 'generate', dict(input=name+'/request.json', out=name+'/result'))
    if obj['ok']:
        return delivery.finish(base, out, identity, [raw], obj)
    if obj.get('schema')=='visio.cli/1':
        obj['diagnostic'] = diagnostic(base, out, raw, obj)
    return obj

