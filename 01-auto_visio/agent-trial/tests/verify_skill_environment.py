"""Verify Windows launcher selection and legacy CLI against an extracted release ZIP."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


# The test double supplies launcher probe responses. The skill subsequently starts
# the real external CPython by its returned executable path to generate the drawing.
LAUNCHER = r"""
using System;
using System.IO;
using System.Reflection;
class Launcher {
    static int Main(string[] args) {
        string name = Path.GetFileName(Assembly.GetExecutingAssembly().Location);
        string selector = args.Length > 0 ? args[0] : "";
        File.AppendAllText(Environment.GetEnvironmentVariable("VISIO_TEST_LOG"),
                           name + " " + selector + Environment.NewLine);
        if (selector == "-0p") {
            Console.WriteLine(@" -V:3.12  *  C:\fixture\Python312\python.exe");
            return 0;
        }
        if (Array.IndexOf(args, "-c") == -1) return 1;
        bool old = name == "python.exe" ||
                   (selector == "-3" && Environment.GetEnvironmentVariable("VISIO_TEST_OLD_DEFAULT") == "1");
        Console.WriteLine(Environment.GetEnvironmentVariable(old ? "VISIO_TEST_OLD" : "VISIO_TEST_CURRENT"));
        return 0;
    }
}
"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def selected_python(exe, resolver, script, args, cwd, env):
    """Run the retained real PowerShell discovery, then the selected Python CLI.

    Only the executable probes are simulated by the C# launcher fixtures.  The
    resolver and the selected external CPython both execute their real code.
    Environment values transport Unicode paths/arguments without shell quoting.
    """
    bootstrap = r"""$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
. $env:VISIO_TEST_RESOLVER
$selected = Resolve-VisioPython
if ($selected.status -ne 'READY') { throw ($selected | ConvertTo-Json -Depth 8) }
$forwarded = @(ConvertFrom-Json -InputObject $env:VISIO_TEST_ARGUMENTS)
& $selected.executable -E -B -X utf8 $env:VISIO_TEST_ENTRY @forwarded
exit $LASTEXITCODE
"""
    encoded = base64.b64encode(bootstrap.encode("utf-16-le")).decode("ascii")
    child_env = dict(env, VISIO_TEST_RESOLVER=str(resolver), VISIO_TEST_ENTRY=str(script),
                     VISIO_TEST_ARGUMENTS=json.dumps([str(arg) for arg in args], ensure_ascii=False))
    proc = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-EncodedCommand", encoded], env=child_env, cwd=cwd, capture_output=True, timeout=120)
    if proc.returncode:
        raise RuntimeError((proc.stderr or proc.stdout).decode("utf-8", errors="replace"))
    return proc.stdout


def verify(archive, work):
    if os.name != "nt":
        raise RuntimeError("This release check requires Windows PowerShell and the real Windows launcher discovery.")
    install = work / "技能 安装"
    with ZipFile(archive) as z:
        z.extractall(install)
    scripts = install / "visio-diagrams" / "scripts"
    resolver = scripts / "resolve-python.ps1"
    jobs = work / "本次 工作"
    jobs.mkdir()
    shim = work / "启动器"
    shim.mkdir()
    windows = Path(os.environ["SystemRoot"])
    ps = windows / "System32/WindowsPowerShell/v1.0/powershell.exe"
    csc = next((windows / "Microsoft.NET" / arch / "v4.0.30319/csc.exe"
                for arch in ("Framework64", "Framework")
                if (windows / "Microsoft.NET" / arch / "v4.0.30319/csc.exe").is_file()), None)
    if csc is None:
        raise RuntimeError("The test fixture needs the Windows .NET Framework C# compiler.")
    source = work / "launcher.cs"
    source.write_text(LAUNCHER, encoding="ascii")
    subprocess.run([csc, "/nologo", "/target:exe", f"/out:{shim / 'py.exe'}", source], cwd=work, check=True)
    log = work / "selection.txt"
    env = dict(os.environ, PATH=str(shim), VISIO_TEST_LOG=str(log), VISIO_TEST_OLD_DEFAULT="0",
               VISIO_TEST_OLD=json.dumps(["visio-python", sys.executable, [3, 10, 11]]),
               VISIO_TEST_CURRENT=json.dumps(["visio-python", sys.executable, list(sys.version_info[:3])]))
    check = json.loads(selected_python(ps, resolver, scripts / "run.py", ["check", "core"], jobs, env))
    require(check["status"] == "READY", str(check))
    require(Path(check["checks"][0]["executable"]).samefile(sys.executable), "Wrong external Python")
    selections = log.read_text(encoding="utf-8").splitlines()
    require(selections == ["py.exe -3"], str(selections))

    log.write_bytes(b"")
    spec = jobs / "流程 输入.json"
    output = jobs / "流程 输出.vsdx"
    spec.write_text(json.dumps({"schema": "visio.diagram/1.0", "nodes": [
        {"id": "one", "text": "接收"}, {"id": "two", "text": "登记"}],
        "edges": [{"id": "next", "from": "one", "to": "two"}]}, ensure_ascii=False), encoding="utf-8")
    selected_python(ps, resolver, scripts / "render-visio.py",
                    ["-SpecPath", spec.name, "-OutputPath", output.name, "-ColorFill", "off"], jobs, env)
    validation = json.loads(output.with_suffix(".validation.json").read_bytes())
    require(validation["status"] == "GENERATED", str(validation.get("diagnostics")))
    with ZipFile(output) as vsdx:
        require(vsdx.testzip() is None and "visio/pages/page1.xml" in vsdx.namelist(), "Invalid VSDX ZIP")
    legacy = log.read_text(encoding="utf-8").splitlines()
    require(legacy == ["py.exe -3"], str(legacy))

    log.write_bytes(b"")
    shutil.copy2(shim / "py.exe", shim / "python.exe")
    env["VISIO_TEST_OLD_DEFAULT"] = "1"
    version = selected_python(ps, resolver, scripts / "run.py", ["core", "--version"], jobs, env).decode("ascii").strip()
    require(version.startswith("visio-core "), version)
    fallback = log.read_text(encoding="utf-8").splitlines()
    require(fallback == ["python.exe -I", "py.exe -3", "py.exe -0p", "py.exe -V:3.12"], str(fallback))
    require(not list(install.rglob("__pycache__")), "The skill launch wrote bytecode inside the installation")
    return {
        "status": "PASS", "archive": archive.name,
        "archiveSha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "externalInterpreter": sys.version.split()[0], "host": "Windows PowerShell 5.1 resolver and selected CPython entries",
        "launcherFixture": "Simulated python.exe and py.exe discovery responses. Each selected executable runs the real external CPython.",
        "pyOnly": {"selectedVia": selections, "check": check["status"]},
        "legacyRenderVisio": {"selectedVia": legacy, "inputAndOutput": "relative paths, Chinese and spaces",
                              "drawingStatus": validation["status"], "vsdxReadable": True},
        "oldDefaultFallback": {"attempts": fallback, "result": version}, "installationBytecodeWrites": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="visio-skill-env-") as temp:
        receipt = verify(args.archive.resolve(), Path(temp))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=True))
