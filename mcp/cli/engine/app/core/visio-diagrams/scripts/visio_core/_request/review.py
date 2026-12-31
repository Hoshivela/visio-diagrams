"""Ephemeral review of a single privately dispatched candidate. No receipt import."""
from copy import deepcopy
from hashlib import sha256
import hmac
import json
import locale
import os
from pathlib import Path
import secrets
import sys
from threading import Lock
from time import monotonic

from .. import delivery_gate as gate, delivery_review
from ..contracts import normalize
from .._flow_layout import tree_native
from .dispatch import dispatch


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _load(path):
    return json.loads(path.read_bytes())


def _environment():
    # No COM, subprocess or environment probe that would open a drawing.
    env = dict(platform=sys.platform, python=sys.version, executable=sys.executable,
               locale=locale.setlocale(locale.LC_CTYPE), path=os.getenv("PATH"))
    if sys.platform == "win32":
        import winreg
        env["windows"] = list(sys.getwindowsversion())
        try:
            cls = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, r"Visio.InvisibleApp\CLSID")
            server = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, "CLSID\\" + cls + r"\LocalServer32")
            exe = Path(server[:server.lower().index(".exe")+4].strip('"'))
            env.update(server=server, cls=cls, executableHash=_digest(exe),
                       office=[(f.name, f.stat().st_size, f.stat().st_mtime_ns)
                               for f in sorted(exe.parent.glob("VIS*.DLL"))],
                       fonts=[(f.name, _digest(f)) for f in sorted(
                           (Path(os.environ["WINDIR"])/"Fonts").glob("msyh*"))])
        except (OSError, ValueError):
            env["server"] = None
    return env


def _policy():
    core = Path(gate.__file__).parent
    return dict(version=gate.VERSION, coverage=deepcopy(gate.RULES),
                implementation={str(p.relative_to(core.parent)): _digest(p) for p in (
                    core.parent/"validate-vsdx.py", core/"native_validation.py", core/"desktop.py",
                    core/"geometry.py", core/"native_jumps.py", core/"line_jumps.py",
                    core/"_flow_layout/tree_routes.py", core/"_flow_layout/lane_routes.py",
                    core/"delivery_gate.py", core/"delivery_review.py", core/"package_check.py",
                    core/"_layout_render/inspection.py", core/"_flow_layout/render.py",
                    core/"_flow_layout/tree_native.py", core/"_flow_layout/lane_native.py",
                    Path(__file__))})


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _rows(g):
    _require(g["version"] == gate.VERSION and set(g["groups"]) == {k[:2] for k, _ in gate.RULES},
             "GATE_COVERAGE")
    rows = {}
    for group, section in g["groups"].items():
        for row in section["checks"]:
            key = row["id"]
            _require(key.startswith(group+".") and key not in rows, "CHECK_ID")
            rows[key] = row
        states = {row["status"] for row in section["checks"]}
        _require(states <= {"PASS", "UNKNOWN"} and section["status"] ==
                 ("UNKNOWN" if "UNKNOWN" in states else "PASS"), "GROUP_STATUS")
    _require(set(rows) == {k for k, _ in gate.RULES}, "CHECK_COVERAGE")
    return rows


def _pending(report, engine, digest):
    """The registered-lane gate defers geometry until native frame readback."""
    g = report["deliveryGate"]
    _require(report["plannedMatchesScene"] is True and report["artifactsRetained"] is True
             and report["diagnostics"] == [] and report["status"] == g["status"] == "UNKNOWN"
             and report["native"] == dict(requested=False, performed=False,
                                           status="NOT_RUN", gateStatus="UNKNOWN")
             and "nativeEvidence" not in g and g["sha256"] == digest and g["deliverable"] is False,
             "OFFLINE_IDENTITY")
    _require(g["constraints"] == dict(min_font_pt=8., target_width_mm=None,
                                      target_height_mm=None, color_fill="spec"), "CONSTRAINTS")
    static = ["structure", "scenecheck", "topologyConstraints"]
    if engine != "P.layout":
        static.append("flow")
    _require(all(report[key]["status"] == "PASS" for key in static), "STATIC_CHECK")
    structure = report["structure"]
    if engine == "F.lanes":
        _require(report["scenecheck"]["laneRoutes"] is True and structure["lanes"]
                 and structure["styles"]["status"] == structure["business"]["status"] == "PASS",
                 "LANE_CHECK")
    if engine == "F.tree":
        _require(all(structure[key]["status"] == "PASS" for key in ("routing", "preview", "styles"))
                 and structure["arrowCheck"] and structure["connectorMap"], "TREE_CHECK")
    rows = _rows(g)
    causes = {"G5.2": "NATIVE_NOT_RUN", "G4.2": "CROSSING_JUMP_UNVERIFIED"}
    expected = {"G5.2"}
    if engine == "F.lanes":
        causes.update({"G1.1": "NATIVE_LANE_MEMBERSHIP", "G5.1": "REGISTERED_LANE_GEOMETRY"})
        expected.update(("G1.1", "G5.1"))
    defects = g["defects"]
    seen = set()
    for i, defect in enumerate(defects):
        key = defect["check"]
        _require(defect["status"] == "UNKNOWN" and key in causes and defect["code"] == causes[key]
                 and i in rows[key]["evidence"], "UNEXPLAINED_DEFECT")
        if key == "G4.2":
            _require(defect["phase"] in ("opened", "reopened"), "JUMP_PHASE")
        seen.add(key)
    _require(expected <= seen, "INCOMPLETE_PENDING")
    for key, row in rows.items():
        deferred = engine == "F.lanes" and key[:2] in ("G2", "G3", "G4")
        ids = [i for i, d in enumerate(defects) if d["check"] == key]
        _require(row["evidence"] == ids and row["status"] ==
                 ("UNKNOWN" if ids or deferred else "PASS"), "UNEXPLAINED_ROW_"+key)
    return static


def _accepted(g, folder, digest, constraints):
    _require(g["sha256"] == digest and g["constraints"] == constraints and
             g["status"] == "PASS" and g["decision"] == "ACCEPT" and g["deliverable"] is True
             and not g["defects"] and all(row["status"] == "PASS" and not row["evidence"]
                                          for row in _rows(g).values()), "FINAL_GATE")
    n = g["nativeEvidence"]
    _require(n == _load(folder/"native.json") and n["status"] == "PASS" and
             n["sourceSha256"] == digest and n["stage"] == "finished" and n["visioBuild"] and
             n["process"]["exitCode"] == 0 and n["process"]["timedOut"] is False and
             n["cleanup"]["workerExited"] is True and n["cleanup"]["status"] == "PASS" and
             n["cleanup"]["visio"]["status"] == "PASS", "WORKER_EVIDENCE")
    _require(n["process"]["progressSha256"] == n["progressSha256"] == _digest(folder/"progress.json")
             and "progressError" not in n["process"] and
             n["move"]["editedSha256"] == _digest(folder/"edited.vsdx"), "LIFECYCLE_EVIDENCE")
    m = g["metrics"]
    _require(m["verifiedBusinessEndpoints"] == n["reopened"]["connects"] and
             m["missingOrWrongEndpoints"] == m["unexpectedGlueCount"] == 0, "GLUE_EVIDENCE")
    _require(m["unverifiedOrMissingJumps"] == 0 and m["lineJumpCount"] == m["crossingCount"],
             "JUMP_EVIDENCE")
    for phase in ("opened", "reopened"):
        if m["crossingCount"] or "lineJumps" in n[phase]:
            jumps = n[phase]["lineJumps"]
            _require(jumps["svgSha256"] == _digest(folder/(phase+"-native.svg"))
                     and len(jumps["crossings"]) == m["crossingCount"]
                     and all(c["status"] == "PASS" for c in jumps["crossings"]), "JUMP_READBACK")
    owner = _load(folder/"owner.json")
    _require(owner == n["ownership"] and owner["owned"] is True and owner["status"] == "QUIT_REQUESTED"
             and owner["origin"] == "DispatchEx Visio.InvisibleApp" and owner["created"]
             and owner["workerPid"] == n["process"]["pid"]
             and owner["pid"] == n["cleanup"]["visio"]["pid"], "OWNERSHIP")
    _require(n["savedSha256"] == _digest(folder/"roundtrip.vsdx")
             and n["previewSha256"] == _digest(folder/"native-preview.png")
             and n["move"]["editSavedReopened"] is True and n["move"]["editedSha256"],
             "ARTIFACT_EVIDENCE")


def _manifest(folder):
    paths = sorted(folder.rglob("*"))
    _require(all(not f.is_symlink() and not f.is_junction() for f in paths), "INDIRECT_FILE")
    return {str(p.relative_to(folder)): _digest(p) for p in paths if p.is_file()}


class ReviewRound:
    """Explicit review only. A live round owns both generation and validation.

    The trust boundary is trusted Python code versus untrusted files/JSON, as
    in delivery_gate. No historical result, path or ID can initialize a pass.
    """

    def __init__(self, request, folder, *, request_id, allow_fixture=False, declared_node_count=None, _candidate=None):
        self._lock = Lock()
        self._pid = os.getpid()
        self._key = secrets.token_bytes(32)
        self._folder = Path(folder).resolve()
        self._request = deepcopy(request)
        self._receipt = dispatch(deepcopy(request), self._folder, request_id=request_id,
                                 allow_fixture=allow_fixture, declared_node_count=declared_node_count,
                                 **({} if _candidate is None else {"_candidate": _candidate}))
        self._result = None
        self._target = None
        self._error = None
        self._failure = None
        self._offline_failed = False
        x = self._receipt
        if x["execution"] != "GENERATED":
            self._error = "NO_SELECTED_GENERATION"
            return
        try:
            _require(x["analysis"]["receipt"]["action"] == "READY_FOR_COMPARE" and
                     x["engine"] == x["planned_engine"] and x["engine"] in
                     ("P.layout", "F.flow", "F.lanes", "F.tree") and x["calls"] == 1
                     and x["native"] == "NOT_RUN" and len(x["files"]) == 1, "DISPATCH")
            _require((x["action"] == "COMPARE_ONLY" and x["offline"] == "PASS" and not x["reasons"])
                     or (x["action"] == "STOP" and x["offline"] == "UNKNOWN" and
                         [v["code"] for v in x["reasons"]] == ["OFFLINE_NOT_PASSED"]), "OFFLINE_STOP")
            self._original = (self._folder/x["files"][0]["path"]).resolve()
            self._digest = x["files"][0]["sha256"]
            _require(self._original.is_relative_to(self._folder)
                     and _digest(self._original) == self._digest, "ORIGINAL")
            self._is_p = x["engine"] == "P.layout"
            d = self._original.parent
            self._report = _load(d/("inspection.json" if self._is_p else "offline.json"))
            self._offline_failed = any(self._report.get(key, {}).get("status") == "FAIL"
                                       for key in ("flow", "structure", "scenecheck", "topologyConstraints",
                                                   "deliveryGate"))
            self._static = _pending(self._report, x["engine"], self._digest)
            if self._is_p:
                _require(_load(d/"receipt.json")["inspection"] == self._report, "P_RECEIPT")
            else:
                _require(x["result"]["detail"]["writer"] == "PASS" and
                         _load(d/"gate.json") == self._report["deliveryGate"], "F_RECEIPT")
            self._files = _manifest(self._folder)
            self._environment = _environment()
            self._policy = _policy()
            self._seal = self._sign()
        except (KeyError, TypeError, ValueError, OSError, IndexError) as exc:
            self._error = str(exc) or "INCOMPLETE_OFFLINE"

    def __getstate__(self):
        raise TypeError("Review rounds cannot be exported")

    @property
    def receipt(self):
        return deepcopy(self._receipt)

    def _sign(self):
        body = json.dumps([self._pid, str(self._original), str(self._target), self._request,
                           self._receipt, self._report, self._static, self._files, self._digest,
                           self._policy, self._environment, self._result],
                          sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
        return hmac.digest(self._key, body, "sha256")

    def _unchanged(self):
        _require(os.getpid() == self._pid, "PROCESS_CHANGED")
        _require(hmac.compare_digest(self._seal, self._sign()), "UNTRUSTED_ROUND")
        _require(self._policy == _policy(), "POLICY_CHANGED")
        _require(self._environment == _environment(), "ENVIRONMENT_CHANGED")
        _require(_digest(self._original) == self._digest, "ORIGINAL_CHANGED")
        current = _manifest(self._folder)
        if current != self._files:
            changed = [p for p in self._files.keys() | current.keys() if self._files.get(p) != current.get(p)]
            raise ValueError("DEPENDENCY_CHANGED " + ", ".join(sorted(changed)))

    def _gate(self, dest, deadline):
        engine = self._receipt["engine"]
        d = self._original.parent
        scene_name = "scene.json" if self._is_p else "planned.json"
        path, planned = dest/self._original.name, dest/scene_name
        for src in (self._original, d/scene_name):
            (dest/src.name).write_bytes(src.read_bytes())
            _require(_digest(dest/src.name) == self._files[str(src.relative_to(self._folder))], "COPY")
        source = _load(d/("source-view.json" if self._is_p else "source.json"))
        if engine == "F.tree":
            original, _, _ = normalize(source)
            return tree_native._review(path, _load(planned), original, deadline, gate._Checks(), self._digest)
        if engine == "F.lanes":
            source = dict(source, lanes=_load(d/"FlowLayoutPlan.json")["swimlane_plan"])
        return delivery_review.review_files(path, source, planned, minimum_pt=8., desktop=True,
                                            deadline=deadline, evidence_dir=dest/"desktop")

    def _artifacts(self):
        folder = self._target/"desktop"
        names = ("owner.json", "progress.json", "native.json", "native-preview.png", "roundtrip.vsdx",
                 "edited.vsdx", "opened-native.svg", "reopened-native.svg", "lanes.json")
        return {name: _digest(folder/name) for name in names if (folder/name).is_file()}

    def verify(self, directory, *, selected=False, deadline=None):
        """A selected audit may also inspect fixtures. Never publish or bill."""
        x = self._receipt
        base = dict(offline=x["offline"], action=x["action"], engine=x["engine"],
                    deliverable=False, stored=False, wrote_version=False, reused=False,
                    status="UNKNOWN", native="NOT_RUN")
        if self._error and self._failure is None:
            return dict(base, reason=self._error, status="FAIL" if self._offline_failed or x["offline"] == "FAIL" else "UNKNOWN")
        if selected is not True:
            return dict(base, reason="NOT_SELECTED")
        with self._lock:
            if self._error:
                return deepcopy(self._failure)
            try:
                self._unchanged()
                dest = Path(directory).resolve()
                if self._result is not None:
                    _require(dest == self._target and self._result["artifacts"] == self._artifacts(),
                             "EVIDENCE_CHANGED")
                    _require(_digest(self._original) == self._digest, "FINAL_BYTES")
                    return dict(deepcopy(self._result), reused=True)
                _require(not dest.is_relative_to(self._folder), "REVIEW_INSIDE_CANDIDATE")
                dest.mkdir(parents=True, exist_ok=False)
                terminal = deadline if deadline is not None else monotonic()+120.
                token = delivery_review._private_review.set(True)
                try:
                    g = self._gate(dest, terminal)
                finally:
                    delivery_review._private_review.reset(token)
                base.update(deliveryGate=g, native=g.get("nativeEvidence", {}).get("status", "UNKNOWN"),
                            status="FAIL" if g.get("status") == "FAIL" else "UNKNOWN")
                self._unchanged()
                _accepted(g, dest/"desktop", self._digest, self._report["deliveryGate"]["constraints"])
                _require(monotonic() < terminal, "DEADLINE")
                self._target = dest
                self._result = dict(base, status="PASS", reason="CURRENT_ROUND_ACCEPTED",
                                    purpose=x["analysis"]["normalized"]["delivery"]["purpose"],
                                    static={k: self._report[k] for k in self._static},
                                    sha256=self._digest, dependencies=self._files,
                                    policy=self._policy, environment=self._environment,
                                    artifacts=self._artifacts())
                _require(_digest(self._original) == self._digest, "FINAL_BYTES")
                self._seal = self._sign()
                return deepcopy(self._result)
            except Exception as exc:
                self._error = f"{type(exc).__name__} {exc}"
                self._failure = dict(base, reason=self._error)
                return deepcopy(self._failure)
