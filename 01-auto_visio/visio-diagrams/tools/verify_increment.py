"""Build and apply the incremental patch between two released source archives."""
import argparse
import json
from pathlib import Path
import tempfile

from verify_patches import apply, compare, digest, git, make_patch, read_source, unpack


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "patch", "report"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--generate", action="store_true")
    args = parser.parse_args()
    patch = args.patch.resolve()
    archives = [args.before.resolve(), args.after.resolve()]
    before, after = map(read_source, archives)
    result = {"status": "FAIL", "checks": [], "generation": [], "environment": [],
              "sources": [{"file": path.name, "sha256": digest(path.read_bytes())} for path in archives]}
    with args.report.open("x", encoding="utf-8") as report, tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        try:
            git(["--version"], work, result["environment"])
            if args.generate:
                make_patch(before, after, patch, work / "diff", result["generation"])
            direct = work / "direct"
            unpack(before, direct)
            compare(direct, before, result.setdefault("extraction", {}))
            apply(direct, patch, before, after, result)
            result["status"] = "PASS"
        finally:
            json.dump(result, report, ensure_ascii=False, indent=2)
    print(result["status"])


if __name__ == "__main__":
    main()
