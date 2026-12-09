"""Rebuild the v1.0.1 Windows x64 installer from a historical PowerShell-based core archive."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo


PREFIX = "visio-diagrams/"
RELEASE_VERSION = "1.0.1"
CORE_FILES = (
    "references/fonts.md", "scripts/render_native.py", "scripts/render-visio.ps1",
    "scripts/validate-vsdx.ps1", "scripts/visio_core/compat_com.ps1",
    "scripts/visio_core/resources/document.xml", "scripts/visio_core/resources/pages.xml",
    "scripts/visio_core/resources/windows.xml",
)
LEGACY_SCRIPTS = ("finalize-swimlane.ps1", "style-workflow.ps1")
SHARED_SCRIPTS = ("swimlane_shapes.py", "review-style.py")
TRIAL_DOCS = ("README.md", "SKILL.md", "agents/openai.yaml", "references/input-format.md")
INSTALL_FILES = ("Install.cmd", "Uninstall.cmd", "setup.ps1", "integration.ps1", "安装与首次使用.txt")
# Windows embeddable package (64-bit), published by the Python Software Foundation:
# https://www.python.org/downloads/release/python-31410/
RUNTIME_FILE = "python-3.14.10-embed-amd64.zip"
RUNTIME_SHA256 = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
RUNTIME_MEMBER = "runtime/python-embed.zip"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def installer_payload(installer):
    runtime = (installer / RUNTIME_FILE).read_bytes()
    if sha(runtime) != RUNTIME_SHA256:
        raise ValueError(f"{RUNTIME_FILE} differs from the published PSF SHA-256")
    files = {name: (installer / name).read_bytes() for name in INSTALL_FILES}
    files[RUNTIME_MEMBER] = runtime  # Unmodified archive, including LICENSE.txt.
    return files


def build(base, out):
    overlay = Path(__file__).resolve().parent
    out.mkdir(parents=True, exist_ok=True)
    with ZipFile(base) as archive:
        if len(archive.namelist()) != len(set(archive.namelist())):
            raise ValueError("Duplicate member in the standalone ZIP")
        source = {name: archive.read(name) for name in archive.namelist()}
    index = json.loads(base.with_suffix(".manifest.json").read_text(encoding="utf-8"))
    hashes = {r["path"]: r["sha256"] for r in index["files"]}
    if {k: sha(v) for k, v in source.items()} != hashes:
        raise ValueError("Standalone ZIP differs from its release manifest")
    missing = [name for name in CORE_FILES if PREFIX + name not in source]
    if missing:
        raise ValueError(f"The v{RELEASE_VERSION} installer requires a historical PowerShell-based Core archive. "
                         f"Missing files: {', '.join(missing)}")
    version = RELEASE_VERSION
    target = out / ("visio-diagrams-v" + version + ".zip")
    checksum_path = target.with_suffix(".zip.sha256")
    if target.exists() or checksum_path.exists():
        raise FileExistsError(f"Release {version} already exists in {out}")

    # Copy only executable core modules and their required package resources.
    # The core archive also carries teaching material and case-specific test drivers.
    entries = {PREFIX + name: source[PREFIX + name] for name in CORE_FILES}
    # Earlier rc6 archives carry a self-contained render-visio.ps1.
    for optional in ("scripts/resolve-python.ps1", "scripts/export-pdf.ps1"):
        member = PREFIX + optional
        if member in source:
            entries[member] = source[member]
    core_package = PurePosixPath(PREFIX + "scripts/visio_core")
    for name, data in source.items():
        path = PurePosixPath(name)
        if path.parent == core_package and path.suffix == ".py":
            entries[name] = data
    unchanged = {name: hashes[name] for name in sorted(entries)}

    project = PREFIX + "pyproject.toml"
    # This edition ships the general desktop validator, without the four-drawing test driver.
    entries[project] = source[project].replace(b', "verify_edits.ps1"', b'')
    legacy_scripts = overlay / "no-examples/scripts"
    # Earlier cores use the original v1.0.1 adapter. Later PowerShell cores include page fitting.
    has_page_fit = PREFIX + "scripts/visio_core/page_fit.py" in source
    renderer = "render-swimlane-page-fit.py" if has_page_fit else "render-swimlane.py"
    entries[PREFIX + "scripts/render-swimlane.py"] = (legacy_scripts / renderer).read_bytes()
    for script_root, scripts in ((legacy_scripts, LEGACY_SCRIPTS), (overlay / "scripts", SHARED_SCRIPTS)):
        for name in scripts:
            entries[PREFIX + "scripts/" + name] = (script_root / name).read_bytes()
    for name in TRIAL_DOCS:
        entries[PREFIX + name] = (overlay / "no-examples" / name).read_bytes()
    license_text = (overlay.parents[1] / "LICENSE").read_bytes()
    entries[PREFIX + "LICENSE"] = license_text

    files = {name: sha(data) for name, data in sorted(entries.items())}
    manifest = {"version": version, "edition": "no-examples", "coreVersion": index["version"],
                "baseZipSha256": sha(base.read_bytes()), "baseFiles": unchanged, "trialFiles": files}
    entries[PREFIX + "TRIAL-MANIFEST.json"] = json_bytes(manifest)
    entries["LICENSE"] = license_text
    entries.update(installer_payload(overlay / "installer"))
    entries["INSTALL-MANIFEST.json"] = json_bytes({
        "version": version, "runtimeSha256": RUNTIME_SHA256,
        "files": {name: sha(data) for name, data in sorted(entries.items())},
    })
    with ZipFile(target, "x") as archive:
        for name, data in sorted(entries.items()):
            info = ZipInfo(name, (2026, 11, 20, 0, 0, 0))
            info.compress_type = ZIP_STORED if name == RUNTIME_MEMBER else ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    with ZipFile(target) as archive:
        if (archive.testzip() or set(archive.namelist()) != set(entries)
                or any(sha(archive.read(k)) != sha(v) for k, v in entries.items())):
            raise ValueError("Trial member verification failed")
    with checksum_path.open("x", encoding="ascii") as checksum:
        checksum.write(f"{sha(target.read_bytes())}  {target.name}\n")
    print(target, sha(target.read_bytes()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    build(args.base, args.out)
