"""Regression tests for opt-in profiling, including actual isolated Python children."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from visio_core import performance_trace as trace


class PerformanceTraceTests(unittest.TestCase):
    def test_overlapping_children_have_one_wall_time(self):
        children = [{"startNs": 5, "endNs": 14}, {"startNs": 11, "endNs": 20},
                    {"startNs": 22, "endNs": 26}]
        self.assertEqual(trace.covered_ns(children, 8, 24), 14)

    def test_cross_process_calls_preserve_exit_code_args_and_input(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            parent, worker = folder/"run.py", folder/"render_native.py"
            parent.write_text("import subprocess,sys\nfrom pathlib import Path\n"
                              "raise SystemExit(subprocess.call([sys.executable,'-E','-B','-s','-S',"
                              "str(Path(__file__).with_name('render_native.py')),*sys.argv[1:]]))",encoding="utf-8")
            worker.write_text("import sys\nassert sys.flags.no_site and sys.flags.ignore_environment\n"
                              "print(sys.argv[1])\nraise SystemExit(7)",encoding="utf-8")
            spec = folder / "source input.json"
            spec.write_text('{"nodes":[{}],"edges":[]}',encoding="utf-8")
            directory = folder/"profile"
            command = [sys.executable,"-B",str(Path(trace.__file__)), "--out",str(directory),str(parent),str(spec)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode,7,result.stderr)
            self.assertEqual(result.stdout.strip(),str(spec))
            summary=json.loads((directory/"summary.json").read_bytes())
            self.assertEqual(summary["status"],"COMPLETE")
            self.assertEqual(summary["commandExitStatus"],"FAIL")
            self.assertEqual(summary["inputSize"]["nodes"],1)
            self.assertEqual(summary["stages"]["process"]["calls"],2)
            self.assertEqual(summary["stages"]["png_render"]["observation"],"NOT_RUN")
            self.assertEqual(summary["stages"]["process"]["exclusiveNs"],summary["wallNs"])
            for file in summary["processFiles"]:
                spans=json.loads((directory/file).read_bytes())["spans"]
                self.assertTrue(all(row["status"]=="FAIL" and row["endUtc"]>=row["startUtc"] for row in spans))
            self.assertNotEqual(subprocess.run(command,capture_output=True).returncode,0)

    def test_missing_worker_and_observed_gate_failure_are_distinct(self):
        with TemporaryDirectory() as temp:
            directory=Path(temp)
            session=trace.Trace(directory,"test",None,{"nodes":2,"edges":1})
            with session.span("process","core",{"processes":1}):
                def gate(value):
                    return {"status":"UNKNOWN"}
                self.assertEqual(session.wrap(gate,"delivery_gate")({})["status"],"UNKNOWN")
            session.children.append("aborted-child")
            session.save()
            result=trace.summarize(directory)
            self.assertEqual(result["status"],"PARTIAL")
            self.assertEqual(result["missingWorkers"],["aborted-child"])
            self.assertEqual(result["stages"]["delivery_gate"]["statuses"],{"UNKNOWN":1})
            self.assertEqual(result["stages"]["png_render"]["observation"],"NOT_OBSERVED")
            self.assertEqual(sum(stage["exclusiveNs"] for stage in result["stages"].values()),result["wallNs"])


if __name__=="__main__":
    unittest.main()
