"""One monotonic clock and one optional progress stream per generation."""
from collections import Counter, defaultdict
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
from time import monotonic

from .errors import GenerationError

PROFILE_ID = "rc16-bounded-v1"
DEFAULT_SECONDS = 90.
HEARTBEAT_SECONDS = 2.
_active = ContextVar("visio_execution", default=None)


class SearchStop(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def poll():
    execution = _active.get()
    if execution is not None:
        execution.check()


def observe(name, value=1):
    execution = _active.get()
    if execution is not None:
        execution.count(name, value)


def native_scene_key(scene, conditions=None):
    """Identify graph contents and validation conditions, never ZIP packaging metadata.

    Only scene fields consumed by rendering/verification participate. Object order
    remains significant (it controls drawing order), while diagnostic counters,
    search IDs and timestamps cannot create a new validation opportunity.
    """
    fields = ("schema", "page", "nodes", "edges", "groups", "swimlanes", "fontFamily", "fontAliases")
    ignored = {"runId", "candidateId", "timestamp", "createdAt", "generatedAt", "seq"}
    def stable(value):
        if isinstance(value, dict):
            return {k: stable(v) for k, v in value.items() if k not in ignored}
        if isinstance(value, (list, tuple)):
            return [stable(v) for v in value]
        return value
    payload = {key: stable(scene[key]) for key in fields if key in scene}
    # Match the inputs actually consumed by vsdx_writer.print_setup_cells;
    # comparison scores, elapsed times and selection diagnostics do not print.
    fit = scene.get("page_fit") or {}
    if fit.get("tier") is not None:
        scaled = fit["tier"] == "OVERSIZED_SCALED"
        payload["pagePrint"] = {"scaled": scaled, "orientation": fit["orientation"],
                                "marginIn": fit["margin_in"] if scaled else 0}
    payload["validationConditions"] = stable(conditions or {})
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                      allow_nan=False, separators=(",", ":")).encode()).hexdigest()


class Execution:
    def __init__(self, run_id, *, clock=None):
        self.clock = clock or monotonic
        self.run_id = run_id
        self.started = self.clock()
        self.stage_started = self.started
        self.budget = None
        self.deadline = self.search_deadline = None
        self.attempt_deadline = self.improvement_deadline = None
        self.reserve = None
        self.in_search = False
        self.search_status = "NOT_STARTED"
        self.stop_reason = None
        self.stage = "input"
        self.candidate = self.attempt = self.incumbent = None
        self.incumbent_meets = False
        self.saw_route_blocker = False
        self.guard = "NOT_EVALUATED"
        self.coverage = {}
        self.counts = Counter()
        self.stage_seconds = defaultdict(float)
        self.first_valid = self.first_readable = None
        self.seq = 0
        self.stream = None
        self.progress_warning = None
        self.probe_first_candidate = False
        self.resume_candidates = None
        self.selected_search_key = None
        self.native_results = {}
        self.static_results = {}
        self.pending_native_feedback = []
        self.native_history = []
        self.static_history = []
        self.native_handoff_reason = None
        self.heartbeat = self.started + HEARTBEAT_SECONDS

    def initialize(self, value, progress, forbidden):
        value = DEFAULT_SECONDS if value is None else value
        try:
            valid = type(value) in (int, float) and math.isfinite(value) and value > 0
        except OverflowError:
            valid = False
        if not valid:
            raise GenerationError("INVALID_TIME_BUDGET", "Time budget must be a finite positive number.",
                                  "$.config.time_budget_seconds")
        self.budget = float(value)
        self.deadline = self.started + self.budget
        self.reserve = min(5., self.budget * .10)
        self.search_deadline = self.deadline - self.reserve
        if progress is not None:
            try:
                path = Path(progress).resolve()
                if path in forbidden:
                    raise ValueError("Progress and drawing paths must be distinct.")
                self.stream = path.open("x", encoding="utf-8", newline="\n")
            except (OSError, TypeError, ValueError, RuntimeError) as error:
                raise GenerationError("PROGRESS_OPEN_FAILED", str(error), "$.config.progress_jsonl") from error
        self.event("START")
        self.check()

    def set_stage(self, stage):
        if self.stage != stage:
            now = self.clock()
            self.stage_seconds[self.stage] += now - self.stage_started
            self.stage_started = now
            self.stage = stage
            self.event("STAGE", now=now)
        self.check()

    def start_search(self):
        self.in_search = True
        self.search_status = "COMPLETED"
        self.check()

    def begin_attempt(self, candidate, attempt, *, share):
        self.check()
        self.candidate, self.attempt = candidate, attempt
        now = self.clock()
        self.attempt_deadline = min(self.search_deadline, now + share)
        self.counts["attemptsStarted"] += 1

    def end_attempt(self, state):
        self.attempt_deadline = None
        self.counts[state] += 1
        self.event("ATTEMPT_END")
        self.attempt = None

    def update(self, candidate, meets, *, blockers=False):
        now = self.clock()
        self.incumbent, self.incumbent_meets = candidate, meets
        if self.first_valid is None:
            self.first_valid = now - self.started
        if meets and self.first_readable is None:
            self.first_readable = now - self.started
        self.saw_route_blocker |= blockers
        if not meets or blockers:
            self.improvement_deadline = None
        elif self.improvement_deadline is None:
            allowance = min(10., self.budget * .12) if self.saw_route_blocker else min(3., self.budget * .04)
            self.improvement_deadline = min(self.search_deadline, now + allowance)
        self.event("CANDIDATE_UPDATED", now=now)

    def finish_search(self, reason):
        self.in_search = False
        self.candidate = self.attempt = self.attempt_deadline = None
        self.search_status = "STOPPED" if reason in ("TIME_LIMIT", "IMPROVEMENT_LIMIT", "CANCELLED") else "COMPLETED"
        self.stop_reason = reason

    def count(self, name, value=1):
        self.counts[name] += value

    def record_scene_failure(self, scene, error, *, search_key=None, candidate_id=None):
        """Exclude a confirmed final-scene failure without claiming a native check."""
        key = native_scene_key(scene)
        diagnostic = deepcopy(error.diagnostic)
        details = diagnostic.get("details") or {}
        location = details.get("edgeId") or details.get("nodeId") or diagnostic.get("path", "$")
        for kind, field in (("edge", "edges"), ("node", "nodes"), ("group", "groups")):
            for item in scene.get(field, []):
                prefix = f"{kind} {item['id']}"
                if location == prefix or location.startswith(prefix + "."):
                    location = item["id"]
                    break
        defect = {**diagnostic, "status": "FAIL", "location": location}
        if "other" in details:
            defect["other"] = details["other"]
        prior = self.static_results.get(key)
        record = {"sceneKey": key, "searchSceneKey": search_key or self.selected_search_key,
                  "candidateId": candidate_id or self.incumbent, "state": "STATIC_FAILED",
                  "source": "STATIC_SCENE_CHECK", "fileSha256": None, "gateStatus": "NOT_RUN",
                  "attempts": (prior or {}).get("attempts", 0) + 1, "defects": [defect],
                  "scene": deepcopy(scene), "gate": {"status": "NOT_RUN", "deliverable": False},
                  "elapsedSeconds": self.clock() - self.started}
        self.static_results[key] = record
        self.pending_native_feedback.append(record)
        self.static_history.append({k: deepcopy(v) for k, v in record.items() if k not in ("scene", "gate")})
        self.count("staticSceneFailures")
        self.saw_route_blocker = True
        self.improvement_deadline = None
        return record

    def record_native_result(self, scene, gate, *, conditions=None, search_key=None, candidate_id=None):
        """Bind a completed gate to the exact sent scene and enqueue search feedback.

        A FAIL is deterministic only when its native operation completed and its
        source hash is bound. COM failures, UNKNOWN and interrupted checks remain
        INCOMPLETE; their retry policy is bounded separately by the caller.
        """
        key = native_scene_key(scene, conditions)
        native = gate.get("nativeEvidence") or {}
        bound = (native.get("status") == "PASS" and bool(gate.get("sha256"))
                 and native.get("sourceSha256") == gate.get("sha256"))
        def confirmed(defect):
            if defect.get("status") != "FAIL" or defect.get("code", "").startswith("NATIVE_CHECK"):
                return False
            if defect.get("code") == "CROSSING_JUMP_NOT_VISIBLE":
                row = defect.get("observation") or {}
                return (row.get("status") == "FAIL" or row.get("underInkAtCenter") is False
                        or row.get("arrowContact") is True)
            return True
        confirmed_failure = any(confirmed(defect) for defect in gate.get("defects", []))
        state = ("PASSED" if gate.get("status") == "PASS" and gate.get("deliverable") and bound else
                 "QUALITY_FAILED" if gate.get("status") == "FAIL" and bound and confirmed_failure else "INCOMPLETE")
        prior = self.native_results.get(key)
        record = {"sceneKey": key, "searchSceneKey": search_key or self.selected_search_key,
                  "candidateId": candidate_id or self.incumbent, "state": state,
                  "fileSha256": gate.get("sha256"), "gateStatus": gate.get("status"),
                  "attempts": (prior or {}).get("attempts", 0) + 1,
                  "defects": deepcopy(gate.get("defects", [])),
                  "scene": deepcopy(scene), "gate": deepcopy(gate),
                  "elapsedSeconds": self.clock() - self.started}
        self.native_results[key] = record
        self.pending_native_feedback.append(record)
        self.native_history.append({k: deepcopy(v) for k, v in record.items() if k not in ("scene", "gate")})
        self.count("nativeChecks")
        if state == "QUALITY_FAILED":
            self.saw_route_blocker = True
            self.improvement_deadline = None
        return record

    def check(self):
        now = self.clock()
        if self.deadline is not None and now >= self.deadline:
            raise SearchStop("TIME_LIMIT")
        if self.in_search:
            if now >= self.search_deadline:
                raise SearchStop("TIME_LIMIT")
            if self.improvement_deadline is not None and now >= self.improvement_deadline:
                raise SearchStop("IMPROVEMENT_LIMIT")
            if self.attempt_deadline is not None and now >= self.attempt_deadline:
                raise SearchStop("ATTEMPT_LIMIT")
        if self.stream is not None and now >= self.heartbeat:
            self.heartbeat = now + HEARTBEAT_SECONDS
            self.event("HEARTBEAT", now=now)

    def event(self, event, *, now=None):
        if self.stream is None:
            return
        self.seq += 1
        now = self.clock() if now is None else now
        row = {"schemaVersion": 1, "runId": self.run_id, "seq": self.seq,
               "event": event, "stage": self.stage, "elapsedSeconds": now - self.started,
               "candidateId": self.candidate, "attemptId": self.attempt,
               "counts": dict(self.counts),
               "incumbent": ({"candidateId": self.incumbent, "meetsTarget": self.incumbent_meets}
                             if self.incumbent else None),
               "stopReason": self.stop_reason if event == "FINISH" else None}
        try:
            self.stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
            self.stream.flush()
        except (OSError, UnicodeError) as error:
            self.progress_warning = {"code": "PROGRESS_WRITE_FAILED", "severity": "warning",
                                     "message": str(error)}
            self.close()

    def close(self):
        if self.stream is not None:
            try:
                try:
                    self.stream.close()
                except KeyboardInterrupt:
                    if not self.stream.closed:
                        self.stream.close()
                    raise
            except OSError as error:
                if self.progress_warning is None:
                    self.progress_warning = {"code": "PROGRESS_WRITE_FAILED", "severity": "warning",
                                             "message": str(error)}
            finally:
                self.stream = None

    def summary(self, *, timing_scope="CALL_TERMINAL"):
        now = self.clock()
        stages = dict(self.stage_seconds)
        stages[self.stage] = stages.get(self.stage, 0.) + now - self.stage_started
        return {"schemaVersion": 1, "runId": self.run_id, "budgetProfileId": PROFILE_ID, "timingScope": timing_scope,
                "timeBudgetSeconds": self.budget, "elapsedSeconds": now - self.started,
                "stopReason": self.stop_reason, "searchStatus": self.search_status,
                "coverage": self.coverage, "counts": dict(self.counts),
                "selectedCandidateId": self.incumbent, "qualityGuardStatus": self.guard,
                "searchDeadlineSeconds": self.budget - self.reserve if self.budget is not None else None,
                "finalizationReserveSeconds": self.reserve, "stageSeconds": stages,
                "firstLegalCandidateSeconds": self.first_valid,
                "firstReadableCandidateSeconds": self.first_readable,
                "nativeCandidates": deepcopy(self.native_history),
                "staticCandidates": deepcopy(self.static_history),
                "nativeHandoffReason": self.native_handoff_reason,
                "overrunSeconds": max(0., now - self.deadline) if self.deadline is not None else 0.}
