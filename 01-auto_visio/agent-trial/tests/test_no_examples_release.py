"""Exercise the v1.0.1 installer builder against a historical PowerShell core distribution."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
import unittest
from zipfile import ZipFile


TRIAL = Path(__file__).resolve().parents[1]
ROOT = TRIAL.parents[1]
FROZEN_CORE_COMMIT = "cf65ffb66d67867f541f5f2bc95437e92bf3f115"
spec = importlib.util.spec_from_file_location("package_trial", TRIAL / "package_trial.py")
package_trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package_trial)


class NoExamplesReleaseTests(unittest.TestCase):
    def historical_core(self, root):
        if fixture := os.environ.get("VISIO_LEGACY_CORE_ZIP"):
            return Path(fixture).resolve(strict=True)
        source_zip = root / "legacy-core-source.zip"
        archive = subprocess.run([
            "git", "archive", "--format=zip", f"--output={source_zip}", FROZEN_CORE_COMMIT,
            "01-auto_visio/visio-diagrams",
        ], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(archive.returncode, 0,
                         f"{archive.stderr}Fetch the historical commit or set VISIO_LEGACY_CORE_ZIP "
                         "to a historical standalone PowerShell Core ZIP beside its manifest.")
        source = root / "source"
        with ZipFile(source_zip) as z:
            z.extractall(source)
        builder = source / "01-auto_visio/visio-diagrams/tools/package_release.py"
        out = root / "base"
        subprocess.run([sys.executable, str(builder), "--out", str(out)], check=True, capture_output=True)
        base, = out.glob("*.zip")
        return base

    def test_runtime_is_independent_of_core_and_trial_examples(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            base, out = self.historical_core(root), root / "out"
            subprocess.run([sys.executable, str(TRIAL / "package_trial.py"), str(base), str(out)],
                           check=True, capture_output=True)
            release, = out.glob("*.zip")
            expected_sum = f"{hashlib.sha256(release.read_bytes()).hexdigest()}  {release.name}"
            self.assertEqual(release.with_suffix(".zip.sha256").read_text(encoding="ascii").strip(), expected_sum)
            with ZipFile(release) as z:
                inventory = json.loads(z.read("INSTALL-MANIFEST.json"))
                hashes = {name: hashlib.sha256(z.read(name)).hexdigest()
                          for name in z.namelist() if name != "INSTALL-MANIFEST.json"}
                self.assertEqual(inventory["files"], hashes)
                self.assertEqual(inventory["version"], "1.0.1")
                self.assertEqual(release.name, "visio-diagrams-v1.0.1.zip")
                skill_header = z.read("visio-diagrams/SKILL.md").decode("utf-8").split("---", 2)[1]
                self.assertIn(f'  version: "{inventory["version"]}"', skill_header.splitlines())
                self.assertEqual(inventory["runtimeSha256"], hashes["runtime/python-embed.zip"])
                self.assertEqual(inventory["runtimeSha256"], package_trial.RUNTIME_SHA256)
                self.assertEqual({name for name in hashes if not name.startswith("visio-diagrams/")}, {
                    "Install.cmd", "Uninstall.cmd", "setup.ps1", "integration.ps1", "安装与首次使用.txt",
                    "runtime/python-embed.zip", "LICENSE"})
                project_license = (TRIAL.parents[1] / "LICENSE").read_bytes()
                for name in ("LICENSE", "visio-diagrams/LICENSE"):
                    self.assertEqual(z.read(name), project_license)
                for name in ("Install.cmd", "Uninstall.cmd", "setup.ps1", "integration.ps1", "安装与首次使用.txt"):
                    self.assertEqual(z.read(name), (TRIAL / "installer" / name).read_bytes())
                with ZipFile(io.BytesIO(z.read("runtime/python-embed.zip"))) as runtime:
                    self.assertIsNone(runtime.testzip())
                    self.assertIn("python.exe", runtime.namelist())
                    self.assertIn("PYTHON SOFTWARE FOUNDATION", runtime.read("LICENSE.txt").decode("utf-8"))
                manifest = json.loads(z.read("visio-diagrams/TRIAL-MANIFEST.json"))
                self.assertEqual(manifest["version"], inventory["version"])
                with ZipFile(base) as core_archive:
                    core_project = tomllib.loads(core_archive.read("visio-diagrams/pyproject.toml").decode())
                    has_page_fit = "visio-diagrams/scripts/visio_core/page_fit.py" in core_archive.namelist()
                self.assertEqual(manifest["coreVersion"], core_project["project"]["version"])
                self.assertEqual(manifest["edition"], "no-examples")
                skill_members = {name for name in z.namelist() if name.startswith("visio-diagrams/")}
                self.assertEqual(skill_members, set(manifest["trialFiles"]) |
                                 {"visio-diagrams/TRIAL-MANIFEST.json"})
                self.assertEqual(manifest["trialFiles"], {
                    name: hashes[name] for name in skill_members if not name.endswith("/TRIAL-MANIFEST.json")})
                with ZipFile(base) as core_archive:
                    for name, expected_hash in manifest["baseFiles"].items():
                        self.assertEqual(hashes[name], expected_hash)
                        self.assertEqual(z.read(name), core_archive.read(name))
                for name in z.namelist():
                    path = Path(name)
                    self.assertFalse({"examples", "assets"} & set(path.parts), name)
                    self.assertNotIn("example", path.stem.lower(), name)
                    if path.suffix.lower() == ".json":
                        self.assertIn(name, {"visio-diagrams/TRIAL-MANIFEST.json", "INSTALL-MANIFEST.json"})
                    self.assertNotIn(path.suffix.lower(), {
                        ".vsdx", ".vsd", ".png", ".svg", ".pdf", ".vssx", ".ttf", ".ttc", ".otf"}, name)
                for name in ("README.md", "SKILL.md", "agents/openai.yaml", "references/input-format.md"):
                    self.assertEqual(z.read("visio-diagrams/" + name), (TRIAL / "no-examples" / name).read_bytes())
                for name in package_trial.LEGACY_SCRIPTS:
                    self.assertEqual(z.read("visio-diagrams/scripts/" + name),
                                     (TRIAL / "no-examples/scripts" / name).read_bytes())
                renderer = "render-swimlane-page-fit.py" if has_page_fit else "render-swimlane.py"
                self.assertEqual(z.read("visio-diagrams/scripts/render-swimlane.py"),
                                 (TRIAL / "no-examples/scripts" / renderer).read_bytes())
                self.assertIn("visio-diagrams/scripts/validate-vsdx.ps1", z.namelist())

    def test_packager_rejects_replaced_runtime(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / package_trial.RUNTIME_FILE).write_bytes(b"unexpected runtime")
            with self.assertRaisesRegex(ValueError, "PSF SHA-256"):
                package_trial.installer_payload(root)
