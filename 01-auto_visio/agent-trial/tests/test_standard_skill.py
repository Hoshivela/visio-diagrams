"""Check release composition, entry points, edition parity and building from the source ZIP."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch
from zipfile import ZipFile


TRIAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TRIAL))
import package_skill

BUILDER = TRIAL / "package_skill.py"
BASE = "visio-diagrams-v1.1.0"


def build(script, output):
    subprocess.run([sys.executable, "-B", str(script), str(output)], check=True,
                   cwd=output.parent, capture_output=True)


def members(archive):
    with ZipFile(archive) as z:
        assert not z.testzip()
        return {name: z.read(name) for name in z.namelist()}


class StandardSkillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.output = cls.root / "build"
        build(BUILDER, cls.output)
        cls.skill = members(cls.output / f"{BASE}-skill.zip")

    def test_only_skill_runtime_files_and_the_declared_dependencies_ship(self):
        files = self.skill
        prefix = "visio-diagrams/"
        self.assertTrue(all(name.startswith(prefix) for name in files))
        top = {name.removeprefix(prefix).split("/")[0] for name in files}
        self.assertEqual(top, {"LICENSE", "README.md", "SKILL.md", "CHANGELOG.md", "agents", "references",
                               "scripts", "pyproject.toml", "docs", "release-manifest.json"})
        for name in files:
            self.assertFalse(set(Path(name).parts) & {"__pycache__", "node_modules", ".venv",
                                                       "site-packages", "tests", "examples", "runtime"})
            self.assertIn(Path(name).suffix, {"", ".md", ".yaml", ".toml", ".ps1", ".py", ".xml", ".json"})
        package = tomllib.loads(files[prefix + "pyproject.toml"].decode())
        self.assertEqual(package["project"]["version"], "1.5.0rc16")
        self.assertEqual(package["project"]["dependencies"], [])
        self.assertEqual(set(package["project"]["optional-dependencies"]["native"]),
                         {"pywin32; sys_platform == 'win32'", "Pillow; sys_platform == 'win32'"})
        self.assertEqual(package["project"]["requires-python"], ">=3.11")
        self.assertEqual({name for name in files if name.endswith(".ps1")},
                         {prefix + "scripts/resolve-python.ps1"})
        self.assertNotIn(prefix + "scripts/visio_core/verify_edits.py", files)
        for member in ("render_native.py", "render-visio.py", "validate-vsdx.py", "export-pdf.py", "render-swimlane.py",
                       "finalize-swimlane.py", "style-workflow.py", "review-style.py", "run.py",
                       "resolve-python.ps1", "check_environment.py", "visio_core/compat_com.py",
                       "visio_core/desktop.py", "visio_core/native_validation.py", "visio_core/native_pdf.py",
                       "visio_core/native_swimlane.py", "visio_core/native_style.py",
                       "visio_core/execution.py", "visio_core/search.py",
                       "visio_core/pagination.py", "visio_core/session_guard.py", "visio_core/swimlane_layout.py",
                       "visio_core/version_doctor.py",
                       "visio_core/reading_bands.py", "visio_core/page_candidates.py", "visio_core/page_fit.py",
                       "visio_core/resources/document.xml", "visio_core/resources/pages.xml",
                       "visio_core/resources/windows.xml"):
            self.assertIn(prefix + "scripts/" + member, files)

    def test_workbuddy_only_extends_frontmatter(self):
        workbuddy = members(self.output / f"{BASE}-workbuddy.zip")
        self.assertEqual(workbuddy.keys(), self.skill.keys())
        changed = {key for key in self.skill if self.skill[key] != workbuddy[key]}
        self.assertEqual(changed, {"visio-diagrams/SKILL.md"})
        document = "visio-diagrams/SKILL.md"
        _, standard, body = self.skill[document].decode().split("---", 2)
        _, market, market_body = workbuddy[document].decode().split("---", 2)
        self.assertEqual(body, market_body)
        standard_keys = set(re.findall(r"^([a-z_-]+):", standard, re.M))
        self.assertLessEqual(standard_keys, {"name", "description", "compatibility", "license",
                                             "metadata", "allowed-tools"})
        self.assertRegex(standard, r"(?m)^name: visio-diagrams\s*$")
        for key in ("display_name", "display_name_en", "description_zh", "description_en", "author", "version"):
            source = re.search(rf"^  {key}: (.+)$", standard, re.M)
            target = re.search(rf"^{key}: (.+)$", market, re.M)
            self.assertIsNotNone(source, key)
            self.assertIsNotNone(target, key)
            self.assertEqual(target[1], source[1])

    def test_installed_module_reports_shipped_core_version(self):
        installed = self.root / "installed"
        with ZipFile(self.output / f"{BASE}-skill.zip") as archive:
            archive.extractall(installed)
        actual = subprocess.run([sys.executable, "-B", "-m", "visio_core", "--version"],
                                cwd=installed / "visio-diagrams/scripts",
                                check=True, text=True, capture_output=True)
        self.assertEqual(actual.stdout.strip(), "visio-core 1.5.0rc16")

    @unittest.skipUnless(sys.platform == "win32", "Windows preflight")
    def test_packaged_preflight_checks_actual_directory_before_starting_export(self):
        installed = self.root / "preflight"
        with ZipFile(self.output / f"{BASE}-skill.zip") as archive:
            archive.extractall(installed)
        entry = installed / "visio-diagrams/scripts/run.py"
        job = installed / "任务目录"
        check = [sys.executable, "-B", str(entry), "check"]
        proc = subprocess.run([*check, "core", "--output-dir", str(job)], capture_output=True, timeout=30)
        report = json.loads(proc.stdout)
        entry = next(item for item in report["checks"] if item["component"] == "Output directory")
        self.assertEqual((entry["status"], Path(entry["detail"])), ("READY", job.resolve()))
        self.assertFalse(list(job.iterdir()))
        occupied = job / "reserved"
        occupied.write_bytes(b"keep")
        proc = subprocess.run([*check, "desktop", "--output-dir", str(occupied), "--probe-export", "pdf"],
                              capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 2)
        report = json.loads(proc.stdout)
        states = {item["component"]: item["status"] for item in report["checks"]}
        self.assertEqual(states["Output directory"], "UNAVAILABLE")
        self.assertEqual(states["Visio.InvisibleApp"], "SKIPPED")
        self.assertEqual(report["env_fault_count"], list(states.values()).count("UNAVAILABLE"))
        self.assertEqual(occupied.read_bytes(), b"keep")

    def test_skill_documentation_links_resolve_inside_the_archive(self):
        for name, content in self.skill.items():
            if not name.endswith(".md"):
                continue
            for target in re.findall(r"\[[^\]\n]+\]\(([^\s)]+)\)", content.decode("utf-8")):
                if "://" in target or target.startswith("#"):
                    continue
                linked = PurePosixPath(name).parent / target.split("#")[0]
                self.assertIn(linked.as_posix(), self.skill, (name, target))

    def test_agent_generation_examples_use_the_guarded_entry_in_both_editions(self):
        for edition in (self.skill, members(self.output / f"{BASE}-workbuddy.zip")):
            skill = edition["visio-diagrams/SKILL.md"].decode("utf-8")
            readme = edition["visio-diagrams/README.md"].decode("utf-8")
            for document in (skill, readme):
                for workflow in ("core $spec $output", "swimlane $spec $output",
                                 "swimlane $spec $lanes $output"):
                    self.assertIn("$run guarded --skill-file $skill " + workflow, document)
                self.assertNotRegex(document, r"\$run (?:core|swimlane) \$spec")
                for status in ("BLOCKED", "UNKNOWN", "INCOMPATIBLE", "EXECUTED", "receipt"):
                    self.assertIn(status, document)
            reference = edition["visio-diagrams/references/input-format.md"].decode("utf-8")
            self.assertIn("swimlane <flow.json> <lanes.json> <output.vsdx>", reference)
            self.assertIn("run.py guarded --skill-file", reference)

    def test_build_from_distributed_sources_is_reproducible(self):
        tree = self.root / "解压 源码"
        with ZipFile(self.output / f"{BASE}-source.zip") as archive:
            self.assertEqual({name for name in archive.namelist() if name.endswith(".ps1")},
                             {"01-auto_visio/visio-diagrams/scripts/resolve-python.ps1"})
            archive.extractall(tree)
        rebuilt = self.root / "rebuilt"
        build(tree / "01-auto_visio/agent-trial/package_skill.py", rebuilt)
        sums = (self.output / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines()
        self.assertEqual(len(sums), 3)
        for line in sums:
            digest, filename = line.split("  ")
            self.assertEqual(hashlib.sha256((self.output / filename).read_bytes()).hexdigest(), digest)
            self.assertEqual((rebuilt / filename).read_bytes(), (self.output / filename).read_bytes())

    def test_concurrent_output_is_preserved_and_partial_release_is_rolled_back(self):
        publish = package_skill.publish
        for index in (1, 2, 3):
            with self.subTest(index=index):
                output = self.root / f"collision-{index}"
                def create_collision(staged):
                    occupied = staged[index][1]
                    occupied.write_bytes(b"other build")
                    publish(staged)

                with patch.object(package_skill, "publish", create_collision), self.assertRaises(FileExistsError):
                    package_skill.build(output)
                preserved, = output.iterdir()
                self.assertEqual(preserved.read_bytes(), b"other build")


if __name__ == "__main__":
    unittest.main()
