"""Offline style migration contracts: identity, preservation and publication."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from visio_core import native_style


class Collection(list):
    @property
    def Count(self):
        return len(self)

    def Item(self, index):
        return self[index - 1]

    def ItemU(self, name):
        return next(item for item in self if item.NameU == name)


class Shape:
    def __init__(self, name, kind="box", text=""):
        self.NameU, self.Text, self.kind = name, text, kind
        self.Connects = Collection()
        self.cells = {}
        self.sections = {10: 2 if kind == "ellipse" else 6}
        self.point_cells = {}

    def CellsU(self, name):
        if name not in self.cells:
            self.cells[name] = SimpleNamespace(FormulaU="original", ResultIU=1.)
        return self.cells[name]

    def CellsSRC(self, section, row, column):
        return self.point_cells.setdefault((section, row, column), SimpleNamespace(FormulaU=""))

    def SectionExists(self, section, local):
        return section in self.sections

    def RowCount(self, section):
        return self.sections[section]

    def RowType(self, section, row):
        return 137 if row == 0 else (143 if self.kind == "ellipse" else (138 if row == 1 else 139))

    def AddSection(self, section):
        self.sections[section] = 0

    def AddRow(self, section, row, tag):
        if row == -1:
            row = self.sections[section]
        self.sections[section] = max(self.sections[section], row + 1)
        return row


def sample():
    plan = {"nodes": [{"id": "a", "kind": "box", "text": "保留正文"},
                      {"id": "z", "kind": "ellipse", "text": ""}],
            "edges": [{"id": "flow", "from": "a", "to": "z", "text": "继续"}]}
    a, z, edge = Shape("node_a", text="保留正文"), Shape("node_z", "ellipse"), Shape("edge_1", text="继续")
    edge.Connects = Collection([SimpleNamespace(FromPart=9, ToSheet=a), SimpleNamespace(FromPart=12, ToSheet=z)])
    page = SimpleNamespace(Shapes=Collection([a, z, edge]))
    doc = SimpleNamespace(Pages=Collection([page]), Save=Mock(), Close=Mock(), Saved=False)
    return plan, doc, (a, z, edge)


class StyleTests(unittest.TestCase):
    def test_fold_ring_and_connection_weights_preserve_text(self):
        plan, doc, (a, z, edge) = sample()
        native_style.validate_plan(plan, ["a"], ["z"])
        native_style.style_document(doc, plan, ["a"], ["z"])
        self.assertEqual(a.Text, "保留正文")
        self.assertEqual(edge.Text, "继续")
        self.assertEqual(a.RowCount(10), 7)
        self.assertEqual(a.RowCount(11), 4)
        self.assertEqual(z.RowCount(11), 2)
        self.assertEqual(z.CellsU("Geometry2.A1").FormulaU, "Width*0.84")
        self.assertEqual(edge.CellsU("LineWeight").FormulaU, "0.5 pt")
        self.assertEqual(a.CellsU("FillForegnd").FormulaU, "RGB(255,255,255)")

    def test_preserve_colors_does_not_touch_fill_or_line_colors(self):
        plan, doc, (a, z, edge) = sample()
        native_style.style_document(doc, plan, preserve_colors=True)
        self.assertNotIn("FillForegnd", a.cells)
        self.assertNotIn("LineColor", edge.cells)
        self.assertEqual(a.CellsU("Rounding").FormulaU, "0.085 in")

    def test_bad_identity_is_rejected(self):
        plan, doc, (a, z, edge) = sample()
        edge.Connects[1].ToSheet = a
        with self.assertRaisesRegex(ValueError, "Planned to endpoint"):
            native_style.style_document(doc, plan)
        with self.assertRaisesRegex(ValueError, "blank planned ellipse"):
            native_style.validate_plan(plan, [], ["a"])

    def run_style(self, directory, on_save=None):
        source = Path(directory) / "source.vsdx"
        planned = Path(directory) / "scene.json"
        output = Path(directory) / "styled.vsdx"
        plan, doc, shapes = sample()
        source.write_bytes(b"original drawing")
        planned.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        def open_document(path, flags):
            def save():
                Path(path).write_bytes(b"styled drawing")
                if on_save:
                    on_save(source, planned, output)
            doc.Save.side_effect = save
            return doc
        app = SimpleNamespace(Documents=SimpleNamespace(OpenEx=open_document), Version="16.0", Quit=Mock())
        return source, planned, output, doc, app

    def test_published_receipt_binds_both_inputs_and_styled_output(self):
        with TemporaryDirectory() as temp:
            source, planned, output, doc, app = self.run_style(temp)
            receipt = native_style.style_workflow(source, planned, output, application=app)
            self.assertEqual(source.read_bytes(), b"original drawing")
            self.assertEqual(output.read_bytes(), b"styled drawing")
            self.assertEqual(receipt["sourceSha256"], hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(receipt["plannedSha256"], hashlib.sha256(planned.read_bytes()).hexdigest())
            self.assertEqual(receipt["outputSha256"], hashlib.sha256(output.read_bytes()).hexdigest())
            self.assertEqual(json.loads(output.with_suffix(".style.json").read_bytes()), receipt)
            app.Quit.assert_not_called()
            doc.Close.assert_called_once_with()

    def test_source_mutation_and_competing_output_are_not_published_over(self):
        with TemporaryDirectory() as temp:
            source, planned, output, doc, app = self.run_style(temp, lambda src, p, out: src.write_bytes(b"concurrent edit"))
            with self.assertRaisesRegex(ValueError, "changed during styling"):
                native_style.style_workflow(source, planned, output, application=app)
            self.assertFalse(output.exists())
        with TemporaryDirectory() as temp:
            source, planned, output, doc, app = self.run_style(temp, lambda src, p, out: out.write_bytes(b"other result"))
            with self.assertRaises(FileExistsError):
                native_style.style_workflow(source, planned, output, application=app)
            self.assertEqual(output.read_bytes(), b"other result")
            self.assertFalse(output.with_suffix(".style.json").exists())

    def test_receipt_collision_rolls_back_only_our_new_output(self):
        with TemporaryDirectory() as temp:
            source, planned, output, doc, app = self.run_style(
                temp, lambda src, p, out: out.with_suffix(".style.json").write_bytes(b"other receipt"))
            with self.assertRaises(FileExistsError):
                native_style.style_workflow(source, planned, output, application=app)
            self.assertFalse(output.exists())
            self.assertEqual(output.with_suffix(".style.json").read_bytes(), b"other receipt")


if __name__ == "__main__":
    unittest.main()
