"""Directory-scoped session quota, shared wall-clock budget and stagnation stop for Agent calls."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4

LEDGER_FILENAME = ".visio-session.json"
ACTIVE_WINDOW_SECONDS = 900.0
MAX_RENDER_CALLS = 4
MAX_SINGLE_CALL_SECONDS = 90.0
MAX_SESSION_SECONDS = 240.0
MAX_FAST_ERRORS = 2
MAX_ARCHIVED_SESSIONS = 3


def _fresh_session(now: float) -> dict:
    return {
        "schemaVersion": 1,
        "sessionId": uuid4().hex[:12],
        "startedEpoch": now,
        "lastUpdatedEpoch": now,
        "renderCalls": 0,
        "fastErrors": 0,
        "elapsedSeconds": 0.0,
        "noImprovementStreak": 0,
        "locked": False,
        "lockReason": None,
        "best": None,
        "history": [],
        "archived": [],
    }


def ledger_path_for(output_path: str | Path) -> Path:
    out = Path(output_path)
    parent = out.parent.resolve() if out.parent else Path.cwd().resolve()
    return parent / LEDGER_FILENAME


def load_ledger(output_path: str | Path, *, now: float | None = None) -> tuple[Path, dict]:
    now = time.time() if now is None else float(now)
    path = ledger_path_for(output_path)
    if not path.is_file():
        return path, _fresh_session(now)
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict) or raw.get("schemaVersion") != 1:
            return path, _fresh_session(now)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return path, _fresh_session(now)

    last = float(raw.get("lastUpdatedEpoch") or 0.0)
    if now - last > ACTIVE_WINDOW_SECONDS:
        fresh = _fresh_session(now)
        archived = list(raw.get("archived") or [])
        archived.append({
            "sessionId": raw.get("sessionId"),
            "renderCalls": raw.get("renderCalls", 0),
            "elapsedSeconds": round(float(raw.get("elapsedSeconds", 0.0)), 3),
            "lockReason": raw.get("lockReason"),
            "bestRunId": (raw.get("best") or {}).get("run_id"),
        })
        fresh["archived"] = archived[-MAX_ARCHIVED_SESSIONS:]
        return path, fresh
    return path, raw


def save_ledger(path: Path, ledger: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(ledger, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    staged = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".visio-ledger-", delete=False) as handle:
            staged = Path(handle.name)
            handle.write(payload)
        os.replace(staged, path)
    except OSError:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _artifacts_exist(best: dict | None, base_dir: Path) -> bool:
    if not best or not isinstance(best.get("artifacts"), dict):
        return False
    artifacts = best["artifacts"]
    parts = artifacts.get("parts")
    if isinstance(parts, list) and parts:
        return all((base_dir / Path(p).name).is_file() for p in parts)
    vsdx = artifacts.get("vsdx")
    if not vsdx:
        return False
    candidate = Path(vsdx)
    target = candidate if candidate.is_absolute() else (base_dir / candidate.name)
    return target.is_file()


def valid_best(ledger: dict, base_dir: Path) -> dict | None:
    best = ledger.get("best")
    if best and best.get("acceptedHashes"):
        if best["acceptedHashes"] != _accepted_hashes(best["artifacts"], base_dir):
            return None
    return best if _artifacts_exist(best, base_dir) else None


def _accepted_hashes(artifacts, base_dir):
    """Verify all awarded VSDX bytes against the atomic single/split delivery report."""
    filenames = artifacts.get("parts") or [artifacts.get("vsdx")]
    report_name = artifacts.get("full_report_path")
    if not all(isinstance(name, str) and name for name in [*filenames, report_name]):
        return None
    try:
        report_path = base_dir / Path(report_name).name
        report_bytes = report_path.read_bytes()
        gate = json.loads(report_bytes)["deliveryGate"]
        if gate["status"] != "PASS" or not gate["deliverable"]:
            return None
        expected = [p["sha256"] for p in gate["parts"]] if "parts" in gate else [gate["sha256"]]
        if len(expected) != len(filenames):
            return None
        hashes = {report_path.name: hashlib.sha256(report_bytes).hexdigest()}
        for filename, digest in zip(filenames, expected):
            path = base_dir / Path(filename).name
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                return None
            hashes[path.name] = digest
        for filename in artifacts.get("previews") or [artifacts.get("preview")]:
            if filename:
                path = base_dir / Path(filename).name
                hashes[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        return hashes
    except (OSError, ValueError, KeyError, TypeError):
        return None


def request_pagination_policy(input_path, *, single_sheet=False):
    """Read only the authorization needed to filter earlier session artifacts."""
    try:
        raw = json.loads(Path(input_path).read_text(encoding="utf-8-sig"))
        page = raw.get("page", {})
        if not isinstance(page, dict):
            return ("invalid", None)
        policy, count = page.get("splitPolicy"), page.get("splitCount")
        if policy not in (None, "auto", "single_sheet") or (count is not None and
                (type(count) is not int or not 1 <= count <= 8)):
            return ("invalid", None)
        if count is not None and count > 1 and (single_sheet or policy == "single_sheet"):
            return ("invalid", None)
        if count is not None:
            return ("count", count)
        if single_sheet or policy == "single_sheet" or policy is None:
            return ("count", 1)
        return ("auto", None)
    except (OSError, ValueError, TypeError, AttributeError):
        return ("invalid", None)


def request_identity(input_path, *, extra_paths=(), options=None):
    """Bind retained artifacts to the complete input and output-affecting options."""
    from .delivery_gate import VERSION as gate_version
    try:
        documents = [json.loads(Path(p).read_text(encoding="utf-8-sig")) for p in (input_path, *extra_paths)]
        options = dict(options or {})
        stencils = [options.get("stencil") or documents[0].get("page", {}).get("stencilPath"),
                    options.get("swimlane_stencil")]
        options["explicitStencilHashes"] = [hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in stencils if p]
        canonical = json.dumps([gate_version, documents, options], ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False, default=str).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def compatible_best(ledger, base_dir, request_policy, request_id=None):
    best = valid_best(ledger, base_dir)
    if best is None or request_policy is None:
        return best
    if request_id is None or best.get("request_identity") != request_id:
        return None
    mode, count = request_policy
    parts = (best.get("artifacts") or {}).get("parts")
    actual_count = len(parts) if isinstance(parts, list) and parts else int(best.get("split_count") or 1)
    if mode == "auto" or (mode == "count" and actual_count == count):
        return best
    return None


def session_brief(ledger: dict) -> dict:
    used = int(ledger.get("renderCalls", 0))
    elapsed = round(float(ledger.get("elapsedSeconds", 0.0)), 2)
    return {
        "session_id": ledger.get("sessionId"),
        "calls_used": used,
        "calls_remaining": max(0, MAX_RENDER_CALLS - used),
        "elapsed_s": elapsed,
        "remaining_s": round(max(0.0, MAX_SESSION_SECONDS - elapsed), 2),
    }


def locked_receipt(ledger: dict, base_dir: Path, reason: str, request_policy=None, request_id=None) -> tuple[dict, int]:
    best = compatible_best(ledger, base_dir, request_policy, request_id)
    has_best = best is not None
    receipt = {
        "status": "QUOTA_LOCKED",
        "action_directive": "BLOCKED",
        "automated_quality": "NOT_ASSESSED",
        "gate_status": "UNKNOWN",
        "retry_allowed": False,
        "lock_reason": reason,
        "call_ms": 0,
        "session": {**session_brief(ledger), "calls_remaining": 0},
        "message": (
            "Generation stopped. Recheck the referenced final bytes before delivery."
            if has_best
            else "Session call/time guard triggered with no valid prior artifact; report blocker to user."
        ),
        "best_run_id": best["run_id"] if has_best else None,
        "best_artifacts": best["artifacts"] if has_best else {},
    }
    if has_best and best.get("metrics"):
        receipt["metrics"] = best["metrics"]
    if has_best and best.get("split_count"):
        receipt["split_count"] = best["split_count"]
    return receipt, (0 if has_best else 1)


def acquire_call_budget(output_path: str | Path, requested_seconds: float | None = None,
                        *, now: float | None = None, request_policy=None, request_id=None) -> tuple[bool, float, dict | None, int]:
    """Check whether a new generation call is permitted and return its capped time budget."""
    now = time.time() if now is None else float(now)
    path, ledger = load_ledger(output_path, now=now)
    base_dir = path.parent
    # A passed final drawing ends optimization for this request. Historical
    # entries only point to a candidate for a fresh file review.
    if (request_id is not None and ledger.get("acceptedRequest") == request_id
            and (ledger.get("best") or {}).get("acceptedHashes")
            and compatible_best(ledger, base_dir, request_policy, request_id)):
        receipt, code = locked_receipt(ledger, base_dir, "EARLY_ACCEPT", request_policy, request_id)
        receipt["mechanism"] = "REPEAT_REQUEST_GUARD"
        return False, 0.0, receipt, code
    reason = None
    if ledger.get("locked"):
        reason = ledger.get("lockReason") or "SESSION_LOCKED"
    elif int(ledger.get("renderCalls", 0)) >= MAX_RENDER_CALLS:
        reason = "CALL_QUOTA_REACHED"
    elif int(ledger.get("fastErrors", 0)) >= MAX_FAST_ERRORS and compatible_best(ledger, base_dir, request_policy, request_id) is None:
        reason = "INPUT_ERROR_QUOTA_REACHED"
    elif MAX_SESSION_SECONDS - float(ledger.get("elapsedSeconds", 0.0)) <= 0.5:
        reason = "SESSION_TIME_BUDGET_EXHAUSTED"

    if reason is not None:
        ledger["locked"] = True
        ledger["lockReason"] = reason
        ledger["lastUpdatedEpoch"] = now
        save_ledger(path, ledger)
        receipt, code = locked_receipt(ledger, base_dir, reason, request_policy, request_id)
        return False, 0.0, receipt, code

    if requested_seconds is not None:
        try:
            valid = type(requested_seconds) in (int, float) and requested_seconds > 0 and requested_seconds != float("inf") and requested_seconds == requested_seconds
        except OverflowError:
            valid = False
        if not valid:
            return True, requested_seconds, None, 0

    remaining = max(1.0, MAX_SESSION_SECONDS - float(ledger.get("elapsedSeconds", 0.0)))
    cap = MAX_SINGLE_CALL_SECONDS if requested_seconds is None else min(float(requested_seconds), MAX_SINGLE_CALL_SECONDS)
    return True, min(cap, remaining), None, 0


def quality_tuple(summary: dict) -> tuple:
    """Preserve the five recorded metrics in the existing ledger order."""
    readability = summary.get("readability_status")
    unreadable = 1 if readability == "BELOW_TARGET" else 0
    metrics = summary.get("metrics") or {}
    crossings = int(metrics.get("crossings") or 0)
    degraded = 1 if summary.get("status") == "DEGRADED" else 0
    severe = int(metrics.get("severe_detours") or 0)
    bends = int(metrics.get("bends") or 0)
    return (unreadable, crossings, degraded, severe, bends)


def _route_rank(values):
    # Earlier ledgers contain the same crossing statistic in position 1.
    return (*values[:1], *values[2:])


def classify_directive(summary: dict, *, retry_allowed: bool) -> tuple[str, str]:
    """Quotas control generation. Only the gate decision can authorize delivery."""
    if summary.get("status") == "FAILED":
        return "BLOCKED", "NOT_ASSESSED"
    if summary.get("gate_status") == "PASS" and summary.get("action_directive") == "DELIVER":
        return "DELIVER", "PASS"
    return "BLOCKED", "NEEDS_FIX" if summary.get("gate_status") == "FAIL" else "NOT_ASSESSED"


def record_call_result(output_path: str | Path, summary: dict, wall_seconds: float,
                       *, is_fast_input_error: bool = False, node_signature: str | None = None,
                       now: float | None = None, request_policy=None, request_id=None) -> dict:
    """Persist call outcome into the directory ledger and enrich summary with session directives."""
    now = time.time() if now is None else float(now)
    path, ledger = load_ledger(output_path, now=now)
    base_dir = path.parent
    ledger["lastUpdatedEpoch"] = now
    ledger["elapsedSeconds"] = float(ledger.get("elapsedSeconds", 0.0)) + max(0.0, float(wall_seconds))

    status = summary.get("status")
    fingerprint = summary.get("layout_fingerprint")
    prior_fingerprints = {row.get("layout_fingerprint") for row in ledger.get("history", []) if row.get("layout_fingerprint")}
    prior_signatures = [row.get("node_signature") for row in ledger.get("history", []) if row.get("node_signature")]

    if status == "FAILED" and is_fast_input_error:
        ledger["fastErrors"] = int(ledger.get("fastErrors", 0)) + 1
        if ledger["fastErrors"] >= MAX_FAST_ERRORS:
            ledger["locked"] = True
            ledger["lockReason"] = "INPUT_ERROR_QUOTA_REACHED"
    else:
        ledger["renderCalls"] = int(ledger.get("renderCalls", 0)) + 1

    best = compatible_best(ledger, base_dir, request_policy, request_id)
    improved = False
    if status in ("GENERATED", "DEGRADED"):
        current_q = quality_tuple(summary)
        if best is None or summary.get("action_directive") == "DELIVER" or _route_rank(current_q) < _route_rank(best["quality_tuple"]):
            improved = True
            best = {
                "run_id": summary.get("run_id"),
                "quality_tuple": list(current_q),
                "artifacts": dict(summary.get("artifacts") or {}),
                "metrics": dict(summary.get("metrics") or {}),
                "split_count": summary.get("split_count", 1),
                "layout_fingerprint": fingerprint,
                "request_identity": request_id,
            }
            ledger["best"] = best
            ledger["noImprovementStreak"] = 0
        else:
            ledger["noImprovementStreak"] = int(ledger.get("noImprovementStreak", 0)) + 1

        if fingerprint and fingerprint in prior_fingerprints:
            ledger["locked"] = True
            ledger["lockReason"] = "DUPLICATE_LAYOUT_FINGERPRINT"
        elif not improved and node_signature and prior_signatures and prior_signatures[-1] == node_signature:
            ledger["locked"] = True
            ledger["lockReason"] = "NO_NET_IMPROVEMENT"
        elif int(ledger.get("noImprovementStreak", 0)) >= 2:
            ledger["locked"] = True
            ledger["lockReason"] = "NO_NET_IMPROVEMENT"
    elif status == "FAILED" and not is_fast_input_error:
        ledger["noImprovementStreak"] = int(ledger.get("noImprovementStreak", 0)) + 1
        if int(ledger.get("noImprovementStreak", 0)) >= 2:
            ledger["locked"] = True
            ledger["lockReason"] = "REPEATED_GENERATION_FAILURE"

    if int(ledger.get("renderCalls", 0)) >= MAX_RENDER_CALLS and not ledger.get("locked"):
        ledger["locked"] = True
        ledger["lockReason"] = "CALL_QUOTA_REACHED"
    elif MAX_SESSION_SECONDS - float(ledger.get("elapsedSeconds", 0.0)) <= 0.5 and not ledger.get("locked"):
        ledger["locked"] = True
        ledger["lockReason"] = "SESSION_TIME_BUDGET_EXHAUSTED"

    ledger.setdefault("history", []).append({
        "run_id": summary.get("run_id"),
        "status": status,
        "wall_s": round(float(wall_seconds), 3),
        "layout_fingerprint": fingerprint,
        "node_signature": node_signature,
        "split_count": summary.get("split_count", 1),
    })

    preliminary_retry = not bool(ledger.get("locked"))
    directive, quality = classify_directive(summary, retry_allowed=preliminary_retry)
    retry_allowed = preliminary_retry and (status == "FAILED" or summary.get("gate_status") == "FAIL")
    if directive == "DELIVER" and request_id is not None and best:
        if summary.get("artifact_base") == "requested_output_without_suffix":
            stem = Path(output_path).stem
            best["artifacts"] = {
                key: [stem + suffix for suffix in value] if isinstance(value, list) else stem + value
                for key, value in best["artifacts"].items() if value}
        hashes = _accepted_hashes(best["artifacts"], base_dir)
        if hashes:
            best["acceptedHashes"] = hashes
            ledger["acceptedRequest"] = request_id

    save_ledger(path, ledger)

    summary["automated_quality"] = quality
    summary["action_directive"] = directive
    summary["retry_allowed"] = retry_allowed
    if ledger.get("lockReason"):
        summary["lock_reason"] = ledger["lockReason"]
    summary["session"] = session_brief(ledger)
    best = compatible_best(ledger, base_dir, request_policy, request_id)
    if best is not None:
        summary["best_run_id"] = best["run_id"]
        if best["run_id"] != summary.get("run_id"):
            summary["best_artifacts"] = best["artifacts"]
    return summary
