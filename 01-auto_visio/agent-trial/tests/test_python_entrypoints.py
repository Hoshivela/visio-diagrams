"""Exercise migrated command contracts without claiming native Visio success."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

TRIAL = Path(__file__).resolve().parents[1]
CORE = TRIAL.parent / "visio-diagrams"
sys.path.insert(0, str(CORE / "scripts"))


def module_from_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PythonEntryTests(unittest.TestCase):
    def test_named_legacy_action_preserves_paths_child_options_and_exit_status(self):
        run = module_from_file("migration_run", TRIAL / "scripts/run.py")
        with TemporaryDirectory(prefix="visio 路径 ") as tmp:
            installed = Path(tmp) / "installed scripts"
            installed.mkdir()
            # A real subprocess verifies argument boundaries and its selected
            # interpreter; a failing child must remain a failing entry call.
            child = installed / "render_native.py"
            child.write_text(
                "import json,sys\nfrom pathlib import Path\n"
                "Path(sys.argv[4]).write_text(json.dumps({'arguments':sys.argv[5:],'defaults':sys.argv[1:4],"
                "'executable':sys.executable,'no_site':sys.flags.no_site}),encoding='utf-8')\n"
                "raise SystemExit(7)\n", encoding="utf-8")
            record = Path(tmp) / "record.json"
            arguments = ["中文 输入.json", "--font-family", "Microsoft YaHei", "--time-budget-seconds=0"]
            with patch.object(run, "__file__", str(installed / "run.py")):
                self.assertEqual(run.main(["-Action", "core", str(record), *arguments]), 7)
            result = json.loads(record.read_text(encoding="utf-8"))
            self.assertEqual(result["defaults"], ["--receipt", "compact", "--verify-delivery"])
            self.assertEqual(result["arguments"], arguments)
            self.assertEqual(Path(result["executable"]).resolve(), Path(sys.executable).resolve())
            self.assertTrue(result["no_site"])

    def test_missing_installed_program_is_a_diagnostic(self):
        run = module_from_file("migration_run_missing", TRIAL / "scripts/run.py")
        with TemporaryDirectory() as tmp, patch.object(run, "__file__", str(Path(tmp) / "run.py")):
            error = io.StringIO()
            with contextlib.redirect_stderr(error):
                self.assertEqual(run.main(["core", "in.json", "out.vsdx"]), 2)
            self.assertEqual(json.loads(error.getvalue())["status"], "FAILED")

    def test_render_alias_keeps_explicit_invalid_budget_for_core_rejection(self):
        render = module_from_file("migration_render", CORE / "scripts/render-visio.py")
        import visio_core.cli

        # Silently treating zero as omitted would grant an unintended full
        # generation budget instead of allowing the core to reject the input.
        with patch.object(visio_core.cli, "main", return_value=5) as generate:
            code = render.main(["-SpecPath", "输入 文件.json", "-OutputPath", "输出 文件.vsdx",
                                "-Backend", "com", "-TimeBudgetSeconds", "0",
                                "-FontFamily", "", "-ProgressJsonl", "事件 日志.jsonl"])
        self.assertEqual(code, 5)
        forwarded = generate.call_args.args[0]
        self.assertEqual(forwarded[:2], ["输入 文件.json", "输出 文件.vsdx"])
        self.assertIn("--time-budget-seconds=0.0", forwarded)
        self.assertEqual(forwarded[forwarded.index("--font-family") + 1], "")
        self.assertEqual(forwarded[-1], "事件 日志.jsonl")

    def test_native_probe_uses_selected_interpreter_with_site_available(self):
        environment = module_from_file("migration_environment", TRIAL / "scripts/check_environment.py")
        with TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            (scripts / "visio_core").mkdir(parents=True)
            (scripts / "visio_core/desktop.py").write_text(
                "import json,sys\n"
                "print(json.dumps({'status':'READY','version':str(sys.flags.no_site)+':'"
                "+str(sys.flags.no_user_site)+':'+sys.executable}))\n", encoding="utf-8")
            with patch.object(environment, "SCRIPTS", scripts):
                result = environment.check_desktop()
            self.assertEqual(result, "0:0:" + sys.executable)

    def test_all_new_command_help_is_independent_of_native_dependencies(self):
        paths = [CORE / "scripts" / name for name in ("render-visio.py", "validate-vsdx.py", "export-pdf.py")]
        paths.extend(TRIAL / "scripts" / name for name in ("run.py", "finalize-swimlane.py", "style-workflow.py"))
        paths.extend([CORE / "scripts/visio_core/compat_com.py", CORE / "scripts/visio_core/verify_edits.py",
                      CORE / "tools/verify_native.py"])
        with TemporaryDirectory(prefix="visio help ") as tmp:
            for path in paths:
                with self.subTest(entry=path.name):
                    result = subprocess.run([sys.executable, "-E", "-B", "-s", "-S", str(path), "--help"],
                                            cwd=tmp, capture_output=True, text=True, timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("usage:", result.stdout)

    def test_resolver_is_the_only_powershell_source_in_the_current_tool(self):
        project = CORE.parents[1]
        active_sources = (CORE, TRIAL / "scripts", TRIAL / "standard-skill")
        self.assertEqual({path.relative_to(project).as_posix() for folder in active_sources
                          for path in folder.rglob("*.ps1")},
                         {"01-auto_visio/visio-diagrams/scripts/resolve-python.ps1"})

    @unittest.skipIf(sys.platform == "win32", "This check asserts the non-Windows diagnostic")
    def test_real_desktop_probe_never_reports_pass_on_linux(self):
        proc = subprocess.run([sys.executable, "-E", "-B", "-X", "utf8",
                               str(CORE / "scripts/visio_core/desktop.py"), "--probe"],
                              capture_output=True, text=True, timeout=20)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["code"], "WINDOWS_REQUIRED")
        self.assertEqual(json.loads(proc.stdout)["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
