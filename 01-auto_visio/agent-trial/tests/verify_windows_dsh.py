"""Run the DSH installer lifecycle using trial.9 and the candidate ZIP on Windows."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from verify_windows_agent_selection import digest, read_json, tree


def verify(root, previous, candidate, cases):
    old, new = root / "v9", root / "new"
    for archive, folder in ((previous, old), (candidate, new)):
        with ZipFile(archive) as package:
            package.extractall(folder)
    profile, local = root / "p", root / "a"
    profile.mkdir()
    local.mkdir()
    env = dict(os.environ, USERPROFILE=str(profile), LOCALAPPDATA=str(local))
    env.pop("DSH_HOME", None)
    env.pop("PYTHONPATH", None)
    target = local / "Hoshivela/VisioDiagrams"
    ledger = target / "agent-registration.json"

    def run(label, *args, folder=new, answer="", entry="Install.cmd"):
        result = subprocess.run([str(folder / entry), *args], cwd=root, env=env,
                                input=answer.encode("ascii"), capture_output=True, timeout=120)
        output = result.stdout + result.stderr
        try:
            console = output.decode("utf-8")
        except UnicodeDecodeError:
            console = output.decode(f"cp{ctypes.windll.kernel32.GetOEMCP()}", errors="replace")
        row = {"test": label, "exit": result.returncode, "arguments": list(map(str, args)),
               "answer": answer.strip(), "console": console}
        if (target / "capabilities.json").is_file():
            row["agent"] = read_json(target / "capabilities.json")["agent"]
        cases.append(row)
        print(label, result.returncode, flush=True)
        return row

    def check(row, selection, directory):
        assert row["exit"] in (0, 2) and row["agent"]["status"] == "registered", row
        registration = directory / "visio-diagrams"
        state = read_json(ledger)
        assert state["agent"] == selection and Path(state["skillRoot"]) == directory, state
        assert row["agent"]["selection"] == selection and Path(row["agent"]["path"]) == registration, row
        assert ledger.read_bytes() == (registration / ".hoshivela-owner.json").read_bytes()
        assert str(target / "current/runtime/python.exe") in (registration / "SKILL.md").read_text(encoding="utf-8")

    baseline = root / "baseline"
    check(run("trial.9-installed", "-AgentChoice", "Codex", "-SkillRoot", baseline, "-NonInteractive", folder=old),
          "Codex", baseline)
    default = profile / ".dsh/skills"
    check(run("upgrade-choose-8-with-no-arguments", answer="8\n\n"), "DSH", default)
    assert not (baseline / "visio-diagrams").exists()

    dsh_home = root / "配置 空间"
    skills = dsh_home / "skills"
    env["DSH_HOME"] = str(dsh_home)
    foreign = skills / "visio-diagrams"
    foreign.mkdir(parents=True)
    (foreign / "SKILL.md").write_text("Existing user skill", encoding="utf-8")
    saved = tree(default / "visio-diagrams"), ledger.read_bytes(), tree(foreign)
    refused = run("dsh-home-conflict", "-NonInteractive")
    assert refused["exit"] == 2 and refused["agent"]["status"] == "registration-failed", refused
    assert Path(refused["agent"]["activePath"]) == default / "visio-diagrams"
    assert (tree(default / "visio-diagrams"), ledger.read_bytes(), tree(foreign)) == saved
    backup = root / "user-backup"
    foreign.rename(backup)
    check(run("follow-new-dsh-home", "-NonInteractive"), "DSH", skills)
    assert not (default / "visio-diagrams").exists()
    explicit = root / "手动 目录"
    check(run("explicit-skill-root", "-AgentChoice", "DSH", "-SkillRoot", explicit, "-NonInteractive"),
          "DSH", explicit)
    assert not (skills / "visio-diagrams").exists()
    env["DSH_HOME"] = str(root / "new home")
    check(run("retain-explicit-path-after-home-change", "-NonInteractive"), "DSH", explicit)
    current_home_skills = Path(env["DSH_HOME"]) / "skills"
    assert not current_home_skills.exists()
    check(run("switch-to-codex", "-AgentChoice", "Codex", "-SkillRoot", baseline, "-NonInteractive"),
          "Codex", baseline)
    assert not (explicit / "visio-diagrams").exists()
    check(run("choose-dsh-by-name", answer="DSH\n\n"), "DSH", current_home_skills)
    assert not (baseline / "visio-diagrams").exists()
    for value, expected, label in [
            ("~/路径", profile / "路径/skills", "tilde"),
            ("relative home", root / "relative home/skills", "relative"),
            ("   ", default, "blank")]:
        env["DSH_HOME"] = value
        check(run(f"dsh-home-{label}", "-NonInteractive"), "DSH", expected)
        assert not (current_home_skills / "visio-diagrams").exists()
        current_home_skills = expected
    assert run("uninstall-with-no-arguments", entry="Uninstall.cmd", answer="\n")["exit"] == 0
    assert not ledger.exists() and not (current_home_skills / "visio-diagrams").exists()
    assert tree(backup) == saved[2]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("A Windows installer is required.")
    report = {"result": "FAIL", "trial9Sha256": digest(args.previous),
              "candidateSha256": digest(args.candidate), "cases": []}
    try:
        with TemporaryDirectory(prefix="ds") as directory:
            verify(Path(directory), args.previous, args.candidate, report["cases"])
        report["result"] = "PASS"
    finally:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
