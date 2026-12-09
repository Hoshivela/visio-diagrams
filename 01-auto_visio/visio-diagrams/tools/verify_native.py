"""Collect before/after native release evidence with the selected Python runtime."""
import argparse
import importlib
import json
from pathlib import Path
import shutil
import sys


def verify_native(runtime_root, before, after, work):
    runtime = Path(runtime_root).resolve(strict=True)
    scripts = runtime / "scripts"
    validator_path = scripts / "validate-vsdx.py"
    if not validator_path.is_file():
        raise FileNotFoundError(f"Missing installed Python validator: {validator_path}")
    sys.path.insert(0, str(scripts))
    validation = importlib.import_module("visio_core.native_validation")
    if Path(validation.__file__).resolve().parent != (scripts / "visio_core").resolve():
        raise ValueError("A different Visio runtime is already imported; run this driver in a fresh Python process.")
    from visio_core.desktop import visio_session
    from visio_core.service import json_bytes, sha

    before, after = Path(before).resolve(strict=True), Path(after).resolve(strict=True)
    work = Path(work).absolute()
    work.mkdir(parents=True, exist_ok=False)
    moves = {"flowchart": "submit", "interfaces-extended": "reply"}
    common = ("architecture", "incident-response", "mixed-size", "interfaces", "interfaces-extended", "flowchart")
    groups = ((before, "before", common),
              (after, "after", (*common, "bilingual-default", "bilingual-explicit", "fixed-constraints",
                                "incident-response-shuffled", "mixed-size-shuffled")))
    results = []
    with visio_session() as app:
        try:
            for original_dir, snapshot, names in groups:
                dest = work / snapshot
                dest.mkdir()
                for name in names:
                    original, source = original_dir / (name + ".vsdx"), dest / (name + ".vsdx")
                    shutil.copy2(original, source)
                    shutil.copy2(original_dir / (name + ".planned.json"), dest / (name + ".planned.json"))
                    generation = original_dir / (name + ".validation.json")
                    if generation.is_file():
                        shutil.copy2(generation, dest / generation.name)
                    report = dest / (name + ".visio-validation.json")
                    options = {"roundtrip_path": dest / (name + ".saved.vsdx"),
                               "preview_path": dest / (name + ".visio.png"), "report": report,
                               "export_dpi": 144, "application": app}
                    if snapshot == "after" and name in moves:
                        options["move_node"] = moves[name]
                    else:
                        options["skip_move"] = True
                    code, error_text, receipt = 0, None, {}
                    try:
                        receipt = validation.validate_vsdx(source, **options)
                        if receipt.get("status") != "PASS":
                            code, error_text = 1, receipt.get("error")
                    except Exception as error:
                        code, error_text = 1, str(error)
                        if report.is_file():
                            receipt = json.loads(report.read_text(encoding="utf-8-sig"))
                    source_hash = sha(original)
                    passed = code == 0 and receipt.get("status") == "PASS" and source_hash == str(receipt.get("sourceSha256", "")).lower()
                    results.append({"diagram": name, "snapshot": snapshot, "stage": receipt.get("stage"),
                                    "status": "PASS" if passed else "FAIL", "exit": code,
                                    "fontVerification": receipt.get("fontVerification"), "error": error_text,
                                    "sourceSha256": source_hash})
                    print(f"{snapshot} {name} {results[-1]['status']} {error_text or ''}")
        finally:
            app = None
    (work / "native-batch.json").write_bytes(json_bytes(results))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", "-RuntimeRoot", required=True)
    for name in ("before", "after", "work"):
        parser.add_argument("--" + name, "-" + name.title(), required=True)
    args = parser.parse_args(argv)
    try:
        results = verify_native(**vars(args))
    except Exception as error:
        parser.exit(1, f"Native release verification failed: {error}\n")
    return int(any(row["status"] != "PASS" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
