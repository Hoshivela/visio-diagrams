"""Verify Doubao Work registration using the public Windows installer and release ZIPs."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from verify_windows_agent_selection import digest, read_json, tree


def verify(previous, candidate, root, cases):
    old, new = root / "old", root / "new"
    for archive, folder in ((previous, old), (candidate, new)):
        with ZipFile(archive) as package:
            package.extractall(folder)
    profile, local, roaming, temp = (root / name for name in ("p", "a", "r", "t"))
    for directory in (profile, local, roaming, temp):
        directory.mkdir()
    env = dict(os.environ, USERPROFILE=str(profile), LOCALAPPDATA=str(local), APPDATA=str(roaming),
               TMP=str(temp), TEMP=str(temp))
    env.pop("DSH_HOME", None)
    env.pop("PYTHONPATH", None)
    target = local / "Hoshivela/VisioDiagrams"
    ledger = target / "agent-registration.json"
    caps = target / "capabilities.json"
    oem = f"cp{ctypes.windll.kernel32.GetOEMCP()}"

    def run(label, *args, folder=new, answer=None, uninstall=False):
        cmd = [str(folder / ("Uninstall.cmd" if uninstall else "Install.cmd")), *map(str, args)]
        if answer is None:
            cmd.append("-NonInteractive")
        proc = subprocess.run(cmd, cwd=root, env=env, input=(answer or "").encode(oem),
                              capture_output=True, timeout=120)
        output = proc.stdout + proc.stderr
        try:
            console = output.decode("utf-8")
        except UnicodeDecodeError:
            console = output.decode(oem, errors="replace")
        row = {"case": label, "exit": proc.returncode, "console": console}
        if caps.is_file():
            data = read_json(caps)
            row.update({key: data[key] for key in ("status", "agent", "message", "installerVersion")})
        cases.append(row)
        print(label, proc.returncode, flush=True)
        return row

    def registered(row, agent, directory):
        skill = directory / "visio-diagrams"
        assert row["exit"] in (0, 2) and row["agent"]["status"] == "registered", row
        assert row["agent"]["selection"] == row["agent"]["activeSelection"] == agent, row
        assert row["agent"]["discovery"] == "NOT_VERIFIED", row
        assert Path(row["agent"]["path"]) == Path(row["agent"]["activePath"]) == skill, row
        state = read_json(ledger)
        assert state["agent"] == agent and Path(state["skillRoot"]) == directory, state
        assert (skill / ".hoshivela-owner.json").read_bytes() == ledger.read_bytes()
        assert str(target / "current/runtime/python.exe") in (skill / "SKILL.md").read_text(encoding="utf-8")

    def refused(row, agent, directory, snapshot):
        assert row["exit"] == 2 and row["status"] == "partial", row
        assert row["agent"]["selection"] == "DoubaoWork" and row["agent"]["status"] == "registration-failed", row
        assert row["agent"]["activeSelection"] == agent, row
        assert Path(row["agent"]["activePath"]) == directory / "visio-diagrams", row
        assert snapshot == (ledger.read_bytes(), tree(directory / "visio-diagrams"))

    dsh = profile / ".dsh/skills"
    legacy = run("v1.0.0-menu-8-dsh", folder=old, answer="8\n\n")
    registered(legacy, "DSH", dsh)
    assert legacy["installerVersion"] == "1.5.0rc6-agent-trial.10", legacy
    saved = ledger.read_bytes(), tree(dsh / "visio-diagrams")
    local_base, roaming_base = local / "DoubaoWork/User Data", roaming / "DoubaoWork"
    missing = run("v1.0.1-missing-workspace-preserves-v1.0.0-registration", "-AgentChoice", "DoubaoWork")
    refused(missing, "DSH", dsh, saved)
    assert missing["installerVersion"] == "1.0.1", missing
    assert "本地任务" in missing["message"] and not local_base.exists() and not roaming_base.exists()

    suffix = Path(".doubaowork/agent_mode/workspace/.user_skills")
    first = local_base / "用户 A" / suffix
    second = roaming_base / "用户 B" / suffix
    first.mkdir(parents=True)
    registered(run("menu-9-single-local-profile", answer="9\n\n"), "DoubaoWork", first)
    assert not (dsh / "visio-diagrams").exists()
    custom = root / "custom"
    registered(run("menu-7-still-custom", answer=f"7\n{custom}\n\n"), "Custom", custom)
    assert not (first / "visio-diagrams").exists()
    second.mkdir(parents=True)
    other = first / "other-skill" / "SKILL.md"
    other.parent.mkdir()
    other.write_text("User-owned skill", encoding="utf-8")
    untouched = tree(first), tree(second)
    saved = ledger.read_bytes(), tree(custom / "visio-diagrams")
    ambiguous = run("two-locations-noninteractive-ambiguous", "-AgentChoice", "DoubaoWork")
    refused(ambiguous, "Custom", custom, saved)
    assert str(first) in ambiguous["message"] and str(second) in ambiguous["message"], ambiguous
    assert (tree(first), tree(second)) == untouched
    registered(run("two-locations-interactive-select-roaming", answer="Doubao Work\n2\n\n"),
               "DoubaoWork", second)
    assert tree(first) == untouched[0] and not (custom / "visio-diagrams").exists()
    registered(run("two-locations-noninteractive-reinstall"), "DoubaoWork", second)
    registered(run("two-locations-interactive-retain", answer="9\n\n\n"), "DoubaoWork", second)

    foreign = first / "visio-diagrams"
    foreign.mkdir()
    (foreign / "SKILL.md").write_text("Foreign skill with the same name", encoding="utf-8")
    foreign_snapshot = tree(first)
    saved = ledger.read_bytes(), tree(second / "visio-diagrams")
    conflict = run("foreign-skill-conflict-in-another-profile", "-AgentChoice", "DoubaoWork", "-SkillRoot", first)
    refused(conflict, "DoubaoWork", second, saved)
    assert tree(first) == foreign_snapshot
    backup = root / "user-backup"
    foreign.rename(backup)
    registered(run("explicit-path-with-multiple-profiles", "-AgentChoice", "DoubaoWork", "-SkillRoot", first),
               "DoubaoWork", first)
    assert not (second / "visio-diagrams").exists()
    registered(run("v1.0.1-menu-8-switch-back-to-dsh", answer="8\n\n"), "DSH", dsh)
    assert tree(first) == untouched[0]
    # Simulate a machine that only uses the roaming location.
    local_base.rename(root / "old-local")
    registered(run("single-roaming-profile", "-AgentChoice", "DoubaoWork"), "DoubaoWork", second)
    assert not (dsh / "visio-diagrams").exists()
    direct = roaming_base / suffix
    direct.mkdir(parents=True)
    registered(run("two-workspaces-in-roaming-location", answer="9\n1\n\n"), "DoubaoWork", direct)
    assert not (second / "visio-diagrams").exists()
    codex = profile / ".agents/skills"
    registered(run("switch-to-codex", "-AgentChoice", "Codex"), "Codex", codex)
    assert not (direct / "visio-diagrams").exists()
    roaming_base.rename(root / "old-roaming")
    portable = root / "便携 配置"
    portable.mkdir()
    saved = ledger.read_bytes(), tree(codex / "visio-diagrams")
    invalid = run("reject-unrelated-existing-directory", "-AgentChoice", "DoubaoWork", "-SkillRoot", portable)
    refused(invalid, "Codex", codex, saved)
    assert not any(portable.iterdir())
    explicit = portable / suffix
    missing = run("reject-nonexistent-explicit-workspace", "-AgentChoice", "DoubaoWork", "-SkillRoot", explicit)
    refused(missing, "Codex", codex, saved)
    assert not any(portable.iterdir())
    explicit.mkdir(parents=True)
    registered(run("explicit-portable-workspace", "-AgentChoice", "DoubaoWork", "-SkillRoot", explicit),
               "DoubaoWork", explicit)
    registered(run("retain-explicit-path-on-reinstall"), "DoubaoWork", explicit)
    if read_json(caps)["probes"]["drawing"]["generation"]["ok"]:
        spec = root / "input.json"
        spec.write_text(json.dumps({"schema": "visio.diagram/1.0", "layout": {"mode": "intent"},
                                    "nodes": [{"id": "a", "kind": "box", "text": "开始"},
                                              {"id": "b", "kind": "terminator", "text": "完成"}],
                                    "edges": [{"from": "a", "to": "b"}]}), encoding="utf-8")
        document = target / "user-drawing.vsdx"
        subprocess.run([str(target / "current/runtime/python.exe"), "-B", "-m", "visio_core", str(spec),
                        str(document)], cwd=target / "current/visio-diagrams/scripts", env=env,
                       check=True, capture_output=True, timeout=90)
        with ZipFile(document) as drawing:
            assert not drawing.testzip() and "visio/pages/page1.xml" in drawing.namelist()
    else:
        document = target / "user-document.txt"
        document.write_bytes(b"User file inside the tool directory")
    original = digest(document)
    assert run("uninstall-from-cmd", uninstall=True, answer="\n")["exit"] == 0
    assert not ledger.exists() and not (explicit / "visio-diagrams").exists()
    assert digest(document) == original
    assert tree(root / "old-local" / first.relative_to(local_base)) == untouched[0]
    assert tree(backup) == {"SKILL.md": foreign_snapshot["visio-diagrams/SKILL.md"]}
    cases.append({"case": "uninstall-preserved-user-files", "userFile": document.name,
                  "beforeAndAfterSha256": original, "otherSkill": "preserved", "foreignSkill": "preserved"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--temp-root", type=Path, help="Short, local Windows directory for the isolated test profile")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Run on Windows.")
    report = {"result": "FAIL", "previousSha256": digest(args.previous),
              "candidateSha256": digest(args.candidate), "cases": []}
    try:
        with TemporaryDirectory(prefix="dw", dir=args.temp_root) as directory:
            verify(args.previous, args.candidate, Path(directory), report["cases"])
        report["result"] = "PASS"
    finally:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
