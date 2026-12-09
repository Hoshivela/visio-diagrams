"""Final decision, stopped-session behavior and reconstruction of a split business edge."""
import unittest
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import subprocess
import sys
from time import monotonic
from unittest.mock import patch

from visio_core.delivery_review import _lane_geometry, _review_options, split_review
from visio_core.session_guard import acquire_call_budget, record_call_result, request_identity
from visio_core.delivery_review import _native_process, _owned_visio_cleanup


class NativeDeadlineTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'Windows process ownership API')
    def test_process_identity_query_works_in_isolated_standard_library_core(self):
        scripts = str(Path(__file__).resolve().parent)
        code = ('import os,sys; sys.path.insert(0,' + repr(scripts) + '); '
                'from visio_core.delivery_review import _open_owned_process; '
                'handle=_open_owned_process(os.getpid()); print(handle.creation()); handle.close(); '
                'assert "win32api" not in sys.modules')
        process = subprocess.run([sys.executable,'-E','-B','-s','-S','-c',code],capture_output=True,timeout=5)
        self.assertEqual(process.returncode,0,process.stderr)
        self.assertIn(b'+00:00',process.stdout)

    def test_reused_pid_is_left_untouched_and_handles_close(self):
        handle = SimpleNamespace(close=lambda:closed.append(True), creation=lambda:'new-process',
                                 terminate=lambda:terminated.append(True))
        closed, terminated = [], []
        with TemporaryDirectory() as folder, patch('visio_core.delivery_review._open_owned_process', return_value=handle):
            owner = Path(folder)/'owner.json'
            owner.write_text(json.dumps({'owned':True,'workerPid':123,'origin':'DispatchEx Visio.InvisibleApp',
                                         'pid':456,'created':'old-process'}))
            result = _owned_visio_cleanup(owner,123,100.,lambda:90.)
        self.assertEqual(result['status'],'PASS')
        self.assertTrue(result['reusedPidLeftUntouched'])
        self.assertFalse(terminated)
        self.assertEqual(closed,[True])

    def test_unproven_ownership_never_opens_or_terminates_a_process(self):
        with TemporaryDirectory() as folder:
            owner = Path(folder)/'owner.json'
            owner.write_text(json.dumps({'owned':True,'workerPid':999,'pid':456}))
            result = _owned_visio_cleanup(owner,123,100.,lambda:90.)
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertEqual(result['reason'],'OWNERSHIP_NOT_PROVEN')

    def test_short_remaining_budget_never_starts_a_worker(self):
        with TemporaryDirectory() as folder, patch('visio_core.delivery_review.subprocess.Popen') as popen:
            result = _native_process(['unused'], folder, deadline=104., clock=lambda:100.)
        popen.assert_not_called()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual(result['errorCode'], 'TIME_LIMIT')
        self.assertFalse(result['cleanup']['started'])

    def _run(self, mode, cleanup_status='PASS'):
        now = [100.]
        waits, children = [], []
        class Child:
            pid = 99999
            returncode = None
            killed = False
            def __init__(self, command, **kwargs):
                children.append(self)
                path = Path(command[command.index('--report')+1])
                path.write_text(json.dumps({'status':'PASS','scope':'Desktop Visio COM','stage':'finished'}))
                owner = Path(command[command.index('--owner-path')+1])
                owner.write_text('{}')
                self.deadline = float(command[command.index('--deadline')+1])
            def poll(self):
                return self.returncode
            def wait(self, timeout):
                waits.append(timeout)
                if self.killed:
                    self.returncode = 1
                    now[0] += .1
                    return 1
                if mode == 'timeout':
                    now[0] += timeout
                    raise subprocess.TimeoutExpired('worker',timeout)
                if mode == 'error':
                    now[0] += .1
                    raise OSError('controlled wait failure')
                now[0] += 3.
                self.returncode = 0
                return 0
            def kill(self):
                self.killed = True
        def cleanup(path,pid,deadline,clock):
            self.assertEqual(pid,99999)
            self.assertEqual(deadline,112.)
            self.assertLess(clock(), deadline)
            now[0] += .1
            return {'status':cleanup_status,'pid':pid}
        with TemporaryDirectory() as folder, patch('visio_core.delivery_review.subprocess.Popen', Child), \
                patch('visio_core.delivery_review._owned_visio_cleanup', side_effect=cleanup) as owned:
            result = _native_process(['worker'],folder,deadline=112.,clock=lambda:now[0])
            recorded = json.loads((Path(folder)/'native.json').read_text())
        self.assertEqual(result,recorded)
        self.assertEqual(children[0].deadline,112.)
        owned.assert_called_once()
        self.assertEqual(waits[0],10.)
        self.assertLess(now[0],112.)
        return result,children[0]

    def test_normal_exit_collects_result_and_confirms_owned_cleanup(self):
        result, child = self._run('normal')
        self.assertEqual(result['status'],'PASS')
        self.assertFalse(child.killed)
        self.assertEqual(result['cleanup']['status'],'PASS')

    def test_timeout_terminates_worker_and_owned_instance_within_original_deadline(self):
        result, child = self._run('timeout')
        self.assertTrue(child.killed)
        self.assertTrue(result['cleanup']['workerExited'])
        self.assertEqual(result['errorCode'],'TIME_LIMIT')
        self.assertEqual(result['status'],'UNKNOWN')

    def test_exception_terminates_worker_and_does_not_accept_preexisting_pass(self):
        result, child = self._run('error')
        self.assertTrue(child.killed)
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertEqual(result['errorCode'],'NATIVE_PROCESS_INCOMPLETE')

    def test_incomplete_cleanup_is_reported_and_prevents_pass(self):
        result, child = self._run('normal','INCOMPLETE')
        self.assertEqual(result['cleanup']['status'],'INCOMPLETE')
        self.assertEqual(result['status'],'UNKNOWN')

    def test_real_sleeping_worker_is_stopped_and_reaped(self):
        with TemporaryDirectory() as folder:
            started = monotonic()
            result = _native_process([sys.executable,'-c','import time; time.sleep(60)'],
                                     folder,deadline=started+5.1)
            elapsed = monotonic()-started
        self.assertEqual(result['errorCode'],'TIME_LIMIT')
        self.assertTrue(result['cleanup']['workerExited'])
        self.assertLess(elapsed,5.1)
        self.assertEqual(result['cleanup']['status'],'INCOMPLETE')
        self.assertEqual(result['cleanup']['visio']['reason'],'OWNERSHIP_RECORD_MISSING')


class DeliveryReviewTests(unittest.TestCase):
    def test_earlier_gate_acceptance_cannot_lock_new_generation(self):
        with TemporaryDirectory() as folder:
            spec = Path(folder) / "input.json"
            spec.write_bytes(b'{}')
            drawing = Path(folder) / "drawing.vsdx"
            drawing.write_bytes(b"ledger fixture")
            previous_id = hashlib.sha256(b'[[{}],{}]').hexdigest()
            summary = {"run_id":"old", "status":"GENERATED", "metrics":{}, "gate_status":"PASS",
                       "action_directive":"DELIVER", "artifacts":{"vsdx":drawing.name}}
            record_call_result(drawing,summary,1,request_id=previous_id,request_policy=("count",1))
            self.assertTrue(acquire_call_budget(drawing,request_id=request_identity(spec),request_policy=("count",1))[0])

    def test_supplementary_review_binds_original_source_scene_and_minimum(self):
        with TemporaryDirectory() as folder:
            f=Path(folder)
            args=SimpleNamespace(vsdx=f/"drawing.vsdx", input=f/"input.json", lanes=None, min_font_pt=None,
                                 target_width_mm=None, target_height_mm=None, color_fill=None)
            scene=f/"drawing.planned.json"
            scene.write_bytes(b"{}")
            args.input.write_bytes(b'{"page": {}}')
            digest=lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
            record={"identity":{"inputSha256":digest(args.input),"inputEncoding":"file-bytes"},
                    "hashes":{"scene":digest(scene)},"deliveryGate":{"constraints":{"min_font_pt":14}}}
            args.vsdx.with_suffix(".validation.json").write_text(json.dumps(record),encoding="utf-8")
            self.assertEqual(_review_options(args, {}, scene)["minimum_pt"],14)
            args.min_font_pt=8
            with self.assertRaisesRegex(ValueError,"constraint"):
                _review_options(args, {}, scene)
            args.min_font_pt=None
            args.vsdx.write_bytes(b"legacy receipt binding fixture")
            record["backend"]="com"
            record["hashes"]["vsdx"]=digest(args.vsdx)
            args.vsdx.with_suffix(".validation.json").write_text(json.dumps(record),encoding="utf-8")
            self.assertTrue(_review_options(args, {}, scene)["legacy_com"])
            args.vsdx.write_bytes(b"changed writer identity")
            with self.assertRaisesRegex(ValueError,"writer identity"):
                _review_options(args, {}, scene)
            scene.write_bytes(b'{"forged":true}')
            with self.assertRaisesRegex(ValueError,"scene"):
                _review_options(args, {}, scene)
            args.input.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError,"input"):
                _review_options(args, {}, scene)

    def test_only_current_accept_stops_same_request(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "current.vsdx"
            path.write_bytes(b"ledger fixture")
            validation = path.with_suffix(".validation.json")
            validation.write_text(json.dumps({"deliveryGate": {"status": "PASS", "deliverable": True,
                                   "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}}))
            summary = {"run_id": "one", "status": "GENERATED", "metrics": {}, "gate_status": "PASS",
                       "action_directive": "DELIVER", "artifacts": {"vsdx": path.name, "full_report_path": validation.name}}
            saved = record_call_result(path, summary, 1, request_id="request", request_policy=("count", 1))
            self.assertFalse(saved["retry_allowed"])
            allowed, _, prior, _ = acquire_call_budget(path, request_id="request", request_policy=("count", 1))
            self.assertFalse(allowed)
            self.assertEqual(prior["lock_reason"], "EARLY_ACCEPT")
            self.assertEqual(prior["mechanism"], "REPEAT_REQUEST_GUARD")
            self.assertEqual((prior["gate_status"], prior["action_directive"]), ("UNKNOWN", "BLOCKED"))
            self.assertTrue(acquire_call_budget(path, request_id="other", request_policy=("count", 1))[0])
            self.assertTrue(acquire_call_budget(path, request_id="request", request_policy=("count", 2))[0])
            path.write_bytes(b"changed")
            self.assertTrue(acquire_call_budget(path, request_id="request", request_policy=("count", 1))[0])
            path.unlink()
            self.assertTrue(acquire_call_budget(path, request_id="request", request_policy=("count", 1))[0])

    def test_guard_binds_split_part_bytes_and_does_not_suppress_failed_or_unknown(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            parts = [root / "p1.vsdx", root / "p2.vsdx"]
            for index, path in enumerate(parts):
                path.write_bytes(str(index).encode())
            validation = root / "all.validation.json"
            hashes = [{"sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in parts]
            for status in ("FAIL", "UNKNOWN", "PASS"):
                gate = {"parts": hashes, "status": status, "deliverable": status == "PASS"}
                validation.write_text(json.dumps({"deliveryGate": gate}))
                summary = {"run_id": status, "status": "GENERATED", "gate_status": status, "split_count": 2,
                           "action_directive": "DELIVER" if status == "PASS" else "BLOCKED",
                           "artifacts": {"parts": [p.name for p in parts], "full_report_path": validation.name}}
                record_call_result(parts[0], summary, 1, request_id="input", request_policy=("count", 2))
                allowed = acquire_call_budget(parts[0], request_id="input", request_policy=("count", 2))[0]
                self.assertEqual(allowed, status != "PASS")
            parts[1].write_bytes(b"changed part")
            self.assertTrue(acquire_call_budget(parts[0], request_id="input", request_policy=("count", 2))[0])

    def test_split_requires_all_parts_and_complete_original_projection(self):
        a, b = ({"id": s, "text": s} for s in ("a", "b"))
        source = {"nodes": [a, b], "edges": [{"id": "e", "from": "a", "to": "b", "text": "yes"}],
                  "lanes": [{"id":"l","title":"Ops","members":["a","b"]}]}
        pages = [{"nodes": [a, {"id": "pin_out_P1", "text": "P1"}],
                  "edges": [{"id":"e__out_P1","from":"a","to":"pin_out_P1","text":"yes"}],
                  "lanes":[{"id":"l","title":"Ops","members":["a","pin_out_P1"]}]},
                 {"nodes": [b, {"id": "pin_in_P1", "text": "P1"}],
                  "edges": [{"id":"e__in_P1","from":"pin_in_P1","to":"b"}],
                  "lanes":[{"id":"l","title":"Ops","members":["b","pin_in_P1"]}]}]
        pins = [{"pinId": "P1","edgeId":"e","fromPage":1,"toPage":2}]
        gate = {"version":"test","sha256":"fixture","status":"PASS"}
        self.assertEqual(split_review(source,pages,[gate,gate],pins)["status"],"PASS")
        for state in ("UNKNOWN","FAIL"):
            self.assertEqual(split_review(source,pages,[gate,dict(gate,status=state)],pins)["status"],state)
        self.assertEqual(split_review(source,pages,[gate],pins)["status"],"UNKNOWN")
        pages[1]["lanes"][0]["members"]=[]
        self.assertEqual(split_review(source,pages,[gate,gate],pins)["status"],"FAIL")
        pages[0]["edges"][0]["text"]="no"
        self.assertTrue(any("edge" in f for f in split_review(source,pages,[gate,gate],pins)["projectionDefects"]))

    def test_native_lane_geometry_both_orientations(self):
        lane = {"id":"office","title":"Office","members":["a"],"frameIn":[1,2,9,8],
                "headingFrameIn":[1,6,3,8],"orientation":"vertical"}
        scene = {"page":{"height":10},"swimlanes":[lane]}
        spec=_lane_geometry(scene)
        self.assertEqual((spec["top"],spec["bottom"],spec["headerBottom"]),(2,8,4))
        self.assertEqual((spec["lanes"][0]["left"],spec["lanes"][0]["right"]),(1,9))
        lane["orientation"]="horizontal"
        spec=_lane_geometry(scene)
        self.assertEqual((spec["left"],spec["right"],spec["headerRight"]),(1,9,3))
        self.assertEqual((spec["lanes"][0]["top"],spec["lanes"][0]["bottom"]),(2,8))
