"""Build the standalone Visio Core ZIP and its checksum manifest."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import tomllib
import zipfile

COMPAT_SAMPLES = (
    "example", "grouped-example", "nested-architecture-example", "folded-flow-example",
    "k8s-activity-example", "manual-route-example", "local-adjust-example",
    "layout-optimized-example", "degraded-example",
)
COMPAT_COMMANDS = ("render_native.py", "render-visio.py", "resolve-python.ps1", "validate-vsdx.py", "export-pdf.py")
JOB_EXAMPLES = ("flowchart", "architecture", "interfaces", "interfaces-extended", "incident-response",
                "intent-architecture", "intent-flow")
REFERENCE_DOCS = ("diagram-format", "diagram-planning", "style", "configuration",
                  "schema", "local-layout", "routing", "containers-routing", "python-backend", "fonts")


def runtime_files(root):
    top = ["README.md", "SKILL.md", "RELEASE_NOTES.md", "pyproject.toml", "agents/openai.yaml"]
    files = [root / name for name in top]
    files.extend(root / "scripts" / name for name in COMPAT_COMMANDS)
    files.extend(root / "assets" / (name + ".json") for name in COMPAT_SAMPLES)
    files.extend(root / "examples" / (name + ".json") for name in JOB_EXAMPLES)
    files.extend(root / "references" / (name + ".md") for name in REFERENCE_DOCS)
    package = root / "scripts" / "visio_core"
    files.extend(p for p in package.glob("*.py") if p.is_file())
    files.extend(package / "resources" / name for name in ("document.xml", "pages.xml", "windows.xml"))
    return {f"visio-diagrams/{p.relative_to(root).as_posix()}": p for p in files}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def archive(path, entries):
    manifest = []
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as output:
        for name, source in sorted(entries.items()):
            data = source.read_bytes()
            info = zipfile.ZipInfo(name, date_time=(2026, 11, 17, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            output.writestr(info, data)
            manifest.append({"path": name, "bytes": len(data), "sha256": digest(data)})
    with zipfile.ZipFile(path) as output:
        if output.testzip() is not None:
            raise ValueError(f"ZIP integrity check failed: {path}")
    return manifest



def source_files(root, listing):
    checkout = root.parents[1]
    entries = {}
    for name in listing.read_text(encoding="utf-8").splitlines():
        relative = PurePosixPath(name)
        if relative.is_absolute() or relative.as_posix() != name or ".." in relative.parts or name in entries:
            raise ValueError(f"Invalid source manifest entry: {name!r}")
        entries[name] = checkout / relative
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--source-files", type=Path, help="Workspace-relative files for a source snapshot")
    args = parser.parse_args()
    root, out = args.root.resolve(), args.out.resolve()
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    name = f"visio-diagrams-v{version}"
    manifest = out / f"{name}.manifest.json"
    checksum = out / "SHA256SUMS.txt"
    bundle = out / f"{name}.zip"
    entries = runtime_files(root)
    source_bundle = out / f"visio-core-{version}-source.zip"
    source_entries = source_files(root, args.source_files) if args.source_files else {}
    for source in [*entries.values(), *source_entries.values()]:
        if not source.is_file():
            raise FileNotFoundError(source)
    outputs = [bundle, manifest]
    if source_entries:
        outputs.append(source_bundle)
    for path in [*outputs, checksum]:
        if path.exists():
            raise FileExistsError(path)
    out.mkdir(parents=True, exist_ok=True)
    files = archive(bundle, entries)
    if source_entries:
        archive(source_bundle, source_entries)
    data = {"name": project["name"], "version": version, "requiresPython": project["requires-python"], "files": files}
    with manifest.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    with checksum.open("x", encoding="ascii") as stream:
        for path in outputs:
            stream.write(f"{digest(path.read_bytes())}  {path.name}\n")
    print(json.dumps({"version": version, "archive": str(bundle), "files": len(files)}))


if __name__ == "__main__":
    main()
