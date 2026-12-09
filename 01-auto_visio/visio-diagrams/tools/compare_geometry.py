"""Compare CORE-02 and CORE-03 scene geometry and native PNG scale."""
import argparse
import hashlib
from itertools import combinations
import json
import math
from pathlib import Path
import re
import shutil
import struct
import sys
import zipfile

CASES = ("flowchart", "architecture", "interfaces", "interfaces-extended", "incident-response", "mixed-size")


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def rect(item):
    return {key: item[key] for key in ("x", "y", "w", "h")}


def bounds(boxes, points=()):
    corners = list(points)
    for box in boxes:
        corners.extend(((box["x"], box["y"]), (box["x"] + box["w"], box["y"] + box["h"])))
    return [min(p[0] for p in corners), min(p[1] for p in corners),
            max(p[0] for p in corners), max(p[1] for p in corners)]


def text_metrics(font, item, default):
    text = item.get("text", "")
    if not text:
        return None
    points = item.get("fontSize", default)
    lines = text.split("\n")
    extents = [font.measure(line, points, item.get("bold", False)) for line in lines]
    return {"text": text, "sourceText": item.get("sourceText", text), "points": points, "lines": len(lines),
            "widthIn": max(w for w, _ in extents), "heightIn": sum(h for _, h in extents),
            "lineWidthsIn": [w for w, _ in extents], "lineHeightsIn": [h for _, h in extents]}


def occupancy(metrics, frame):
    if metrics is None:
        return 0
    return metrics["widthIn"] * metrics["heightIn"] / (frame["w"] * frame["h"])


def describe(font, scene, receipt, proper_crossing):
    nodes, edges, page = (scene[key] for key in ("nodes", "edges", "page"))
    boxes = []
    node_data = {}
    for node in nodes:
        box = rect(node)
        frame = node.get("_textFrame")
        metrics = text_metrics(font, node, 11)
        record = {"kind": node["kind"], "parent": node.get("parent"), "bodyIn": box,
                  "textBoxIn": frame, "measure": metrics, "measuredAreaOverBody": occupancy(metrics, box)}
        if frame:
            record["measuredAreaOverTextBox"] = occupancy(metrics, frame)
        if node["kind"] == "container":
            members = [n for n in nodes if n.get("parent") == node["id"]]
            record.update(memberIds=[m["id"] for m in members], membersBoundsIn=bounds(members),
                          memberAreaOverBody=sum(m["w"] * m["h"] for m in members) / (box["w"] * box["h"]),
                          paddingIn=node["padding"], headerHeightIn=node["headerHeight"])
        node_data[node["id"]] = record
        boxes.append(box)
    edge_data, tracks = {}, []
    for edge in edges:
        edge_id, points = edge["id"], edge["routePoints"]
        segments = list(zip(points, points[1:]))
        tracks.extend((edge_id, a, b) for a, b in segments)
        record = {"from": edge["from"], "to": edge["to"], "ports": [edge["fromPort"], edge["toPort"]],
                  "routeIn": points, "lengthIn": sum(math.dist(a, b) for a, b in segments),
                  "bends": len(points) - 2}
        if label := edge.get("label") or edge.get("_inlineLabel"):
            metrics = text_metrics(font, edge, 10)
            record.update(labelBoxIn=label, measure=metrics, measuredAreaOverLabelBox=occupancy(metrics, label),
                          labelOwnership=scene["_labelOwnership"][edge_id])
            boxes.append(label)
        edge_data[edge_id] = record

    title = page.get("_title")
    return {"font": scene["fontFamily"], "pageIn": [page["width"], page["height"]],
            "drawingBoundsIn": bounds([*boxes, *([rect(title)] if title else [])], (p for _, a, b in tracks for p in (a, b))),
            "nodeAndLabelBoundsIn": bounds(boxes, (p for _, a, b in tracks for p in (a, b))),
            "title": {"textBoxIn": rect(title), "measure": text_metrics(font, title, 16)} if title else None,
            "nodes": node_data, "edges": edge_data, "totalBodyAreaIn2": sum(n["w"] * n["h"] for n in nodes),
            "totalLengthIn": sum(e["lengthIn"] for e in edge_data.values()),
            "turns": sum(e["bends"] for e in edge_data.values()),
            "crossings": [[i, j] for (i, a, b), (j, c, d) in combinations(tracks, 2)
                          if i != j and proper_crossing(a, b, c, d)],
            "placement": receipt.get("placement"), "routeReceipt": receipt.get("routing")}


def png_details(path, page):
    # Read the actual, unmodified Visio PNG size and physical DPI metadata.
    with path.open("rb") as image:
        if image.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError(f"Not a PNG: {path}")
        result = {}
        while header := image.read(8):
            size, kind = struct.unpack(">I4s", header)
            if kind == b"IHDR":
                result["pixels"] = list(struct.unpack_from(">II", image.read(size)))
            elif kind == b"pHYs":
                x, y, unit = struct.unpack(">IIB", image.read(size))
                if unit == 1:
                    result["metadataDpi"] = [x * .0254, y * .0254]
            elif kind == b"IEND":
                break
            else:
                image.seek(size, 1)
            image.seek(4, 1)
    observed = [px / inches for px, inches in zip(result["pixels"], page)]
    result["pixelsPerPageInch"] = observed
    if any(abs(dpi - 144) > 2 for dpi in observed):
        raise ValueError(f"Native export is not at the declared physical scale: {path}: {observed}")
    return result


def stage_baseline(before, out):
    """Create a comparison copy that changes only the old page's font bindings."""
    out.mkdir(parents=True)
    pattern = re.compile(rb"<Cell N='(Font|AsianFont)' V='1' F='FONT\(&quot;Microsoft YaHei&quot;\)'/>")
    receipt = []
    for name in CASES:
        plan = before / f"{name}.planned.json"
        if load(plan)["fontFamily"] != "Microsoft YaHei":
            raise ValueError(f"Unexpected baseline font in {plan}")
        source, target = (folder / f"{name}.vsdx" for folder in (before, out))
        with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as new:
            page = old.read("visio/pages/page1.xml")
            corrected, count = pattern.subn(rb"<Cell N='\1' V='Microsoft YaHei'/>", page)
            if count < 2 or count % 2:
                raise ValueError(f"Missing Latin/Asian font cell pairs in {source}")
            for part in old.namelist():
                new.writestr(part, corrected if part == "visio/pages/page1.xml" else old.read(part))
        shutil.copyfile(plan, out / plan.name)
        receipt.append({"case": name, "sourceSha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                        "controlSha256": hashlib.sha256(target.read_bytes()).hexdigest(), "fontCellsChanged": count})
    (out / "font-control.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    control = modes.add_parser("font-control", help="Prepare original geometry with the same effective font as 1.2.0")
    control.add_argument("--before", required=True, type=Path)
    control.add_argument("--out", required=True, type=Path)
    compare = modes.add_parser("compare", help="Compare the original scenes and font-controlled native previews")
    for option in ("scripts", "before", "after", "native-before", "native-after", "report"):
        compare.add_argument("--" + option, required=True, type=Path)
    args = parser.parse_args()
    if args.action == "font-control":
        stage_baseline(args.before, args.out)
        return
    sys.path.insert(0, str(args.scripts.resolve()))
    from visio_core.geometry import proper_crossing
    from visio_core.text_layout import WindowsFont

    cases = {}
    with WindowsFont("Microsoft YaHei") as font:
        for name in CASES:
            records = {}
            for stage, folder, native in (("core02", args.before, args.native_before),
                                          ("core03", args.after, args.native_after)):
                scene = load(folder / f"{name}.planned.json")
                if scene["fontFamily"] != font.family:
                    raise ValueError(f"Comparison family mismatch for {name} ({stage})")
                records[stage] = describe(font, scene, load(folder / f"{name}.validation.json"), proper_crossing)
                records[stage]["nativePng"] = png_details(native / f"{name}.visio.png", records[stage]["pageIn"])
            before, after = records.values()
            for kind in ("nodes", "edges"):
                for key, item in before[kind].items():
                    new = after[kind][key]
                    old_metrics, new_metrics = item.get("measure"), new.get("measure")
                    old_content = None if old_metrics is None else (old_metrics["sourceText"], old_metrics["points"])
                    new_content = None if new_metrics is None else (new_metrics["sourceText"], new_metrics["points"])
                    if old_content != new_content:
                        raise ValueError(f"Content or font size changed for {name} {key}")
            cases[name] = records

    data = {"units": "inches except labelOwnership (mm) and point sizes",
            "measure": "GDI line extents with production rasterization allowance; measured rectangles include line height",
            "bounds": "[left, top, right, bottom], page top-left as origin; include logical frames and path coordinates",
            "nativeScale": "Visio 144 dpi, source page size",
            "beforeNativeFontControl": "Only the baseline page Font and AsianFont cells were bound by name before Visio export",
            "cases": cases}
    with args.report.open("x", encoding="utf-8") as report:
        json.dump(data, report, ensure_ascii=False, indent=2)
        report.write("\n")


if __name__ == "__main__":
    main()
