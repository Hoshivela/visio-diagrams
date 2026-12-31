"""Private flow data. The only ordering primitive is a business member's explicit ordinal."""
from dataclasses import dataclass, fields, is_dataclass
from typing import Mapping


@dataclass(frozen=True)
class Diagnostic:
    code: str
    path: str
    reason: str
    sequence_id: str | None = None
    node_id: str | None = None
    status: str = "INVALID"
    recoverable: bool = False


class FlowError(ValueError):
    """A blocking diagnostic. No partially registered model is returned."""

    def __init__(self, code, path, reason, sequence_id=None, node_id=None):
        self.code = code
        self.diagnostic = Diagnostic(code, path, reason, sequence_id, node_id)
        super().__init__(f"{code} at {path}: {reason}")


@dataclass(frozen=True)
class Node:
    node_id: str
    kind: str
    attributes: Mapping[str, object]


@dataclass(frozen=True)
class Connection:
    connection_id: str
    source: str
    target: str
    direction: str
    attributes: Mapping[str, object]


@dataclass(frozen=True)
class Member:
    node_id: str
    member_order: int


@dataclass(frozen=True)
class Sequence:
    sequence_id: str
    flow_id: str
    members: tuple[Member, ...]
    display_number: str | None = None
    source: str | None = None
    parent_sequence_id: str | None = None
    insertion_point: int | None = None
    start_ids: tuple[str, ...] = ()
    end_ids: tuple[str, ...] = ()

    # Opaque F2, F3 and F4 declarations. None means unspecified.
    branch_source_id: str | None = None
    merge_target_id: str | None = None
    entry_id: str | None = None
    target_id: str | None = None
    closed: bool | None = None

    @property
    def kind(self):
        return "ROOT" if self.parent_sequence_id is None else "CHILD"


def as_json(value):
    """Export a detached JSON value, including nested read-only attribute maps."""
    if is_dataclass(value):
        return {field.name: as_json(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {key: as_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [as_json(item) for item in value]
    return value
