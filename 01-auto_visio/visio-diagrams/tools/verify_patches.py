"""Build byte-preserving release patches and verify clean upgrade paths.

Archive members are the declared source scope. No checkout normalization is
applied to the extraction used by git apply or to the comparison targets.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import zipfile

GIT = ["git", "-c", "core.autocrlf=false", "-c", "core.whitespace=cr-at-eol"]
GIT_ENV = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
GIT_ENV.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_source(path):
    with zipfile.ZipFile(path) as archive:
        files = {}
        for member in archive.infolist():
            if member.is_dir():
                continue
            name = member.filename
            parts = PurePosixPath(name).parts
            if (not parts or PurePosixPath(name).is_absolute() or "\\" in name or ":" in name
                    or any(part in ("..", ".git", "__pycache__", ".pytest_cache") for part in parts)
                    or PurePosixPath(name).as_posix() != name or name.casefold() in files):
                raise ValueError(f"Unexpected source member {name!r}")
            files[name.casefold()] = (name, archive.read(member))
        return dict(files.values())


def unpack(files, directory):
    directory.mkdir()
    write_files(files, directory)


def write_files(files, directory):
    for name, data in files.items():
        file = directory / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(data)


def manifest(files):
    return [{"path": name, "bytes": len(data), "sha256": digest(data)} for name, data in sorted(files.items())]


def git(args, directory, log):
    command = [*GIT, *map(str, args)]
    run = subprocess.run(command, cwd=directory, env=GIT_ENV, capture_output=True, check=False)
    log.append({"cwd": str(directory), "command": command, "exit": run.returncode,
                "stdout": (f"<{len(run.stdout)} patch bytes; SHA256 {digest(run.stdout)}>"
                           if args[0] == "diff" else run.stdout.decode("utf-8", "replace")),
                "stderr": run.stderr.decode("utf-8", "replace")})
    if run.returncode:
        raise RuntimeError(f"Git failed in {directory}: {run.stderr.decode('utf-8', 'replace')}")
    return run.stdout


def make_patch(before, after, target, directory, log):
    unpack(before, directory)
    git(["init", "--quiet", "--template="], directory, log)
    # Store both snapshots in this temporary repository with literal bytes.
    # No source manifest currently includes attributes or a working tree filter.
    for tree in (before, after):
        if any(PurePosixPath(name).name == ".gitattributes" for name in tree):
            raise ValueError("Source attributes must be reviewed for byte-preserving patch generation")
    git(["add", "--all", "--force"], directory, log)
    a = git(["write-tree"], directory, log).strip().decode("ascii")
    for name in before.keys() - after.keys():
        (directory / name).unlink()
    write_files(after, directory)
    git(["add", "--all", "--force"], directory, log)
    b = git(["write-tree"], directory, log).strip().decode("ascii")
    patch = git(["diff", "--binary", "--no-renames", "--no-textconv", "--no-ext-diff",
                 "--no-color", "--src-prefix=a/", "--dst-prefix=b/", a, b, "--"], directory, log)
    with target.open("xb") as stream:
        stream.write(patch)


def compare(directory, expected, step):
    actual = {file.relative_to(directory).as_posix(): file.read_bytes()
              for file in directory.rglob("*") if file.is_file()}
    step["comparedFiles"] = len(expected)
    step["missing"] = sorted(expected.keys() - actual.keys())
    step["extra"] = sorted(actual.keys() - expected.keys())
    step["differentBytes"] = sorted(name for name in expected.keys() & actual.keys() if expected[name] != actual[name])
    step["status"] = "FAIL" if step["missing"] or step["extra"] or step["differentBytes"] else "PASS"
    if step["status"] != "PASS":
        raise ValueError(f"Source files differ after patch application: {step}")


def apply(directory, patch, before, target, result):
    step = {"patch": patch.name, "sha256": digest(patch.read_bytes()),
            "added": sorted(target.keys() - before.keys()), "deleted": sorted(before.keys() - target.keys()),
            "modified": sorted(name for name in before.keys() & target.keys() if before[name] != target[name]),
            "commands": []}
    result["checks"].append(step)
    git(["apply", "--check", patch], directory, step["commands"])
    git(["apply", patch], directory, step["commands"])
    compare(directory, target, step)


def run(args, result):
    work = args.work.resolve()
    work.mkdir(parents=True)
    archives = [path.resolve(strict=True) for path in (args.core01, args.core02, args.core03)]
    core01, core02, core03 = snapshots = [read_source(path) for path in archives]
    result["sourceArchives"] = [{"archive": path.name, "sha256": digest(path.read_bytes()), "files": manifest(files)}
                                for path, files in zip(archives, snapshots)]
    exemplar = git(["--version"], work, result["environment"])
    result["gitVersion"] = exemplar.decode().strip()
    patch01, patch02 = (path.resolve() for path in (args.patch01, args.patch02))
    if args.generate:
        result["generation"] = []
        make_patch(core01, core02, patch01, work / "diff-01-02", result["generation"])
        make_patch(core02, core03, patch02, work / "diff-02-03", result["generation"])

    chained = work / "chained"
    unpack(core01, chained)
    compare(chained, core01, result["extractions"].setdefault("originalCore01", {}))
    apply(chained, patch01, core01, core02, result)
    apply(chained, patch02, core02, core03, result)
    direct = work / "direct"
    unpack(core02, direct)
    compare(direct, core02, result["extractions"].setdefault("originalCore02", {}))
    apply(direct, patch02, core02, core03, result)
    result["status"] = "PASS"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("core01", "core02", "core03", "patch01", "patch02", "work", "report"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--generate", action="store_true", help="Create both patches before checking and applying")
    args = parser.parse_args()
    if args.report.exists():
        raise FileExistsError(args.report)
    result = {"status": "FAIL", "environment": [], "system": os.name, "config": GIT[1:],
              "systemAndGlobalGitConfig": "disabled", "checks": [], "extractions": {}}
    try:
        run(args, result)
    except Exception as error:
        result["error"] = str(error)
        raise
    finally:
        with args.report.open("x", encoding="utf-8") as report:
            json.dump(result, report, indent=2, ensure_ascii=False)
            report.write("\n")
    print(json.dumps({"status": result["status"], "checks": len(result["checks"]), "report": str(args.report)}))


if __name__ == "__main__":
    main()
