"""Verify directory-scoped 4-call / 240s session guard, anti-bypass, early stop and best_artifacts."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from visio_core.cli import main as cli_main
from visio_core.session_guard import (
    ACTIVE_WINDOW_SECONDS,
    MAX_RENDER_CALLS,
    MAX_SESSION_SECONDS,
    acquire_call_budget,
    load_ledger,
    record_call_result,
)

SCRIPTS = Path(__file__).resolve().parent


def simple_spec(node_count=3, label_prefix="步骤"):
    nodes = [{"id": f"n{i}", "kind": "box", "text": f"{label_prefix}{i}"} for i in range(node_count)]
    edges = [{"id": f"e{i}", "from": f"n{i}", "to": f"n{i+1}", "role": "main"} for i in range(node_count - 1)]
    return {
        "schema": "visio.diagram/1.0",
        "page": {"title": "测试流程"},
        "layout": {"mode": "intent"},
        "nodes": nodes,
        "edges": edges,
    }


class SessionGuardTests(unittest.TestCase):
    def test_four_call_quota_locks_fifth_call_across_renamed_outputs_and_returns_best_artifacts(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            t0 = 1_700_000_000.0
            for i in range(1, MAX_RENDER_CALLS + 1):
                allowed, budget, locked, _ = acquire_call_budget(folder / f"v{i}.vsdx", now=t0 + i * 10)
                self.assertTrue(allowed)
                self.assertIsNone(locked)
                self.assertLessEqual(budget, 90.0)
                out_file = folder / f"v{i}.vsdx"
                out_file.write_bytes(b"vsdx")
                # Improve bends each time so stagnation lock does not fire before call 4
                summary = {
                    "run_id": f"run-{i}",
                    "status": "GENERATED",
                    "readability_status": "MEETS_TARGET",
                    "layout_fingerprint": f"fp-{i}",
                    "metrics": {"minimum_effective_pt": 10.0, "crossings": 1, "severe_detours": 0, "bends": 10 - i},
                    "artifacts": {"vsdx": out_file.name, "preview": f"v{i}.svg", "full_report_path": f"v{i}.validation.json"},
                }
                res = record_call_result(out_file, summary, 25.0, node_signature=f"sig-{i}", now=t0 + i * 10 + 5)
                self.assertEqual(res["session"]["calls_used"], i)

            # 5th call with a brand new output filename in the same folder is blocked in 0ms!
            allowed, budget, locked, code = acquire_call_budget(folder / "v5-bypass.vsdx", now=t0 + 60)
            self.assertFalse(allowed)
            self.assertEqual(budget, 0.0)
            self.assertEqual(code, 0)
            self.assertEqual(locked["status"], "QUOTA_LOCKED")
            self.assertEqual(locked["lock_reason"], "CALL_QUOTA_REACHED")
            self.assertFalse(locked["retry_allowed"])
            self.assertEqual(locked["best_run_id"], "run-4")
            self.assertEqual(locked["best_artifacts"]["vsdx"], "v4.vsdx")

            # After 15-minute window (> 900s), a new user request rolls over cleanly
            allowed_after, budget_after, _, _ = acquire_call_budget(
                folder / "next_turn.vsdx", now=t0 + 60 + ACTIVE_WINDOW_SECONDS + 5
            )
            self.assertTrue(allowed_after)
            self.assertEqual(budget_after, 90.0)
            _, ledger = load_ledger(folder / "next_turn.vsdx", now=t0 + 60 + ACTIVE_WINDOW_SECONDS + 5)
            self.assertEqual(len(ledger["archived"]), 1)

    def test_duplicate_fingerprint_and_no_improvement_lock_early_and_preserve_earlier_best(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            v1 = folder / "a1.vsdx"
            v1.write_bytes(b"best")
            v2 = folder / "a2.vsdx"
            v2.write_bytes(b"worse")
            t0 = 1_700_000_000.0
            s1 = {
                "run_id": "r1",
                "status": "GENERATED",
                "readability_status": "MEETS_TARGET",
                "layout_fingerprint": "fp-clean",
                "metrics": {"minimum_effective_pt": 10.0, "crossings": 0, "severe_detours": 1, "bends": 4},
                "artifacts": {"vsdx": "a1.vsdx"},
            }
            out1 = record_call_result(v1, s1, 10.0, node_signature="same-nodes", now=t0)
            self.assertEqual(out1["action_directive"], "BLOCKED")
            self.assertEqual(out1["automated_quality"], "NOT_ASSESSED")
            self.assertFalse(out1["retry_allowed"])

            # Rogue retry on the exact same node set that degrades crossings -> immediately locks session!
            s2 = {
                "run_id": "r2",
                "status": "GENERATED",
                "readability_status": "MEETS_TARGET",
                "layout_fingerprint": "fp-worse",
                "metrics": {"minimum_effective_pt": 10.0, "crossings": 2, "severe_detours": 1, "bends": 8},
                "artifacts": {"vsdx": "a2.vsdx"},
            }
            out2 = record_call_result(v2, s2, 12.0, node_signature="same-nodes", now=t0 + 15)
            self.assertFalse(out2["retry_allowed"])
            self.assertEqual(out2["lock_reason"], "NO_NET_IMPROVEMENT")
            self.assertEqual(out2["best_run_id"], "r1")
            self.assertEqual(out2["best_artifacts"]["vsdx"], "a1.vsdx")

            allowed, _, locked, code = acquire_call_budget(folder / "a3.vsdx", now=t0 + 20)
            self.assertFalse(allowed)
            self.assertEqual(code, 0)
            self.assertEqual(locked["best_run_id"], "r1")

    def test_session_wall_clock_240s_pool_caps_remaining_budget_and_locks(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            v1 = folder / "t1.vsdx"
            v1.write_bytes(b"ok")
            t0 = 1_700_000_000.0
            record_call_result(
                v1,
                {"run_id": "r1", "status": "GENERATED", "readability_status": "MEETS_TARGET",
                 "layout_fingerprint": "fp1", "metrics": {"crossings": 1, "bends": 5},
                 "artifacts": {"vsdx": "t1.vsdx"}},
                205.0,
                node_signature="sig1",
                now=t0,
            )
            allowed, capped, _, _ = acquire_call_budget(folder / "t2.vsdx", now=t0 + 5)
            self.assertTrue(allowed)
            self.assertAlmostEqual(capped, MAX_SESSION_SECONDS - 205.0, places=2)

            v2 = folder / "t2.vsdx"
            v2.write_bytes(b"ok2")
            record_call_result(
                v2,
                {"run_id": "r2", "status": "GENERATED", "readability_status": "MEETS_TARGET",
                 "layout_fingerprint": "fp2", "metrics": {"crossings": 0, "bends": 2},
                 "artifacts": {"vsdx": "t2.vsdx"}},
                35.0,
                node_signature="sig2",
                now=t0 + 40,
            )
            allowed3, _, locked3, code3 = acquire_call_budget(folder / "t3.vsdx", now=t0 + 45)
            self.assertFalse(allowed3)
            self.assertEqual(code3, 0)
            self.assertEqual(locked3["lock_reason"], "SESSION_TIME_BUDGET_EXHAUSTED")
            self.assertEqual(locked3["best_run_id"], "r2")

    def test_cli_compact_mode_enforces_guard_while_inspect_is_free(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            spec_path = folder / "spec.json"
            spec_path.write_text(json.dumps(simple_spec(3), ensure_ascii=False), encoding="utf-8")

            # Run 1: clean 1:1 A4 diagram
            proc1 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "render_native.py"),
                 "--receipt", "compact", str(spec_path), str(folder / "d1.vsdx")],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc1.returncode, 0, proc1.stderr)
            res1 = json.loads(proc1.stdout)
            self.assertEqual(res1["action_directive"], "BLOCKED")
            self.assertEqual(res1["gate_status"], "UNKNOWN")
            self.assertFalse(res1["retry_allowed"])

            # Run 2 with identical input produces duplicate fingerprint -> locks session!
            proc2 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "render_native.py"),
                 "--receipt", "compact", str(spec_path), str(folder / "d2.vsdx")],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc2.returncode, 0)
            res2 = json.loads(proc2.stdout)
            self.assertEqual(res2["lock_reason"], "DUPLICATE_LAYOUT_FINGERPRINT")

            # Inspect still works freely even when session is locked
            insp = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "render_native.py"),
                 "--inspect", "--report", str(folder / "d1.validation.json"), "--ids", "n0"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(insp.returncode, 0)
            self.assertTrue(json.loads(insp.stdout)["objects"][0]["found"])

            # Run 3 is intercepted in 0ms with QUOTA_LOCKED and exit code 0!
            proc3 = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "render_native.py"),
                 "--receipt", "compact", str(spec_path), str(folder / "d3.vsdx")],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc3.returncode, 0)
            res3 = json.loads(proc3.stdout)
            self.assertEqual(res3["status"], "QUOTA_LOCKED")
            self.assertEqual(res3["action_directive"], "BLOCKED")
            self.assertEqual(res3["best_artifacts"]["vsdx"], "d1.vsdx")
            self.assertFalse((folder / "d3.vsdx").exists())


if __name__ == "__main__":
    unittest.main()
