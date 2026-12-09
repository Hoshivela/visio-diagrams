"""Check the installed skill and the Windows components used by the requested workflow."""
import argparse
import importlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree
from zipfile import ZipFile


SCRIPTS = Path(__file__).resolve().parent
if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(SCRIPTS))
RESTORE_SKILL = "Extract the complete visio-diagrams directory again from the skill ZIP."
INSTALL_VISIO = (
    "Install or repair a licensed Windows desktop edition of Visio with its stencils, "
    "start Visio once in this Windows user session and finish activation. "
    "Open the Microsoft 365 apps portal with: Start-Process 'https://m365.cloud.microsoft/apps'"
)
DESKTOP_REPAIRS = {
    "PYWIN32_REQUIRED": "Install pywin32 in the selected Python and repeat the desktop check.",
    "VISIO_SAVE_REOPEN_FAILED": "Check native VSDX save and reopen in the requested directory. Continue with the core workflow if native validation is optional.",
    "VISIO_EXPORT_FAILED": "Check the requested export format in Visio. Use the core SVG preview when the delivery contract allows it.",
    "DESKTOP_PROBE_DIRECTORY_FAILED": "Check write and cleanup permissions in the requested output directory.",
    "DESKTOP_PROBE_INVALID": RESTORE_SKILL,
    "DESKTOP_PROBE_TIMEOUT": "Check for a blocked or unresponsive Visio session. Use the core SVG preview when the delivery contract allows it.",
}


class DesktopProbeError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def check_core_files():
    for module in ("visio_core.cli", "visio_core.review", "visio_core.intent_layout"):
        importlib.import_module(module)
    resources = SCRIPTS / "visio_core" / "resources"
    for name in ("document.xml", "pages.xml", "windows.xml"):
        ElementTree.parse(resources / name)
    return "Visio Core, XML resources and Python standard library available"


def check_font(family):
    from visio_core.resources import DEFAULT_FONT
    from visio_core.text_layout import WindowsFont

    with WindowsFont(DEFAULT_FONT if family is None else family) as font:
        font.measure("Ag", 11, False)
        return font.family


def check_basic_stencil(explicit):
    from visio_core.resources import resolve_stencil
    from visio_core.vsdx_writer import load_masters

    path = resolve_stencil(explicit)
    missing = {"Process", "Decision", "Start/End", "On-page reference", "Dynamic connector"} - load_masters(path).keys()
    if missing:
        raise ValueError("Missing basic flowchart masters: " + ", ".join(sorted(missing)))
    return str(path)


def check_swimlane_stencil(explicit):
    from swimlane_shapes import V, _stencil

    path = _stencil(explicit)
    with ZipFile(path) as stencil:
        index = ElementTree.fromstring(stencil.read("visio/masters/masters.xml"))
    available = {master.get("NameU") for master in index.findall(V + "Master")}
    missing = {"Swimlane List", "Swimlane", "Swimlane (vertical)"} - available
    if missing:
        raise ValueError("Missing cross-functional masters: " + ", ".join(sorted(missing)))
    return str(path.resolve())


def check_output_directory(directory):
    from visio_core.service import publish

    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="visio-probe-", dir=directory) as stage:
        marker = Path(stage) / "write-test"
        marker.write_bytes(b"visio")
        published = directory / (Path(stage).name + ".probe")
        publish([(marker, published)])
        try:
            if published.read_bytes() != b"visio":
                raise OSError("The published probe could not be read back.")
        finally:
            published.unlink()
    return str(directory)


def check_desktop(output_dir=None, export=None):
    # A separate Python process owns the COM instance and restores its thread.
    # Site initialization stays enabled here so native extras are discoverable.
    probe = SCRIPTS / "visio_core" / "desktop.py"
    command = [sys.executable, "-E", "-B", "-X", "utf8", str(probe), "--probe"]
    if export:
        command.extend(["--output-dir", str(output_dir.resolve()), "--probe-export", export])
    try:
        proc = subprocess.run(command, capture_output=True, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise DesktopProbeError("DESKTOP_PROBE_TIMEOUT", "The requested native probe timed out.") from None
    detail = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
    try:
        receipt = json.loads(proc.stdout.decode("utf-8-sig"))
    except (UnicodeError, ValueError):
        raise DesktopProbeError("DESKTOP_PROBE_INVALID", "No native probe receipt. " + detail) from None
    if not isinstance(receipt, dict):
        raise DesktopProbeError("DESKTOP_PROBE_INVALID", "The native probe receipt must be an object.")
    if proc.returncode or receipt.get("status") != "READY":
        raise DesktopProbeError(receipt.get("code", "DESKTOP_PROBE_INVALID"), receipt.get("error", detail))
    if not receipt.get("version") or (export and (
            receipt.get("savedAndReopened") is not True or receipt.get("format") != export
            or not receipt.get("directory") or Path(receipt["directory"]) != output_dir.resolve())):
        raise DesktopProbeError("DESKTOP_PROBE_INVALID", "Native probe did not confirm the requested capability.")
    return receipt if export else receipt["version"]


def check_pillow():
    proc = subprocess.run(
        [sys.executable, "-E", "-B", "-X", "utf8", "-c", "from PIL import Image; print(Image.__version__)"],
        capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise RuntimeError((proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip())
    return proc.stdout.decode("utf-8").strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", nargs="?", default="core", choices=("core", "desktop", "swimlane"))
    parser.add_argument("--font-family")
    parser.add_argument("--stencil", type=Path)
    parser.add_argument("--swimlane-stencil", type=Path)
    parser.add_argument("--output-dir", type=Path, help="Probe creating, writing and publishing inside the actual job directory")
    parser.add_argument("--probe-export", choices=("vsdx", "png", "pdf"),
                        help="Test native save and reopen, plus the selected export, inside --output-dir")
    args = parser.parse_args()
    if args.probe_export and (args.output_dir is None or args.profile == "core"):
        parser.error("--probe-export requires --output-dir and the desktop or swimlane profile")
    checks = []
    started = time.monotonic()

    def record(component, probe, repair):
        try:
            detail = probe()
        except Exception as exc:
            entry = {"component": component, "status": "UNAVAILABLE", "detail": str(exc), "repair": repair}
            if isinstance(exc, DesktopProbeError):
                entry.update(code=exc.code, repair=DESKTOP_REPAIRS.get(exc.code, repair))
            checks.append(entry)
            return False
        else:
            checks.append({"component": component, "status": "READY", "detail": detail})
            return True

    compatible = (3, 11) <= sys.version_info[:2] < (4, 0)
    checks.append({"component": "Python", "status": "READY" if compatible else "UNAVAILABLE",
                   "version": platform.python_version(), "executable": sys.executable})
    if not compatible:
        checks[-1]["repair"] = "Install Python 3.11+ with: winget install --exact --id Python.Python.3.14"
    if os.name != "nt":
        checks.append({"component": "Windows", "status": "UNAVAILABLE", "repair": "Run this skill on Windows."})
    else:
        output_ready = True
        if args.output_dir is not None:
            output_ready = record("Output directory", lambda: check_output_directory(args.output_dir),
                                  "Select a writable job directory and repeat this check there.")
        record("Visio Core and standard library", check_core_files, RESTORE_SKILL +
               " If a Python standard library module is missing, repair the standard Python installation.")
        record("Windows GDI font", lambda: check_font(args.font_family),
               "Open Windows Fonts with: Start-Process 'ms-settings:fonts'. "
               "Install the requested font or pass --font-family followed by an installed family name to check and generate.")
        record("BASFLO_M.VSSX", lambda: check_basic_stencil(args.stencil),
               "Pass --stencil followed by the full path to your BASFLO_M.VSSX for both check and generate. " + INSTALL_VISIO)
        if args.profile == "swimlane":
            record("XFUNC_M.VSSX", lambda: check_swimlane_stencil(args.swimlane_stencil),
                   "Pass --swimlane-stencil followed by the full path to your XFUNC_M.VSSX for both check and swimlane. "
                   + INSTALL_VISIO)
        if args.probe_export and not output_ready:
            checks.append({"component": "Visio.InvisibleApp", "status": "SKIPPED",
                           "detail": "The export probe requires a writable output directory."})
        elif args.profile in ("desktop", "swimlane"):
            record("Visio.InvisibleApp", lambda: check_desktop(args.output_dir, args.probe_export),
                   INSTALL_VISIO)
        if args.profile == "swimlane":
            record("Pillow", check_pillow,
                   "Install Pillow into the selected Python with: python -m pip install Pillow.")
    ready = all(c["status"] == "READY" for c in checks)
    report = {"status": "READY" if ready else "UNAVAILABLE", "profile": args.profile, "checks": checks,
              "elapsed_ms": round((time.monotonic() - started) * 1000),
              "env_fault_count": sum(c["status"] == "UNAVAILABLE" for c in checks)}
    if not ready:
        report["verify"] = f"Run python -B scripts/run.py check {args.profile} again with the selected font and stencil options."
    print(json.dumps(report, indent=2))
    return 0 if ready else 2


if __name__ == "__main__":
    sys.exit(main())
