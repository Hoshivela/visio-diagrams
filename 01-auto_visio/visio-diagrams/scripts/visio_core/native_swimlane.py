"""Register native swimlanes, reuse one Visio session, and verify real PNG bands."""
import argparse
from contextlib import ExitStack
from importlib import metadata
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from .service import json_bytes, publish, sha


def formal_validator(path=None):
    """Retain the legacy selector while binding it to this installed Python validator."""
    # Direct Python callers already use this package's native_validation API.
    # A wheel puts the optional CLI wrapper under share/visio-core, rather than
    # alongside the package, so the default must not require that script.
    if path is None:
        return None
    actual = Path(path).resolve(strict=True)
    module = Path(__file__).resolve(strict=True)
    adjacent = module.parent.parent / "validate-vsdx.py"
    if actual == adjacent.resolve() and actual.is_file():
        return actual
    try:
        distribution = metadata.distribution("visio-core")
    except metadata.PackageNotFoundError:
        distribution = None
    if distribution is not None:
        files = distribution.files or ()
        owns_module = any(
            entry.parts[-2:] == ("visio_core", "native_swimlane.py")
            and Path(distribution.locate_file(entry)).resolve() == module
            for entry in files)
        if owns_module and any(
                entry.parts[-3:] == ("share", "visio-core", "validate-vsdx.py")
                and Path(distribution.locate_file(entry)).resolve() == actual
                for entry in files) and actual.is_file():
            return actual
    raise ValueError("Validator must be the Python entry point belonging to this visio_core runtime.")


def register_lanes(page, spec):
    lane_list = page.Shapes.ItemU("native_swimlane_list").ContainerProperties
    for index, row in enumerate(spec["lanes"], 1):
        lane = page.Shapes.ItemU("lane_" + row["id"])
        if int(lane.ID) not in tuple(lane_list.GetListMembers() or ()):
            lane_list.InsertListMember(lane, index)
        container = lane.ContainerProperties
        members = set(container.GetMemberShapes(0) or ())
        for node_id in row["members"]:
            node = page.Shapes.ItemU("node_" + node_id)
            if int(node.ID) not in members:
                container.AddMember(node, 2)
                members.add(int(node.ID))


def preview_bands(bitmap, spec, plan):
    """Inspect sampled RGBA pixels from Visio's export; no synthetic preview is accepted."""
    from PIL import ImageColor

    width, height = bitmap.size
    pw, ph = spec["page"]["width"], spec["page"]["height"]
    if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in (pw, ph)):
        raise ValueError("Invalid swimlane page dimensions.")
    sx, sy = width / pw, height / ph
    if not width or not height or abs(sx / sy - 1) > .012:
        raise ValueError("Preview does not match the page aspect ratio.")
    frames = [*plan.get("nodes", []), *(edge["label"] for edge in plan.get("edges", []) if edge.get("label"))]
    orientation = spec.get("orientation", "horizontal")
    if orientation not in ("horizontal", "vertical"):
        raise ValueError(f"Invalid swimlane orientation: {orientation}")
    vertical = orientation == "vertical"
    result = []
    pixels = bitmap.convert("RGBA")
    try:
        for lane in spec["lanes"]:
            if vertical:
                lane_start, lane_end = lane["left"], lane["right"]
                table_start, header_end, table_end = spec["top"], spec["headerBottom"], spec["bottom"]
            else:
                lane_start, lane_end = lane["top"], lane["bottom"]
                table_start, header_end, table_end = spec["left"], spec["headerRight"], spec["right"]
            bands = (("header", table_start, header_end, lane["headerFill"]),
                     ("body", header_end, table_end, lane["fill"]))
            for part, start, end, color in bands:
                want = ImageColor.getrgb(color)
                tested = matched = 0
                for index in range(24):
                    along = start + (index + .5) * (end - start) / 24
                    exposed = False
                    for fraction in (.045, .955, .15, .85, .35, .65):
                        across = lane_start + (lane_end - lane_start) * fraction
                        x, y = (across, along) if vertical else (along, across)
                        if part == "body" and any(
                                frame["x"] - .01 <= x <= frame["x"] + frame["w"] + .01
                                and frame["y"] - .01 <= y <= frame["y"] + frame["h"] + .01
                                for frame in frames):
                            continue
                        exposed = True
                        pixel = pixels.getpixel((min(width - 1, max(0, round(x * sx))),
                                                 min(height - 1, max(0, round(y * sy)))))
                        if pixel[3] >= 248 and all(abs(actual - expected) < 8 for actual, expected in zip(pixel[:3], want)):
                            matched += 1
                            break
                    if exposed:
                        tested += 1
                if tested == 0 or matched < .9 * tested:
                    raise ValueError(f"Native preview did not show the {part} of lane {lane['id']} ({matched}/{tested} scans).")
                counts = {"lane": lane["id"], "part": part}
                suffix = "Rows" if vertical else "Columns"
                counts["sampled" + suffix], counts["matched" + suffix] = tested, matched
                result.append(counts)
    finally:
        pixels.close()
    return {"status": "PASS", "width": width, "height": height, "bands": result}


def finalize_swimlane(source, drawing, planned, swimlanes, preview, report, *, validator=None, application=None):
    from PIL import Image
    from .desktop import visio_session
    from .native_validation import validate_vsdx

    formal_validator(validator)
    source, planned, swimlanes = (Path(value).resolve(strict=True) for value in (source, planned, swimlanes))
    drawing, preview, report = (Path(value).absolute() for value in (drawing, preview, report))
    if len({path.resolve() for path in (drawing, preview, report)}) != 3:
        raise ValueError("Drawing, preview and report must use distinct output paths.")
    for path in (drawing, preview, report):
        if os.path.lexists(path):
            raise FileExistsError(f"Output already exists: {path}")
        if not path.parent.is_dir():
            raise FileNotFoundError(f"Output directory does not exist: {path.parent}")
    spec = json.loads(swimlanes.read_text(encoding="utf-8-sig"))
    plan = json.loads(planned.read_text(encoding="utf-8-sig"))
    phase = {}
    with ExitStack() as cleanup:
        # Each staged artifact shares a volume with its destination, including
        # direct callers that keep drawings, previews and reports in different folders.
        stages = {parent: Path(cleanup.enter_context(TemporaryDirectory(prefix=".visio-swimlane-", dir=parent)))
                  for parent in dict.fromkeys(path.parent for path in (drawing, preview, report))}
        staged = stages[drawing.parent] / "registered.vsdx"
        png = stages[preview.parent] / "preview.png"
        receipt_path = stages[report.parent] / "native.json"
        start = perf_counter()
        with visio_session(application) as app:
            phase["startVisio"] = perf_counter() - start
            doc = None
            start = perf_counter()
            try:
                doc = app.Documents.OpenEx(str(source), 2)
                register_lanes(doc.Pages.Item(1), spec)
                doc.SaveAs(str(staged))
                doc.Close()
                doc = None
                phase["registerAndSave"] = perf_counter() - start
                start = perf_counter()
                native = validate_vsdx(staged, planned=planned, swimlanes=swimlanes,
                                       preview_path=png, export_dpi=150, application=app)
                if native.get("status") != "PASS":
                    raise RuntimeError(f"Desktop verification failed: {native.get('error', 'unknown failure')}")
                phase["verifyReopenExportAndMove"] = perf_counter() - start
            finally:
                try:
                    if doc is not None:
                        doc.Saved = True
                        doc.Close()
                finally:
                    doc = app = None
        start = perf_counter()
        with Image.open(png) as bitmap:
            if bitmap.format != "PNG":
                raise ValueError("Native preview must be a PNG file.")
            pixels = preview_bands(bitmap, spec, plan)
        phase["checkPreviewPixels"] = perf_counter() - start
        if (sha(staged) != str(native.get("sourceSha256", "")).lower()
                or sha(png) != str(native.get("previewSha256", "")).lower()):
            raise ValueError("Drawing or preview differs from its desktop verification receipt.")
        native.update(previewVisibility=pixels, phaseSeconds=phase, source=str(drawing), preview=str(preview))
        receipt_path.write_bytes(json_bytes(native))
        # Last-file commit keeps a failed pixel check or destination race from publishing a partial result.
        publish([(staged, drawing), (png, preview), (receipt_path, report)])
    return native


def finalize_swimlane_batch(jobs, *, validator=None, application=None):
    """Finalize multiple swimlane parts inside a single owned desktop Visio session."""
    from .desktop import visio_session

    formal_validator(validator)
    if not isinstance(jobs, list) or not jobs:
        raise ValueError("Expected a non-empty list of swimlane batch jobs.")
    results = []
    with visio_session(application) as app:
        for job in jobs:
            results.append(finalize_swimlane(
                job["source"], job["drawing"], job["planned"], job["swimlanes"],
                job["preview"], job["report"], validator=validator, application=app,
            ))
        app = None
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", "-Batch", help="JSON manifest path for multi-part single-session finalization")
    for name in ("source", "drawing", "planned", "swimlanes", "preview", "report"):
        parser.add_argument("--" + name, "-" + name.title(), required=False)
    parser.add_argument("--validator", "-Validator")
    args = parser.parse_args(argv)
    try:
        if args.batch:
            manifest = json.loads(Path(args.batch).read_text(encoding="utf-8-sig"))
            finalize_swimlane_batch(manifest["jobs"], validator=args.validator)
        else:
            missing = [n for n in ("source", "drawing", "planned", "swimlanes", "preview", "report")
                       if getattr(args, n) is None]
            if missing:
                parser.error("Missing required arguments: " + ", ".join("--" + m for m in missing))
            finalize_swimlane(
                args.source, args.drawing, args.planned, args.swimlanes,
                args.preview, args.report, validator=args.validator,
            )
    except Exception as error:
        parser.exit(1, f"Swimlane finalization failed: {error}\n")
    return 0
