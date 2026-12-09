"""Lazy, owned desktop Visio sessions for the optional Windows COM features.

Importing this module does not import pywin32 or start Visio.  New sessions use
an independent InvisibleApp and generated type information, so methods with
COM output parameters return Python values (for example XYToPage -> (x, y)).
An explicitly supplied application belongs to its caller and is never quit.
"""
from contextlib import contextmanager
import argparse
import gc
import json
from pathlib import Path
import sys
import tempfile


class DesktopUnavailable(RuntimeError):
    """The optional native runtime is unavailable, without changing the host."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _load_com():
    if sys.platform != "win32":
        raise DesktopUnavailable("WINDOWS_REQUIRED", "Desktop Visio requires Windows.")
    try:
        import pythoncom
        import win32com.client
        import win32com.client.gencache
    except ImportError as error:
        raise DesktopUnavailable(
            "PYWIN32_REQUIRED",
            "Desktop Visio requires pywin32 in the selected Python environment.",
        ) from error
    return pythoncom, win32com.client


@contextmanager
def visio_session(application=None, *, ownership=None):
    """Yield a typed Visio application; close only an instance created here.

    A borrowed application must already be usable in the caller's COM
    apartment. This branch also permits offline doubles without pywin32.
    Callers close their own documents before leaving the session.
    """
    if application is not None:
        yield application
        return

    pythoncom, client = _load_com()
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    raw = app = None
    try:
        # DispatchEx creates a separate process instead of adopting a user's
        # already-open Visio session. Keep the raw reference for setup failures.
        raw = client.DispatchEx("Visio.InvisibleApp")
        if ownership is not None:
            ownership(raw, "created", None)
        app = client.gencache.EnsureDispatch(raw)
        app.AlertResponse = 7
        yield app
    finally:
        failing = sys.exc_info()[0] is not None
        try:
            owned = app if app is not None else raw
            if owned is not None:
                try:
                    owned.Quit()
                    if ownership is not None:
                        ownership(None, "quit", None)
                except Exception as error:
                    if ownership is not None:
                        ownership(None, "cleanup-failed", str(error))
                    if not failing:
                        raise
        finally:
            owned = app = raw = None
            gc.collect()
            pythoncom.CoUninitialize()


def double_array(values):
    """Return an explicit SAFEARRAY(double) for Visio's polyline methods."""
    pythoncom, client = _load_com()
    return client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8,
                          tuple(float(value) for value in values))


def probe(output_dir=None, export=None):
    """Probe in a disposable session; never install packages or register COM."""
    failure_code = "VISIO_COM_UNAVAILABLE"
    try:
        with visio_session() as app:
            try:
                version = str(app.Version)
                if export:
                    failure_code = "DESKTOP_PROBE_DIRECTORY_FAILED"
                    with tempfile.TemporaryDirectory(prefix="visio-native-probe-", dir=output_dir) as temp:
                        drawing = Path(temp).resolve() / "probe.vsdx"
                        failure_code = "VISIO_SAVE_REOPEN_FAILED"
                        doc = app.Documents.Add("")
                        try:
                            doc.Pages.Item(1).DrawRectangle(1, 1, 2, 2)
                            doc.SaveAs(str(drawing))
                        finally:
                            doc.Saved = True
                            doc.Close()
                            doc = None
                        doc = app.Documents.Open(str(drawing))
                        try:
                            if doc.Pages.Item(1).Shapes.Count != 1:
                                raise ValueError("Native save/reopen did not preserve the test shape")
                            if export in ("png", "pdf"):
                                failure_code = "VISIO_EXPORT_FAILED"
                                target = drawing.with_suffix("." + export)
                                if export == "png":
                                    doc.Pages.Item(1).Export(str(target))
                                    signature = b"\x89PNG\r\n\x1a\n"
                                else:
                                    doc.ExportAsFixedFormat(1, str(target), 1, 0)
                                    signature = b"%PDF-"
                                with target.open("rb") as stream:
                                    if stream.read(len(signature)) != signature:
                                        raise ValueError(f"Invalid {export} export")
                        finally:
                            doc.Saved = True
                            doc.Close()
                            doc = None
                        failure_code = "DESKTOP_PROBE_DIRECTORY_FAILED"
                    failure_code = "VISIO_COM_UNAVAILABLE"
            finally:
                # Drop the caller's reference before the owned session balances
                # its COM apartment. The session retains its own Quit handle.
                app = None
        result = {"status": "READY", "version": version, "dispatch": "typed"}
        if export:
            result.update(savedAndReopened=True, format=export, directory=str(Path(output_dir).resolve()))
        return result
    except Exception as error:
        result = {"status": "BLOCKED", "code": getattr(error, "code", failure_code), "error": str(error)}
        if export:
            result["format"] = export
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", required=True)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--probe-export", choices=("vsdx", "png", "pdf"))
    args = parser.parse_args(argv)
    if args.probe_export and args.output_dir is None:
        parser.error("--probe-export requires --output-dir")
    result = probe(args.output_dir, args.probe_export)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "READY" else 1


if __name__ == "__main__":
    raise SystemExit(main())
