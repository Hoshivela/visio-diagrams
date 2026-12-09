"""Exercise the generation budget and progress contract at the public entry points."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from visio_core import GenerationConfig, generate
from visio_core.cli import main
from visio_core.execution import DEFAULT_SECONDS, Execution, SearchStop


SUMMARY_FIELDS = {"schemaVersion", "runId", "budgetProfileId", "timeBudgetSeconds", "elapsedSeconds",
                  "stopReason", "searchStatus", "coverage", "counts", "selectedCandidateId",
                  "qualityGuardStatus", "timingScope", "stageSeconds", "overrunSeconds"}
TIMING_FIELDS = {"timingScope", "elapsedSeconds", "stageSeconds", "overrunSeconds"}
EVENT_FIELDS = {"schemaVersion", "runId", "seq", "event", "stage", "elapsedSeconds",
                "candidateId", "attemptId", "counts", "incumbent", "stopReason"}
EVENTS = {"START", "STAGE", "HEARTBEAT", "ATTEMPT_END", "CANDIDATE_UPDATED", "FINISH"}
SOURCE = {"schema": "visio.diagram/1.0", "nodes": [{"id": "receive", "text": "接收"}], "edges": []}


def assert_page_fit_snapshots(test, saved, terminal):
    saved_execution = saved["search"]["execution"]
    terminal_execution = terminal["search"]["execution"]
    test.assertEqual(saved_execution["timingScope"], "PRE_COMMIT")
    test.assertEqual(terminal_execution["timingScope"], "CALL_TERMINAL")
    for field in ("elapsedSeconds", "overrunSeconds"):
        test.assertLessEqual(saved_execution[field], terminal_execution[field])
    test.assertEqual({key: value for key, value in saved_execution.items() if key not in TIMING_FIELDS},
                     {key: value for key, value in terminal_execution.items() if key not in TIMING_FIELDS})
    test.assertEqual(saved | {"search": saved["search"] | {"execution": terminal_execution}}, terminal)


class ExecutionProtocol(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "需求.json"
        self.source.write_text(json.dumps(SOURCE, ensure_ascii=False), encoding="utf-8")
        self.output = self.root / "图纸.vsdx"
        self.progress = self.root / "进度.jsonl"

    def summary(self, report):
        json.dumps(report, allow_nan=False)
        record = report["page_fit"]["search"]["execution"]
        self.assertLessEqual(SUMMARY_FIELDS, set(record))
        self.assertEqual(record["schemaVersion"], 1)
        self.assertTrue(record["runId"])
        self.assertTrue(record["budgetProfileId"])
        self.assertEqual(record["timingScope"], "CALL_TERMINAL")
        self.assertGreaterEqual(record["elapsedSeconds"], 0)
        self.assertAlmostEqual(sum(record["stageSeconds"].values()), record["elapsedSeconds"])
        if report["status"] == "FAILED":
            self.assertEqual(report["artifacts"], {})
            self.assertFalse(self.output.exists())
        return record

    def publication(self, report):
        execution = self.summary(report)
        self.assertEqual(set(report["artifacts"]), {"vsdx", "preview", "scene", "report"})
        paths = {name: Path(path) for name, path in report["artifacts"].items()}
        self.assertEqual(paths["vsdx"], self.output.resolve())
        saved = json.loads(paths["report"].read_bytes())
        planned = json.loads(paths["scene"].read_bytes())
        saved_execution = saved["page_fit"]["search"]["execution"]
        self.assertEqual(planned["page_fit"], saved["page_fit"])
        assert_page_fit_snapshots(self, saved["page_fit"], report["page_fit"])
        saved["page_fit"]["search"]["execution"] = execution
        self.assertEqual(saved, json.loads(json.dumps(report, allow_nan=False)))
        self.assertEqual(set(report["hashes"]), {"vsdx", "preview", "scene"})
        for name, digest in report["hashes"].items():
            self.assertEqual(digest, hashlib.sha256(paths[name].read_bytes()).hexdigest())
        self.assertEqual(report["sha256"], report["hashes"]["vsdx"])
        self.assertEqual(report["preview"]["sceneSha256"], report["hashes"]["scene"])
        return saved_execution

    def events(self, record):
        rows = [json.loads(line) for line in self.progress.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[0]["event"], "START")
        self.assertEqual(rows[-1]["event"], "FINISH")
        self.assertEqual(rows[-1]["stopReason"], record["stopReason"])
        self.assertEqual([row["seq"] for row in rows], sorted({row["seq"] for row in rows}))
        for row in rows:
            self.assertLessEqual(EVENT_FIELDS, set(row))
            self.assertEqual(row["runId"], record["runId"])
            self.assertEqual(row["schemaVersion"], 1)
            self.assertIn(row["event"], EVENTS)
        self.assertEqual([row["elapsedSeconds"] for row in rows], sorted(row["elapsedSeconds"] for row in rows))
        return rows

    def test_api_rejects_invalid_budgets_before_search(self):
        for invalid in (0, -1, math.nan, math.inf, -math.inf, True, False):
            with self.subTest(invalid=invalid):
                report = generate(SOURCE, self.output, config=GenerationConfig(time_budget_seconds=invalid))
                execution = self.summary(report)
                self.assertEqual(report["status"], "FAILED")
                self.assertEqual(report["diagnostics"][-1]["code"], "INVALID_TIME_BUDGET")
                self.assertIsNone(execution["timeBudgetSeconds"])
                self.assertEqual(execution["searchStatus"], "NOT_STARTED")

    def test_early_schema_failure_uses_default_budget_and_writes_finish(self):
        result = generate({"schema": "other"}, self.output, config=GenerationConfig(progress_jsonl=self.progress))
        execution = self.summary(result)
        self.assertEqual(execution["timeBudgetSeconds"], DEFAULT_SECONDS)
        self.assertEqual(execution["searchStatus"], "NOT_STARTED")
        self.assertIsNone(execution["selectedCandidateId"])
        self.assertEqual(execution["stopReason"], "ERROR")
        self.assertEqual(result["diagnostics"][-1]["code"], "UNKNOWN_SCHEMA")
        self.events(execution)

    def test_early_font_failure_preserves_execution_record(self):
        report = generate(SOURCE, self.output, config=GenerationConfig(
            progress_jsonl=self.progress, font_family="Visio audit nonexistent 3627c8b"))
        self.assertEqual(report["status"], "FAILED")
        self.assertEqual(report["diagnostics"][-1]["code"], "FONT_MISSING")
        execution = self.summary(report)
        self.assertEqual(execution["searchStatus"], "NOT_STARTED")
        self.assertIsNone(execution["selectedCandidateId"])
        self.events(execution)

    def test_progress_cannot_replace_input_or_any_artifact_path(self):
        before = self.source.read_bytes()
        occupied = self.root / "occupied.jsonl"
        occupied.write_bytes(b"existing content")
        for forbidden in (self.source, self.output, self.output.with_suffix(".svg"),
                          self.output.with_suffix(".planned.json"), self.output.with_suffix(".validation.json"),
                          occupied):
            with self.subTest(forbidden=forbidden):
                self.assertFalse(self.output.exists())
                report = generate(self.source, self.output, config=GenerationConfig(progress_jsonl=forbidden))
                self.assertEqual(report["status"], "FAILED")
                self.assertEqual(report["diagnostics"][-1]["code"], "PROGRESS_OPEN_FAILED")
                self.assertEqual(self.summary(report)["searchStatus"], "NOT_STARTED")
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(occupied.read_bytes(), b"existing content")

    def test_cli_terminal_json_and_exit_code_for_rejected_values(self):
        for value in ("0", "-1", "nan", "inf", "-inf"):
            with self.subTest(value=value), redirect_stdout(StringIO()) as stdout:
                exit_code = main([str(self.source), str(self.output), "--time-budget-seconds=" + value])
                self.assertEqual(exit_code, 1)
                result = json.loads(stdout.getvalue())
                self.assertEqual(result["status"], "FAILED")
                self.assertEqual(self.summary(result)["stopReason"], "ERROR")

    def test_cli_help_version_and_structure_errors_do_not_begin_generation(self):
        variants = (["--help"], ["--version"], ["--progress-jsonl", str(self.progress)])
        for command, expected in zip(variants, (0, 0, 2)):
            with self.subTest(command=command), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as exited:
                    main(command)
                self.assertEqual(exited.exception.code, expected)
                self.assertFalse(self.progress.exists())
                self.assertFalse(self.output.exists())

    def test_cli_progress_and_terminal_json_for_success(self):
        with redirect_stdout(StringIO()) as stdout:
            exit_code = main([str(self.source), str(self.output), "--time-budget-seconds", "30",
                              "--progress-jsonl", str(self.progress)])
        report = json.loads(stdout.getvalue())
        self.assertEqual(exit_code, 0, report.get("diagnostics"))
        self.assertEqual(report["status"], "GENERATED")
        self.assertEqual(report["checks"]["vsdx"]["status"], "PASS")
        self.assertTrue(self.output.exists())
        execution = self.summary(report)
        self.assertEqual(execution["timeBudgetSeconds"], 30.0)
        self.assertIsNotNone(execution["selectedCandidateId"])
        self.assertIn("CANDIDATE_UPDATED", {row["event"] for row in self.events(execution)})
        self.publication(report)

    def test_com_rejects_new_controls_without_creating_progress_or_output(self):
        for options in ({"time_budget_seconds": 30}, {"progress_jsonl": self.progress}):
            with self.subTest(options=options):
                report = generate(SOURCE, self.output, config=GenerationConfig(backend="com", **options))
                self.assertEqual(report["status"], "FAILED")
                self.assertEqual(report["artifacts"], {})
                code = report["diagnostics"][-1]["code"]
                self.assertEqual(code, "EXECUTION_CONTROL_UNSUPPORTED")
                self.assertFalse(self.progress.exists())
                self.assertFalse(self.output.exists())

    def test_midstream_progress_failure_disables_only_the_stream(self):
        class FaultyStream(StringIO):
            def write(self, value):
                if '"event": "START"' not in value:
                    raise OSError("simulated full progress volume")
                return super().write(value)

        original_open = Path.open
        stream = FaultyStream()

        def custom_open(path, *args, **kwargs):
            if path == self.progress and args == ("x",):
                return stream
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", custom_open):
            report = generate(self.source, self.output, config=GenerationConfig(progress_jsonl=self.progress))
        self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
        self.summary(report)
        warnings = [diagnostic for diagnostic in report["diagnostics"] if diagnostic["code"] == "PROGRESS_WRITE_FAILED"]
        self.assertEqual(len(warnings), 1)
        self.assertTrue(stream.closed)
        self.assertTrue(self.output.exists())
        receipt = json.loads(self.output.with_suffix(".validation.json").read_bytes())
        self.assertIn(warnings[0], receipt["diagnostics"])

    def test_attempt_limit_does_not_reset_shared_deadline(self):
        now = [10.0]
        execution = Execution("fake-clock", clock=lambda: now[0])
        execution.initialize(20.0, None, set())
        execution.start_search()
        execution.begin_attempt("c01", "a01", share=4.0)
        now[0] = 14.0
        with self.assertRaisesRegex(SearchStop, "ATTEMPT_LIMIT"):
            execution.check()
        execution.end_attempt("attemptsStopped")
        execution.begin_attempt("c02", "a02", share=99.0)
        now[0] = 28.0
        with self.assertRaisesRegex(SearchStop, "TIME_LIMIT"):
            execution.check()
        self.assertEqual(execution.deadline, 30.0)
        self.assertEqual(execution.summary()["counts"]["attemptsStarted"], 2)

    def test_cancelled_publication_rolls_back_only_files_created_by_this_call(self):
        existing = self.root / "用户资料.json"
        existing.write_bytes(b"preserve this")
        moved = []

        def before_move(target):
            if target.parent == self.root:
                if moved:
                    raise KeyboardInterrupt()
                moved.append(target)

        with self.intercept_publication(before=before_move):
            report = generate(SOURCE, self.output, config=GenerationConfig(progress_jsonl=self.progress))
        self.assertEqual(len(moved), 1)
        self.assertEqual(report["status"], "FAILED")
        execution = self.summary(report)
        self.assertEqual(execution["stopReason"], "CANCELLED")
        self.assertEqual(report["diagnostics"][-1]["code"], "CANCELLED")
        self.assertEqual(set(self.root.iterdir()), {self.source, existing, self.progress})
        self.assertEqual(existing.read_bytes(), b"preserve this")
        self.events(execution)

    @staticmethod
    def intercept_publication(*, before=None, after=None):
        owner, name = (Path, "rename") if os.name == "nt" else (os, "link")
        operation = getattr(owner, name)

        def intercept(source, target):
            if before:
                before(Path(target))
            result = operation(source, target)
            if after:
                after(Path(target))
            return result

        return patch.object(owner, name, intercept)

    def test_cancel_after_final_rename_keeps_the_committed_receipt(self):
        receipt = self.output.with_suffix(".validation.json")
        committed = []

        def interrupt_after_move(target):
            if target == receipt:
                committed.append(target.read_bytes())
                raise KeyboardInterrupt()

        with self.intercept_publication(after=interrupt_after_move):
            report = generate(self.source, self.output, config=GenerationConfig(progress_jsonl=self.progress))
        self.assertEqual(committed, [receipt.read_bytes()])
        self.assertEqual(report["status"], "GENERATED")
        self.publication(report)
        self.events(self.summary(report))
        self.assertEqual(set(self.root.iterdir()), {self.source, self.progress, *map(Path, report["artifacts"].values())})

    def test_exclusive_copy_distinguishes_partial_write_from_completed_receipt(self):
        original_open = Path.open
        existing = self.root / "用户资料.json"
        existing.write_bytes(b"preserve this")
        for phase in ("partial", "committed"):
            with self.subTest(phase=phase):
                self.output = self.root / f"{phase}.vsdx"
                receipt = self.output.with_suffix(".validation.json")
                interrupted_bytes = []

                def force_copy(target):
                    if target == receipt:
                        raise PermissionError("shared-folder control")

                class ReceiptStream:
                    def __init__(self, stream):
                        self.stream = stream

                    @property
                    def closed(self):
                        return self.stream.closed

                    def fileno(self):
                        return self.stream.fileno()

                    def write(self, value):
                        if phase == "partial":
                            self.stream.write(value[:len(value) // 2])
                            self.stream.flush()
                            interrupted_bytes.append(receipt.read_bytes())
                            raise KeyboardInterrupt()
                        return self.stream.write(value)

                    def __enter__(self):
                        return self

                    def __exit__(self, *_):
                        self.stream.close()
                        if phase == "committed":
                            interrupted_bytes.append(receipt.read_bytes())
                            raise KeyboardInterrupt()

                def custom_open(path, *args, **kwargs):
                    stream = original_open(path, *args, **kwargs)
                    if path == receipt and args == ("xb",):
                        return ReceiptStream(stream)
                    return stream

                with self.intercept_publication(before=force_copy), patch.object(Path, "open", custom_open):
                    report = generate(self.source, self.output)
                self.assertEqual(len(interrupted_bytes), 1)
                self.assertEqual(existing.read_bytes(), b"preserve this")
                if phase == "partial":
                    self.assertEqual(self.summary(report)["stopReason"], "CANCELLED")
                    self.assertEqual(report["status"], "FAILED")
                    self.assertEqual(set(self.root.iterdir()), {self.source, existing})
                else:
                    self.assertEqual(report["status"], "GENERATED")
                    self.assertEqual(interrupted_bytes, [receipt.read_bytes()])
                    self.publication(report)

    def test_final_progress_write_and_close_cancellation_return_committed_success(self):
        original_open = Path.open
        for phase in ("FINISH", "close"):
            with self.subTest(phase=phase):
                self.output = self.root / f"{phase}.vsdx"
                self.progress = self.root / f"{phase}.jsonl"
                receipt = self.output.with_suffix(".validation.json")
                interruptions = []
                streams = []

                def interrupt():
                    interruptions.append(receipt.read_bytes())
                    raise KeyboardInterrupt()

                class ProgressStream:
                    def __init__(self, stream):
                        self.stream = stream

                    @property
                    def closed(self):
                        return self.stream.closed

                    def write(self, value):
                        if phase == "FINISH" and json.loads(value)["event"] == "FINISH" and not interruptions:
                            interrupt()
                        return self.stream.write(value)

                    def flush(self):
                        self.stream.flush()

                    def close(self):
                        if phase == "close" and not interruptions:
                            interrupt()
                        self.stream.close()

                def custom_open(path, *args, **kwargs):
                    stream = original_open(path, *args, **kwargs)
                    if path == self.progress and args == ("x",):
                        streams.append(stream)
                        self.addCleanup(stream.close)
                        return ProgressStream(stream)
                    return stream

                with patch.object(Path, "open", custom_open):
                    report = generate(self.source, self.output, config=GenerationConfig(progress_jsonl=self.progress))
                self.assertEqual(interruptions, [receipt.read_bytes()])
                self.assertEqual(len(streams), 1)
                self.assertTrue(streams[0].closed)
                self.assertEqual(report["status"], "GENERATED")
                self.publication(report)
                if phase == "close":
                    self.events(self.summary(report))

    def test_terminal_timing_includes_overrun_after_receipt_commit_and_stream_close(self):
        receipt = self.output.with_suffix(".validation.json")
        now = [0.0]
        committed = []
        original_close = Execution.close

        def slow_final_move(target):
            if target == receipt:
                committed.append(target.read_bytes())
                now[0] = 2.0

        def slow_close(execution):
            original_close(execution)
            now[0] = 3.5

        with patch("visio_core.execution.monotonic", new=lambda: now[0]), self.intercept_publication(after=slow_final_move), \
                patch.object(Execution, "close", slow_close):
            report = generate(self.source, self.output, config=GenerationConfig(
                time_budget_seconds=1.0, progress_jsonl=self.progress))
        self.assertEqual(report["status"], "GENERATED")
        self.assertEqual(committed, [receipt.read_bytes()])
        saved = self.publication(report)
        terminal = self.summary(report)
        self.assertEqual((saved["elapsedSeconds"], saved["overrunSeconds"]), (0.0, 0.0))
        self.assertEqual(self.events(terminal)[-1]["elapsedSeconds"], 2.0)
        self.assertEqual((terminal["elapsedSeconds"], terminal["overrunSeconds"]), (3.5, 2.5))


if __name__ == "__main__":
    unittest.main()
