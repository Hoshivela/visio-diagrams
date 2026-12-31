"""Inspect a specific bundle, Skill and input before using the existing renderer.

The manifest is an accidental-mixing check, not a signature or an assertion
about which Skill text an Agent host actually loaded.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import subprocess
import sys
import tomllib

from .contracts import SCHEMA, load, normalize
from .errors import GenerationError
from .service import VERSION

FORMAT = "visio.release-manifest/1"
LEGACY = "legacy-geometry"
CANDIDATE = "1.1.0+f66.1"
DRAFT = "visio.request/0.1-draft"
OLD_SKILLS = {"1.5.0rc6", "1.5.0rc6-agent-trial.10"}
REQUIRED_FILES = {"pyproject.toml", "scripts/run.py", "scripts/render_native.py",
                  "scripts/visio_core/service.py", "scripts/visio_core/version_doctor.py"}


def _check(component, state, actual=None, expected=None, message=None, remedy=None):
    return {key: value for key, value in {
        "component": component, "state": state, "actual": actual, "expected": expected,
        "message": message, "remedy": remedy,
    }.items() if value is not None}


def _manifest(root):
    path = root / "release-manifest.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("format") != FORMAT:
            raise ValueError("unrecognized manifest format")
        files = record.get("files")
        required = REQUIRED_FILES
        if record.get("candidate") == "f66.1":
            if record.get("edition") not in ("agent", "core"):
                raise ValueError("invalid candidate edition")
            if record["edition"] == "core":
                required = REQUIRED_FILES - {"scripts/run.py"}
            required = required | {"scripts/visio_core/f6.py", "scripts/visio_core/_request/versions.py",
                                   "scripts/swimlane_shapes.py", "scripts/validate-vsdx.py",
                                   "scripts/visio_core/resources/document.xml"}
            if not isinstance(files, dict) or record.get("tool_version") != CANDIDATE:
                raise ValueError("candidate identity mismatch")
            actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
                      and "__pycache__" not in p.parts and p.suffix != ".pyc"}
            if set(files) | {"release-manifest.json", "SKILL.md"} != actual:
                raise ValueError("candidate inventory mismatch: " + str(sorted(
                    actual ^ (set(files) | {"release-manifest.json", "SKILL.md"}))[:6]))
        if not isinstance(files, dict) or not required.issubset(files):
            raise ValueError("manifest does not identify all required runtime files")
        if not isinstance(record.get("tool_version"), str) or not record["tool_version"].strip():
            raise ValueError("missing tool version")
        if not isinstance(record.get("kernel_version"), str) or not record["kernel_version"].strip():
            raise ValueError("missing kernel version")
        hashes = record.get("skill_sha256")
        if not isinstance(hashes, list) or not hashes or any(
                not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes):
            raise ValueError("missing Skill fingerprints")
        bad = []
        for name, expected in files.items():
            rel = PurePosixPath(name)
            if (not isinstance(name, str) or rel.is_absolute() or ".." in rel.parts
                    or "\\" in name or not isinstance(expected, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", expected)):
                raise ValueError("invalid manifest file entry")
            try:
                digest = hashlib.sha256((root / Path(*rel.parts)).read_bytes()).hexdigest()
            except OSError:
                digest = None
            if digest != expected:
                bad.append(name)
        return record, bad, None
    except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return None, [], str(exc)


def _skill_version(path):
    if path is None:
        return None, None, "No Skill file was supplied."
    try:
        raw = Path(path).read_bytes()
        lines = raw.decode("utf-8-sig").splitlines()
        if not lines or lines[0].strip() != "---":
            raise ValueError("missing frontmatter")
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
        front = lines[1:end]
        names = [m.group(1).strip().strip("\"'") for line in front
                 if (m := re.fullmatch(r"name:\s*(.+?)\s*", line))]
        # Both standard and WorkBuddy metadata are accepted, but contradictory
        # values are never guessed away.
        versions = [m.group(1).strip().strip("\"'") for line in front
                    if (m := re.fullmatch(r"(?:  )?version:\s*(.+?)\s*", line))]
        if names != ["visio-diagrams"] or not versions or len(set(versions)) != 1 or not versions[0]:
            raise ValueError("missing or conflicting Skill name/version")
        return versions[0], hashlib.sha256(raw).hexdigest(), None
    except (OSError, UnicodeError, ValueError, StopIteration) as exc:
        return None, None, str(exc)


def _input_schema(input_path, declared):
    if input_path is None:
        return declared, None, None
    try:
        data = load(input_path)
        if not isinstance(data, dict):
            raise ValueError("input must be a JSON object")
        feature = "logical-swimlane" if (data.get("lanes") or data.get("swimlanes")
                  or isinstance(data.get("layout"), dict) and data["layout"].get("lanes")) else None
        if "schema" in data:
            value = data["schema"]
            return value if isinstance(value, str) else "<invalid schema field>", feature, None
        # Absence of a schema is not proof of legacy Geometry: positively
        # validate its actual shape before assigning that identifier.
        normalize(data)
        return LEGACY, feature, None
    except (GenerationError, OSError, ValueError, TypeError) as exc:
        diagnostic = getattr(exc, "diagnostic", None)
        return None, None, diagnostic or {"message": str(exc)}


def _optional_dependencies():
    # run.py starts core with -S. Probe the same interpreter with site enabled;
    # metadata presence still does not prove the native component will work.
    code = ("import json,importlib.metadata as m\n"
            "out={}\n"
            "for name in ('pywin32','Pillow'):\n"
            " try: out[name]=m.version(name)\n"
            " except m.PackageNotFoundError: out[name]=None\n"
            "print(json.dumps(out))")
    try:
        proc = subprocess.run([sys.executable, "-E", "-B", "-X", "utf8", "-c", code],
                              capture_output=True, timeout=15,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        versions = json.loads(proc.stdout.decode("utf-8")) if proc.returncode == 0 else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        versions = {}
    return {name: {"version": versions.get(name), "status": "METADATA_ONLY" if versions.get(name) else "UNKNOWN"}
            for name in ("pywin32", "Pillow")}


def inspect_versions(root, *, skill_path=None, skill_origin="not_supplied", input_path=None,
                     declared_schema=None, workflow="core"):
    root = Path(root)
    checks, warnings = [], []
    record, changed, manifest_error = _manifest(root)
    tool_version = record.get("tool_version") if record else None
    if record is None:
        checks.append(_check("tool_manifest", "UNKNOWN", message=manifest_error,
                             remedy=("候选清单预检未通过。核对 release-manifest.json、缺失项与额外文件，"
                                     "请在包外保存宿主资料，重新解压同版完整包后运行 doctor。业务绘图未启动。"
                                     if workflow == "f6" else
                                     "Use a complete newly built Skill package; a source tree has no release manifest.")))
    elif changed:
        checks.append(_check("tool_manifest", "INCOMPATIBLE", actual=changed,
                             message="Runtime files do not match this bundle's manifest.",
                             remedy=("候选清单预检发现文件摘要不一致。核对 actual 中的文件并恢复同版完整包，"
                                     "再次运行 doctor。业务绘图未启动。" if workflow == "f6" else
                                     "Restore the complete package; do not mix files from different builds.")))
    else:
        checks.append(_check("tool_manifest", "PASS", actual=tool_version))

    try:
        package_version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        if not isinstance(package_version, str) or not package_version:
            raise ValueError("missing project version")
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        package_version = None
        checks.append(_check("kernel_metadata", "UNKNOWN", message=str(exc), remedy="Restore pyproject.toml."))
    expected_kernel = record.get("kernel_version") if record else None
    if package_version is not None and package_version != VERSION or expected_kernel is not None and expected_kernel != VERSION:
        checks.append(_check("kernel", "INCOMPATIBLE", actual={"runtime": VERSION, "metadata": package_version,
                                                                  "manifest": expected_kernel},
                             remedy="Restore a consistent package and retry."))
    elif package_version is not None:
        checks.append(_check("kernel", "PASS", actual=VERSION))

    skill_version, skill_hash, skill_error = _skill_version(skill_path)
    candidate = (record and record.get("candidate") == "f66.1" and tool_version == CANDIDATE
                 and VERSION == "1.5.0rc16")
    if candidate and record["edition"] == "core" and workflow == "f6":
        if skill_path is not None or hashlib.sha256((root/"SKILL.md").read_bytes()).hexdigest() not in record["skill_sha256"]:
            checks.append(_check("core_edition", "INCOMPATIBLE", message="Expected standalone Core ZIP."))
        else:
            checks.append(_check("core_edition", "PASS", actual="standalone"))
    elif skill_version is None:
        checks.append(_check("skill", "UNKNOWN", message=skill_error,
                             remedy="Pass --skill-file with the actual Skill loaded by the Agent."))
    elif tool_version is None:
        checks.append(_check("skill", "UNKNOWN", actual=skill_version, message="Tool version is unknown."))
    elif (candidate and record["edition"] == "agent" and skill_version == CANDIDATE
          and skill_hash in record["skill_sha256"]
          and skill_hash == hashlib.sha256((root/"SKILL.md").read_bytes()).hexdigest()):
        checks.append(_check("skill", "PASS", actual=skill_version, expected=tool_version))
    elif (skill_version == tool_version == "1.1.0" and VERSION == "1.5.0rc16"
          and skill_hash in record["skill_sha256"]):
        checks.append(_check("skill", "PASS", actual=skill_version, expected=tool_version))
    else:
        checks.append(_check("skill", "UNKNOWN", actual=skill_version, expected=tool_version,
                             message="This Skill and backend combination is not verified.",
                             remedy="Load the matching complete Skill bundle; do not infer compatibility from version order."))

    schema, feature, input_error = _input_schema(input_path, declared_schema)
    if schema is None:
        checks.append(_check("schema", "UNKNOWN", message=str(input_error or "No input or schema supplied."),
                             remedy="Provide --input with the actual JSON or declare --schema for inspection."))
    elif workflow == "f6":
        checks.append(_check("schema", "PASS" if schema == DRAFT and candidate else "INCOMPATIBLE",
                             actual=schema, expected=DRAFT))
        if sys.version_info < (3, 12):
            checks.append(_check("candidate_python", "INCOMPATIBLE", expected="3.12+ (Path.is_junction)"))
    elif schema not in (SCHEMA, LEGACY):
        checks.append(_check("schema", "INCOMPATIBLE", actual=schema, expected=[SCHEMA, LEGACY],
                             message="The requested input schema is not supported by this backend.",
                             remedy="Convert to a supported schema without changing business meaning."))
    elif schema == LEGACY:
        checks.append(_check("schema", "WARNING", actual=schema,
                             message="Legacy Geometry remains available; routing and constraints differ."))
    else:
        checks.append(_check("schema", "PASS", actual=schema))

    if workflow == "core" and feature == "logical-swimlane":
        checks.append(_check("workflow", "INCOMPATIBLE", actual="core", expected="swimlane",
                             message="Embedded logical swimlane fields require the swimlane entry.",
                             remedy="Use the swimlane workflow with the matching Skill."))
    if workflow == "swimlane" and feature == "logical-swimlane" and skill_version in OLD_SKILLS:
        checks.append(_check("skill_capability", "INCOMPATIBLE", actual=skill_version,
                             expected="1.1.0", message="This rc6 Skill predates the logical swimlane entry contract.",
                             remedy="Load the matching current Skill and recheck the request."))
    if skill_origin == "installed_file":
        checks.append(_check("host_skill", "UNKNOWN", message="The host's loaded Skill cannot be observed.",
                             remedy="Pass --skill-file with the actual Skill loaded by the Agent."))
    if sys.version_info < (3, 11) or os.name != "nt":
        checks.append(_check("environment", "INCOMPATIBLE", actual={"python": platform.python_version(), "os": os.name},
                             expected="Windows and Python 3.11+", remedy="Use the supported Windows environment."))
    else:
        checks.append(_check("environment", "PASS", actual={"python": platform.python_version(), "os": os.name}))

    states = {row["state"] for row in checks}
    status = ("INCOMPATIBLE" if "INCOMPATIBLE" in states else "UNKNOWN" if "UNKNOWN" in states else
              "COMPATIBLE_WITH_WARNING" if "WARNING" in states else "COMPATIBLE")
    warnings.extend(row.get("message", "") for row in checks if row["state"] in ("WARNING", "UNKNOWN"))
    if skill_origin == "installed_file":
        warnings.append("The installed Skill file was inspected; the host's actually loaded Skill is not observable."
                        " Pass --skill-file for the active Skill.")
    return {"status": status, "tool_version": tool_version, "kernel_version": VERSION,
            "schema_version": schema, "skill_version": skill_version,
            "skill_source": {"path": str(skill_path) if skill_path else None, "origin": skill_origin},
            "workflow": workflow, "feature": feature, "checks": checks, "warnings": warnings,
            "environment": {"python": platform.python_version(), "executable": sys.executable,
                            "platform": platform.platform(), "optional_dependencies": _optional_dependencies(),
                            "readiness": "NOT_CHECKED", "preflight": "run.py check <core|desktop|swimlane>"}}


def _common(parser):
    parser.add_argument("--skill-file", type=Path, help="Path to the Skill text actually loaded by the Agent")
    parser.add_argument("--installed-skill", type=Path, help=argparse.SUPPRESS)


def _skill(args):
    if args.skill_file is not None:
        return args.skill_file, "caller_supplied"
    if args.installed_skill is not None:
        return args.installed_skill, "installed_file"
    return None, "not_supplied"


def doctor_main(argv=None):
    parser = argparse.ArgumentParser(prog="visio-core doctor", description=__doc__)
    _common(parser)
    parser.add_argument("--workflow", choices=("core", "swimlane", "f6"), default="core")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--input", type=Path)
    choice.add_argument("--schema")
    args = parser.parse_args(argv)
    skill, origin = _skill(args)
    result = inspect_versions(Path(__file__).resolve().parents[2], skill_path=skill, skill_origin=origin,
                              input_path=args.input, declared_schema=args.schema, workflow=args.workflow)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("COMPATIBLE", "COMPATIBLE_WITH_WARNING") else 2


def guard_main(argv=None):
    parser = argparse.ArgumentParser(prog="run.py guarded", description="Check compatibility before invoking an existing workflow.")
    _common(parser)
    parser.add_argument("--entry", type=Path, required=True, help=argparse.SUPPRESS)
    parser.add_argument("workflow", choices=("core", "swimlane"))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if len(args.arguments) < 2 or args.arguments[0].startswith("-"):
        parser.error("supply input and output paths before any workflow options")
    skill, origin = _skill(args)
    result = inspect_versions(Path(__file__).resolve().parents[2], skill_path=skill, skill_origin=origin,
                              input_path=Path(args.arguments[0]), workflow=args.workflow)
    if result["status"] not in ("COMPATIBLE", "COMPATIBLE_WITH_WARNING"):
        print(json.dumps({"status": "BLOCKED", "error": {"code": "VERSION_INCOMPATIBLE"
                          if result["status"] == "INCOMPATIBLE" else "VERSION_UNKNOWN"},
                          "compatibility": result}, ensure_ascii=False))
        return 2
    command = [sys.executable, "-E", "-B", "-X", "utf8", str(args.entry), args.workflow, *args.arguments]
    try:
        proc = subprocess.run(command, capture_output=True)
        output = proc.stdout.decode("utf-8", errors="replace")
        try:
            receipt = json.loads(output)
        except ValueError:
            receipt = {"raw_stdout": output}
        print(json.dumps({"status": "EXECUTED", "compatibility": result, "exit_code": proc.returncode,
                          "receipt": receipt, "stderr": proc.stderr.decode("utf-8", errors="replace")},
                         ensure_ascii=False))
        return proc.returncode
    except OSError as exc:
        print(json.dumps({"status": "FAILED", "error": {"code": "ENVIRONMENT_ERROR", "message": str(exc)},
                          "compatibility": result}, ensure_ascii=False))
        return 2
