"""Offline checks for the migrated legacy COM worker's native contracts."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from visio_core import compat_com


class Cells:
    def __init__(self, values):
        self.values = {key: SimpleNamespace(ResultIU=value, FormulaU="") for key, value in values.items()}

    def __call__(self, key):
        return self.values.setdefault(key, SimpleNamespace(ResultIU=0., FormulaU=""))


class Collection(list):
    @property
    def Count(self):
        return len(self)

    def Item(self, index):
        return self[index - 1]

    def ItemU(self, name):
        return next(item for item in self if item.NameU == name)


def scene():
    return {"page": {"width": 8., "height": 10.}, "fontFamily": "Microsoft YaHei",
            "fontAliases": ["Microsoft YaHei", "微软雅黑"], "_printCells": {"PrintScale": 1.},
            "nodes": [{"id": "a", "x": 1., "y": 1., "w": 2., "h": 1., "text": "原文", "kind": "box"},
                      {"id": "b", "x": 1., "y": 3., "w": 2., "h": 1., "text": "目标", "kind": "box"}],
            "edges": [{"id": "e", "from": "a", "to": "b", "fromPort": "bottom", "toPort": "top",
                       "routePoints": [[2., 2.], [2., 3.]]}]}


class CompatTests(unittest.TestCase):
    def test_input_validation_retains_locked_geometry_and_rejects_bad_spec(self):
        original = scene()
        self.assertEqual(compat_com.validate_spec(original), (8., 10.))
        self.assertEqual(original, scene())
        invalid = deepcopy(original)
        invalid["nodes"][0]["w"] = 10
        with self.assertRaisesRegex(ValueError, "outside page"):
            compat_com.validate_spec(invalid)
        invalid = deepcopy(original)
        invalid["edges"][0]["to"] = "absent"
        with self.assertRaisesRegex(ValueError, "Unknown edge"):
            compat_com.validate_spec(invalid)

    def test_legacy_worker_rejects_case_only_duplicate_ids(self):
        original = scene()
        original["nodes"][1]["id"] = "A"
        with self.assertRaisesRegex(ValueError, "duplicate node id"):
            compat_com.validate_spec(original)

    def test_stencil_alias_matches_service_command(self):
        with patch.object(compat_com, "render", return_value={}) as render, patch("builtins.print"):
            self.assertEqual(compat_com.main(["--spec-path", "scene.json", "--output-path", "out.vsdx",
                                              "--stencil", "BASFLO_M.VSSX"]), 0)
            render.assert_called_once_with("scene.json", "out.vsdx", "BASFLO_M.VSSX")

    def test_glue_ports_keep_top_down_fraction_convention(self):
        cell, target = Mock(), Mock()
        compat_com.glue_port(cell, target, "left", .2)
        cell.GlueToPos.assert_called_once_with(target, 0., .8)
        cell.reset_mock()
        compat_com.glue_port(cell, target, "top", .2)
        cell.GlueToPos.assert_called_once_with(target, .2, 1.)
        cell.reset_mock()
        compat_com.glue_port(cell, target, None)
        cell.GlueTo.assert_called_once_with(target.CellsU("PinX"))

    def test_typed_bounding_box_and_path_output_preserve_page_coordinates(self):
        shape = SimpleNamespace(
            NameU="edge_1", Text="", OneD=1,
            CellsU=Cells({"LinePattern": 1., "FillPattern": 0., "LineWeight": .02, "EndArrow": 4.,
                          "EndX": 3., "EndY": 7.}),
            BoundingBox=Mock(return_value=(1., 7., 3., 8.)),
            Paths=Collection([SimpleNamespace(Points=Mock(return_value=(1., 8., 3., 8., 3., 7.)))]))
        self.assertEqual(compat_com.reopened_extent(shape, 10.), [.99, 1.9900000000000002, 3.25, 3.25])
        shape.BoundingBox.assert_called_once_with(0x6006)
        self.assertEqual(compat_com.reopened_route(shape, 10.), [[1., 2.], [3., 2.], [3., 3.]])
        shape.Paths[0].Points.assert_called_once_with(.001)

    def verification_fixture(self):
        spec = scene()
        shapes = Collection()
        for name, text, bounds in [("node_a", "原文", (1., 8., 3., 9.)),
                                    ("node_b", "目标", (1., 6., 3., 7.)),
                                    ("edge_1", "", (2., 7., 2., 8.))]:
            shape = SimpleNamespace(NameU=name, Text=text, OneD=name == "edge_1",
                                    CellsU=Cells({"LinePattern": 1., "FillPattern": 1., "LineWeight": .01,
                                                  "EndArrow": 4., "EndX": 2., "EndY": 7.,
                                                  "Char.Font": 1., "Char.AsianFont": 1.}),
                                    BoundingBox=Mock(return_value=bounds))
            shapes.append(shape)
        line = shapes[-1]
        line.Paths = Collection([SimpleNamespace(Points=Mock(return_value=(2., 8., 2., 7.)))])
        line.RowCount = Mock(return_value=3)
        line.CellsSRC = lambda section, row, col: SimpleNamespace(ResultIU=[[2., 8.], [2., 7.]][row-1][col])
        line.XYToPage = Mock(side_effect=lambda x, y: (x, y))
        page = SimpleNamespace(Shapes=shapes, Connects=SimpleNamespace(Count=2),
                               PageSheet=SimpleNamespace(CellsU=Cells({"PageWidth": 8., "PageHeight": 10., "PrintScale": 1.})))
        doc = SimpleNamespace(Pages=Collection([page]),
                              Fonts=SimpleNamespace(ItemFromID=lambda ident: SimpleNamespace(Name="Microsoft YaHei")))
        return spec, doc, line

    def test_reopen_report_contains_measured_geometry_and_checked_vertices(self):
        spec, doc, line = self.verification_fixture()
        result = compat_com._verify(SimpleNamespace(Version="16.0"), doc, spec, 8., 10.,
                                    {"node_a": "原文", "node_b": "目标", "edge_1": ""},
                                    {"a": {"type": "self-drawn"}, "b": {"type": "self-drawn"}}, [])
        self.assertEqual(result["nativeVerification"], "PASS")
        self.assertEqual(result["savedRoutePointsChecked"], 2)
        self.assertEqual(result["reopenedGeometry"]["route_points_in"]["e"], [[2., 2.], [2., 3.]])
        self.assertEqual(result["reopenedGeometry"]["print_cells"], {"PrintScale": 1.})
        line.XYToPage.assert_any_call(2., 8.)

    def test_changed_native_route_and_font_do_not_receive_pass(self):
        spec, doc, line = self.verification_fixture()
        expected = {"node_a": "原文", "node_b": "目标", "edge_1": ""}
        line.XYToPage.side_effect = lambda x, y: (x+.1, y)
        with self.assertRaisesRegex(ValueError, "Saved route position"):
            compat_com._verify(SimpleNamespace(Version="16.0"), doc, spec, 8., 10., expected, {}, [])
        doc.Fonts.ItemFromID = lambda ident: SimpleNamespace(Name="Wrong Font")
        with self.assertRaisesRegex(ValueError, "Font mismatch"):
            compat_com._verify(SimpleNamespace(Version="16.0"), doc, spec, 8., 10., expected, {}, [])

    def test_legacy_worker_publishes_artifacts_only_after_verification(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            source, output = directory / "scene.json", directory / "drawing.vsdx"
            source.write_text(json.dumps(scene()), encoding="utf-8")
            doc = SimpleNamespace(Fonts=[SimpleNamespace(Name="Microsoft YaHei", ID=1)],
                                  SaveAs=Mock(side_effect=lambda path: Path(path).write_bytes(b"native vsdx")),
                                  Close=Mock(), Saved=False)
            verified = SimpleNamespace(Close=Mock())
            app = SimpleNamespace(Documents=SimpleNamespace(Add=Mock(return_value=doc), OpenEx=Mock(return_value=verified)),
                                  Path=str(directory), Version="16.0", Quit=Mock())
            page = SimpleNamespace(Export=Mock(side_effect=lambda path: Path(path).write_bytes(b"native png")))
            with patch.object(compat_com, "_draw", return_value=(page, {}, {})), \
                    patch.object(compat_com, "_verify", return_value={"status": "PASS", "nativeVerification": "PASS"}):
                compat_com.render(source, output, application=app)
            self.assertEqual(output.read_bytes(), b"native vsdx")
            self.assertEqual(output.with_suffix(".png").read_bytes(), b"native png")
            self.assertEqual(json.loads(output.with_suffix(".validation.json").read_bytes())["status"], "PASS")
            app.Quit.assert_not_called()
            doc.Close.assert_called_once_with()
            verified.Close.assert_called_once_with()
            with self.assertRaises(FileExistsError):
                compat_com.render(source, output, application=app)


if __name__ == "__main__":
    unittest.main()
