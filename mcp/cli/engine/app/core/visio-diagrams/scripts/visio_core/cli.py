"""Command line for the Visio Core generation service."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from .agent_receipt import compact, fit_wire_limit, inspect_objects, short_json
from .service import GenerationConfig, VERSION, generate
from .session_guard import acquire_call_budget, record_call_result, request_identity, request_pagination_policy


FAST_INPUT_STAGES = {"input", "output", "strategy"}
FAST_STRUCTURAL_CODES = {"INTENT_RANK_CYCLE", "INTENT_RANK_CONFLICT", "INTENT_CONTAINMENT_DEPTH",
                         "INTENT_GROUP_CONTAINMENT", "LAYOUT_CYCLE"}


def _node_signature(input_path):
    try:
        raw = json.loads(Path(input_path).read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict) or not isinstance(raw.get("nodes"), list):
            return None
        ids = sorted(str(n.get("id", "")) for n in raw["nodes"] if isinstance(n, dict))
        return hashlib.sha256(json.dumps(ids, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    except Exception:
        return None


def _is_fast_input_error(report, wall_seconds):
    if report.get("status") != "FAILED" or wall_seconds >= 2.5:
        return False
    diags = report.get("diagnostics") or []
    if not diags:
        return False
    return all(d.get("stage", "input") in FAST_INPUT_STAGES or d.get("code") in FAST_STRUCTURAL_CODES for d in diags)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Keep JSON messages readable when redirected by Windows PowerShell.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    if argv[:1] == ["--f6"]:
        from .f6 import main as candidate_main
        return candidate_main(argv[1:])
    if argv[:1] == ["--inspect"]:
        return inspect_main(argv[1:])
    if argv[:1] == ["--gate"]:
        from .delivery_review import gate_main
        return gate_main(argv[1:])
    if argv[:1] == ["--doctor"] or (argv[:1] == ["doctor"] and
            (len(argv) == 1 or argv[1] in {"--skill-file", "--installed-skill", "--workflow", "--input", "--schema"})):
        from .version_doctor import doctor_main
        return doctor_main(argv[1:])
    if argv[:1] == ["--guard"]:
        from .version_doctor import guard_main
        return guard_main(argv[1:])
    parser = argparse.ArgumentParser(prog="visio-core", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("input", help="UTF-8 visio.diagram/1.0 or legacy Geometry JSON")
    parser.add_argument("output", help="New .vsdx output path")
    parser.add_argument("--stencil", help="Path to the basic flowchart BASFLO_M.VSSX stencil")
    parser.add_argument("--font-family", help="Installed Windows font family (default Microsoft YaHei)")
    parser.add_argument("--color-fill", choices=("spec", "on", "off"), default="spec")
    parser.add_argument("--backend", choices=("python", "com"), default="python",
                        help="Use com only for legacy visual boundaries and Visio-controlled routing")
    parser.add_argument("--target-width-mm", type=float, help="Available figure width in millimetres")
    parser.add_argument("--target-height-mm", type=float, help="Available figure height in millimetres")
    parser.add_argument("--min-font-pt", type=float, help="Required font size at the target display scale")
    parser.add_argument("--paper-orientation", choices=("portrait", "landscape"), help="Lock the A4 paper orientation")
    parser.add_argument("--page-margin-in", type=float, help="Uniform A4 safety margin in inches (default 0.55)")
    parser.add_argument("--single-sheet", action="store_true",
                        help="Keep one drawing canvas and never split into -p1..-pN files")
    parser.add_argument("--verify-delivery", action="store_true",
                        help="Supplement final-file quality gates with a live Microsoft Visio check")
    parser.add_argument("--time-budget-seconds", type=float,
                        help="Finite positive time budget for Python generation (uses the version default if omitted)")
    parser.add_argument("--progress-jsonl", metavar="PATH",
                        help="Write UTF-8 generation progress to a new JSONL file")
    parser.add_argument("--receipt", choices=("compact", "full"), default="full",
                        help="JSON on stdout: full for direct calls, compact by default through Skill run.py")
    parser.add_argument("--session-guard", dest="session_guard", action="store_true", default=None,
                        help="Enforce directory-scoped 4-call / 240s session guard (enabled automatically in compact mode)")
    parser.add_argument("--no-session-guard", dest="session_guard", action="store_false",
                        help="Disable directory-scoped session guard for batch test harnesses")
    args = parser.parse_args(argv)

    use_guard = (args.receipt == "compact" and os.environ.get("VISIO_DISABLE_SESSION_GUARD") != "1"
                 if args.session_guard is None else bool(args.session_guard))
    budget = args.time_budget_seconds
    request_policy = request_pagination_policy(args.input, single_sheet=args.single_sheet)
    request_id = request_identity(args.input, options={key: getattr(args, key) for key in (
        "stencil", "font_family", "color_fill", "backend", "target_width_mm", "target_height_mm",
        "min_font_pt", "paper_orientation", "page_margin_in", "single_sheet", "verify_delivery",
        "time_budget_seconds")} | {"entry": "core"})
    if use_guard and args.backend == "python":
        allowed, effective_budget, locked_summary, exit_code = acquire_call_budget(args.output, args.time_budget_seconds,
                                                                                   request_policy=request_policy,
                                                                                   request_id=request_id)
        if not allowed:
            locked_summary = fit_wire_limit(locked_summary)
            if args.receipt == "compact":
                print(short_json(locked_summary))
            else:
                print(json.dumps(locked_summary, ensure_ascii=False, indent=2))
            return exit_code
        budget = effective_budget

    started = time.monotonic()
    report = generate(args.input, args.output, config=GenerationConfig(
        stencil=args.stencil, font_family=args.font_family, color_fill=args.color_fill, backend=args.backend,
        target_width_mm=args.target_width_mm, target_height_mm=args.target_height_mm, min_font_pt=args.min_font_pt,
        paper_orientation=args.paper_orientation, page_margin_in=args.page_margin_in,
        single_sheet=args.single_sheet, time_budget_seconds=budget, progress_jsonl=args.progress_jsonl,
        verify_delivery=args.verify_delivery))
    elapsed = time.monotonic() - started

    if args.receipt == "compact":
        summary = compact(report, args.output, elapsed)
        if use_guard and args.backend == "python":
            summary = record_call_result(
                args.output, summary, elapsed,
                is_fast_input_error=_is_fast_input_error(report, elapsed),
                node_signature=_node_signature(args.input),
                request_policy=request_policy,
                request_id=request_id,
            )
            summary = fit_wire_limit(summary)
        print(short_json(summary))
    else:
        if use_guard and args.backend == "python":
            summary = compact(report, args.output, elapsed)
            record_call_result(
                args.output, summary, elapsed,
                is_fast_input_error=_is_fast_input_error(report, elapsed),
                node_signature=_node_signature(args.input),
                request_policy=request_policy,
                request_id=request_id,
            )
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["status"] == "FAILED" else 0


def inspect_main(argv):
    parser = argparse.ArgumentParser(prog="inspect", description="Read selected objects and findings from a run.")
    parser.add_argument("--report", required=True, help="Generation or failure receipt JSON")
    parser.add_argument("--ids", default="", help="Comma-separated object IDs or diagnostic codes (five in total)")
    parser.add_argument("--id", action="append", default=[], help="One exact ID, including literal commas; repeatable")
    args = parser.parse_args(argv)
    split_ids = [i.strip() for i in args.ids.split(",") if i.strip()]
    ids = list(dict.fromkeys([*split_ids, *args.id]))
    if not 1 <= len(ids) <= 5:
        parser.error("supply 1 to 5 IDs")
    try:
        result = inspect_objects(args.report, ids)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(short_json({"status": "INSPECTION_FAILED", "error": str(exc)[:240]}))
        return 1
    print(short_json(result))
    return 0
