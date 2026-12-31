"""Workspace boundary and the I2.0.1 process contract. No engine imports."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess

ROOT = Path(__file__).resolve().parent
CLI = ROOT / 'cli'
PYTHON = CLI / 'engine/runtime/windows-x64/python.exe'
DIAGRAMS = {'architecture', 'flow', 'swimlane', 'tree'}
ERRORS = {2:'USAGE', 3:'INPUT', 4:'OUTPUT', 5:'RUNTIME', 6:'ENGINE', 7:'RESULT', 8:'INTERNAL'}
ARTIFACTS = dict(vsdx='sealed.vsdx', png='read/preview.png', svg='read/preview.svg', review_html='review.html')
GATES = 'generation readback comparison file_check business geometry structure'.split()
UNSAFE = re.compile(r'[\x00-\x1f%!"&|<>^()*?]')


class InvalidArgument(ValueError):
    pass


def text(value):
    return isinstance(value, str) and bool(value.strip())


def strict_json(raw):
    def invalid(_):
        raise ValueError('non-JSON value')

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError('duplicate JSON key')
        return obj

    obj = json.loads(raw.decode('utf-8'), object_pairs_hook=unique, parse_constant=invalid)
    # Reject overflow and unpaired surrogates before writing a response.
    json.dumps(obj, ensure_ascii=False, allow_nan=False).encode('utf-8')
    return obj


def workspace(value):
    p = Path(value)
    if not p.is_absolute() or p.drive.startswith('\\') or UNSAFE.search(value):
        raise InvalidArgument('工作区须为本地绝对路径，避免命令特殊字符')
    p = p.resolve(strict=True)
    if not p.is_dir() or p.drive.startswith('\\') or p.is_relative_to(ROOT) or ROOT.is_relative_to(p):
        raise InvalidArgument('工作区须为已存在的独立目录，与程序目录互不包含')
    if UNSAFE.search(str(p)) or UNSAFE.search(str(ROOT)):
        raise InvalidArgument('程序或工作区路径含 CLI 不支持的特殊字符')
    return p


def local_path(base, value):
    """Validate each existing component, including dangling reparse points."""
    if not text(value) or ':' in value or UNSAFE.search(value) or Path(value).anchor:
        raise InvalidArgument('仅允许工作区内的非空相对路径')
    current = base
    for part in Path(value).parts:
        if (part == '..' or part.endswith((' ', '.')) or part.startswith('--')
                or os.path.isreserved(part)):
            raise InvalidArgument('路径含父级、保留名或不明确的参数')
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise InvalidArgument('路径不能经过符号链接或目录联接')
    actual = current.resolve()
    if not actual.is_relative_to(base):
        raise InvalidArgument('路径超出工作区')
    return actual


def inputs(base, source):
    files = sorted(source.glob('*.json')) if source.is_dir() else [source]
    snapshot = {}
    for path in files:
        local_path(base, str(path.relative_to(base)))
        if path.suffix.lower() != '.json':
            raise InvalidArgument('输入须为 JSON 文件或目录')
        # Missing/unreadable requests are diagnosed by the CLI itself.
        try:
            snapshot[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            snapshot[path] = None
    return snapshot


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def bounded(out, name, limit):
    path = local_path(out, name)
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit and info.st_nlink == 1, '文件类型或大小异常')
    with path.open('rb') as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())), '文件已替换')
        raw = stream.read(info.st_size+1)
    require(len(raw) == info.st_size and os.path.samestat(info, path.lstat()), '文件变化')
    return raw


def artifact(out, relative):
    p = local_path(out, relative)
    require(p.is_file() and p.stat().st_size, '缺失或空文件')
    return p


def check_items(data, out, snapshot):
    require(data['technical'] == 'PASS' and data['formal'] == 'NOT_RUN'
            and data['review_html'] == 'review.html', '批次状态或入口不符')
    artifact(out, 'review.html')
    index = strict_json(bounded(out, 'index.json', max(1048576, 262144*len(snapshot))))
    rows, items = index['entries'], data['items']
    require(index['formal'] == 'NOT_RUN' and isinstance(items, list) and isinstance(rows, list)
            and len(rows) == len(items) == len(snapshot) > 0, '输入数量不符')
    seen = set()
    for (path, digest), item, row in zip(snapshot.items(), items, rows):
        uid = item['run_id']
        require(re.fullmatch('[0-9a-f]{16}', uid) and uid not in seen and uid == row['run_id']
                and row['path'] == 'jobs/'+uid, '运行编号错配')
        seen.add(uid)
        source = path.read_bytes()
        require(item['input'] == path.name and row['case'] == path.stem and
                item['request_sha256'] == row['request_sha'] == digest == hashlib.sha256(source).hexdigest()
                and item['diagram_type'] == json.loads(source)['diagram_type'] in DIAGRAMS, '请求错配')
        require(item['technical'] == 'PASS' and item['formal'] == row['formal'] == 'NOT_RUN'
                and item['visual'] == item['outcome'] == row['visual'] == row['outcome'] == 'UNKNOWN'
                and all(item['audit'][key] == row[key] == 'PASS' for key in GATES), '题级状态冲突')
        expected = {key: row['path']+'/'+name for key, name in ARTIFACTS.items()}
        require(item['artifacts'] == expected, '交付路径不符')
        for name in expected.values():
            artifact(out, name)


def validate(receipt, rc, command, out, existed, snapshot):
    require(receipt['schema'] == 'visio.cli/1' and receipt['command'] == command
            and text(receipt['request_id']), '回执身份不符')
    ms = receipt['elapsed_ms']
    require(type(ms) in (int, float) and math.isfinite(ms) and ms >= 0, '耗时异常')
    require(type(receipt['exit_code']) is int and receipt['exit_code'] == rc
            and receipt['ok'] is (rc == 0), '状态与进程码冲突')
    data, error = receipt['data'], receipt['error']
    require(isinstance(data, dict) and not {'batch','delivery'} & data.keys(), '数据格式错误')
    if 'output_dir' in data:
        require(out is not None and Path(data['output_dir']) == out, '输出目录错配')
    if rc:
        require(rc in ERRORS and error['code'] == ERRORS[rc] and text(error['stage'])
                and text(error['message']) and not {'items','review_html'} & data.keys(), '失败回执异常')
        if rc == 7:
            require(command == 'generate' and error['stage'] == 'verify' and
                    data['engine_exit_code'] == 0 and Path(data['output_dir']) == out, '结果错误来源不符')
        if 'engine_exit_code' in data:
            engine = data['engine_exit_code']
            require(type(engine) is int and error.get('engine_exit_code') == engine
                    and (rc != 6 or engine != 0), '原码不符')
        return
    require(error is None, '成功回执带错误')
    if command == 'version':
        require(data['build'] == 'I2.0.1' and data['engine'] == 'I1.4'
                and data['protocol'] == 'visio.cli/1' and data['platform'] == 'windows-x64', '版本错配')
    elif command == 'capabilities':
        require(data['operation'] == 'generate' and data['request_schema'] == 'visio.request/0.1-draft'
                and set(data['diagram_type']) == DIAGRAMS and set(data['inputs']) == {'file','directory'}
                and set(data['outputs']) == {'vsdx','png','svg','html'} and text(data['limits']), '能力不符')
    else:
        require(not existed and Path(data['output_dir']) == out == out.resolve(strict=True)
                and type(data['engine_exit_code']) is int and data['engine_exit_code'] == 0, '输出或引擎状态不符')
        if command == 'doctor':
            require(data['receipt'] == 'SUCCESS.json' and data['status'] == 'PASS', '诊断失败')
            record = strict_json(artifact(out, data['receipt']).read_bytes())
            require(record['status'] == 'PASS' and record['manifest'] == data['manifest'] ==
                    hashlib.sha256((CLI/'engine/SHA256SUMS.txt').read_bytes()).hexdigest(), '自检清单不符')
        else:
            check_items(data, out, snapshot)


def failure(code, message):
    return dict(source='mcp_adapter', ok=False, error=dict(code=code, message=message))


def call(base, command, args, *, response_limit=None):
    argv = [str(PYTHON), '-I', '-B', '-S', '-X', 'utf8', str(CLI/'cli.py'), command]
    out, existed, snapshot = None, False, {}
    try:
        if command == 'generate':
            source = local_path(base, args['input'])
            snapshot = inputs(base, source)
            argv.append(str(source))
        if command in ('doctor', 'generate'):
            out = local_path(base, args['out'])
            existed = out.exists()
            argv.extend(['--out', str(out)])
    except (OSError, RuntimeError, UnicodeError) as ex:
        raise InvalidArgument('工作区路径无法安全解析') from ex
    argv.append('--json')
    try:
        proc = subprocess.run(argv, shell=False, stdin=subprocess.DEVNULL, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        return failure('START', '无法启动私有 CLI，请检查完整解压目录')
    if response_limit is not None and len(proc.stdout) > response_limit:
        return failure('RESPONSE_TOO_LARGE', '批量 CLI 回执超过限制，未确认交付')
    if proc.returncode not in {0, *ERRORS}:
        return failure('INTERRUPTED', 'CLI 进程异常退出，未确认交付')
    try:
        obj = strict_json(proc.stdout)
    except (ValueError, RecursionError, OverflowError):
        return failure('INVALID_JSON', 'CLI 未返回唯一的 UTF-8 JSON 回执')
    try:
        validate(obj, proc.returncode, command, out, existed, snapshot)
    except (ValueError, OSError, KeyError, TypeError, OverflowError, RuntimeError):
        return failure('MISMATCH', 'CLI 回执与进程、请求、状态或输出文件不一致')
    return obj
