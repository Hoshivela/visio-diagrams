"""Offline contracts for native acceptance, not desktop Visio PASS evidence.

Test doubles exercise failure detection and cleanup only. A Windows/Visio run
is still required to establish the generated COM signatures and native output.
"""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from visio_core import native_validation as native


class _Shape:
    def __init__(self, name="node_test", **cells):
        self.NameU = name
        self.cells = {key: SimpleNamespace(ResultIU=value, FormulaU="") for key, value in cells.items()}

    def CellsU(self, name):
        return self.cells.setdefault(name, SimpleNamespace(ResultIU=0., FormulaU=""))


class NativeValidationContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.source = self.folder / "diagram.vsdx"
        self.source.write_bytes(b"offline source identity only; not a valid Visio drawing")
        self.plan = self.source.with_suffix(".planned.json")
        self.plan.write_text(json.dumps({"page": {"width": 4., "height": 3.}, "nodes": [], "edges": []}))

    def test_existing_output_is_rejected_before_session_or_source_changes(self):
        report = self.folder / "native.json"
        report.write_text("existing evidence")
        with patch("visio_core.desktop.visio_session") as session:
            with self.assertRaises(FileExistsError):
                native.validate_vsdx(self.source, report=report)
            session.assert_not_called()
        self.assertEqual(report.read_text(), "existing evidence")

    def test_invalid_dpi_is_rejected_without_native_work(self):
        with patch("visio_core.desktop.visio_session") as session:
            for dpi in (0, 35, 1201, math.nan, math.inf):
                with self.subTest(dpi=dpi), self.assertRaises(ValueError):
                    native.validate_vsdx(self.source, export_dpi=dpi)
            session.assert_not_called()

    def test_parent_deadline_stops_before_creating_native_resources(self):
        with patch('visio_core.native_validation.monotonic', return_value=99.), \
                patch('visio_core.desktop.visio_session') as session:
            result = native.validate_vsdx(self.source, deadline=100.)
        session.assert_not_called()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual(result['errorCode'], 'TIME_LIMIT')
        self.assertEqual(result['stage'], 'native-start')

    @unittest.skipIf(sys.platform == "win32", "Non-Windows boundary only; never launch Visio in this test")
    def test_unavailable_windows_returns_failed_receipt_without_artifacts(self):
        receipt = native.validate_vsdx(self.source)
        self.assertEqual(receipt["status"], "FAIL")
        self.assertEqual(receipt["errorCode"], "WINDOWS_REQUIRED")
        self.assertNotEqual(receipt["fontVerification"], "PASS")
        self.assertNotIn("opened", receipt)
        self.assertEqual({p.name for p in self.folder.iterdir()}, {"diagram.vsdx", "diagram.planned.json"})

    def test_failed_open_borrows_session_and_binds_receipt_to_actual_source(self):
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.source.with_suffix(".validation.json").write_text(json.dumps({
            "identity": {"runId": "offline-test-run"}, "hashes": {"vsdx": digest.upper()}}))
        application = SimpleNamespace(Version="offline double", Documents=SimpleNamespace(
            OpenEx=Mock(side_effect=RuntimeError("intentional open failure"))), Quit=Mock())
        report = self.folder / "native.json"
        with patch.object(native, "_visio_build", return_value="offline-double"):
            receipt = native.validate_vsdx(self.source, report=report, application=application)
        self.assertEqual(receipt["status"], "FAIL")
        self.assertEqual(receipt["stage"], "open")
        self.assertEqual(receipt["sourceSha256"], digest)
        self.assertEqual(receipt["runId"], "offline-test-run")
        self.assertEqual(receipt["error"], "intentional open failure")
        self.assertNotIn("opened", receipt)
        application.Quit.assert_not_called()
        self.assertEqual(json.loads(report.read_text()), receipt)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), digest)

    def test_failed_drawing_check_closes_only_its_document(self):
        document = SimpleNamespace(Saved=False, Close=Mock())
        application = SimpleNamespace(Version="offline double", Documents=SimpleNamespace(
            OpenEx=Mock(return_value=document)), Quit=Mock())
        with patch.object(native, "_visio_build", return_value="offline-double"), \
                patch.object(native._Validator, "check_drawing", side_effect=ValueError("invalid route vertex")):
            receipt = native.validate_vsdx(self.source, application=application)
        self.assertEqual(receipt["status"], "FAIL")
        self.assertEqual(receipt["error"], "invalid route vertex")
        document.Close.assert_called_once_with()
        self.assertTrue(document.Saved)
        application.Quit.assert_not_called()

    def test_stale_generation_hash_does_not_attach_run_identity(self):
        self.source.with_suffix(".validation.json").write_text(json.dumps({
            "identity": {"runId": "stale"}, "hashes": {"vsdx": "0" * 64}}))
        application = SimpleNamespace(Version="offline double", Documents=SimpleNamespace(
            OpenEx=Mock(side_effect=RuntimeError("intentional open failure"))), Quit=Mock())
        with patch.object(native, "_visio_build", return_value="offline-double"):
            receipt = native.validate_vsdx(self.source, application=application)
        self.assertEqual(receipt["status"], "FAIL")
        self.assertNotIn("runId", receipt)

    def test_cli_preserves_old_aliases_and_switches(self):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(native, "validate_vsdx", return_value={
                "status": "FAIL", "error": "offline argument forwarding only"}) as run:
            code = native.main(["-Vsdx", "input.vsdx", "-Planned", "plan.json", "-Report", "report.json",
                                "-PreviewPath", "preview.png", "-RoundTripPath", "copy.vsdx",
                                "-MoveNode", "node-1", "-Swimlanes", "lanes.json", "-ExportDpi", "150",
                                "-SkipMove", "-RecordBaselineFonts"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output.getvalue())["status"], "FAIL")
        args = run.call_args.kwargs
        self.assertEqual(args["vsdx"], "input.vsdx")
        self.assertEqual(args["preview_path"], "preview.png")
        self.assertEqual(args["roundtrip_path"], "copy.vsdx")
        self.assertEqual(args["export_dpi"], 150.)
        self.assertTrue(args["skip_move"])
        self.assertTrue(args["record_baseline_fonts"])

    def test_cli_missing_required_input_or_bad_dpi_is_argparse_error(self):
        with patch.object(native, "validate_vsdx") as run, redirect_stderr(io.StringIO()):
            for args in ([], ["--vsdx", "x.vsdx", "--export-dpi", "nan"]):
                with self.subTest(args=args), self.assertRaises(SystemExit) as caught:
                    native.main(args)
                self.assertEqual(caught.exception.code, 2)
            run.assert_not_called()


class NativeGeometryAndFonts(unittest.TestCase):
    def test_visible_end_vertex_uses_page_coordinates(self):
        line = SimpleNamespace(
            GetResults=Mock(return_value=(2., 3.)),
            XYToPage=lambda x, y: (10. + y, 20. - x))
        self.assertEqual(native._page_vertex(line, 4), (13., 18.))
        line.GetResults.assert_called_once_with((10, 4, 0, 10, 4, 1), 0, (65,))

    def test_nonfinite_coordinate_cannot_pass_tolerance(self):
        for actual in (math.nan, math.inf, -math.inf):
            with self.subTest(actual=actual), self.assertRaises(ValueError):
                native._assert_near(actual, 1., "test coordinate")

    def test_font_id_is_resolved_again_for_each_document(self):
        fonts = SimpleNamespace(ItemFromID=Mock(side_effect=[SimpleNamespace(Name="Microsoft YaHei"),
                                                           SimpleNamespace(Name="Arial")]))
        cell = SimpleNamespace(ResultIU=3, FormulaU="3")
        first, second = native._read_font(fonts, cell), native._read_font(fonts, cell)
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["name"], second["name"])
        self.assertEqual(fonts.ItemFromID.call_count, 2)

    def test_same_document_font_table_is_reread_once_per_drawing_check(self):
        fonts = SimpleNamespace(ItemFromID=Mock(side_effect=[
            SimpleNamespace(Name=family) for family in ("Microsoft YaHei", "Arial", "Microsoft YaHei")]))
        title = _Shape("diagram_title", **{"Char.Size": 16 / 72})
        title.Text = "Title"
        title.Characters = SimpleNamespace(End=5, CharPropsRow=lambda bias: 0)
        title.CellsSRC = lambda section, row, column: SimpleNamespace(
            ResultIU={0: 3, 51: 3, 7: 16 / 72, 5: 1., 2: 0}[column],
            FormulaU=f"font formula {column}")

        class NoLinks(tuple):
            Count = 0

        page = SimpleNamespace(PageSheet=_Shape(PageWidth=4., PageHeight=3.), Connects=NoLinks(),
                               Shapes=SimpleNamespace(Count=1, ItemU=lambda name: title))
        document = SimpleNamespace(Pages=SimpleNamespace(Item=lambda index: page), Fonts=fonts)
        validator = native._Validator({"page": {"width": 4., "height": 3., "title": "Title"},
                                       "nodes": [], "edges": []}, None, ["Microsoft YaHei"], True)
        for family in ("Microsoft YaHei", "Arial", "Microsoft YaHei"):
            run = validator.check_drawing(document)["texts"][0]["runs"][0]
            self.assertEqual(run["latin"], {"id": 3, "name": family, "formula": "font formula 0"})
            self.assertEqual(run["asian"], {"id": 3, "name": family, "formula": "font formula 51"})
            self.assertEqual(run["familyMatches"], family == "Microsoft YaHei")
        self.assertEqual(fonts.ItemFromID.call_count, 3)

    def test_batch_frames_keep_all_six_checks_and_inch_tolerances(self):
        frame = {"x": 2., "y": 1., "w": 4., "h": 2.}
        shape = SimpleNamespace(NameU="node_1", GetResults=Mock())
        for cells, valid, coords, check in (
            ((1, 1, 0, 1, 1, 1, 1, 1, 2, 1, 1, 3), (4., 6., 4., 2.),
             ("PinX", "PinY", "Width", "Height"), lambda: native._check_frame(shape, frame, 8.)),
            ((1, 12, 2, 1, 12, 3), (4., 2.), ("TxtWidth", "TxtHeight"),
             lambda: native._check_text_frame(shape, frame)),
        ):
            shape.GetResults.reset_mock()
            shape.GetResults.return_value = valid
            check()
            shape.GetResults.assert_called_once_with(cells, 0, (65,))
            for index, coord in enumerate(coords):
                for value in (valid[index] + .0011, math.nan):
                    with self.subTest(cell=coord, value=value):
                        changed = list(valid)
                        changed[index] = value
                        shape.GetResults.return_value = changed
                        with self.assertRaisesRegex(ValueError, "node_1 " + coord):
                            check()
            shape.GetResults.return_value = valid[:-1]
            with self.assertRaises(ValueError):
                check()

    def test_detail_ranges_follow_visio_utf16_offsets(self):
        ranges = []
        characters = SimpleNamespace(Begin=0, End=5)

        def row(_):
            span = (characters.Begin, characters.End)
            ranges.append(span)
            return {(0, 3): 0, (4, 5): 1}.get(span, -1)

        characters.CharPropsRow = row
        shape = _Shape(**{"Char.Size": 11 / 72})
        shape.Text, shape.Characters = "A😀\nB", characters
        shape.CellsSRC = lambda section, row, column: SimpleNamespace(
            ResultIU={0: 3, 51: 3, 7: (11 if row == 0 else 10) / 72,
                      5: 1., 2: (1 if row == 0 else 0)}[column], FormulaU="3")
        fonts = SimpleNamespace(ItemFromID=lambda identity: SimpleNamespace(Name="Microsoft YaHei"))
        validator = native._Validator({}, None, ["Microsoft YaHei"])
        result = validator.check_text(shape, shape.Text, 11, fonts, "node",
                                      {"text": "A😀", "detail": "B", "bold": True})
        self.assertIn((0, 3), ranges)
        self.assertIn((4, 5), ranges)
        self.assertEqual([item["actualPt"] for item in result["runs"]], [11, 10])
        self.assertEqual([item["bold"] for item in result["runs"]], [True, False])

    def test_baseline_font_observation_still_enforces_size(self):
        shape = _Shape(**{"Char.Size": 10 / 72})
        shape.Text = "sample"
        validator = native._Validator({}, None, ["Microsoft YaHei"], record_baseline_fonts=True)
        with self.assertRaisesRegex(ValueError, "font pt"):
            validator.check_text(shape, "sample", 11, None, "node")

    def test_glue_requires_actual_target_and_connection_point(self):
        line, node = SimpleNamespace(ID=10, NameU="edge_1"), SimpleNamespace(ID=2, NameU="node_2")
        for index in ({(10, 9): (3, "Connections.X1")}, {(10, 9): (2, "PinX")}):
            with self.subTest(index=index), self.assertRaises(ValueError):
                native._endpoint_glue(index, line, "BeginX", node)

    def test_move_rejects_stationary_endpoint_even_when_glue_count_is_unchanged(self):
        node = _Shape("node_a", PinX=1., PinY=2.)
        node.ID = 1
        line = _Shape("edge_1", BeginX=1., BeginY=2.)
        line.ID = 2
        shapes = {"node_a": node, "edge_1": line}
        link = SimpleNamespace(FromSheet=line, FromPart=9, ToSheet=node,
                               ToCell=SimpleNamespace(Name="Connections.X1"))

        def move(x, y):
            node.CellsU("PinX").ResultIU += x
            node.CellsU("PinY").ResultIU += y

        page = SimpleNamespace(Shapes=SimpleNamespace(ItemU=shapes.__getitem__), Connects=[link],
                               CreateSelection=lambda mode: SimpleNamespace(Select=lambda shape, flag: None, Move=move))
        result = {}
        with self.assertRaisesRegex(ValueError, "moved endpoint X"):
            native._move_node(page, SimpleNamespace(DiagramServicesEnabled=0),
                              {"nodes": [{"id": "a"}], "edges": [{"from": "a", "to": "b"}]}, "a", result)
        self.assertAlmostEqual(result["move"]["actualNodeDeltaIn"][0], .18)
        self.assertEqual(result["move"]["endpoints"], [])

    def test_preview_failure_restores_export_settings_and_document_state(self):
        settings = SimpleNamespace(
            GetRasterExportResolution=lambda: (0, None, None, None),
            GetRasterExportSize=lambda: (3, 800., 600., 0),
            SetRasterExportResolution=Mock(), SetRasterExportSize=Mock())
        background = _Shape()
        background.SendToBack = Mock()
        page = SimpleNamespace(PageSheet=_Shape(PageWidth=8., PageHeight=11.),
                               DrawRectangle=Mock(return_value=background),
                               Export=Mock(side_effect=RuntimeError("export failed")))
        app = SimpleNamespace(Settings=settings, BeginUndoScope=Mock(return_value=9), EndUndoScope=Mock())
        document = SimpleNamespace(DiagramServicesEnabled=7)
        with self.assertRaisesRegex(RuntimeError, "export failed"):
            native._export_preview(page, "not-created.png", 150, app, document, swimlanes=True)
        self.assertEqual(document.DiagramServicesEnabled, 7)
        app.EndUndoScope.assert_called_once_with(9, False)
        self.assertEqual(settings.SetRasterExportResolution.call_args.args, (0, 0, 0, 0))
        self.assertEqual(settings.SetRasterExportSize.call_args.args, (3, 800., 600., 0))
        self.assertEqual(background.CellsU("FillPattern").FormulaU, "0")


if __name__ == "__main__":
    unittest.main()
