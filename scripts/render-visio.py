"""Compatibility options for the Python Visio generation entry point."""
import argparse
from pathlib import Path
import sys

sys.dont_write_bytecode = True
if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec-path", "-SpecPath", required=True)
    parser.add_argument("--output-path", "-OutputPath", required=True)
    parser.add_argument("--color-fill", "-ColorFill", choices=("spec", "on", "off"), default="spec")
    parser.add_argument("--backend", "-Backend", choices=("python", "com"), default="python")
    parser.add_argument("--stencil", "-StencilPath")
    parser.add_argument("--font-family", "-FontFamily")
    parser.add_argument("--time-budget-seconds", "-TimeBudgetSeconds", type=float)
    parser.add_argument("--progress-jsonl", "-ProgressJsonl")
    args = parser.parse_args(argv)
    native_args = [args.spec_path, args.output_path, "--color-fill", args.color_fill, "--backend", args.backend]
    if args.stencil:
        native_args.extend(["--stencil", args.stencil])
    if args.font_family is not None:
        native_args.extend(["--font-family", args.font_family])
    if args.time_budget_seconds is not None:
        native_args.append(f"--time-budget-seconds={args.time_budget_seconds!r}")
    if args.progress_jsonl is not None:
        native_args.extend(["--progress-jsonl", args.progress_jsonl])
    from visio_core.cli import main as generate_main

    return generate_main(native_args)


if __name__ == "__main__":
    raise SystemExit(main())
