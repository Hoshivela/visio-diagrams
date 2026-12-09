"""Offline coverage of ownership and failure cleanup for desktop sessions."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from visio_core import desktop


class DesktopTests(unittest.TestCase):
    def runtime(self):
        runtime = SimpleNamespace(COINIT_APARTMENTTHREADED=2,
                                  CoInitializeEx=Mock(), CoUninitialize=Mock(),
                                  VT_ARRAY=8192, VT_R8=5)
        raw = Mock()
        typed = Mock()
        client = SimpleNamespace(DispatchEx=Mock(return_value=raw),
                                 gencache=SimpleNamespace(EnsureDispatch=Mock(return_value=typed)),
                                 VARIANT=Mock(side_effect=lambda kind, values: (kind, values)))
        return runtime, client, raw, typed

    def test_owned_session_uses_independent_typed_instance_and_balances_apartment(self):
        runtime, client, raw, app = self.runtime()
        with patch.object(desktop, "_load_com", return_value=(runtime, client)):
            with desktop.visio_session() as actual:
                self.assertIs(actual, app)
                self.assertEqual(actual.AlertResponse, 7)
            client.DispatchEx.assert_called_once_with("Visio.InvisibleApp")
            client.gencache.EnsureDispatch.assert_called_once_with(raw)
            app.Quit.assert_called_once_with()
            runtime.CoInitializeEx.assert_called_once_with(2)
            runtime.CoUninitialize.assert_called_once_with()

    def test_borrowed_session_never_loads_com_or_quits(self):
        application = Mock()
        with patch.object(desktop, "_load_com", side_effect=AssertionError("unexpected import")):
            with desktop.visio_session(application) as app:
                self.assertIs(app, application)
        application.Quit.assert_not_called()

    def test_dispatch_setup_failure_closes_raw_instance(self):
        runtime, client, raw, app = self.runtime()
        client.gencache.EnsureDispatch.side_effect = RuntimeError("type information unavailable")
        with patch.object(desktop, "_load_com", return_value=(runtime, client)):
            with self.assertRaisesRegex(RuntimeError, "type information"):
                with desktop.visio_session():
                    self.fail("Must not enter")
        raw.Quit.assert_called_once_with()
        runtime.CoUninitialize.assert_called_once_with()

    def test_cleanup_failure_preserves_original_operation_error(self):
        runtime, client, raw, app = self.runtime()
        app.Quit.side_effect = RuntimeError("quit failed")
        with patch.object(desktop, "_load_com", return_value=(runtime, client)):
            with self.assertRaisesRegex(ValueError, "original failure"):
                with desktop.visio_session():
                    raise ValueError("original failure")
        runtime.CoUninitialize.assert_called_once_with()

    def test_probe_reports_unavailability_without_installing_anything(self):
        with patch.object(desktop, "_load_com", side_effect=desktop.DesktopUnavailable("PYWIN32_REQUIRED", "missing")):
            self.assertEqual(desktop.probe(), {"status": "BLOCKED", "code": "PYWIN32_REQUIRED", "error": "missing"})

    def test_probe_distinguishes_failed_native_save_from_failed_pdf_export(self):
        runtime, client, raw, app = self.runtime()
        with TemporaryDirectory() as tmp, patch.object(desktop, "_load_com", return_value=(runtime, client)):
            app.Documents.Add.return_value.SaveAs.side_effect = OSError("save unavailable")
            result = desktop.probe(Path(tmp), "pdf")
            self.assertEqual(result["code"], "VISIO_SAVE_REOPEN_FAILED")
            self.assertEqual(result["error"], "save unavailable")
            app.Documents.Add.return_value.SaveAs.side_effect = None
            reopened = app.Documents.Open.return_value
            reopened.Pages.Item.return_value.Shapes.Count = 1
            reopened.ExportAsFixedFormat.side_effect = OSError("export unavailable")
            result = desktop.probe(Path(tmp), "pdf")
            self.assertEqual(result["code"], "VISIO_EXPORT_FAILED")
            self.assertEqual(result["format"], "pdf")
            reopened.Close.assert_called_once()
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_double_array_has_explicit_double_element_type(self):
        runtime, client, raw, app = self.runtime()
        with patch.object(desktop, "_load_com", return_value=(runtime, client)):
            self.assertEqual(desktop.double_array([1, 2.5]), (8197, (1., 2.5)))

    def test_plain_import_does_not_load_windows_dependencies(self):
        script = Path(__file__).resolve().parent
        command = [sys.executable, "-E", "-B", "-X", "utf8", "-c",
                   "import sys; import visio_core.desktop; "
                   "assert 'pythoncom' not in sys.modules; assert 'win32com.client' not in sys.modules"]
        result = subprocess.run(command, cwd=script, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
