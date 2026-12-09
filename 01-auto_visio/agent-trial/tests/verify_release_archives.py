"""Verify the three actual release ZIPs, prior-release hashes and a clean source rebuild."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checksums(directory):
    records = {}
    for line in (directory / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines():
        expected, name = line.split("  ", 1)
        actual = digest((directory / name).read_bytes())
        if actual != expected:
            raise ValueError(f"Checksum mismatch: {name}")
        records[name] = actual
    return records


def inventory(archive):
    with ZipFile(archive) as z:
        if z.testzip() or len(z.namelist()) != len(set(z.namelist())):
            raise ValueError(f"Invalid archive: {archive.name}")
        return {member: digest(z.read(member)) for member in z.namelist()}


def verify(release, previous):
    current, old = checksums(release), checksums(previous)
    if len(current) != 3:
        raise ValueError("Expected three release ZIPs")
    standard, = release.glob("*-skill.zip")
    workbuddy, = release.glob("*-workbuddy.zip")
    source, = release.glob("*-source.zip")
    source_files = inventory(source)
    old_source, = previous.glob("*-source.zip")
    old_files = inventory(old_source)
    changes = {"baseline": old_source.name, "candidate": source.name,
               "added": sorted(source_files.keys() - old_files.keys()),
               "removed": sorted(old_files.keys() - source_files.keys()),
               "changed": sorted(n for n in old_files.keys() & source_files.keys() if old_files[n] != source_files[n])}
    generic, market = inventory(standard), inventory(workbuddy)
    doc = "visio-diagrams/SKILL.md"
    if market.keys() != generic.keys() or {n for n in market if market[n] != generic[n]} != {doc}:
        raise ValueError("Unexpected platform-specific files")
    with ZipFile(standard) as a, ZipFile(workbuddy) as b:
        if a.read(doc).split(b"---", 2)[2] != b.read(doc).split(b"---", 2)[2]:
            raise ValueError("Platform-specific instructions differ")
    with TemporaryDirectory(prefix="visio-source-rebuild-") as tmp:
        tmp = Path(tmp)
        tree = tmp / "src"
        rebuilt = tmp / "rebuilt"
        with ZipFile(source) as z:
            z.extractall(tree)
        subprocess.run([sys.executable, "-B", str(tree / "01-auto_visio/agent-trial/package_skill.py"),
                        str(rebuilt)], cwd=tmp, capture_output=True, check=True)
        parity = {name: (release / name).read_bytes() == (rebuilt / name).read_bytes()
                  for name in [*current, "SHA256SUMS.txt"]}
        if not all(parity.values()):
            raise ValueError(f"Source rebuild differs: {parity}")
        with ZipFile(standard) as z:
            z.extractall(tmp / "installed")
        core = subprocess.check_output([sys.executable, "-B", "-m", "visio_core", "--version"],
                                       cwd=tmp / "installed/visio-diagrams/scripts", text=True).strip()
    return {"release": release.name, "extractedCoreVersion": core, "sha256": current, "previousRelease": old,
            "rebuildFromSource": parity, "platformDifferences": "SKILL.md frontmatter only",
            "sourceFileChanges": changes,
            "bytes": {n: (release / n).stat().st_size for n in current},
            "memberCounts": {standard.name: len(generic), workbuddy.name: len(market), source.name: len(source_files)}}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("release", type=Path)
    p.add_argument("previous", type=Path)
    p.add_argument("receipt", type=Path)
    args = p.parse_args()
    result = verify(args.release.resolve(), args.previous.resolve())
    with args.receipt.open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2, ensure_ascii=False)
    print(json.dumps(result))
