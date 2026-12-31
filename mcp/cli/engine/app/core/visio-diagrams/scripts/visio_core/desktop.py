"""Lazy, owned desktop Visio sessions for the optional Windows COM features.

Importing this module does not import pywin32 or start Visio.  New sessions use
an independent InvisibleApp and generated type information, so methods with
COM output parameters return Python values (for example XYToPage -> (x, y)).
An explicitly supplied application belongs to its caller and is never quit.
"""
from contextlib import contextmanager
import argparse
import gc
import os
from time import monotonic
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


def _atomic_json(path, data):
    """Leave either the previous complete checkpoint or the new one on disk."""
    temp = path.with_suffix(path.suffix + f".{os.getpid()}.writing")
    with temp.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)


class _Progress:
    def __init__(self, directory, identity, deadline):
        self.path = directory / "progress.json"
        self.identity = identity
        self.started = monotonic()
        self.deadline = deadline
        self.events = []

    def record(self, phase, **fields):
        now = monotonic()
        self.events.append(dict(seq=len(self.events), phase=phase, elapsed=now-self.started,
                                remaining=max(0., self.deadline-now), **fields))
        _atomic_json(self.path, dict(self.identity, deadline=self.deadline, events=self.events))


def _quit_owned(owned, ownership):
    """A positive empty, invisible session check is required on the worker path."""
    if ownership is None:
        owned.Quit()
        return
    ownership(None, "documents-start", None)
    try:
        count = owned.Documents.Count
        if type(count) is not int or count < 0:
            raise ValueError("Invalid Visio document count")
    except Exception as exc:
        ownership(None, "documents-unknown", str(exc))
        raise
    ownership(None, "documents-return", count)
    ownership(None, "visible-start", None)
    try:
        visible = owned.Visible
        if type(visible) not in (bool, int) or visible not in (0, 1, -1):
            raise ValueError("Unknown Visio visibility")
        visible = bool(visible)
    except Exception as exc:
        ownership(None, "visible-unknown", str(exc))
        raise
    ownership(None, "visible-return", visible)
    if count or visible:
        raise RuntimeError("Visio session is not empty and invisible; Quit withheld")
    ownership(None, "quit-start", None)
    owned.Quit()
    ownership(None, "quit", None)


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
        if ownership is not None:
            ownership(None, "dispatch-start", None)
        raw = client.DispatchEx("Visio.InvisibleApp")
        if ownership is not None:
            ownership(raw, "created", None)
        if ownership is not None:
            ownership(None, "typed-start", None)
        app = client.gencache.EnsureDispatch(raw)
        if ownership is not None:
            ownership(None, "typed-return", None)
        app.AlertResponse = 7
        yield app
    finally:
        failing = sys.exc_info()[0] is not None
        try:
            owned = app if app is not None else raw
            if owned is not None:
                try:
                    _quit_owned(owned, ownership)
                except Exception as error:
                    if ownership is not None:
                        ownership(None, "cleanup-failed", str(error))
                    if not failing:
                        raise
        finally:
            try:
                if ownership is not None:
                    ownership(None, "release-start", None)
            finally:
                owned = app = raw = None
                try:
                    gc.collect()
                    if ownership is not None:
                        ownership(None, "release-return", None)
                        ownership(None, "uninitialize-start", None)
                finally:
                    pythoncom.CoUninitialize()
                if ownership is not None:
                    ownership(None, "uninitialize-return", None)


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
