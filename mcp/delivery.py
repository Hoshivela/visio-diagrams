"""Reconcile a fresh direct draw with its seals, then publish a portable copy."""
import hashlib
import os
import re
from html import escape
from pathlib import Path

import cli_bridge as bridge
from cli_bridge import bounded, local_path, require, strict_json

INVALID = (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError, AttributeError, OverflowError)
GENERATED = set('request.json original.json labels.json transform.json geometry.json prewrite.json map.json sealed.vsdx'.split())
READ = set('facts.json preview.svg preview.png diagnostics.json access.json'.split())
FILE_LIMIT = 64 << 20
GUIDE = (
    'data.delivery.status=READY 时，答复中的首个审核入口必须是 data.delivery.root 拼接 entry 的完整路径。'
    '按 data.delivery.items 的 index 对应题号，用 root 拼接各项 vsdx 和 png 返回便携原件和预览。'
    '明确告诉用户“转交时请整体复制 delivery 文件夹，再打开其中的 index.html”。不要代为复制或另调工具查目录。'
    '副本失败时说明未完成，用 data.output_dir 拼接已核项 artifacts 的 vsdx 和 png。无可取项不报入口。'
    '原 review_html 和 SVG 仅供本机核验。')
TYPES = dict(flow='流程图', architecture='架构图', swimlane='泳道图', tree='树形图')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def bind(base, out, identity, payloads, data, entries, batch):
    root = out.parent
    require(bridge.workspace(str(base)) == base and local_path(base, str(out.relative_to(base))) == out
            and os.path.samestat(identity, root.lstat()) and Path(data['output_dir']) == out
            and out.is_dir(), '调用目录不符')
    if batch:
        source = local_path(root, 'requests')
        require({p.name for p in source.iterdir()} == {e['input'] for e in entries}, '输入集合不符')
    else:
        source = root
    index = strict_json(bounded(out, 'index.json', 1 << 20))
    rows = index['entries']
    require(index['formal'] == 'NOT_RUN' and isinstance(rows, list) and len(rows) == len(entries), '索引不完整')
    seen = set()
    for item, row, raw in zip(entries, rows, payloads):
        uid = row['run_id']
        require(re.fullmatch('[0-9a-f]{16}', uid) and uid not in seen and row['path'] == 'jobs/'+uid
                and row['case']+'.json' == item['input'] and row['request_sha'] == sha(raw)
                and bounded(source, item['input'], len(raw)) == raw, '题号或请求错配')
        seen.add(uid)
    return rows


def verify_job(out, row, raw, item, diagnose):
    prefix = row['path']+'/'
    def read(name, limit=FILE_LIMIT):
        return bounded(out, prefix+name, limit)

    uid = row['run_id']
    require(strict_json(read('result.json', 262144)) == row and read('request.json', len(raw)) == raw
            and row['formal'] == 'NOT_RUN', '题目证据不匹配')
    chain = strict_json(read('chain.json', 262144))
    require(chain['run_id'] == uid and chain['request'] == row['request_sha'], '封存链错配')
    if row.get('failed_stage'):
        stage = row['failed_stage']
        failure = strict_json(read('failure.json', 16384))
        require(diagnose and stage in ('setup','generate','transfer','reader','compare','report')
                and row['outcome'] == 'FAIL' and failure['stage'] == stage
                and bridge.text(row['error']) and failure['reason'] == row['error']
                and any(ev['stage'] == 'failure' and ev['phase'] == stage and ev['error'] == row['error']
                        for ev in chain['events']), '失败证据不一致')
        gate = {'generate':'generation','reader':'readback','compare':'comparison'}.get(stage)
        require(not gate or row[gate] == 'FAIL', '失败阶段不符')
        diag = diagnose(out, row, raw, row['case']) if stage == 'generate' else None
        if not diag:
            diag = dict(code='ENGINE', path='$', located=True, hint=stage_label(stage)+'。请核对本题输入和失败记录。')
        diag.update(index=item['index'], path=f"$.jobs[{item['index']-1}]"+diag['path'][1:])
        item.update(status='FAILED', run_id=uid, stage=stage, diagnostic=diag, evidence=prefix+'failure.json')
        return

    require(all(row[k] == 'PASS' for k in ('comparison', 'business', 'geometry', 'structure')),
            '业务或几何比较不通过')
    require(all(row[k] == 'PASS' for k in bridge.GATES) and row['visual'] == row['outcome'] == 'UNKNOWN'
            and row['error'] is None and not local_path(out, prefix+'failure.json').exists()
            and chain['post_comparison'] == chain['post_report'] == 'PASS'
            and chain['original_unchanged'] is True and chain['read_unchanged'] is True
            and not any(ev['stage'] == 'failure' for ev in chain['events']), '审核状态冲突')
    generation = strict_json(read('generation-seal.json', 16384))
    reader = strict_json(read('read-seal.json', 16384))
    vsdx = generation['files']['sealed.vsdx']
    require(chain['anonymous'] == chain['reader_actual'] == chain['registered'] == reader['input'] == vsdx
            and generation['files']['request.json'] == row['request_sha'], '封存原件不一致')
    for group, seal, names, folder in [('generated', generation, GENERATED, ''), ('read_seal', reader, READ, 'read/')]:
        hashes = seal['files']
        require(isinstance(hashes, dict) and set(hashes) == names and hashes == chain[group], '封存清单不一致')
        for name in names:
            blob = read(folder+name)
            require(sha(blob) == hashes[name], '封存文件变化')
            if name == 'diagnostics.json':
                diag = strict_json(blob)
                require(diag['sha256'] == vsdx and diag['status'] == 'PASS', '回读原件不一致')
    comparison = read('comparison.json')
    checks = strict_json(comparison)
    require(sha(comparison) == chain['comparison_sha'] and not checks['differences']
            and all(checks[k] == 'PASS' for k in ('business','geometry','structure','overall')), '比较不一致')
    item.update(status='SUCCEEDED', run_id=uid, technical='PASS', visual='UNKNOWN', outcome='UNKNOWN',
                formal='NOT_RUN', artifacts=dict(vsdx=prefix+'sealed.vsdx', png=prefix+'read/preview.png'),
                sha256=dict(vsdx=vsdx, png=reader['files']['preview.png']))


def reconcile(base, out, identity, payloads, data, diagnose):
    entries = [dict(index=n, input=f'{n:03}.json' if diagnose else 'request.json',
                    diagram_type=strict_json(raw)['diagram_type'], status='UNVERIFIED')
               for n, raw in enumerate(payloads, 1)]
    try:
        rows = bind(base, out, identity, payloads, data, entries, bool(diagnose))
    except INVALID:
        for item in entries:
            item['reason'] = '本批目录、输入或索引无法一一对应。'
        return entries
    for entry, row, raw in zip(entries, rows, payloads):
        try:
            verify_job(out, row, raw, entry, diagnose)
        except INVALID:
            entry['reason'] = '该题证据缺失、路径异常或封存核对不一致。'
    return entries


def stage_label(stage):
    if stage == 'generate':
        return '未生成'
    if stage in ('transfer', 'reader', 'compare', 'report'):
        return '未通过核验，暂不可交付'
    return '未确认'


def page(entries, payloads):
    count = sum(e['status'] == 'SUCCEEDED' for e in entries)
    nav, cards = [], []
    for item, raw in zip(entries, payloads):
        number = f"{item['index']:03}"
        kind = TYPES[item['diagram_type']]
        label = f'{number} · {kind}'
        nodes = strict_json(raw)['content']['nodes']
        title = '、'.join(n['text'] for n in nodes[:3])[:120] + ('等' if len(nodes) > 3 else '')
        ok = item['status'] == 'SUCCEEDED'
        status = '已核对' if ok else stage_label(item.get('stage')) if item['status'] == 'FAILED' else '未确认'
        nav.append(f'<a href="#job-{number}">{label}　{status}</a>')
        if ok:
            body = (f'<p><a download href="{number}.vsdx">下载 VSDX 原件</a>'
                    f'<a href="{number}.png">查看 PNG 大图</a></p>'
                    f'<img src="{number}.png" alt="{label} 预览">')
        elif 'diagnostic' in item:
            diag = item['diagnostic']
            message = ' · '.join([diag['code'], *diag.get('ids', []), diag['hint']])
            body = f'<p class="issue">{escape(message)}</p>'
        else:
            body = f'<p class="issue">{escape(item["reason"])}</p>'
        cards.append(f'<article id="job-{number}"><h2>{label}　{status}</h2>'
                     f'<div>{escape(title)}</div>{body}<a href="#top">返回目录 ↑</a></article>')
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>图纸交付清单</title><style>
body{{font:16px/1.65 "Microsoft YaHei",sans-serif;color:#193145;background:#f1f5f7;margin:0}}
main{{max-width:980px;margin:auto;padding:24px}}header,article{{padding:24px;background:white;border-radius:12px;margin-bottom:20px}}
header{{border-top:5px solid #087467}}h1,h2{{line-height:1.35;margin:0 0 12px}}h2{{font-size:21px}}
nav{{display:flex;flex-wrap:wrap;gap:8px}}a{{color:#065c67;text-underline-offset:3px}}
nav a,p a{{display:inline-block;padding:8px 14px;border-radius:6px;background:#e4f3f1;margin-right:8px}}
p a[download]{{background:#07675d;color:white}}div{{color:#546572;overflow-wrap:anywhere}}
img{{display:block;max-width:100%;max-height:80vh;margin:18px auto}}.issue{{color:#843905;background:#fff4e5;padding:14px}}
</style></head><body id="top"><main><header><h1>图纸交付清单</h1><strong>共 {len(entries)} 张，{count} 张可取</strong>
<p>已核对原件与回读预览。图面和 Visio 编辑效果请另行确认。转交时请整体复制 delivery 文件夹。</p>
<nav>{''.join(nav)}</nav></header>{''.join(cards)}</main></body></html>'''.encode('utf-8')


def publish(base, out, identity, entries, payloads):
    root = out.parent
    def check_root():
        require(local_path(base, str(out.relative_to(base))) == out and os.path.samestat(identity, root.lstat()),
                '调用目录变化')
    check_root()
    dest = local_path(root, 'delivery')
    require(not dest.exists(), '已有交付目录')
    temp = local_path(root, '.delivery-'+os.urandom(12).hex())
    temp.mkdir()
    expected = {}
    def put(name, raw, digest):
        require(sha(raw) == digest, '复制前文件变化')
        with local_path(root, temp.name+'/'+name).open('xb') as fp:
            fp.write(raw)
        expected[name] = digest
    items = []
    for e in entries:
        if e['status'] != 'SUCCEEDED':
            continue
        item = dict(index=e['index'], run_id=e['run_id'])
        for ext in ('vsdx','png'):
            item[ext] = f"{e['index']:03}.{ext}"
            put(item[ext], bounded(out, e['artifacts'][ext], FILE_LIMIT), e['sha256'][ext])
        items.append(item)
    html = page(entries, payloads)
    put('index.html', html, sha(html))
    check_root()
    require(local_path(root, temp.name) == temp and {p.name for p in temp.iterdir()} == set(expected), '交付目录异常')
    for name, digest in expected.items():
        require(sha(bounded(temp, name, FILE_LIMIT)) == digest, '复制后摘要不一致')
    # Windows rename never replaces an existing destination.
    temp.rename(dest)
    return dict(status='READY', root=str(dest), entry='index.html', items=items,
                hint='请先提供本目录下 index.html 的完整路径作为审核入口，并告诉用户，转交时请整体复制 delivery 文件夹，再打开其中的 index.html。')


def finish(base, out, identity, payloads, obj, diagnose=None):
    """Called only for direct draws. Single failures stay on the original diagnostic path."""
    if not obj['ok']:
        error = obj['error']
        fallback = dict(code=error['code'], path='$.jobs', located=False, hint='本批未确认，勿交付残片。')
        if (obj.get('schema') != 'visio.cli/1' or obj.get('exit_code') != 6 or error['code'] != 'ENGINE'
                or error['stage'] != 'generate' or not obj['data'].get('engine_exit_code')):
            obj['diagnostic'] = fallback
            return obj
    data = obj['data']
    entries = reconcile(base, out, identity, payloads, data, diagnose)
    total = len(entries)
    success = [e['index'] for e in entries if e['status'] == 'SUCCEEDED']
    if obj['ok']:
        if len(success) != total or any(a['run_id'] != b['run_id'] for a,b in zip(entries, data['items'])):
            return bridge.failure('MISMATCH', '本次原件或封存证据不一致，未确认交付。')
    else:
        if len(success) == total:
            for entry in entries:
                for key in ('artifacts','sha256','technical'):
                    entry.pop(key)
                entry.update(status='UNVERIFIED', reason='整批失败与全通过记录冲突。')
            success = []
        errors = [e['diagnostic'] for e in entries if e['status'] == 'FAILED']
        unknown = total-len(success)-len(errors)
        state = 'UNVERIFIED' if unknown else 'PARTIAL' if success else 'FAILED'
        obj['diagnostic'] = dict(errors[0]) if errors else fallback
        if len(errors) > 1:
            obj['diagnostic']['additional'] = errors[1:]
        data['batch'] = dict(state=state, total=total, succeeded=len(success), failed=len(errors), unknown=unknown,
                             available=success, entries=entries, retried=False)
    if success:
        try:
            data['delivery'] = publish(base, out, identity, entries, payloads)
        except INVALID:
            data['delivery'] = dict(status='FAILED', hint='原图可取，便携目录未完成。请从本次 output_dir 按已核对的 artifacts 路径另存原件与预览，不要覆盖已有目录。')
    return obj

