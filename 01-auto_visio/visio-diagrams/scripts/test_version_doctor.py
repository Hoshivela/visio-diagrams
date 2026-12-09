"""Exercise version checks through freshly built and extracted Skill packages."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

SCRIPTS = Path(__file__).resolve().parent
PROJECT = SCRIPTS.parents[1]
BUILDER = PROJECT / "agent-trial" / "package_skill.py"


@unittest.skipUnless(sys.platform == "win32", "Current drawing environment requires Windows")
class VersionDoctorIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        output = cls.root / "release"
        subprocess.run([sys.executable, "-B", str(BUILDER), str(output)], check=True, capture_output=True)
        for edition in ("skill", "workbuddy"):
            target = cls.root / edition
            with ZipFile(output / f"visio-diagrams-v1.1.0-{edition}.zip") as archive:
                archive.extractall(target)
        cls.bundle = cls.root / "skill" / "visio-diagrams"
        cls.entry = cls.bundle / "scripts" / "run.py"
        cls.skill = cls.bundle / "SKILL.md"
        cls.normal = cls.root / "normal.json"
        cls.normal.write_text(json.dumps({"schema": "visio.diagram/1.0", "nodes": [], "edges": []}), encoding="utf-8")
        cls.logical = cls.root / "logical.json"
        cls.logical.write_text(json.dumps({"schema": "visio.diagram/1.0", "lanes": [{"id": "a"}],
                                           "nodes": [], "edges": []}), encoding="utf-8")
        cls.old = cls.root / "old-skill.md"
        cls.old.write_text('---\nname: visio-diagrams\nmetadata:\n  version: "1.5.0rc6"\n---\n', encoding="utf-8")

    def call(self, *args, entry=None):
        proc = subprocess.run([sys.executable, "-B", str(entry or self.entry), *map(str, args)],
                              capture_output=True, timeout=60)
        self.assertTrue(proc.stdout, proc.stderr.decode("utf-8", errors="replace"))
        return proc.returncode, json.loads(proc.stdout.decode("utf-8"))

    def test_matching_standard_and_workbuddy_fingerprints(self):
        for edition in ("skill", "workbuddy"):
            bundle = self.root / edition / "visio-diagrams"
            code, result = self.call("doctor", "--skill-file", bundle / "SKILL.md", "--input", self.normal,
                                     entry=bundle / "scripts/run.py")
            self.assertEqual((code, result["status"]), (0, "COMPATIBLE"), result)
            self.assertEqual((result["tool_version"], result["kernel_version"], result["skill_version"],
                              result["schema_version"]), ("1.1.0", "1.5.0rc16", "1.1.0", "visio.diagram/1.0"))
            self.assertEqual(result["environment"]["readiness"], "NOT_CHECKED")

    def test_old_skill_is_unknown_for_common_path_and_blocked_for_logical_swimlane(self):
        code, report = self.call("doctor", "--skill-file", self.old, "--input", self.normal)
        self.assertEqual((code, report["status"]), (2, "UNKNOWN"))
        code, report = self.call("doctor", "--skill-file", self.old, "--workflow", "swimlane", "--input", self.logical)
        self.assertEqual((code, report["status"]), (2, "INCOMPATIBLE"))
        target = self.root / "blocked-old.vsdx"
        code, report = self.call("guarded", "--skill-file", self.old, "swimlane", self.logical, target)
        self.assertEqual((code, report["status"], report["error"]["code"]), (2, "BLOCKED", "VERSION_INCOMPATIBLE"))
        self.assertFalse(target.exists())

    def test_logical_swimlane_is_blocked_at_the_ordinary_core_entry(self):
        target = self.root / "blocked-wrong-workflow.vsdx"
        code, report = self.call("guarded", "--skill-file", self.skill, "core", self.logical, target)
        self.assertEqual((code, report["status"], report["compatibility"]["status"]),
                         (2, "BLOCKED", "INCOMPATIBLE"))
        self.assertIn("workflow", [row["component"] for row in report["compatibility"]["checks"]])
        self.assertFalse(target.exists())

    def test_missing_unknown_and_conflicting_skill_are_not_compatible(self):
        code, report = self.call("doctor", "--input", self.normal)
        self.assertEqual((code, report["status"], report["skill_source"]["origin"]), (2, "UNKNOWN", "installed_file"))
        for content in ('---\nname: visio-diagrams\nmetadata:\n  version: "9.9"\n---\n',
                        '---\nname: visio-diagrams\nmetadata:\n  author: someone\n---\n',
                        '---\nname: visio-diagrams\nversion: "1.1.0"\nmetadata:\n  version: "9.9"\n---\n'):
            with self.subTest(content=content), TemporaryDirectory(dir=self.root) as folder:
                skill = Path(folder) / "SKILL.md"
                skill.write_text(content, encoding="utf-8")
                code, report = self.call("doctor", "--skill-file", skill, "--input", self.normal)
                self.assertEqual((code, report["status"]), (2, "UNKNOWN"))
                code, report = self.call("guarded", "--skill-file", skill, "core", self.normal,
                                         Path(folder) / "blocked.vsdx")
                self.assertEqual((code, report["status"]), (2, "BLOCKED"))
                self.assertFalse((Path(folder) / "blocked.vsdx").exists())

    def test_incompatible_schema_and_missing_schema_do_not_enter_renderer(self):
        for data, expected in [({"schema": "visio.diagram/9.0"}, "INCOMPATIBLE"),
                               ({"nodes": [], "edges": []}, "UNKNOWN"),
                               ({"schema": None}, "INCOMPATIBLE")]:
            with self.subTest(data=data), TemporaryDirectory(dir=self.root) as folder:
                spec, target = Path(folder) / "input.json", Path(folder) / "out.vsdx"
                spec.write_text(json.dumps(data), encoding="utf-8")
                code, report = self.call("guarded", "--skill-file", self.skill, "core", spec, target)
                self.assertEqual((code, report["status"], report["compatibility"]["status"]), (2, "BLOCKED", expected))
                self.assertFalse(target.exists())
                self.assertFalse((Path(folder) / ".visio-session.json").exists())

    def test_legacy_geometry_is_recognized_with_warning(self):
        with TemporaryDirectory(dir=self.root) as folder:
            path = Path(folder) / "old.json"
            path.write_text(json.dumps({"page": {"width": 5, "height": 5}, "nodes": [
                {"id": "a", "text": "A", "x": 1, "y": 1, "w": 1, "h": 1}], "edges": []}), encoding="utf-8")
            code, report = self.call("doctor", "--skill-file", self.skill, "--input", path)
            self.assertEqual((code, report["status"], report["schema_version"]),
                             (0, "COMPATIBLE_WITH_WARNING", "legacy-geometry"), report)

    def test_unmanifested_and_mixed_runtime_are_not_trusted(self):
        with TemporaryDirectory(dir=self.root) as folder:
            # Keep the original bundle untouched while testing the actual packaged command.
            from shutil import copytree
            bundle = Path(folder) / "visio-diagrams"
            copytree(self.bundle, bundle)
            entry = bundle / "scripts/run.py"
            skill = bundle / "SKILL.md"
            manifest = bundle / "release-manifest.json"
            saved = manifest.read_bytes()
            manifest.unlink()
            code, report = self.call("doctor", "--skill-file", skill, "--input", self.normal, entry=entry)
            self.assertEqual((code, report["status"]), (2, "UNKNOWN"))
            manifest.write_bytes(saved)
            path = bundle / "scripts/render_native.py"
            path.write_bytes(path.read_bytes() + b"\n# changed after build\n")
            code, report = self.call("doctor", "--skill-file", skill, "--input", self.normal, entry=entry)
            self.assertEqual((code, report["status"]), (2, "INCOMPATIBLE"))
            self.assertIn("scripts/render_native.py", next(c for c in report["checks"] if c["component"] == "tool_manifest")["actual"])

    def test_existing_core_cli_accepts_an_input_file_named_doctor(self):
        with TemporaryDirectory(dir=self.root) as folder:
            folder = Path(folder)
            (folder / "doctor").write_text("not JSON", encoding="utf-8")
            for options in ([], ["--backend", "python"]):
                with self.subTest(options=options):
                    proc = subprocess.run([sys.executable, "-B", str(self.bundle / "scripts/render_native.py"),
                                           "doctor", *options, str(folder / "out.vsdx")], cwd=folder,
                                          capture_output=True, timeout=60)
                    self.assertEqual(proc.returncode, 1, proc.stderr.decode("utf-8", errors="replace"))
                    report = json.loads(proc.stdout.decode("utf-8"))
                    self.assertEqual(report["status"], "FAILED")
                    self.assertEqual(report["diagnostics"][-1]["code"], "INVALID_JSON")


if __name__ == "__main__":
    unittest.main()
