"""Build the standard Skill, WorkBuddy variant and rebuildable source ZIP from this checkout."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

TRIAL = Path(__file__).resolve().parent
CORE = TRIAL.parent / "visio-diagrams"
ROOT = TRIAL.parents[1]
sys.path.insert(0, str(CORE / "scripts"))
from visio_core.service import VERSION as KERNEL_VERSION, publish

VERSION = "1.1.0"
BASE = "visio-diagrams-v" + VERSION
PREFIX = "visio-diagrams/"
CORE_FILES = (
    "references/fonts.md", "scripts/render_native.py", "scripts/render-visio.py",
    "scripts/validate-vsdx.py", "scripts/visio_core/compat_com.py",
    "scripts/visio_core/resources/document.xml", "scripts/visio_core/resources/pages.xml",
    "scripts/visio_core/resources/windows.xml",
)
TRIAL_SCRIPTS = (
    "render-swimlane.py", "finalize-swimlane.py", "swimlane_shapes.py",
    "style-workflow.py", "review-style.py",
)
MARKET_FIELDS = ("display_name", "display_name_en", "description_zh", "description_en", "author", "version")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def skill_sources():
    """Map each Skill-relative member to its authoritative source, before edition-specific edits."""
    files = {name: CORE / name for name in (*CORE_FILES, "pyproject.toml", "scripts/resolve-python.ps1",
                                            "scripts/export-pdf.py")}
    for line in (CORE / "tools/source-files.txt").read_text(encoding="utf-8").splitlines():
        path = ROOT / line
        if (path.parent == CORE / "scripts/visio_core" and path.suffix == ".py"
                and path.name != "verify_edits.py"):
            files[path.relative_to(CORE).as_posix()] = path
    for name in (*TRIAL_SCRIPTS, "run.py", "check_environment.py"):
        files["scripts/" + name] = TRIAL / "scripts" / name
    for name in ("SKILL.md", "README.md", "CHANGELOG.md", "references/input-format.md", "references/python-migration.md"):
        files[name] = TRIAL / "standard-skill" / name
    files["agents/openai.yaml"] = TRIAL / "no-examples/agents/openai.yaml"
    files["LICENSE"] = ROOT / "LICENSE"
    for name in ("TOOL-CAPABILITY-MATRIX.md", "TOOL-VERSION-COMPATIBILITY.md",
                 "EXECUTION-CONTRACT.md", "VALIDATION-CONTRACT.md"):
        files["docs/" + name] = ROOT / "docs" / name
    return files


def market_skill(document):
    """Promote the six single-line metadata values, preserving their original YAML quoting."""
    lines = document.decode("utf-8").splitlines(keepends=True)
    if lines[0].strip() != "---":
        raise ValueError("Missing SKILL.md frontmatter")
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    start = next(i for i in range(1, end) if lines[i].rstrip() == "metadata:")
    promoted = {}
    for line in lines[start + 1:end]:
        if line.strip() and not line.startswith(" "):
            break
        match = re.fullmatch(r"  ([a-z_]+): ([^\r\n]+)(?:\r?\n)?", line)
        if match and match[1] in MARKET_FIELDS:
            if match[1] in promoted:
                raise ValueError(f"Duplicate SKILL.md metadata: {match[1]}")
            promoted[match[1]] = line[2:]
    if set(promoted) != set(MARKET_FIELDS):
        raise ValueError(f"Missing single-line SKILL.md metadata: {set(MARKET_FIELDS) - promoted.keys()}")
    if promoted["version"].partition(":")[2].strip().strip("\"'") != VERSION:
        raise ValueError("SKILL.md metadata version differs from product version")
    lines[start:start] = [promoted[key] for key in MARKET_FIELDS]
    return "".join(lines).encode("utf-8")


def source_entries(files):
    """Reuse the core source manifest and add the active release sources, tests and fixtures."""
    paths = set(files.values())
    paths.update(ROOT / line for line in (CORE / "tools/source-files.txt").read_text(encoding="utf-8").splitlines())
    paths.update((Path(__file__).resolve(), TRIAL / "tests/test_standard_skill.py",
                  TRIAL / "tests/test_swimlanes.py", TRIAL / "tests/test_swimlane_page.py",
                  TRIAL / "tests/test_readability.py",
                  TRIAL / "tests/test_python_entrypoints.py",
                  TRIAL / "tests/verify_python_migration.py",
                  TRIAL / "tests/verify_diamond_clearance.py",
                  TRIAL / "tests/verify_skill_environment.py", TRIAL / "tests/verify_page_fit_release.py",
                  TRIAL / "tests/verify_release_archives.py",
                  TRIAL / "examples/swimlane-flow.json",
                  TRIAL / "examples/swimlane-bands.json"))
    return {path.relative_to(ROOT).as_posix(): path.read_bytes() for path in paths}


def write_zip(target, entries):
    with ZipFile(target, "x") as archive:
        for name, data in sorted(entries.items()):
            item = ZipInfo(name, date_time=(2026, 11, 29, 0, 0, 0))
            item.create_system = 3
            item.compress_type = ZIP_DEFLATED
            item.external_attr = 0o100644 << 16
            archive.writestr(item, data)
    with ZipFile(target) as archive:
        if archive.testzip() or set(archive.namelist()) != set(entries):
            raise ValueError(f"ZIP verification failed: {target.name}")


def build(out):
    names = [f"{BASE}-{edition}.zip" for edition in ("skill", "workbuddy", "source")]
    checksum = "SHA256SUMS.txt"
    out.mkdir(parents=True, exist_ok=True)
    for name in [*names, checksum]:
        if (out / name).exists():
            raise FileExistsError(out / name)
    files = skill_sources()
    entries = {PREFIX + name: path.read_bytes() for name, path in files.items()}
    # The manifest identifies the actual packaged runtime. It deliberately
    # excludes SKILL.md, whose WorkBuddy edition has different frontmatter;
    # the selected Skill is identified separately by the doctor.
    runtime = {name.removeprefix(PREFIX): sha(data) for name, data in entries.items()
               if name.endswith((".py", ".xml", ".toml", ".ps1"))}
    skill_doc = entries[PREFIX + "SKILL.md"]
    manifest = {"format": "visio.release-manifest/1", "tool_version": VERSION,
                "kernel_version": KERNEL_VERSION, "files": dict(sorted(runtime.items())),
                "skill_sha256": sorted({sha(skill_doc), sha(market_skill(skill_doc))})}
    entries[PREFIX + "release-manifest.json"] = (json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                                             indent=2) + "\n").encode("utf-8")
    # The four-drawing developer driver is excluded by skill_sources and stays in source.
    workbuddy = dict(entries)
    workbuddy[PREFIX + "SKILL.md"] = market_skill(entries[PREFIX + "SKILL.md"])
    with TemporaryDirectory(prefix="skill-build-", dir=out) as temp:
        stage = Path(temp)
        for name, content in zip(names, (entries, workbuddy, source_entries(files)), strict=True):
            write_zip(stage / name, content)
        sums = "".join(f"{sha((stage / name).read_bytes())}  {name}\n" for name in names)
        (stage / checksum).write_bytes(sums.encode("ascii"))
        publish([(stage / name, out / name) for name in [*names, checksum]])
    return sums


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="Output directory (release files must not already exist)")
    print(build(parser.parse_args().out.resolve()), end="")
