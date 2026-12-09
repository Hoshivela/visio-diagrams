"""Regression tests for the benchmark's evidence and timing boundaries."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

SCRIPT = Path(__file__).resolve().parents[1]/"tools"/"layout_benchmark.py"
SPEC = importlib.util.spec_from_file_location("layout_benchmark",SCRIPT)
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)


def groups(status="PASS"):
    return {f"G{i}":{"status":status} for i in range(1,6)}


class BenchmarkTests(unittest.TestCase):
    def test_repaired_revision_cannot_double_count_old_runs(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            original = root / "drawing.vsdx"
            original.write_bytes(b"prior unit identity")
            revised = root / "updated.vsdx"
            revised.write_bytes(b"revised unit identity")
            bench.write(root / "request.json", {"nodes": [], "edges": []})
            case = {"id": "flow", "materials": {"source": {
                "path": "request.json", "sha256": bench.digest(root / "request.json")}}}
            bench.write(root / "catalog.json", {"cases": [case]})
            observation = root / "observation.json"
            bench.write(observation, {
                "case": "flow", "directory": "flow-01", "fileSha256": bench.digest(original),
                "startedUtc": "2026-11-20T00:00:00+00:00", "seconds": {"T_generation": 4},
            })
            bench.write(root / "events.json", [])
            cmd = ["review-repair", "--runner", __file__, "--catalog", str(root / "catalog.json"),
                   "--prior", str(observation), "--prior", str(observation), "--vsdx", str(revised),
                   "--planned", str(root / "request.json"), "--events", str(root / "events.json"),
                   "--output", str(root / "new")]
            with self.assertRaisesRegex(ValueError, "overlapping or duplicate"):
                bench.main(cmd)
            self.assertFalse((root / "new").exists())
            original.write_bytes(b"different original")
            with self.assertRaisesRegex(ValueError, "prior artifact has changed"):
                bench.main(cmd)

    def test_split_artifacts_are_retained_as_unaggregated_evidence(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(bench.split_evidence(root, {}), {})
            for name in ("drawing-p1.vsdx", "drawing-p2.vsdx"):
                (root/name).write_bytes(name.encode())
            split = bench.split_evidence(root, {"deliveryGate":{"status":"UNKNOWN"}})
            self.assertTrue(split["failure"].startswith("UNSUPPORTED_SPLIT_BENCHMARK"))
            self.assertEqual(split["multiFileGateStatus"], "UNKNOWN")
            self.assertEqual(len(split["observedParts"]), 2)
            self.assertEqual(split["observedParts"][1]["sha256"], bench.digest(root/"drawing-p2.vsdx"))

    def test_shared_clock_events_and_missing_measurement(self):
        timing = {"clock":"perf_counter","candidateReady":103,"gatePassed":109}
        self.assertEqual(bench.event_times(timing, 100, 111), {"candidateReady":3, "gatePassed":9})
        timing["gatePassed"] = 99
        self.assertIsNone(bench.event_times(timing, 100, 111)["gatePassed"])
        timing["gatePassed"] = 102
        with self.assertRaises(ValueError):
            bench.event_times(timing, 100, 111)
        self.assertIsNone(bench.event_times({}, 100, 111)["candidateReady"])

    def test_input_drift_stops_before_generation(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            spec = root/"requirement.txt"
            spec.write_bytes(b"original")
            case = {"id":"flow","materials":{"requirement":{"path":spec.name,"sha256":bench.digest(spec)}}}
            self.assertEqual(bench.materials(root/"catalog.json",case)["requirement"],spec)
            spec.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                bench.materials(root/"catalog.json",case)

    def test_rejected_first_file_does_not_inherit_final_files_gate(self):
        timing = {"clock": "perf_counter", "candidateReady": 103, "gatePassed": 109}
        first_probe = {"decision": "CONTINUE", "candidateReady": 103, "gateStatus": "FAIL"}
        events = bench.event_times(timing, 100, 111, first_probe)
        gate = {"status": "PASS", "deliverable": True, "groups": groups()}
        measured = bench.time_fields(11, gate, None, True, events)
        self.assertEqual(events["candidateReady"], 3)
        self.assertIsNone(measured["T_first_usable"])
        self.assertEqual(measured["T_gate_pass"], 9)

    def test_usable_and_gate_pass_are_independent_observations(self):
        g = {"status":"UNKNOWN","deliverable":False,"groups":groups()}
        g["groups"]["G4"]["status"]="UNKNOWN"
        times={"candidateReady":2,"gatePassed":None}
        timed = bench.time_fields(12,g,0,True,times)
        self.assertEqual(timed["T_first_usable"],2)
        self.assertIsNone(timed["T_gate_pass"])
        self.assertIsNone(timed["T_delivery"])
        g["groups"]["G4"]["status"]="FAIL"
        self.assertIsNone(bench.time_fields(12,g,0,True,times)["T_first_usable"])
        self.assertIsNone(bench.time_fields(12,{},0,False,times)["T_gate_pass"])

    def test_times_need_all_five_groups_and_a_final_artifact(self):
        g = {"status":"PASS","deliverable":True,"groups":groups()}
        times={"candidateReady":1,"gatePassed":8}
        timed = bench.time_fields(9,g,6,True,times)
        pending = bench.time_fields(9,g,None,True,times)
        self.assertEqual(pending["T_gate_pass"],8)
        self.assertIsNone(pending["T_manual"])
        self.assertIsNone(pending["T_delivery"])
        self.assertEqual(timed["T_gate_pass"],8)
        self.assertEqual(timed["T_delivery"],15)
        self.assertIsNone(bench.time_fields(9,g,6,False,times)["T_gate_pass"])
        del g["groups"]["G3"]
        self.assertIsNone(bench.time_fields(9,g,6,True,times)["T_gate_pass"])
        self.assertIsNone(bench.time_fields(9,g,6,True,times)["T_first_usable"])

    def test_manual_registration_keeps_evidence_and_rejects_changed_file(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            run=root/"flow-01"
            run.mkdir()
            drawing=run/"drawing.vsdx"
            drawing.write_bytes(b"unit-test identity only")
            hash_=bench.digest(drawing)
            gate={"status":"PASS","deliverable":True,"groups":groups(),"sha256":hash_}
            bench.write(drawing.with_suffix(".validation.json"),{"deliveryGate":gate})
            row={"case":"flow","directory":run.name,"gateStatus":"PASS","fileSha256":hash_,
                 "startedUtc":"2026-11-29T10:00:00+00:00","seconds":{"T_generation":9},"metrics":{},
                 "manualInterventions":0,"observedEventsSeconds":{"candidateReady":2,"gatePassed":8}}
            bench.write(root/"results.json",{"runs":[row]})
            event={"finalSha256":hash_,"action":"operator corrected source","started":"2026-11-29T09:59:00+00:00",
                   "ended":"2026-11-29T09:59:06+00:00"}
            bench.write(root/"events.json",{run.name:[event]})
            cmd=["record-manual",str(root/"results.json"),str(root/"events.json"),str(root/"measured.json")]
            bench.main(cmd)
            self.assertEqual(bench.read(root/"measured.json")["runs"][0]["seconds"]["T_delivery"],15)
            self.assertEqual(bench.read(root/"results.json")["runs"][0]["manualInterventions"],0)
            self.assertIsNone(bench.manual_time([], hash_))
            with self.assertRaises(ValueError):
                bench.manual_time([event,event],hash_)
            drawing.write_bytes(b"other revision")
            with self.assertRaises(ValueError):
                bench.main(cmd)

    def test_variation_keeps_failed_observations(self):
        rows=[dict(case="a",gateStatus=status,seconds={"T_generation":t},metrics={"a":m},manualInterventions=0)
              for status,t,m in (("PASS",11,0),("FAIL",12,1),("UNKNOWN",13,None))]
        item=bench.group_summary(rows)["a"]
        self.assertEqual(item["generationSeconds"]["median"],12)
        self.assertEqual(item["observedQualityVariants"],3)
        self.assertEqual(item["gateStatuses"],{"PASS":1,"FAIL":1,"UNKNOWN":1})


if __name__=="__main__":
    unittest.main()
