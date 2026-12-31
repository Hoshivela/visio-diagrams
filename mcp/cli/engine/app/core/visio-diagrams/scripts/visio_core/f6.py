"""Explicit F6 candidate ZIP command. No ambient install, migration or automatic fallback."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from time import monotonic
from uuid import uuid4

from . import session_guard as guard
from .version_doctor import CANDIDATE, DRAFT, inspect_versions

ROOT = Path(__file__).resolve().parents[2]
FORMAT = "visio.candidate-workspace/f65.1"


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _new(path, data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")


def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _unique(pairs):
    item = {}
    for k, v in pairs:
        _require(k not in item, "DUPLICATE_JSON_KEY "+k)
        item[k] = v
    return item


def _workspace(folder, create):
    """Only bootstrap a brand new, explicitly chosen workspace. Never mark a preexisting store."""
    path = folder.absolute()
    _require(not path.is_symlink() and not path.is_junction(), "INDIRECT_WORKSPACE")
    root = path.resolve()
    _require(not root.is_relative_to(ROOT), "WORKSPACE_INSIDE_PACKAGE")
    db = root/"versions"
    identity = root/"workspace.json"
    if create:
        root.mkdir(exist_ok=False)
        db.mkdir()
        (root/"attempts").mkdir()
        _new(db/".isolated", b"private-test/1")
        _new(identity, _json(dict(format=FORMAT, root=str(root))))
    for p in (identity, db, db/".isolated", root/"attempts", root/guard.LEDGER_FILENAME):
        _require(not p.is_symlink() and not p.is_junction(), "INDIRECT_WORKSPACE_MEMBER")
    _require(json.loads(identity.read_bytes()) == dict(format=FORMAT, root=str(root))
             and (db/".isolated").read_bytes() == b"private-test/1"
             and (root/"attempts").is_dir(), "WORKSPACE_MISMATCH")
    return root


def _blocked(code, detail=None, *, stage=None, path=None, guidance=None):
    reason = dict(code=code, detail=detail)
    if stage:
        reason.update(path=path, reason=f"{stage}失败，未执行制图业务。{detail or ''}")
    return dict(action="STOP", execution="BLOCKED", quality="NOT_RUN", native="NOT_RUN",
                generated=False, deliverable=False, wrote_version=False, stored=False, calls=0,
                reasons=[reason], next=guidance or "核实完整候选包、请求和工作区后再操作")


class _Attempt:
    """One outer guard around a real dispatch. Neither ReviewRound nor a version is a billable unit."""
    def __init__(self, root, request):
        self.id = uuid4().hex
        self.root = root
        self.request = request
        self.folder = root/"attempts"/self.id
        self.output = root/(self.id+".vsdx")
        self.report = self.output.with_suffix(".json")
        self.started = self.lock = self.locked = self.bound = None
        self.policy = ("count", 1)

    def admit(self):
        # Called once after successful semantic/adapter checks and just before the engine.
        _require(self.started is None, "DUPLICATE_DISPATCH")
        try:
            self.lock = os.open(self.root/".generation-lock",
                                os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_TEMPORARY)
        except FileExistsError:
            raise ValueError("SESSION_BUSY") from None
        source = self.folder/"request.json"
        _new(source, _json(self.request))
        self.identity = guard.request_identity(source, options={"entry": "f6"})
        _require(self.identity, "INVALID_IDENTITY")
        allowed, seconds, self.locked, self.lock_code = guard.acquire_call_budget(
            self.output, request_policy=self.policy, request_id=self.identity)
        if not allowed:
            raise ValueError(self.locked["lock_reason"])
        self.started = monotonic()
        self.deadline = self.started + seconds

    def bind(self, receipt, audit):
        # Only called with the live, sealed recheck inside versions._render's caller.
        # Destination names sit next to the ledger, as required by _accepted_hashes.
        gate = audit["deliveryGate"]
        original = self.folder/"out"/receipt["files"][0]["path"]
        digest = receipt["files"][0]["sha256"]
        _require(audit["stored"] is False and audit["deliverable"] is False and audit["reused"]
                 and gate["decision"] == "ACCEPT" and gate["deliverable"] is True
                 and gate["status"] == "PASS" and gate["sha256"] == digest == audit["sha256"]
                 and gate["nativeEvidence"]["sourceSha256"] == digest == _sha(original)
                 and monotonic() < self.deadline, "DELIVERY_IDENTITY")
        self.bound = original, digest, gate

    def finish(self, reply):
        reply.update(run_id=self.id, deliverable=False, session=None,
                     session_note="F6 generation guard", workspace=str(self.root))
        if self.folder.is_dir():
            reply["diagnostics"] = str(self.folder)
        if self.locked:
            reply.update(action="STOP", execution="QUOTA_LOCKED", lock_reason=self.locked["lock_reason"],
                         session=self.locked["session"], retry_allowed=False, prior=self.locked["best_artifacts"],
                         next="停止生成。历史文件仅作定位，可读取或恢复已有版本")
            return self.lock_code
        if self.started is None:
            target = reply.get("target", {})
            if target.get("healthy"):
                p = self.root/"versions"/self.request["version"]["document"]
                p = p/"versions"/target["version"]/"artifacts"/target["file"]
                reply.update(original=str(p), sha256=target["sha256"], evidence_origin="historical_only")
            return 0 if reply["execution"] == "SUCCEEDED" else 2

        ok = reply["execution"] == "SUCCEEDED" and self.bound is not None
        offline = reply["execution"] == "CANDIDATE_ONLY"
        data = dict(status="FAILED", run_id=self.id, gate_status=reply["quality"], action_directive="BLOCKED")
        try:
            if reply.get("candidate"):
                preview = (self.folder/"out"/reply["candidate"]["path"]).with_name("preview.svg")
                if preview.is_file():
                    data["layout_fingerprint"] = _sha(preview)
            if ok:
                original, digest, gate = self.bound
                _require(not reply.get("wrote_version") or reply["target"]["sha256"] == digest, "VERSION_DIGEST")
                _new(self.output, original.read_bytes())
                _require(_sha(self.output) == digest, "FINAL_BYTES")
                _new(self.report, _json(dict(deliveryGate=gate, run_id=self.id, sha256=digest)))
                files = dict(vsdx=self.output.name, full_report_path=self.report.name)
                _require(guard._accepted_hashes(files, self.root), "FINAL_REPORT_MISMATCH")
                data.update(status="GENERATED", action_directive="DELIVER", artifacts=files,
                            metrics=dict(crossings=gate["metrics"]["crossingCount"],
                                         severe_detours=gate["metrics"]["severeDetourCount"]))
            elif offline:
                data["status"] = "DEGRADED"
        except (ValueError, KeyError, OSError) as exc:
            ok = False
            reply.update(action="STOP", execution="OUTPUT_FAILED", next="检查保存位置并先读取当前指针")
            reply["reasons"].append(dict(code="OUTPUT_FAILED", detail=str(exc)))
        finally:
            summary = guard.record_call_result(self.output, data, monotonic()-self.started,
                                               request_policy=self.policy, request_id=self.identity)
            reply.update(session=summary["session"], retry_allowed=summary["retry_allowed"],
                         lock_reason=summary.get("lock_reason"))
        if ok:
            reply.update(deliverable=True, action="DELIVER", output=str(self.output), sha256=digest,
                         report=str(self.report), next="按回执交付绑定的原始 VSDX，停止生成")
        return 0 if ok or (offline and reply["action"] == "COMPARE_ONLY") else 1


def _run(args, q, root):
    from ._request.versions import execute
    attempt = _Attempt(root, q)
    try:
        try:
            x = execute(q, attempt.folder, request_id=attempt.id, store_root=root/"versions",
                        version_id=args.version_id, authorize_structure=args.authorize_structure, _host=attempt)
        except Exception as exc:
            x = _blocked("EXECUTION_ERROR", str(exc))
            if attempt.started is not None:
                x.update(quality="UNKNOWN", native="UNKNOWN", wrote_version=None, stored=None)
        code = attempt.finish(x)
        if attempt.folder.exists():
            modules = {n: str(Path(m.__file__).resolve()) for n, m in tuple(sys.modules.items())
                       if (n == "visio_core" or n.startswith("visio_core.")) and getattr(m, "__file__", None)}
            _new(attempt.folder/"sources.json", _json(dict(python=sys.executable, cli=sys.argv[0],
                                                          package=str(ROOT), modules=modules)))
            _new(attempt.folder/"result.json", _json(x))
        # Keep the command receipt small. The complete generation record stays in diagnostics.
        if "analysis" in x:
            a = x.pop("analysis")
            x["questions"] = a["questions"]
        if "target" in x:
            x["target"] = {k: v for k, v in x["target"].items() if k not in ("request", "attachments")}
        x.update(operation=q.get("operation", "generate"))
        x.setdefault("next", "读取当前指针和原件，后续操作使用实际返回的 ID")
        return x, code
    finally:
        if attempt.lock is not None:
            os.close(attempt.lock)


def main(argv):
    parser = argparse.ArgumentParser(prog="visio-core --f6", description=__doc__, allow_abbrev=False)
    parser.add_argument("--workspace", required=True, type=Path, help="One dedicated candidate workspace per session")
    parser.add_argument("--skill-file", type=Path, help="Actual loaded Skill document (required for Agent editions)")
    parser.add_argument("--init", action="store_true", help="Initialize a new, nonexistent candidate workspace")
    parser.add_argument("--authorize-structure", action="store_true", help="Host explicitly permits endpoint edits")
    parser.add_argument("--version-id", help="Optional host version ID for explicit writes")
    parser.add_argument("input", nargs="?", type=Path, help="UTF-8 visio.request/0.1-draft request")
    args = parser.parse_args(argv)
    result, code = None, 2
    stage, path = "请求读取", "$"
    guidance = "请核对输入文件路径、UTF-8 JSON 对象和重复字段，初始化时不传请求。"
    try:
        _require(args.init == (args.input is None), "SUPPLY_INIT_OR_REQUEST")
        q = None if args.init else json.loads(args.input.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
        _json(q)  # Reject non-finite input before any admission or receipt serialization.
        _require(args.init or isinstance(q, dict), "INVALID_REQUEST")
        stage, path = "运行环境与清单预检", "compatibility.checks"
        guidance = "请核查 doctor 结果、运行环境、候选包清单及配套 Skill，恢复完整匹配版本后再试。"
        check = inspect_versions(ROOT, workflow="f6", skill_path=args.skill_file, declared_schema=DRAFT if args.init else q.get("schema"),
                                 skill_origin="caller_supplied" if args.skill_file else "not_supplied")
        if check["status"] != "COMPATIBLE" or check["tool_version"] != CANDIDATE:
            failed = [row["component"] for row in check["checks"] if row["state"] != "PASS"]
            if failed == ["schema"]:
                path, guidance = "$.schema", f"请核对请求协议，F6 要求 schema 为 {DRAFT}。"
            result = dict(_blocked("VERSION_MISMATCH", "、".join(failed) or "tool_version",
                                   stage=stage, path=path, guidance=guidance), compatibility=check)
        else:
            stage, path = "工作区预检", "--workspace"
            guidance = ("请核对目标路径和写入权限，初始化只适用于尚不存在的新目录。"
                        if args.init else "请检查原工作区的路径、workspace.json、versions 和 attempts，请勿重置会话。")
            root = _workspace(args.workspace, args.init)
            if args.init:
                result = dict(action="REPORT", execution="INITIALIZED", workspace=str(root), deliverable=False,
                              next="使用同一工作区提交请求")
                code = 0
            else:
                stage = None
                guidance = "请检查运行环境和工作区诊断，先核实版本与计次记录。"
                result, code = _run(args, q, root)
            result["candidate_version"] = CANDIDATE
    except (ValueError, TypeError, KeyError, OSError, ImportError, RecursionError) as exc:
        result = _blocked("INVALID_CONTEXT", str(exc), stage=stage, path=path, guidance=guidance)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return code
