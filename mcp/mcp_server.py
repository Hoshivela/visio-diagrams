"""2.6.0: one local, sequential MCP session, owned by its stdio client."""
import ctypes
import json
import os
from pathlib import Path
import queue
import sys
import threading

# The bundled _pth deliberately omits the script directory.
sys.path.append(str(Path(__file__).resolve().parent))
import cli_bridge as bridge
import direct_draw
import batch_draw

PROTOCOL = '2025-06-18'
TOOLS = {
    'visio_version': ('version', (), '查询冻结 CLI 的构建号、协议、引擎和目标平台。'),
    'visio_capabilities': ('capabilities', (), '查询请求版本、architecture、flow、swimlane、tree 及交付格式和限制。'),
    'visio_doctor': ('doctor', ('out',), '运行离线环境诊断。out 为工作区内尚不存在的相对目录。自检通过不代表制图通过。'),
    'visio_generate': ('generate', ('input', 'out'),
        '仅用于已有的 visio.request/0.1-draft 文件或目录。新建单图直接用 visio_draw，多图用 visio_draw_batch。input 为 JSON 文件或只取第一层 JSON 的目录，'
        '支持 architecture、flow、swimlane、tree。out 须为新目录，路径均相对工作区。'
        '技术 PASS 表示生成、独立回读和技术核对通过。视觉与最终结论未知，原生 Visio 未验证。'),
}


def tool_list():
    tools = [dict(name='visio_draw', description=direct_draw.DESCRIPTION, inputSchema=direct_draw.SCHEMA, annotations=dict(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))]
    tools.append(dict(name='visio_draw_batch', description=batch_draw.DESCRIPTION, inputSchema=batch_draw.SCHEMA,
                      annotations=dict(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)))
    for name, (_, fields, description) in TOOLS.items():
        props = {key: dict(type='string', minLength=1, pattern=r'\S',
                           description='相对路径，JSON 文件或目录' if key == 'input' else '新建输出目录的相对路径')
                 for key in fields}
        schema = dict(type='object', properties=props, required=list(fields), additionalProperties=False)
        tools.append(dict(name=name, description=description, inputSchema=schema))
    return dict(tools=tools)


def bind_process_tree():
    """Keep the sole, non-inheritable job handle until OS process teardown."""
    class BasicLimits(ctypes.Structure):
        _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                    ('flags', ctypes.c_ulong), ('min_set', ctypes.c_size_t), ('max_set', ctypes.c_size_t),
                    ('active', ctypes.c_ulong), ('affinity', ctypes.c_size_t),
                    ('priority', ctypes.c_ulong), ('scheduling', ctypes.c_ulong)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [('basic', BasicLimits), ('io_counters', ctypes.c_ulonglong * 6),
                    ('memory_limits_and_peaks', ctypes.c_size_t * 4)]

    dll = ctypes.WinDLL('kernel32', use_last_error=True)
    handle = ctypes.c_void_p
    dll.CreateJobObjectW.restype = handle
    dll.GetCurrentProcess.restype = handle
    dll.SetInformationJobObject.argtypes = (handle, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong)
    dll.AssignProcessToJobObject.argtypes = (handle, handle)
    job = dll.CreateJobObjectW(None, None)
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not dll.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) \
            or not dll.AssignProcessToJobObject(job, dll.GetCurrentProcess()):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def error(rid, code, message):
    return dict(jsonrpc='2.0', id=rid, error=dict(code=code, message=message))


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def tool_result(obj):
    return dict(isError=not obj['ok'], structuredContent=obj,
                content=[dict(type='text', text=encode(obj))])


class Session:
    def __init__(self, base):
        self.base = base
        self.state = 'new'

    def call(self, params):
        name, args = params.get('name'), params.get('arguments', {})
        if not isinstance(name, str) or params.keys() - {'name', 'arguments', '_meta'}:
            raise bridge.InvalidArgument('工具名或调用参数无效')
        try:
            if name == 'visio_draw':
                result = direct_draw.draw(self.base, args)
            elif name == 'visio_draw_batch':
                result = batch_draw.draw(self.base, args)
            elif name in TOOLS:
                cmd, fields, _ = TOOLS[name]
                if not isinstance(args, dict) or set(args) != set(fields) or not all(map(bridge.text, args.values())):
                    raise bridge.InvalidArgument('请按 inputSchema 提供必填参数，不接受额外字段')
                result = bridge.call(self.base, cmd, args)
            else:
                raise bridge.InvalidArgument('未知工具名')
        except bridge.InvalidArgument:
            raise
        except Exception:
            result = bridge.failure('INTERNAL', '适配层处理异常，未确认交付')
        return tool_result(result)

    def dispatch(self, raw):
        try:
            msg = bridge.strict_json(raw)
        except (ValueError, RecursionError, OverflowError):
            return error(None, -32700, '需要单行 UTF-8 JSON')
        if (not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0'
                or not isinstance(msg.get('method'), str)
                or 'id' in msg and type(msg['id']) not in (str, int)
                or 'result' in msg or 'error' in msg):
            return error(None, -32600, '无效 JSON-RPC 请求')
        method, params = msg['method'], msg.get('params', {})
        if 'id' not in msg:
            if method == 'notifications/initialized' and self.state == 'negotiated' and isinstance(params, dict):
                self.state = 'ready'
            return None
        rid = msg['id']
        if not isinstance(params, dict) or '_meta' in params and not isinstance(params['_meta'], dict):
            return error(rid, -32602, 'params 须为对象')
        if method == 'initialize':
            if self.state != 'new':
                return error(rid, -32600, '会话已协商')
            client = params.get('clientInfo')
            if not (bridge.text(params.get('protocolVersion')) and isinstance(params.get('capabilities'), dict)
                    and isinstance(client, dict) and bridge.text(client.get('name')) and bridge.text(client.get('version'))):
                return error(rid, -32602, '初始化参数不完整')
            # Return our sole supported version even when the proposed version differs.
            self.state = 'negotiated'
            result = dict(protocolVersion=PROTOCOL, capabilities=dict(tools={}),
                          serverInfo=dict(name='visio-diagrams', version='2.6.0'))
        elif method == 'ping':
            result = {}
        elif method not in ('tools/list', 'tools/call'):
            return error(rid, -32601, '未知方法')
        elif self.state != 'ready':
            return error(rid, -32002, '请先完成初始化和 initialized 通知')
        elif method == 'tools/list':
            result = tool_list()
        else:
            try:
                result = self.call(params)
            except direct_draw.ParameterError as exc:
                reply = error(rid, -32602, str(exc))
                reply['error']['data'] = exc.detail
                return reply
            except bridge.InvalidArgument as exc:
                return error(rid, -32602, str(exc))
        return dict(jsonrpc='2.0', id=rid, result=result)


def serve(session, inbox):
    for line in iter(inbox.get, None):
        response = session.dispatch(line)
        if response is not None:
            try:
                sys.stdout.buffer.write(encode(response).encode('utf-8') + b'\n')
                sys.stdout.buffer.flush()
            except OSError:
                os._exit(0)  # The client closed its response pipe.


def main():
    if len(sys.argv) != 3 or sys.argv[1] != '--workspace':
        print('用法：mcp_server.py --workspace 已存在的工作区绝对路径', file=sys.stderr)
        return 2
    try:
        base = bridge.workspace(sys.argv[2])
        job = bind_process_tree()
    except bridge.InvalidArgument as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, RuntimeError, ValueError) as exc:
        print('工作区不可用或无法绑定进程树', getattr(exc, 'winerror', None), file=sys.stderr)
        return 2
    # Keep reading stdin while a CLI call is blocked. EOF cuts off in-flight work;
    # the kernel also reclaims descendants if the client forcibly ends the server.
    inbox = queue.SimpleQueue()
    worker = threading.Thread(target=serve, args=(Session(base), inbox), daemon=True)
    worker.start()
    try:
        for line in sys.stdin.buffer:
            inbox.put(line)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    inbox.put(None)
    worker.join(0.5)
    if worker.is_alive():
        os._exit(0)
    return 0


if __name__ == '__main__':
    sys.exit(main())
