"""Export a receipt-bound drawing through desktop Visio at its planned print scale."""
import argparse
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .service import publish, sha


def _number(value, name, *, positive=False):
    if type(value) not in (int, float) or not math.isfinite(value) or (positive and value <= 0):
        raise ValueError(f"Expected a {'positive ' if positive else ''}finite number for {name}.")
    return float(value)


def scaled_paper(plan):
    """Return the physical paper and scale, checking the whole-sheet fit equation."""
    fit = plan.get("page_fit", {})
    if fit.get("tier") != "OVERSIZED_SCALED":
        return None
    width = _number(plan["page"]["width"], "page.width", positive=True)
    height = _number(plan["page"]["height"], "page.height", positive=True)
    paper = fit.get("paper_size_in")
    if not isinstance(paper, (list, tuple)) or len(paper) != 2:
        raise ValueError("Expected two physical paper dimensions in page_fit.paper_size_in.")
    sw, sh = (_number(value, "page_fit.paper_size_in", positive=True) for value in paper)
    margin = _number(fit.get("margin_in"), "page_fit.margin_in")
    scale = _number(fit.get("a4_scale_ratio"), "page_fit.a4_scale_ratio", positive=True)
    expected = min((sw - 2 * margin) / width, (sh - 2 * margin) / height)
    if margin < 0 or expected <= 0 or scale >= 1 or abs(expected - scale) > .00001:
        raise ValueError("Invalid single-sheet print scale in plan.")
    return sw, sh, scale


def bound_drawing(vsdx, planned=None):
    source = Path(vsdx).resolve(strict=True)
    if source.suffix.lower() != ".vsdx":
        raise ValueError("Source must be a VSDX file.")
    plan_path = Path(planned).resolve(strict=True) if planned else source.with_suffix(".planned.json")
    receipt = json.loads(source.with_suffix(".validation.json").read_text(encoding="utf-8-sig"))
    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    hashes = receipt.get("hashes", {})
    source_hash, plan_hash = sha(source), sha(plan_path)
    if (receipt.get("status") != "GENERATED" or source_hash != str(hashes.get("vsdx", "")).lower()
            or plan_hash != str(hashes.get("scene", "")).lower()):
        raise ValueError("Drawing and plan must match their generation receipt.")
    return source, plan_path, plan, source_hash, plan_hash


def _close(document):
    if document is not None:
        document.Saved = True
        document.Close()


def export_pdf(vsdx, output, *, planned=None, application=None):
    """Export without changing the source or replacing a pre-existing destination."""
    from .desktop import visio_session

    source, plan_path, plan, source_hash, plan_hash = bound_drawing(vsdx, planned)
    dest = Path(output).absolute()
    if dest.suffix.lower() != ".pdf" or not dest.parent.is_dir():
        raise ValueError("Output must be a PDF in an existing directory.")
    if os.path.lexists(dest):
        raise FileExistsError(f"Output already exists: {dest}")
    physical = scaled_paper(plan)
    # Staging beside the destination lets publication keep its exclusive commit semantics.
    with TemporaryDirectory(prefix=".visio-pdf-", dir=dest.parent) as temporary:
        local = Path(temporary)
        exported, vector = local / "drawing.pdf", local / "drawing.emf"
        with visio_session(application) as app:
            doc = paper = page = sheet = figure = background = None
            try:
                doc = app.Documents.OpenEx(str(source), 2)
                if int(doc.Pages.Count) != 1:
                    raise ValueError("Expected a single drawing page.")
                page = doc.Pages.Item(1)
                width = float(page.PageSheet.CellsU("PageWidth").ResultIU)
                height = float(page.PageSheet.CellsU("PageHeight").ResultIU)
                if (abs(width - float(plan["page"]["width"])) > .00001
                        or abs(height - float(plan["page"]["height"])) > .00001):
                    raise ValueError("Drawing page size differs from plan.")
                if physical is not None:
                    # A native PDF uses the drawing sheet, so preserve the whole sheet in
                    # an EMF and place that vector copy on its physical A4 output page.
                    doc.DiagramServicesEnabled = 0
                    background = page.DrawRectangle(0, 0, width, height)
                    for name, formula in (("LinePattern", "0"), ("FillPattern", "1"),
                                          ("FillForegnd", "RGB(255,255,255)"), ("ShdwPattern", "0")):
                        background.CellsU(name).FormulaU = formula
                    background.SendToBack()
                    page.Export(str(vector))
                    sw, sh, scale = physical
                    paper = app.Documents.Add("")
                    paper.DiagramServicesEnabled = 0
                    sheet = paper.Pages.Item(1)
                    for name, value in (("DrawingResizeType", 0.), ("PageWidth", sw), ("PageHeight", sh)):
                        sheet.PageSheet.CellsU(name).ResultIU = value
                    figure = sheet.Import(str(vector))
                    figure.CellsU("Width").ResultIU = width * scale
                    figure.CellsU("Height").ResultIU = height * scale
                    figure.CellsU("LocPinX").FormulaU = "Width*0.5"
                    figure.CellsU("LocPinY").FormulaU = "Height*0.5"
                    figure.CellsU("PinX").ResultIU = sw / 2
                    figure.CellsU("PinY").ResultIU = sh / 2
                    paper.ExportAsFixedFormat(1, str(exported), 1, 0)
                else:
                    doc.ExportAsFixedFormat(1, str(exported), 1, 0)
            finally:
                try:
                    _close(paper)
                finally:
                    try:
                        _close(doc)
                    finally:
                        # Release owner-held proxies while the session apartment is active.
                        doc = paper = page = sheet = figure = background = app = None
        if sha(source) != source_hash or sha(plan_path) != plan_hash:
            raise ValueError("Drawing or plan changed during PDF export.")
        if not exported.is_file() or not exported.read_bytes().startswith(b"%PDF-"):
            raise ValueError("Visio did not produce a PDF file.")
        publish([(exported, dest)])
    return dest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vsdx", "-Vsdx", required=True)
    parser.add_argument("--planned", "-Planned")
    parser.add_argument("--output", "-Output", required=True)
    args = parser.parse_args(argv)
    try:
        print(export_pdf(args.vsdx, args.output, planned=args.planned))
    except Exception as error:
        parser.exit(1, f"PDF export failed: {error}\n")
    return 0
