"""Collect the existing four-diagram native edit evidence through Python COM."""
import argparse
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import traceback

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from visio_core.service import json_bytes, sha
from visio_core.native_swimlane import formal_validator


def pin(page, name):
    shape = page.Shapes.ItemU("node_" + name)
    return [float(shape.CellsU("PinX").ResultIU), float(shape.CellsU("PinY").ResultIU)]


def member_ids(page, name):
    shape = page.Shapes.ItemU("node_" + name)
    names = (str(page.Shapes.ItemFromID(index).NameU)
             for index in (shape.ContainerProperties.GetMemberShapes(16) or ()))
    return sorted(name for name in names if name.startswith("node_"))


def links(page, ids, plan):
    records = []
    for index, edge in enumerate(plan["edges"], 1):
        for side in ("from", "to"):
            if edge[side] not in ids:
                continue
            line = page.Shapes.ItemU(f"edge_{index}")
            part, cell = (9, "Begin") if side == "from" else (12, "End")
            matches = [row for row in page.Connects
                       if int(row.FromSheet.ID) == int(line.ID) and int(row.FromPart) == part]
            if len(matches) != 1 or str(matches[0].ToSheet.NameU) != "node_" + edge[side]:
                raise ValueError(f"Endpoint mismatch on {edge['id']} {side}")
            records.append({"edge": edge["id"], "endpoint": side, "node": edge[side],
                            "glue": str(matches[0].ToCell.Name),
                            "x": float(line.CellsU(cell + "X").ResultIU),
                            "y": float(line.CellsU(cell + "Y").ResultIU)})
    return records


def near(value, wanted, label):
    if abs(value - wanted) > .001:
        raise ValueError(f"{label} ({value} vs {wanted})")


def move(page, node_id, dx, dy):
    selection = page.CreateSelection(0)
    selection.Select(page.Shapes.ItemU("node_" + node_id), 2)
    selection.Move(dx, dy)


def verify_case(app, dest, local, name, validate):
    local.mkdir()
    for extension in ("vsdx", "planned.json", "validation.json"):
        shutil.copy2(dest / ("final." + extension), local / ("final." + extension))
    source = local / "final.vsdx"
    plan = json.loads((local / "final.planned.json").read_text(encoding="utf-8-sig"))
    try:
        native = validate(source, skip_move=True, application=app, export_dpi=144,
                          preview_path=local / "native.png", roundtrip_path=local / "saved.vsdx",
                          report=local / "native.json")
        if native.get("status") != "PASS":
            print(f"{name} roundtrip failed {native.get('error', 'unknown failure')}")
    except Exception as error:
        print(f"{name} roundtrip failed {error}")
    for filename in ("native.json", "saved.vsdx", "native.png"):
        if (local / filename).is_file():
            shutil.copy2(local / filename, dest / filename)
    generation = json.loads((local / "final.validation.json").read_text(encoding="utf-8-sig"))
    edit = {"status": "FAIL", "runId": generation.get("identity", {}).get("runId"),
            "source": "final.vsdx", "sourceSha256": sha(source),
            "saved": "edited.vsdx", "preview": "edited.png", "environment": f"Visio {app.Version}",
            "actions": [], "reopened": False}
    doc = None
    try:
        if not edit["runId"] or edit["sourceSha256"] != str(generation.get("hashes", {}).get("vsdx", "")).lower():
            raise ValueError("Source VSDX does not match generation receipt")
        edited_path = local / edit["saved"]
        doc = app.Documents.OpenEx(str(source), 0)
        doc.DiagramServicesEnabled = 2
        page = doc.Pages.Item(1)
        checks = []
        if name == "architecture":
            node_id = "run"
            shape = page.Shapes.ItemU("node_" + node_id)
            old = str(shape.Text)
            chars = shape.Characters
            chars.Begin = chars.End
            chars.Text = "（复核）"
            expected = str(shape.Text)
            if expected == old:
                raise ValueError("Long text did not change")
            edit["actions"].append({"kind": "edit-long-text", "node": node_id, "before": old, "after": expected})
            checks.append({"kind": "text", "id": node_id, "expected": expected})
        else:
            node_id = {"host": "overview", "assets": "collect", "interfaces": "gateway"}[name]
            node_ids = [node_id]
            before, pin_before = links(page, node_ids, plan), pin(page, node_id)
            move(page, node_id, .06, .03)
            edit["actions"].append({"kind": "move-node", "node": node_id, "deltaIn": [.06, .03],
                                    "before": before, "pinBefore": pin_before})
            checks.append({"kind": "move", "ids": node_ids, "before": before, "id": node_id,
                           "pin": pin_before, "dx": .06, "dy": .03})
            if name == "interfaces":
                members = member_ids(page, "runtime")
                if "node_fed" not in members:
                    raise ValueError("Missing native container membership")
                member_names = [member[5:] for member in members]
                pins = {member: pin(page, member) for member in member_names}
                affected = ["runtime", *member_names]
                before, container_pin = links(page, affected, plan), pin(page, "runtime")
                move(page, "runtime", .09, .04)
                checks[0]["dx"] += .09
                checks[0]["dy"] += .04
                edit["actions"].append({"kind": "move-native-container", "container": "runtime",
                                        "deltaIn": [.09, .04], "members": members, "before": before})
                checks.append({"kind": "move", "ids": affected, "before": before, "id": "runtime",
                               "pin": container_pin, "dx": .09, "dy": .04, "members": members, "pins": pins})
        doc.SaveAs(str(edited_path))
        doc.Close()
        doc = None
        doc = app.Documents.OpenEx(str(edited_path), 0)
        page = doc.Pages.Item(1)
        edit["reopened"] = True
        edit["endpointChecks"] = []
        for check in checks:
            if check["kind"] == "text":
                edit["reopenedText"] = str(page.Shapes.ItemU("node_" + check["id"]).Text)
                if edit["reopenedText"] != check["expected"]:
                    raise ValueError("Edited text was not preserved")
                continue
            position = pin(page, check["id"])
            near(position[0] - check["pin"][0], check["dx"], f"move {check['id']} X")
            near(position[1] - check["pin"][1], check["dy"], f"move {check['id']} Y")
            if check.get("members"):
                if member_ids(page, "runtime") != check["members"]:
                    raise ValueError("Reopened container membership changed")
                for member, old in check["pins"].items():
                    current = pin(page, member)
                    near(current[0] - old[0], check["dx"], f"member {member} X")
                    near(current[1] - old[1], check["dy"], f"member {member} Y")
            after = links(page, check["ids"], plan)
            if len(after) != len(check["before"]):
                raise ValueError(f"Endpoint sample count mismatch for {check['id']}")
            for previous, current in zip(check["before"], after):
                if previous["glue"] != current["glue"]:
                    raise ValueError("Glue point changed")
                near(current["x"] - previous["x"], check["dx"], "Endpoint X")
                near(current["y"] - previous["y"], check["dy"], "Endpoint Y")
            edit["endpointChecks"].append({"object": check["id"], "count": len(after), "after": after,
                                           "status": "PASS" if after else "NOT_APPLICABLE", "pinAfter": position})
        page.Export(str(local / edit["preview"]))
        doc.Close()
        doc = None
        for field in ("saved", "preview"):
            staged, published = local / edit[field], dest / edit[field]
            shutil.copy2(staged, published)
            digest = sha(staged)
            if sha(published) != digest:
                raise ValueError(f"Published {field} hash mismatch at {published}")
            edit[field + "Sha256"] = digest
        edit["status"] = "PASS"
    except Exception as error:
        edit.update(error=str(error), location=traceback.format_exc())
    finally:
        if doc is not None:
            doc.Saved = True
            doc.Close()
    (dest / "edits.json").write_bytes(json_bytes(edit))
    print(f"{name} edit={edit['status']} {edit.get('error', '')}")
    return edit


def verify_edits(drawings, *, validator=None, names=("host", "assets", "architecture", "interfaces")):
    from visio_core.desktop import visio_session
    from visio_core.native_validation import validate_vsdx

    root = Path(drawings).resolve(strict=True)
    formal_validator(validator)
    unsupported = set(names) - {"host", "assets", "architecture", "interfaces"}
    if unsupported:
        raise ValueError(f"Unsupported edit fixture names: {sorted(unsupported)}")
    with TemporaryDirectory(prefix="visio-core05-native-") as temporary, visio_session() as app:
        try:
            results = [verify_case(app, root / name, Path(temporary) / name, name, validate_vsdx) for name in names]
        finally:
            app = None
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drawings", "-Drawings", required=True)
    parser.add_argument("--validator", "-Validator")
    parser.add_argument("--names", "-Names", nargs="+", default=["host", "assets", "architecture", "interfaces"])
    args = parser.parse_args(argv)
    try:
        names = [name for item in args.names for name in item.split(",") if name]
        results = verify_edits(args.drawings, validator=args.validator, names=names)
    except Exception as error:
        parser.exit(1, f"Native edit verification failed: {error}\n")
    return int(any(row["status"] != "PASS" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
