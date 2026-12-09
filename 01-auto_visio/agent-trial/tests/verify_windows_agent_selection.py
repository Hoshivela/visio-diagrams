"""Exercise the real Windows installer and its registration ledger under temporary roots.

Usage: python verify_windows_agent_selection.py <trial.8.zip> <candidate.zip> <report.json>
The old installer uses the supplied isolated Skill root too. No personal Skill is installed.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from zipfile import ZipFile


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree(path):
    return {file.relative_to(path).as_posix(): digest(file)
            for file in path.rglob("*") if file.is_file()}


def verify(old_archive, candidate, root, results):
    old = root / "old"
    new = root / "new"
    for archive, folder in ((old_archive, old), (candidate, new)):
        with ZipFile(archive) as package:
            package.extractall(folder)

    target = root / "工具"
    shared = root / "共享 Skills"
    custom = root / "自定义 Skills"
    conflict = root / "其他 Skills"
    profile_root = root / "Test profile"
    profile_root.mkdir()
    env = os.environ.copy()
    env["USERPROFILE"] = str(profile_root)
    env.pop("PYTHONPATH", None)
    env.pop("DSH_HOME", None)
    foreign = conflict / "visio-diagrams" / "SKILL.md"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("Unrelated, pre-existing Skill", encoding="utf-8")
    other = shared / "keep" / "SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("Another Skill", encoding="utf-8")
    foreign_digest, other_digest = digest(foreign), digest(other)
    ledger = target / "agent-registration.json"

    def run(label, folder, skills=None, agent=None, answer=None, uninstall=False):
        args = [str(folder / ("Uninstall.cmd" if uninstall else "Install.cmd")),
                "-InstallRoot", str(target)]
        if skills is not None:
            args.extend(["-SkillRoot", str(skills)])
        if agent:
            args.extend(["-AgentChoice", agent])
        if answer is None:
            args.append("-NonInteractive")
        started = time.monotonic()
        # Windows PowerShell reads and writes redirected console input in the OEM code page.
        encoding = f"cp{ctypes.windll.kernel32.GetOEMCP()}"
        proc = subprocess.run(args, cwd=root, env=env, input=(answer or "").encode(encoding),
                              capture_output=True, timeout=120)
        output = proc.stdout + proc.stderr
        try:
            console = output.decode("utf-8")
        except UnicodeDecodeError:
            console = output.decode(encoding, errors="replace")
        row = {"test": label, "exit": proc.returncode, "seconds": round(time.monotonic()-started, 2),
               "console": console}
        caps = target / "capabilities.json"
        if caps.exists():
            data = read_json(caps)
            row["status"] = data["status"]
            row["agent"] = data["agent"]
            row["message"] = data["message"]
        results.append(row)
        print(label, proc.returncode, flush=True)
        return row

    def installed(row, selection, directory):
        assert row["exit"] in (0, 2), row
        assert row["agent"]["selection"] == selection, row
        assert row["agent"]["status"] == "registered", row
        assert Path(row["agent"]["path"]) == directory / "visio-diagrams", row
        state = read_json(ledger)
        assert Path(state["skillRoot"]) == directory, state
        if row["test"] != "real-trial.8-registration":
            assert state["agent"] == selection and row["agent"]["discovery"] == "NOT_VERIFIED", row
        marker = directory / "visio-diagrams" / ".hoshivela-owner.json"
        assert marker.read_bytes() == ledger.read_bytes()
        assert str(target / "current" / "runtime" / "python.exe") in (
            directory / "visio-diagrams" / "SKILL.md").read_text(encoding="utf-8-sig")

    row = run("noninteractive-first-use", new, shared)
    assert row["exit"] == 2 and not ledger.exists() and not (shared / "visio-diagrams").exists(), row
    assert row["agent"]["selection"] == "None" and row["agent"]["status"] == "skipped", row

    # Invoke the released integration in real PS5.1 with the former discovery function
    # trapped. The Windows machine may have Codex installed; this case supplies no host.
    probe = root / "check-no-host.ps1"
    probe.write_text(r"""
param($Integration, $Install, $Skills, $OutputFile)
$ErrorActionPreference = 'Stop'
. $Integration
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
if (Get-Command codex -ErrorAction SilentlyContinue) { throw 'Unexpected Codex executable on isolated PATH' }
function Get-VisioCodexHosts { throw 'The manual selection consulted Codex host detection' }
$result = Invoke-VisioIntegration -InstallRoot $Install -SkillRoot $Skills -AgentChoice WorkBuddy -NonInteractive
$profiles = Get-VisioAgentProfiles
# Dry-run resolution before exercising default locations through the batch file.
# Abort before the real registration if this package would address a personal profile.
function Register-VisioSkill($InstallRoot, $Agent, $SkillRoot, $Previous) { return @{path=$SkillRoot} }
function Read-VisioRegistration($InstallRoot) {}
function Get-VisioDrawingCapabilities($InstallRoot) { return $script:probeDrawing }
$script:probeDrawing = $result.probes.drawing
$resolved = @{}
foreach ($id in $profiles.Keys) {
    if ($profiles[$id].root) {
        $check = Invoke-VisioIntegration -InstallRoot $Install -AgentChoice $id -NonInteractive
        $resolved[$id] = $check.agent.path
    }
}
$data = @{agent=$result.agent; defaultRoots=$resolved; psVersion=$PSVersionTable.PSVersion.ToString()}
[IO.File]::WriteAllText($OutputFile, ($data | ConvertTo-Json -Depth 8))
""", encoding="utf-8-sig")
    receipt = root / "no-host.json"
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([str(ps), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(probe),
                    str(new / "integration.ps1"), str(target), str(shared), str(receipt)], cwd=root, env=env,
                   timeout=90, check=True)
    no_host = read_json(receipt)
    results.append({"test": "no-codex-on-path-with-detection-trap", **no_host})
    assert no_host["psVersion"].startswith("5.1.") and no_host["agent"]["status"] == "registered", no_host
    assert no_host["agent"]["selection"] == "WorkBuddy"
    assert Path(no_host["agent"]["path"]) == shared / "visio-diagrams"
    defaults = {"Codex": (".agents", "1"), "ClaudeCode": (".claude", "Claude Code"),
                "Cursor": (".cursor", "4"), "GeminiCLI": (".gemini", "Gemini CLI"),
                "WorkBuddy": (".workbuddy", "6"), "DSH": (".dsh", "8")}
    for agent, (subdir, _) in defaults.items():
        assert Path(no_host["defaultRoots"][agent]) == profile_root / subdir / "skills", no_host
    assert run("remove-isolated-registration", new, shared, uninstall=True)["exit"] == 0
    assert not ledger.exists() and not (shared / "visio-diagrams").exists()
    installed(run("real-trial.8-registration", old, shared, "Codex"), "Codex", shared)
    assert "agent" not in read_json(ledger)
    if read_json(target / "capabilities.json")["probes"]["drawing"]["generation"]["ok"]:
        spec = root / "user-input.json"
        spec.write_text(json.dumps({"schema": "visio.diagram/1.0", "layout": {"mode": "intent"},
                                    "nodes": [{"id": "a", "kind": "box", "text": "检查"},
                                              {"id": "b", "kind": "terminator", "text": "完成"}],
                                    "edges": [{"from": "a", "to": "b"}]}), encoding="utf-8")
        document = target / "user-drawing.vsdx"
        subprocess.run([str(target / "current/runtime/python.exe"), "-B", "-m", "visio_core", str(spec),
                        str(document)], cwd=target / "current/visio-diagrams/scripts", env=env,
                       timeout=90, check=True, capture_output=True)
        with ZipFile(document) as drawing:
            assert "visio/pages/page1.xml" in drawing.namelist()
    else:
        document = target / "user-document.txt"
        document.write_bytes(b"User work retained across upgrades and uninstall")
    document_sha = digest(document)
    installed(run("upgrade-from-trial.8-retain-agent", new, shared), "Codex", shared)
    registered = shared / "visio-diagrams"
    installed(run("manual-menu-invalid-then-claude", new, shared, answer="0\n3\n"), "ClaudeCode", shared)
    installed(run("retain-agent-and-directory-noninteractive", new), "ClaudeCode", shared)
    installed(run("retain-agent-and-directory-enter", new, answer="\n"), "ClaudeCode", shared)

    existing = tree(registered)
    record_before = ledger.read_bytes()
    row = run("foreign-target-conflict", new, conflict, "Custom")
    assert row["exit"] == 2 and row["agent"]["status"] == "registration-failed", row
    assert row["agent"]["activeSelection"] == "ClaudeCode" and Path(row["agent"]["activePath"]) == registered
    assert tree(registered) == existing and ledger.read_bytes() == record_before, row
    assert digest(foreign) == foreign_digest
    source = registered / "SKILL.md"
    source_bytes = source.read_bytes()
    source.write_bytes(source_bytes + b"\nUser customization\n")
    modified = tree(registered)
    row = run("modified-old-registration", new, custom, "Custom")
    assert row["exit"] == 2 and row["agent"]["status"] == "registration-failed", row
    assert tree(registered) == modified and not (custom / "visio-diagrams").exists(), row
    assert ledger.read_bytes() == record_before
    source.write_bytes(source_bytes)

    row = run("custom-requires-path", new, agent="Custom")
    assert row["exit"] == 2 and row["agent"]["status"] == "registration-failed"
    assert tree(registered) == existing and ledger.read_bytes() == record_before
    # ASCII path typed at the prompt works with both OEM and UTF-8 Windows consoles.
    typed_root = root / "Custom Skills"
    installed(run("interactive-custom-path", new, answer=f"7\n{typed_root}\n"), "Custom", typed_root)
    assert not registered.exists()
    row = run("explicitly-detach", new, agent="None")
    assert row["exit"] == 2 and row["agent"]["status"] == "skipped"
    assert not ledger.exists() and not (typed_root / "visio-diagrams").exists()
    previous = None
    for agent, (subdir, answer) in defaults.items():
        directory = profile_root / subdir / "skills"
        installed(run(f"manual-default-{agent}", new, answer=answer + "\n"), agent, directory)
        assert previous is None or not (previous / "visio-diagrams").exists()
        previous = directory
    installed(run("custom-unicode-directory", new, custom, "Custom"), "Custom", custom)
    assert not (previous / "visio-diagrams").exists()
    registered_custom = custom / "visio-diagrams"
    custom_files = tree(registered_custom)
    with ledger.open("rb") as locked_record:
        row = run("detach-with-locked-ledger", new, agent="None")
        assert row["exit"] == 2 and row["agent"]["status"] == "preserved", row
        assert tree(registered_custom) == custom_files and locked_record.read() == ledger.read_bytes()
        row = run("uninstall-with-locked-ledger", new, custom, uninstall=True)
        assert row["exit"] == 1 and tree(registered_custom) == custom_files
        assert (target / "current/runtime/python.exe").is_file() and ledger.is_file()
    assert run("uninstall-owned-only", new, custom, uninstall=True)["exit"] == 0
    assert not (custom / "visio-diagrams").exists() and not ledger.exists()
    assert not (target / "current/runtime/python.exe").exists()
    assert digest(document) == document_sha
    assert digest(foreign) == foreign_digest and digest(other) == other_digest
    results.append({"test": "preserved-user-files", "document": document.name,
                    "sha256BeforeAndAfter": document_sha, "unrelatedSkillsPreserved": 2})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_archive", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("This installer test runs on Windows.")
    report = {"result": "FAIL", "oldArchiveSha256": digest(args.old_archive),
              "candidateSha256": digest(args.candidate), "cases": []}
    try:
        with tempfile.TemporaryDirectory(prefix="Visio test ") as temp:
            verify(args.old_archive, args.candidate, Path(temp), report["cases"])
        report["result"] = "PASS"
    finally:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
