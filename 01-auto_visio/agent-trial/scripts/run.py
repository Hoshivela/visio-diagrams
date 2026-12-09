"""Run an installed Visio workflow with the current Python interpreter."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True

PROGRAMS = {
    "check": "check_environment.py",
    "core": "render_native.py",
    "inspect": "render_native.py",
    "gate": "render_native.py",
    "swimlane": "render-swimlane.py",
    "doctor": "render_native.py",
    "guarded": "render_native.py",
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="check", choices=PROGRAMS)
    parser.add_argument("arguments", nargs=argparse.REMAINDER,
                        help="Arguments forwarded unchanged to the selected workflow")
    argv = list(sys.argv[1:] if argv is None else argv)
    # Preserve the documented PowerShell parameter name as well as positional
    # actions. All arguments after the action still belong to the child CLI.
    if argv and argv[0] in ("-Action", "--action"):
        if len(argv) < 2:
            parser.error("-Action/--action requires a workflow name")
        argv.pop(0)
    args = parser.parse_args(argv)
    program = Path(__file__).resolve().with_name(PROGRAMS[args.action])
    # Keep the standard-library core isolated. Native COM workers explicitly
    # start this same interpreter with site enabled so pywin32 is discoverable.
    defaults = {"core": ["--receipt", "compact", "--verify-delivery"], "inspect": ["--inspect"],
                "gate": ["--gate"], "swimlane": ["--session-guard"],
                "doctor": ["--doctor", "--installed-skill", str(program.parent.parent / "SKILL.md")],
                "guarded": ["--guard", "--entry", str(Path(__file__).resolve()),
                            "--installed-skill", str(program.parent.parent / "SKILL.md")]}.get(args.action, [])
    command = [sys.executable, "-E", "-B", "-s", "-S", "-X", "utf8", str(program), *defaults, *args.arguments]
    try:
        if not program.is_file():
            raise FileNotFoundError(f"Restore the complete skill ZIP; missing entry: {program}")
        return subprocess.call(command)
    except OSError as exc:
        print(json.dumps({"status": "FAILED", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
