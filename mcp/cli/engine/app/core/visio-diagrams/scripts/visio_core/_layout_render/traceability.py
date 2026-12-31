"""Private, read-only P8 requirement evidence. No inference or gate changes."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from ..package_check import NS, checked_xml


ORIGINS = {"EXPLICIT", "AGENT_INFERRED", "REPRESENTATIVE", "UNKNOWN"}
REFERENCES = (("element_ids", "elements"), ("connection_ids", "connections"),
              ("visual_group_ids", "groups"), ("layout_intent_ids", "layout_intents"))


def _index(rows, field):
    result = {}
    for row in rows:
        key = row[field]
        if not isinstance(key, str) or not key or key in result:
            raise ValueError(f"Missing or duplicate {field}: {key!r}")
        result[key] = deepcopy(row)
    return result


def _references(row, field, valid):
    keys = row.setdefault(field, [])
    if not isinstance(keys, list) or len(set(keys)) != len(keys):
        raise ValueError(f"{row['requirement_id']}.{field} needs unique IDs")
    for key in keys:
        if key not in valid:
            raise ValueError(f"{row['requirement_id']}.{field}: unknown {key!r}")


def build_trace(drawing_id, source_bytes, source_path, records, *,
                elements, connections, groups, layout_intents):
    """Index caller-supplied semantic decisions independently of any rendering.

    Line numbers are one-based and relative to the immutable source bytes. Stable
    IDs are supplied by the caller, never computed from route or array position.
    """
    lines = source_bytes.decode("utf-8-sig").splitlines()
    graph = {"elements": _index(elements, "id"), "connections": _index(connections, "id"),
             "groups": _index(groups, "id"), "layout_intents": _index(layout_intents, "id")}
    records = _index(records, "requirement_id")
    if not drawing_id or not records:
        raise ValueError("Missing drawing or requirements")
    for key, edge in graph["connections"].items():
        for endpoint in ("from", "to"):
            if edge.get(endpoint) not in graph["elements"]:
                raise ValueError(f"{key}.{endpoint}: unknown endpoint")
        if edge.setdefault("origin", "UNKNOWN") not in ORIGINS:
            raise ValueError(f"{key}.origin: invalid classification")
        edge.update(identity=f"{drawing_id}:{key}", review_status="UNREVIEWED",
                    reviewer_note=None, requirement_ids=[])
        edge.setdefault("confidence", None)
    for key, row in records.items():
        line = row["source_line"]
        text = row["requirement_text"]
        if (type(line) is not int or not 1 <= line <= len(lines) or
                not isinstance(text, str) or not text.strip() or text not in lines[line-1]):
            raise ValueError(f"{key}: invalid source reference {source_path}#L{line}")
        row["source_path"] = f"{source_path}#L{line}"
        # Initial exports are never a review or an approval import.
        row.update(review_status="UNREVIEWED", reviewer_note=None)
        for name in ("agent_decision", "confidence", "unresolved_questions"):
            row.setdefault(name, None)
        for field, section in REFERENCES:
            _references(row, field, graph[section])
        for edge_id in row["connection_ids"]:
            graph["connections"][edge_id]["requirement_ids"].append(key)
    unlinked = [k for k, edge in graph["connections"].items() if not edge["requirement_ids"]]
    if unlinked:
        raise ValueError(f"Unreferenced connections: {unlinked}")
    return dict(format="visio.private.requirements/1", drawing_id=drawing_id,
                source={"path": source_path, "sha256": sha256(source_bytes).hexdigest()},
                requirements=records, **graph, render=None)


def attach_render(trace, scene, inspection, drawing, relative_path):
    """Join a P5 object index to the inspected bytes without approving semantics."""
    gate = inspection["deliveryGate"]
    digest = sha256(Path(drawing).read_bytes()).hexdigest()
    native = inspection.get("native", {})
    if (digest != gate.get("sha256") or
            digest != native.get("evidence", {}).get("sourceSha256", digest)):
        raise ValueError("Drawing SHA-256 differs from inspection")
    if inspection.get("plannedMatchesScene") is not True:
        raise ValueError("Planned scene not verified by P5")
    page = checked_xml(drawing)["visio/pages/page1.xml"]
    shapes = {s.get("ID"): s.get("NameU") for s in page.findall("v:Shapes/v:Shape", NS)}
    glue = {}
    for link in page.findall("v:Connects/v:Connect", NS):
        glue.setdefault(link.get("FromSheet"), []).append((link.get("FromCell"), link.get("ToSheet")))
    findings = _index(inspection["objectFindings"], "id")
    actual = _index(scene["nodes"] + scene.get("groups", []) + scene["edges"], "id")
    expected = set(trace["elements"]) | set(trace["groups"]) | set(trace["connections"])
    if actual.keys() != expected:
        raise ValueError(f"Unexpected render object IDs: {sorted(actual.keys() ^ expected)}")
    objects = {}
    for section in ("elements", "groups", "connections"):
        objects[section] = {}
        for key, item in trace[section].items():
            obj, finding = actual.get(key), findings.get(key)
            if not obj or not finding or not finding.get("shapeIds"):
                raise ValueError(f"{key}: unresolved render object")
            ids, names = finding["shapeIds"], finding["shapeNames"]
            if [shapes.get(i) for i in ids] != names:
                raise ValueError(f"{key}: unexpected P5 shape mapping")
            if section == "connections":
                ends = [(field, objects["elements"][item[end]]["shape_ids"][0])
                        for field, end in (("BeginX", "from"), ("EndX", "to"))]
                if (sorted(glue.get(ids[0], [])) != ends or
                        any(item[f] != obj[f] for f in ("from", "to")) or
                        obj.get("sourceText", obj.get("text", "")) != item.get("text", "") or
                        obj.get("text", "").replace("\n", "") != item.get("text", "").replace("\n", "") or
                        any(k in item and item[k] != obj.get(k) for k in ("role", "lineColor"))):
                    raise ValueError(f"{key}: connection differs from authored topology or text")
                geometry = {"route_points": obj["routePoints"], "label_box": obj.get("label")}
            else:
                if (section == "elements" and
                        obj["text"].replace("\n", "") != item["text"].replace("\n", "")):
                    raise ValueError(f"{key}: element text differs")
                geometry = {"bounds": {f: obj[f] for f in ("x", "y", "w", "h")}}
            objects[section][key] = dict(shape_ids=ids, shape_names=names, **geometry)
    render = dict(path=relative_path, sha256=digest, page=1, coordinates="page inches, top left",
                  gate_status=gate["status"], groups={k: v["status"] for k, v in gate["groups"].items()},
                  native_status=native.get("status", "UNKNOWN"), objects=objects)
    return deepcopy(dict(trace, render=render))


def query_requirement(trace, requirement_id):
    """Return one authored requirement and the exact linked objects, if inspected."""
    row = trace["requirements"][requirement_id]
    render = trace["render"]
    result = dict(drawing_id=trace["drawing_id"], source=trace["source"], requirement=row,
                  drawing={k: v for k, v in render.items() if k != "objects"} if render else None)
    for field, section in REFERENCES:
        result[section] = {}
        for key in row[field]:
            item = dict(trace[section][key])
            if render and section != "layout_intents":
                item["render"] = render["objects"][section][key]
            result[section][key] = item
    return deepcopy(result)
