"""Explicit, one-way projection of old flow nodes and edges into the F1 registry."""
from .model import FlowModel, VERSION
from .records import FlowError


def _rows(description, key):
    rows = description.get(key)
    if not isinstance(rows, list):
        raise FlowError("INVALID_ARRAY", "$." + key, "Expected legacy records")
    for index, row in enumerate(rows):
        path = f"$.{key}[{index}]"
        if not isinstance(row, dict):
            raise FlowError("INVALID_RECORD", path, "Expected a legacy object")
        identity = row.get("id")
        if not isinstance(identity, str) or not identity.strip():
            raise FlowError("STABLE_ID_REQUIRED", path + ".id", "Assign an explicit ID before projection")
        yield path, row


def from_legacy(description, *, flow_id, sequences, node_kinds=None):
    """Read an already authored flow without calling the mutating legacy normalizer.

    Only the supplied sequence declarations carry order. Shape types and display
    text carry no information about which end of a flow a terminator denotes.
    """
    if not isinstance(description, dict):
        raise FlowError("INVALID_INPUT", "$", "Expected a legacy diagram object")
    roles = {} if node_kinds is None else node_kinds
    if not isinstance(roles, dict):
        raise FlowError("INVALID_NODE_KIND", "$.node_kinds", "Expected an ID to role mapping")
    nodes = []
    for path, row in _rows(description, "nodes"):
        nid = row["id"]
        if row.get("kind") in ("container", "text", "pin"):
            raise FlowError("NON_FLOW_SHAPE", path + ".kind",
                            "Supply the business topology separately from layout-only shapes", node_id=nid)
        if (row.get("kind") == "terminator" or row.get("master") == "Start/End") and nid not in roles:
            field = ".kind" if row.get("kind") == "terminator" else ".master"
            raise FlowError("AMBIGUOUS_TERMINATOR", path + field,
                            "Provide an explicit START, END or BUSINESS role in node_kinds", node_id=nid)
        nodes.append({"node_id": nid, "kind": roles.get(nid, "BUSINESS"),
                      "attributes": {k: v for k, v in row.items() if k != "id"}})
    known = {node["node_id"] for node in nodes}
    for nid in roles:
        if nid not in known:
            raise FlowError("UNKNOWN_NODE_REF", f"$.node_kinds[{nid!r}]", "Unregistered node role", node_id=nid)

    connections = []
    for path, row in _rows(description, "edges"):
        if row.get("direction", "forward") != "forward":
            raise FlowError("INVALID_DIRECTION", path + ".direction",
                            "Old Writer connectors point from 'from' to 'to'. Do not reverse implicitly.")
        connections.append({"connection_id": row["id"], "source": row.get("from"), "target": row.get("to"),
                            "attributes": {k: v for k, v in row.items() if k not in ("id", "from", "to")}})
    return FlowModel.from_dict({"model_version": VERSION, "flow_id": flow_id,
                                "nodes": nodes, "connections": connections, "sequences": sequences})
