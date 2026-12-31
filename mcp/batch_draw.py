"""One structured array, one directory-mode invocation of the frozen CLI."""
import hashlib
import os
import delivery

import cli_bridge as bridge
import direct_draw as single

MAX_JOBS = 30
SCHEMA = single.record('jobs', jobs=dict(type='array', minItems=1, maxItems=MAX_JOBS, items=single.BATCH_ITEM))
DESCRIPTION = (
    'visio-diagrams MCP 多图入口。以连接器调用记录确认来源，不要改用旧 Skill。'
    '一次调用，jobs 按交付顺序提交 1～30 个单图对象，可混用四种图型。'
    '每题独立，节点 id,text，边 id,from,to。' + single.ENDPOINT_GUIDE +
    '判断用 decision 和分支 label，明确退回用边 role=return。'
    '树的竖向叶框用 direction=down 与 leaf_orientation=vertical。保留原文。'
    '无需预建文件或指定路径。部分失败先说明整批失败，根据 data.batch.entries 和 diagnostic 列原题号、可取项、'
    '失败原因与未确认项，只交付 SUCCEEDED 项。不拆单、不重试。' + delivery.GUIDE +
    '技术通过仍需复核图面和原生编辑。'
    '单图用 visio_draw，已有文件或目录用 visio_generate。')


def prepare(args):
    if not isinstance(args, dict) or set(args) != {'jobs'}:
        # Reuse the single-tool field diagnostics before looking into any item.
        single.validate(args, SCHEMA)
    jobs = args['jobs']
    if not isinstance(jobs, list) or not 1 <= len(jobs) <= MAX_JOBS:
        raise single.ParameterError('$.jobs', f'请按顺序提交 1～{MAX_JOBS} 个单图对象')
    payloads = []
    for i, job in enumerate(jobs):
        try:
            single.check(job, single.BATCH_ITEM)
        except single.ParameterError as exc:
            d = exc.detail
            raise single.ParameterError(f'$.jobs[{i}]'+d['path'][1:], d['hint'], d['code']) from exc
        payloads.append(single.request_bytes(job))
    return payloads


def write_batch(base, payloads):
    bridge.require(bridge.workspace(str(base)) == base, '工作区已重定向')
    bridge.local_path(base, 'batches').mkdir(exist_ok=True)
    name = 'batches/'+os.urandom(12).hex()
    bridge.local_path(base, name).mkdir()
    identity = (base/name).lstat()
    source = bridge.local_path(base, name+'/requests')
    source.mkdir()
    for i, raw in enumerate(payloads, 1):
        with bridge.local_path(base, f'{name}/requests/{i:03}.json').open('xb') as file:
            file.write(raw)
    out = bridge.local_path(base, name+'/result')
    bridge.require(not out.exists() and len(list(source.iterdir())) == len(payloads), '批目录异常')
    for i, raw in enumerate(payloads, 1):
        p = bridge.local_path(base, f'{name}/requests/{i:03}.json')
        bridge.require(p.read_bytes() == raw, '请求落盘不一致')
    return name, out, identity


def draw(base, args):
    payloads = prepare(args)
    try:
        name, out, identity = write_batch(base, payloads)
    except (OSError, RuntimeError, ValueError):
        return bridge.failure('WORKSPACE', '无法独占写入本批目录，请检查权限、目录类型和重定向。')
    result = bridge.call(base, 'generate', dict(input=name+'/requests', out=name+'/result'), response_limit=1048576)
    if result['ok']:
        # Also bind the CLI's input snapshot to the original in-memory argument order.
        items = result['data']['items']
        if len(items) != len(payloads) or any(
                item['input'] != f'{i:03}.json' or item['request_sha256'] != hashlib.sha256(raw).hexdigest()
                for i, (item, raw) in enumerate(zip(items, payloads), 1)):
            return bridge.failure('MISMATCH', '批量请求顺序或摘要与回执不一致')
    return delivery.finish(base, out, identity, payloads, result, single.job_diagnostic)
