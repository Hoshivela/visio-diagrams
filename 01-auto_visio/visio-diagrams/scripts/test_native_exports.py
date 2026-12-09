"""Offline checks for native export contracts; fake COM never proves native rendering."""
from contextlib import contextmanager
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from visio_core.native_pdf import export_pdf, scaled_paper
from visio_core.native_swimlane import finalize_swimlane, formal_validator, preview_bands, register_lanes
from visio_core.service import sha


class Cells:
    def __init__(self, **values):
        self.cells = {key: SimpleNamespace(ResultIU=value, FormulaU="") for key, value in values.items()}

    def CellsU(self, name):
        return self.cells.setdefault(name, SimpleNamespace(ResultIU=0., FormulaU=""))

    def SendToBack(self):
        self.sent_back = True


class Page:
    def __init__(self, width, height):
        self.PageSheet = Cells(PageWidth=width, PageHeight=height)
        self.background = self.figure = None

    def DrawRectangle(self, *bounds):
        self.background = Cells()
        self.background.bounds = bounds
        return self.background

    def Export(self, path):
        Path(path).write_bytes(b"test EMF stand-in")

    def Import(self, path):
        if not Path(path).is_file():
            raise FileNotFoundError(path)
        self.figure = Cells()
        return self.figure


class Document:
    def __init__(self, page, app, source=None):
        self.page, self.app, self.source = page, app, source
        self.Pages = SimpleNamespace(Count=1, Item=lambda index: page)
        self.closed = False
        self.Saved = False
        self.DiagramServicesEnabled = 2

    def ExportAsFixedFormat(self, kind, path, intent, ranges):
        if self.app.failure:
            raise RuntimeError("simulated native export failure")
        Path(path).write_bytes(b"%PDF-1.4\nmock native output\n")
        if self.app.on_export:
            self.app.on_export()

    def SaveAs(self, path):
        Path(path).write_bytes(Path(self.source).read_bytes())

    def Close(self):
        self.closed = True


class App:
    def __init__(self, width=20., height=30., page=None):
        self.width, self.height, self.page = width, height, page
        self.docs = []
        self.failure = False
        self.on_export = None
        self.Documents = SimpleNamespace(OpenEx=self.open, Add=self.add)

    def open(self, source, flags):
        doc = Document(self.page or Page(self.width, self.height), self, source)
        self.docs.append(doc)
        return doc

    def add(self, template):
        doc = Document(Page(8., 11.), self)
        self.docs.append(doc)
        return doc


@contextmanager
def borrowed(app):
    yield app


def pdf_fixture(root, oversized=True):
    source, planned = root / "source.vsdx", root / "source.planned.json"
    source.write_bytes(b"fixture drawing")
    width, height = 20., 30.
    sw, sh, margin = 210 / 25.4, 297 / 25.4, .55
    plan = {"page": {"width": width, "height": height}, "page_fit": {
        "tier": "OVERSIZED_SCALED" if oversized else "A4_PORTRAIT", "paper_size_in": [sw, sh],
        "margin_in": margin, "a4_scale_ratio": min((sw - 2 * margin) / width, (sh - 2 * margin) / height)}}
    planned.write_text(json.dumps(plan), encoding="utf-8")
    source.with_suffix(".validation.json").write_text(json.dumps({
        "status": "GENERATED", "hashes": {"vsdx": sha(source), "scene": sha(planned)}}), encoding="utf-8")
    return source, planned, plan


def lane_fixture(vertical=False):
    spec = {"page": {"width": 10., "height": 6.}, "orientation": "vertical" if vertical else "horizontal"}
    if vertical:
        spec.update(top=1., headerBottom=2., bottom=5.)
        spec["lanes"] = [{"id": "a", "left": 1., "right": 5., "members": ["n"],
                          "headerFill": "#CFE2F3", "fill": "#E2F0D9"},
                         {"id": "b", "left": 5., "right": 9., "members": [],
                          "headerFill": "#FCE4D6", "fill": "#FFF2CC"}]
    else:
        spec.update(left=1., headerRight=3., right=9.)
        spec["lanes"] = [{"id": "a", "top": 1., "bottom": 3., "members": ["n"],
                          "headerFill": "#CFE2F3", "fill": "#E2F0D9"},
                         {"id": "b", "top": 3., "bottom": 5., "members": [],
                          "headerFill": "#FCE4D6", "fill": "#FFF2CC"}]
    bitmap = Image.new("RGBA", (1000, 600), "white")
    draw = ImageDraw.Draw(bitmap)
    for lane in spec["lanes"]:
        if vertical:
            draw.rectangle((lane["left"] * 100, 100, lane["right"] * 100, 200), fill=lane["headerFill"])
            draw.rectangle((lane["left"] * 100, 200, lane["right"] * 100, 500), fill=lane["fill"])
        else:
            draw.rectangle((100, lane["top"] * 100, 300, lane["bottom"] * 100), fill=lane["headerFill"])
            draw.rectangle((300, lane["top"] * 100, 900, lane["bottom"] * 100), fill=lane["fill"])
    return spec, bitmap


class ValidatorLocationTests(unittest.TestCase):
    def test_default_needs_no_wrapper_and_source_accepts_only_adjacent_entry(self):
        from importlib.metadata import PackageNotFoundError

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            module = root / "scripts" / "visio_core" / "native_swimlane.py"
            with patch("visio_core.native_swimlane.__file__", str(module)), patch(
                    "visio_core.native_swimlane.metadata.distribution", side_effect=PackageNotFoundError("visio-core")):
                self.assertIsNone(formal_validator())
                module.parent.mkdir(parents=True)
                module.touch()
                adjacent = module.parent.parent / "validate-vsdx.py"
                adjacent.touch()
                self.assertEqual(formal_validator(adjacent), adjacent)
                unrelated = root / "validate-vsdx.py"
                unrelated.touch()
                with self.assertRaisesRegex(ValueError, "belonging to this"):
                    formal_validator(unrelated)

    def test_wheel_wrapper_requires_record_ownership_of_current_module(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            site = root / "lib"
            module = site / "visio_core" / "native_swimlane.py"
            module.parent.mkdir(parents=True)
            module.touch()
            wrapper = root / "share" / "visio-core" / "validate-vsdx.py"
            wrapper.parent.mkdir(parents=True)
            wrapper.touch()
            distribution = SimpleNamespace(
                files=[Path("visio_core/native_swimlane.py"), Path("../share/visio-core/validate-vsdx.py")],
                locate_file=lambda entry: site / entry)
            with patch("visio_core.native_swimlane.metadata.distribution", return_value=distribution):
                with patch("visio_core.native_swimlane.__file__", str(module)):
                    self.assertEqual(formal_validator(wrapper), wrapper)
                foreign_module = root / "foreign" / "visio_core" / "native_swimlane.py"
                foreign_module.parent.mkdir(parents=True)
                foreign_module.touch()
                with patch("visio_core.native_swimlane.__file__", str(foreign_module)), self.assertRaisesRegex(
                        ValueError, "belonging to this"):
                    formal_validator(wrapper)


class PdfContractTests(unittest.TestCase):
    def test_scale_uses_whole_sheet_and_rejects_invalid_values(self):
        with TemporaryDirectory() as temporary:
            _, _, plan = pdf_fixture(Path(temporary))
            sw, sh, scale = scaled_paper(plan)
            self.assertAlmostEqual(scale, min((sw - 1.1) / 20, (sh - 1.1) / 30))
            for value in (1., 0., -1., float("nan"), .9):
                broken = copy.deepcopy(plan)
                broken["page_fit"]["a4_scale_ratio"] = value
                with self.subTest(value=value), self.assertRaises(ValueError):
                    scaled_paper(broken)

    def test_oversized_export_places_vector_copy_on_physical_paper(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, planned, plan = pdf_fixture(root)
            app = App()
            output = root / "drawing.pdf"
            with patch("visio_core.desktop.visio_session", return_value=borrowed(app)):
                self.assertEqual(export_pdf(source, output, planned=planned, application=app), output)
            self.assertTrue(output.read_bytes().startswith(b"%PDF-"))
            self.assertEqual(len(app.docs), 2)
            original, physical = app.docs
            sw, sh, scale = scaled_paper(plan)
            self.assertEqual(original.page.background.bounds, (0, 0, 20., 30.))
            self.assertTrue(original.page.background.sent_back)
            self.assertAlmostEqual(physical.page.PageSheet.CellsU("PageWidth").ResultIU, sw)
            self.assertAlmostEqual(physical.page.figure.CellsU("Width").ResultIU, 20 * scale)
            self.assertAlmostEqual(physical.page.figure.CellsU("Height").ResultIU, 30 * scale)
            self.assertAlmostEqual(physical.page.figure.CellsU("PinX").ResultIU, sw / 2)
            self.assertAlmostEqual(physical.page.figure.CellsU("PinY").ResultIU, sh / 2)
            self.assertTrue(all(doc.closed for doc in app.docs))
            self.assertFalse(list(root.glob(".visio-pdf-*")))

    def test_receipt_mismatch_stops_before_desktop(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, planned, _ = pdf_fixture(root)
            source.write_bytes(b"changed drawing")
            with patch("visio_core.desktop.visio_session") as session, self.assertRaisesRegex(ValueError, "generation receipt"):
                export_pdf(source, root / "drawing.pdf", planned=planned)
            session.assert_not_called()

    def test_destination_race_preserves_other_file_and_cleans_staging(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, _ = pdf_fixture(root)
            output = root / "drawing.pdf"
            app = App()
            app.on_export = lambda: output.write_bytes(b"another caller")
            with patch("visio_core.desktop.visio_session", return_value=borrowed(app)), self.assertRaises(FileExistsError):
                export_pdf(source, output)
            self.assertEqual(output.read_bytes(), b"another caller")
            self.assertFalse(list(root.glob(".visio-pdf-*")))
            self.assertTrue(all(doc.closed for doc in app.docs))

    def test_native_failure_closes_both_documents_without_publishing(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, _ = pdf_fixture(root)
            app = App()
            app.failure = True
            with patch("visio_core.desktop.visio_session", return_value=borrowed(app)), self.assertRaisesRegex(RuntimeError, "export failure"):
                export_pdf(source, root / "drawing.pdf")
            self.assertFalse((root / "drawing.pdf").exists())
            self.assertTrue(all(doc.closed for doc in app.docs))
            self.assertFalse(list(root.glob(".visio-pdf-*")))

    def test_regular_page_does_not_create_vector_copy(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, _, _ = pdf_fixture(root, oversized=False)
            app = App()
            with patch("visio_core.desktop.visio_session", return_value=borrowed(app)):
                export_pdf(source, root / "drawing.pdf")
            self.assertEqual(len(app.docs), 1)
            self.assertIsNone(app.docs[0].page.background)


class SwimlanePixelTests(unittest.TestCase):
    def test_horizontal_and_vertical_real_pixels_pass(self):
        for vertical in (False, True):
            spec, bitmap = lane_fixture(vertical)
            with bitmap:
                result = preview_bands(bitmap, spec, {"nodes": [], "edges": []})
                self.assertEqual(result["status"], "PASS")
                self.assertEqual(len(result["bands"]), 4)
                self.assertTrue(all(row["sampledRows" if vertical else "sampledColumns"] == 24 for row in result["bands"]))

    def test_missing_opaque_band_and_wrong_aspect_fail(self):
        spec, bitmap = lane_fixture()
        with bitmap:
            bitmap.putalpha(0)
            with self.assertRaisesRegex(ValueError, "Native preview did not show"):
                preview_bands(bitmap, spec, {"nodes": [], "edges": []})
        with Image.new("RGBA", (100, 100), "white") as bitmap:
            with self.assertRaisesRegex(ValueError, "aspect ratio"):
                preview_bands(bitmap, spec, {"nodes": [], "edges": []})

    def test_fully_covered_band_does_not_false_pass(self):
        spec, bitmap = lane_fixture()
        with bitmap, self.assertRaisesRegex(ValueError, "0/0 scans"):
            preview_bands(bitmap, spec, {"nodes": [{"x": 3., "y": 1., "w": 6., "h": 2.}], "edges": []})

    def test_lane_registration_adds_only_missing_members(self):
        inserted, added = [], []
        node = SimpleNamespace(ID=30)
        first = SimpleNamespace(ID=10, ContainerProperties=SimpleNamespace(
            GetMemberShapes=lambda flags: (30,), AddMember=lambda member, flag: added.append((member.ID, flag))))
        second = SimpleNamespace(ID=20, ContainerProperties=SimpleNamespace(
            GetMemberShapes=lambda flags: (), AddMember=lambda member, flag: added.append((member.ID, flag))))
        lane_list = SimpleNamespace(ContainerProperties=SimpleNamespace(
            GetListMembers=lambda: (10,), InsertListMember=lambda lane, index: inserted.append((lane.ID, index))))
        objects = {"native_swimlane_list": lane_list, "lane_a": first, "lane_b": second, "node_n": node}
        page = SimpleNamespace(Shapes=SimpleNamespace(ItemU=objects.__getitem__))
        register_lanes(page, {"lanes": [{"id": "a", "members": ["n"]}, {"id": "b", "members": ["n"]}]})
        self.assertEqual(inserted, [(20, 2)])
        self.assertEqual(added, [(30, 2)])


class SwimlaneCommitTests(unittest.TestCase):
    def run_fixture(self, root, conflict=False):
        spec, bitmap = lane_fixture()
        self.addCleanup(bitmap.close)
        source, planned, lanes = root / "source.vsdx", root / "plan.json", root / "lanes.json"
        source.write_bytes(b"native lane fixture")
        planned.write_text(json.dumps({"nodes": [], "edges": []}), encoding="utf-8")
        lanes.write_text(json.dumps(spec), encoding="utf-8")
        drawing, preview, report = root / "drawing.vsdx", root / "preview.png", root / "report.json"
        app = App()
        def validation(path, **options):
            self.assertIs(options["application"], app)
            self.assertEqual(options["export_dpi"], 150)
            bitmap.save(options["preview_path"], format="PNG")
            if conflict:
                report.write_bytes(b"other report")
            return {"status": "PASS", "sourceSha256": sha(Path(path)), "previewSha256": sha(Path(options["preview_path"]))}
        with patch("visio_core.native_swimlane.formal_validator"), \
                patch("visio_core.native_swimlane.register_lanes"), \
                patch("visio_core.desktop.visio_session", return_value=borrowed(app)) as session, \
                patch("visio_core.native_validation.validate_vsdx", side_effect=validation):
            if conflict:
                with self.assertRaises(FileExistsError):
                    finalize_swimlane(source, drawing, planned, lanes, preview, report)
            else:
                native = finalize_swimlane(source, drawing, planned, lanes, preview, report)
                self.assertEqual(native["source"], str(drawing))
                self.assertEqual(native["sourceSha256"], sha(drawing))
                self.assertEqual(native["previewVisibility"]["status"], "PASS")
            session.assert_called_once()
        self.assertFalse(list(root.glob(".visio-swimlane-*")))
        return drawing, preview, report

    def test_registration_and_validation_share_session_and_bind_committed_files(self):
        with TemporaryDirectory() as temporary:
            drawing, preview, report = self.run_fixture(Path(temporary))
            self.assertTrue(all(path.is_file() for path in (drawing, preview, report)))

    def test_report_collision_rolls_back_own_files_and_preserves_other_report(self):
        with TemporaryDirectory() as temporary:
            drawing, preview, report = self.run_fixture(Path(temporary), conflict=True)
            self.assertFalse(drawing.exists())
            self.assertFalse(preview.exists())
            self.assertEqual(report.read_bytes(), b"other report")


if __name__ == "__main__":
    unittest.main()
