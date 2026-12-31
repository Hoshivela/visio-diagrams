"""Explicit private, isolated revision operations. No public entry or session ledger."""
from copy import deepcopy
import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

from . import SCHEMA, analyze_request
from .dispatch import dispatch
from .review import ReviewRound
from ._managed_store import (ManagedStore, commit, digest, document_path, preflight, require,
                             stable, vs)


def _write(path, obj):
    with path.open("xb") as f:
        f.write(vs._json(obj))


def _context(q, op):
    require(q.get("schema") == SCHEMA, "INVALID_SCHEMA", "$.schema")
    require(op in ("generate", "inspect", "restore", "revise"), "UNKNOWN_OPERATION", "$.operation")
    v = q.get("version")
    require(isinstance(v, dict), "VERSION_REQUIRED", "$.version")
    fields = ["document", "branch"]
    if op not in ("generate", "inspect"):
        fields.append("base")
    if op != "inspect":
        fields += ["expected_selected", "expected_head"]
    for key in fields:
        require(key in v, "MISSING_FIELD", "$.version."+key)
    allowed = fields + (["base"] if op == "inspect" else ["new_branch"] if op == "revise" else [])
    for key, value in v.items():
        path = "$.version."+key
        require(key in allowed, "UNKNOWN_FIELD", path, reason="请核对版本字段，当前操作允许 " + "、".join(allowed))
        if op == "generate" and key.startswith("expected_"):
            require(value is None, "EXPECTED_EMPTY", path, expected=None, actual=value)
        else:
            require(value is not None, "NULL_NOT_ALLOWED", path)
            stable(value, path)
    if op != "generate":
        allowed = ["schema", "operation", "version"] + (["changes"] if op == "revise" else [])
        for key in q:
            require(key in allowed, "UNKNOWN_FIELD", "$."+key,
                    reason="请核对请求字段，当前操作允许 " + "、".join(allowed))
    return v


def _edit(original, changes, document, authorized):
    """Apply the complete batch on a copy. Then run the existing semantic checks."""
    require(isinstance(changes, list) and changes, "EMPTY_CHANGES", "$.changes")
    business = deepcopy(original)
    content = business["content"]
    nodes = {n["id"]: n for n in content["nodes"]}
    edges = {e["id"]: e for e in content["edges"]}
    seen, edits = set(), []
    for i, change in enumerate(changes):
        path = f"$.changes[{i}]"
        require(isinstance(change, dict) and set(change) == {"id", "field", "value"}, "CHANGE_FIELDS", path)
        key, field, value = (change[k] for k in ("id", "field", "value"))
        require(isinstance(key, str) and bool(key.strip()), "INVALID_ID", path+".id")
        require(field in ("text", "to", "orientation"), "UNSUPPORTED_CHANGE", path+".field", actual=field)
        require(isinstance(value, str) and value.strip(), "INVALID_VALUE", path+".value")
        require((key, field) not in seen, "DUPLICATE_CHANGE", path+".field", actual=key)
        seen.add((key, field))
        if field == "orientation":
            require(key == document and business.get("diagram_type") == "swimlane",
                    "ORIENTATION_TARGET", path+".id", actual=key)
            obj = business["layout_intent"]
        else:
            obj = (nodes if field == "text" else edges).get(key)
            require(obj is not None, "UNKNOWN_OBJECT", path+".id", actual=key)
            if field == "to":
                require(value in nodes, "DANGLING_ENDPOINT", path+".value", actual=value, edge=key)
                require(authorized is True, "STRUCTURE_AUTHORIZATION_REQUIRED", path, actual=key)
        require(obj.get(field) != value, "UNCHANGED_VALUE", path+".value", actual=value)
        edits.append(dict(change, old=obj.get(field)))
        obj[field] = value
    return business, edits


def _prepare(q, op, v, path, identifier, authorized, reply, guard):
    ctx = dict(branch=v.get("new_branch", v["branch"]), base=v.get("base"), parent=None,
               changes=q.get("changes"))
    if op == "generate":
        require(not path.exists(), "DOCUMENT_EXISTS", "$.version.document")
        reply["before"] = dict(head=None, selected=None, heads={}, latest_record=None)
        business = deepcopy(q)
    else:
        store = ManagedStore.reader(path)
        pointers, record, loaded = preflight(store, v, op, identifier)
        reply.update(before=pointers, after=pointers)
        if op == "inspect":
            require(store.pointers()["branch_head_version_id"] == pointers["heads"]
                    and store.pointers()["selected_version_id"] == pointers["selected"],
                    "READ_CONFLICT", "$.version")
            reply.update(target=record, action="REPORT", stored=True, mode="ORIGINAL_READ",
                         execution="SUCCEEDED")
            return None, None
        guard["binding"] = digest(path/"versions"/v["base"]/"manifest.json")
        if op == "restore":
            guard["sha256"] = record["sha256"]
            reply.update(mode="ORIGINAL_SELECTION", eligible=True)
            return None, None
        business, reply["edits"] = _edit(record["request"], q.get("changes"), v["document"], authorized)
        ctx.update(parent=loaded["state"], store=store)
        reply["parent_engine"] = record["engine"]
    business["version"] = dict(document=v["document"], branch=ctx["branch"])
    return business, ctx


def _render(business, ctx, folder, request_id, allow_fixture, deadline, reply, host=None):
    a = analyze_request(business)
    if a["receipt"]["action"] != "READY_FOR_COMPARE":
        reasons = a["receipt"]["reasons"]
        if a["receipt"]["action"] == "CLARIFY":
            guidance = "请一次确认 questions 中的业务问题，保留已有动作、条件和目标。"
        elif a["receipt"]["input"] == "INVALID":
            guidance = "请按 reasons 中的 path 核对字段名称、取值和引用，保留原始需求后再提交。"
        elif a["receipt"]["capability"] == "UNVERIFIED":
            guidance = "能力尚未验证，已停止生成。请保留原请求并核实工具能力，无需补交已有信息或添加连线。"
        else:
            guidance = "当前能力不支持所列要求，已停止生成。请保留原始约束，调整需求前先取得确认。"
        reply.update(analysis=a, reasons=reasons, action=a["receipt"]["action"], next=guidance)
        return
    require(a["receipt"]["planned_engine"] == reply.get("parent_engine", a["receipt"]["planned_engine"]),
            "ENGINE_CHANGED", "$.diagram_type")
    folder.mkdir(parents=True, exist_ok=False)
    _write(folder/"business.json", business)
    if host is not None:
        ctx["admit"] = host.admit
    live = ReviewRound(business, folder/"out", request_id=request_id,
                       allow_fixture=allow_fixture, _candidate=ctx)
    d = live.receipt
    _write(folder/"dispatch.json", d)
    reply.update(engine=d["engine"], generated=d["execution"] == "GENERATED",
                 calls=d["calls"], mode=ctx.get("mode", "F_FULL" if d["calls"] else "NOT_RUN"))
    if not reply["generated"]:
        guidance = "查看候选分派诊断"
        if any(r["code"] == "UNSUPPORTED_ADAPTER" for r in d["reasons"]):
            guidance = "当前适配器无法保留所列要求，未调用生成。请保留原请求，调整业务或样式前先取得确认。"
        reply.update(action=d["action"], reasons=d["reasons"], next=guidance)
        return
    if d["engine"].startswith("F."):
        state = ctx["state"]
        reply["preserved"] = state["geometry"].get("preserved", [])
        reply["reused_routes"] = [e["connection_id"] for e in state["routes"].get("edges", [])
                                  if e.get("reused")]
        if reply["preserved"] or reply["reused_routes"]:
            reply["mode"] = "F_REPLAN_WITH_REUSE"
    if host is not None:
        deadline = host.deadline
        if a["normalized"]["delivery"]["verification"] == "offline":
            reply.update(quality="UNKNOWN", candidate=d["files"][0], offline=d["offline"],
                         reasons=d["reasons"], action=d["action"], execution="CANDIDATE_ONLY",
                         next="仅离线对照，未获交付或版本写入资格")
            return
    audits = []
    for name in ("audit", "repeat"):
        result = live.verify(folder/"native", selected=True, deadline=deadline)
        _write(folder/(name+".json"), result)
        audits.append(result)
    first, current = audits
    reply.update(native=current["native"], quality=current["status"], reused=current["reused"],
                 candidate=d["files"][0], audit_reason=current["reason"])
    require(first["status"] == current["status"] == "PASS" and current["reused"] is True
            and current["native"] == "PASS" and current["sha256"] == d["files"][0]["sha256"]
            and current["deliverable"] is False and current["stored"] is False
            and (deadline is None or monotonic() < deadline), "REVIEW_REJECTED", "audit",
            actual=current["reason"], diagnostics=d["reasons"])
    delivery = d["analysis"]["normalized"]["delivery"]
    require(delivery["purpose"] == "production" and delivery["verification"] == "formal"
            and not a["facts"].get("test") and "reference" not in ctx, "COMPARISON_ONLY", "$.delivery",
            actual=delivery)
    gate = current["deliveryGate"]
    require(gate["decision"] == "ACCEPT" and gate["deliverable"] is True
            and gate["nativeEvidence"]["cleanup"]["status"] == "PASS", "GATE_BLOCKED", "deliveryGate")
    return d, current


def _stage(business, ctx, folder, reply, guard, d, audit):
    state, gate = ctx["state"], audit["deliveryGate"]
    original = folder/"out"/d["files"][0]["path"]
    if d["engine"].startswith("F."):
        # Keep the offline report as such. The new quality comes from this live round.
        require(state["status"] == "UNKNOWN" and state["quality"] == "UNKNOWN"
                and state["inspection"]["deliveryGate"]["sha256"] == audit["sha256"]
                and not state["diagnostics"], "FLOW_STATE", "candidate")
        state.update(status="PASS", quality="PASS", native_gate=gate)
    bound = dict(request=business, document=guard["version"]["document"], version=guard["new"],
                 parent=ctx["base"], branch=ctx["branch"], engine=d["engine"], mode=reply["mode"],
                 file=original.name, sha256=audit["sha256"], eligibility="production/formal")
    guard["sha256"] = audit["sha256"]
    artifacts = {original.name: original}
    hashes = {original.name: audit["sha256"]}
    for name, body in (("business.json", bound), ("gate.json", gate)):
        p = folder/("bound-"+name)
        _write(p, body)
        artifacts[name] = p
        hashes[name] = vs._digest(vs._json(body))
    for name in ("native-preview.png", "native.json", "progress.json", "owner.json"):
        artifacts[name] = folder/"native"/"desktop"/name
        hashes[name] = audit["artifacts"][name]
    reply["eligible"] = True
    return dict(state=state, events=ctx.get("events", ()), artifacts=artifacts, hashes=hashes)


def execute(request, folder=None, *, request_id, store_root=None, version_id=None,
            authorize_structure=False, allow_fixture=False, deadline=None, fixture_parent=None, _host=None):
    """Private host supplies paths and authorization. Never accept them from request JSON."""
    q = deepcopy(request)
    op = q.get("operation", "generate") if isinstance(q, dict) else None
    v = q.get("version") if isinstance(q, dict) else None
    unversioned = op == "generate" and (store_root is None or not isinstance(v, dict)
                                        or not {"expected_head", "expected_selected"}.intersection(v))
    if unversioned and _host is None:
        return dispatch(q, folder, request_id=request_id, allow_fixture=allow_fixture)
    reply = dict(request_id=request_id, operation=op, version_context=v, generated=False,
                 stored=False, wrote_version=False, eligible=False, selected=False, deliverable=False,
                 quality="NOT_RUN", native="NOT_RUN", calls=0, action="STOP", execution="BLOCKED",
                 session=None, session_note="private path without session guard", reasons=[])
    guard = {}
    try:
        require(isinstance(q, dict), "INVALID_REQUEST", "$")
        if unversioned:
            require(version_id is None, "EXPLICIT_CREATE_REQUIRED", "version_id")
            ctx = dict(branch=None, base=None, parent=None, changes=None)
            result = _render(q, ctx, Path(folder), request_id, False, deadline, reply, _host)
            if result:
                _host.bind(*result)
                reply.update(eligible=True, execution="SUCCEEDED", action="REPORT")
            return reply
        v = _context(q, op)
        require(store_root is not None, "ISOLATION_REQUIRED", "store_root")
        path = document_path(store_root, v["document"])
        new = None
        if op in ("generate", "revise"):
            new = stable(version_id if version_id is not None else "v-"+uuid4().hex, "version_id")
            require(folder is not None and not Path(folder).resolve().is_relative_to(path.parent),
                    "ATTEMPT_OUTSIDE_STORE_REQUIRED", "folder")
        guard.update(operation=op, new=new, version=v)
        business, ctx = _prepare(q, op, v, path, new, authorize_structure, reply, guard)
        if op == "inspect":
            return reply
        options = {}
        if business:
            if fixture_parent is not None:
                require(op == "generate" and allow_fixture is True
                        and business.get("delivery", {}).get("purpose") == "fixture",
                        "FIXTURE_ONLY", "fixture_parent")
                ctx["reference"] = {k: deepcopy(fixture_parent[k]) for k in ("geometry", "scene")}
            result = _render(business, ctx, Path(folder), request_id, allow_fixture, deadline, reply, _host)
            if not result:
                return reply
            if _host is not None:
                _host.bind(*result)
            options = _stage(business, ctx, Path(folder), reply, guard, *result)
        after, record = commit(path, guard, **options)
        reply.update(after=after, target=record, selected=True, stored=True, wrote_version=bool(new),
                     action="REPORT", execution="SUCCEEDED")
    except (ValueError, TypeError, AttributeError, KeyError, OSError, TimeoutError, IndexError) as exc:
        details = getattr(exc, "details", {})
        code = getattr(exc, "code", type(exc).__name__)
        reply.update(reasons=[dict(code=code, detail=str(exc), **details)],
                     next="检查诊断，先 inspect 刷新两指针和附件，再明确目标")
        if code in ("UNKNOWN_FIELD", "INVALID_ID", "INVALID_VALUE", "UNKNOWN_OPERATION", "EXPECTED_EMPTY",
                    "NULL_NOT_ALLOWED", "CHANGE_FIELDS", "UNSUPPORTED_CHANGE"):
            hints = {"INVALID_ID": "请使用有效标识，版本标识以英文字母或数字开头，限字母、数字、点、短横线和下划线。",
                     "INVALID_VALUE": "变更值必须是非空字符串。",
                     "UNKNOWN_OPERATION": "允许 generate、revise、inspect 和 restore。",
                     "EXPECTED_EMPTY": "创建首版时 expected_selected 与 expected_head 均须为 null。",
                     "NULL_NOT_ALLOWED": "请使用实际版本上下文中的有效标识，不能为 null。",
                     "CHANGE_FIELDS": "每项变更必须仅含 id、field、value。",
                     "UNSUPPORTED_CHANGE": "当前仅支持修改 text、to 或 orientation。"}
            reply["reasons"][0].setdefault("reason", hints.get(code, "请核对字段名。"))
            reply["next"] = "请核对所列路径和允许形式，保留用户需求再修正请求。"
        if "pointers" in details:
            reply["after"] = details["pointers"]
        if code in ("UNKNOWN_OBJECT", "DANGLING_ENDPOINT", "STRUCTURE_AUTHORIZATION_REQUIRED",
                    "EXPLICIT_BRANCH_REQUIRED", "EMPTY_CHANGES", "DUPLICATE_CHANGE", "MISSING_FIELD"):
            reply.update(action="CLARIFY", next="明确新分支或指定当前头" if code == "EXPLICIT_BRANCH_REQUIRED"
                         else "按字段位置补正业务请求或授权后重试")
        if guard.get("published"):
            reply.update(stored=None, wrote_version=None, selected=None, execution="UNCONFIRMED",
                         next="发布后复读异常，禁止盲重试，先检查版本和选择记录")
    return reply
