"""Style a private copy of a Visio Core workflow through desktop Visio."""
import argparse
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
from uuid import uuid4

from .desktop import visio_session
from .service import json_bytes, publish, sha


def set_cell(shape, name, formula):
    shape.CellsU(name).FormulaU = formula


def set_point(shape, section, row, x, y):
    shape.CellsSRC(section, row, 0).FormulaU = x
    shape.CellsSRC(section, row, 1).FormulaU = y


def add_outline(shape):
    if shape.SectionExists(11, 0):
        raise ValueError(f"Geometry2 already exists on {shape.NameU}")
    shape.AddSection(11)
    shape.AddRow(11, 0, shape.RowType(10, 0))
    set_cell(shape, "Geometry2.NoFill", "1")


def add_fold(shape):
    if shape.RowCount(10) != 6:
        raise ValueError(f"Expected rectangular geometry on {shape.NameU}")
    move, line = shape.RowType(10, 1), shape.RowType(10, 2)
    cut = "MIN(0.11 in,Width*0.25,Height*0.25)"
    add_outline(shape)
    shape.AddRow(10, -1, line)
    set_point(shape, 10, 3, "Width", f"Height-{cut}")
    set_point(shape, 10, 4, f"Width-{cut}", "Height")
    set_point(shape, 10, 5, "0 in", "Height")
    set_point(shape, 10, 6, "0 in", "0 in")
    row = shape.AddRow(11, -1, move)
    set_point(shape, 11, row, f"Width-{cut}", "Height")
    row = shape.AddRow(11, -1, line)
    set_point(shape, 11, row, f"Width-{cut}", f"Height-{cut}")
    row = shape.AddRow(11, -1, line)
    set_point(shape, 11, row, "Width", f"Height-{cut}")


def add_end_ring(shape):
    if (str(shape.Text or "").strip()
            or abs(shape.CellsU("Width").ResultIU - shape.CellsU("Height").ResultIU) > .001
            or shape.RowCount(10) != 2):
        raise ValueError(f"Expected a blank circle on {shape.NameU}")
    add_outline(shape)
    shape.AddRow(11, -1, shape.RowType(10, 1))
    for cell, formula in {"X": "Width*0.5", "Y": "Height*0.5", "A": "Width*0.84",
                          "B": "Height*0.5", "C": "Width*0.5", "D": "Height*0.84"}.items():
        set_cell(shape, f"Geometry2.{cell}1", formula)


def validate_plan(plan, note_nodes, end_nodes):
    if (not isinstance(plan, dict) or not isinstance(plan.get("nodes"), list)
            or not plan["nodes"] or not isinstance(plan.get("edges"), list)):
        raise ValueError("Expected nodes and edges arrays in planned scene")
    nodes = {}
    for node in plan["nodes"]:
        key = node.get("id") if isinstance(node, dict) else None
        if not isinstance(key, str) or not key.strip() or key in nodes:
            raise ValueError(f"Missing or duplicate planned node ID: {key!r}")
        nodes[key] = node
    for key in note_nodes:
        if key not in nodes or nodes[key].get("kind") != "box":
            raise ValueError(f"NoteNode must identify a planned box: {key!r}")
    for key in end_nodes:
        node = nodes.get(key, {})
        if (node.get("kind") != "ellipse" or str(node.get("text") or "").strip()
                or str(node.get("detail") or "").strip()):
            raise ValueError(f"EndNode must identify a blank planned ellipse: {key!r}")
    for edge in plan["edges"]:
        if (not isinstance(edge, dict) or edge.get("from") not in nodes
                or edge.get("to") not in nodes):
            raise ValueError(f"Unknown endpoint on planned edge {edge.get('id') if isinstance(edge, dict) else edge!r}")


def style_document(doc, plan, note_nodes=(), end_nodes=(), preserve_colors=False):
    """Modify an already-private document, preserving text and glue identity."""
    if doc.Pages.Count != 1:
        raise ValueError("Expected a single-page Visio Core workflow")
    page = doc.Pages.Item(1)
    native_nodes = [shape for shape in page.Shapes if str(shape.NameU).startswith("node_")]
    native_edges = [shape for shape in page.Shapes if re.fullmatch(r"edge_[0-9]+", str(shape.NameU))]
    if len(native_nodes) != len(plan["nodes"]) or len(native_edges) != len(plan["edges"]):
        raise ValueError("Planned node or connector count differs from the VSDX")
    for node in plan["nodes"]:
        shape = page.Shapes.ItemU("node_" + node["id"])
        if shape.NameU != "node_" + node["id"]:
            raise ValueError(f"Node identity mismatch: {node['id']}")
        if node.get("kind") in ("text", "container"):
            continue
        if not preserve_colors:
            set_cell(shape, "FillForegnd", "RGB(255,255,255)")
            set_cell(shape, "LineColor", "RGB(28,28,28)")
        set_cell(shape, "LineWeight", "0.65 pt")
        if node["id"] in note_nodes:
            add_fold(shape)
        elif node["id"] in end_nodes:
            add_end_ring(shape)
        elif node.get("kind") == "box":
            set_cell(shape, "Rounding", "0.085 in")
    for index, edge in enumerate(plan["edges"], 1):
        shape = page.Shapes.ItemU(f"edge_{index}")
        for side, part in (("from", 9), ("to", 12)):
            links = [link for link in shape.Connects if link.FromPart == part]
            if len(links) != 1 or links[0].ToSheet.NameU != "node_" + edge[side]:
                raise ValueError(f"Planned {side} endpoint differs on edge_{index} ({edge.get('id')})")
        if not preserve_colors:
            set_cell(shape, "LineColor", "RGB(28,28,28)")
        weight = "0.5 pt" if edge["from"] in note_nodes or edge["to"] in note_nodes else "0.7 pt"
        set_cell(shape, "LineWeight", weight)


def style_workflow(vsdx, planned, output, *, note_nodes=(), end_nodes=(),
                   preserve_colors=False, application=None):
    source, plan_file, dest = (Path(path).resolve() for path in (vsdx, planned, output))
    if source.suffix.lower() != ".vsdx" or not source.is_file():
        raise ValueError(f"Expected a source VSDX file: {source}")
    if dest.suffix.lower() != ".vsdx" or not dest.parent.is_dir():
        raise ValueError(f"Output must be a .vsdx in an existing directory: {dest}")
    receipt_path = dest.with_suffix(".style.json")
    for path in (dest, receipt_path):
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite: {path}")
    source_hash, plan_hash = sha(source), sha(plan_file)
    plan = json.loads(plan_file.read_text(encoding="utf-8-sig"))
    note_nodes, end_nodes = list(note_nodes), list(end_nodes)
    validate_plan(plan, note_nodes, end_nodes)
    operation = uuid4().hex
    with tempfile.TemporaryDirectory(prefix="visio-style-") as working, \
            tempfile.TemporaryDirectory(prefix=".visio-style-", dir=dest.parent) as staged:
        local = Path(working) / "working.vsdx"
        pending = Path(staged) / dest.name
        receipt_temp = Path(staged) / receipt_path.name
        shutil.copyfile(source, local)
        with visio_session(application) as app:
            doc = None
            try:
                doc = app.Documents.OpenEx(str(local), 0)
                style_document(doc, plan, note_nodes, end_nodes, preserve_colors)
                doc.Save()
                doc.Close()
                doc = None
                version = str(app.Version)
            finally:
                try:
                    if doc is not None:
                        doc.Saved = True
                        doc.Close()
                finally:
                    # style_document's shape references have left their normal
                    # call scope. Clear our document/application references before
                    # the session performs its owned Quit/CoUninitialize pair.
                    doc = app = None
        shutil.copyfile(local, pending)
        if sha(source) != source_hash or sha(plan_file) != plan_hash:
            raise ValueError("Source drawing or planned scene changed during styling")
        receipt = {
            "schema": "visio.style/1", "operationId": operation, "status": "STYLED",
            "source": str(source), "sourceSha256": source_hash,
            "planned": str(plan_file), "plannedSha256": plan_hash,
            "output": dest.name, "outputSha256": sha(pending),
            "preserveColors": bool(preserve_colors), "noteNodes": note_nodes,
            "endNodes": end_nodes, "visioVersion": version,
        }
        receipt_temp.write_bytes(json_bytes(receipt))
        # Reuse the core's receipt-last transaction and no-overwrite rollback.
        publish(((pending, dest), (receipt_temp, receipt_path)))
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("Vsdx", "Planned", "Output"):
        parser.add_argument("--" + name.lower(), "-" + name, required=True)
    parser.add_argument("--note-node", "-NoteNode", nargs="+", action="extend", default=[])
    parser.add_argument("--end-node", "-EndNode", nargs="+", action="extend", default=[])
    parser.add_argument("--preserve-colors", "-PreserveColors", action="store_true")
    args = parser.parse_args(argv)
    try:
        style_workflow(args.vsdx, args.planned, args.output, note_nodes=args.note_node,
                       end_nodes=args.end_node, preserve_colors=args.preserve_colors)
    except Exception as error:
        parser.exit(1, f"style workflow: {error}\n")
    print(str(Path(args.output).resolve()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
