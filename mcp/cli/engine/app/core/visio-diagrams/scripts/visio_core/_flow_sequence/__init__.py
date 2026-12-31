"""Source-only F1 model. Imported explicitly, never by the public drawing pipeline."""
from .model import FlowModel, VERSION
from .records import Connection, Diagnostic, FlowError, Member, Node, Sequence
from .legacy import from_legacy

__all__ = ["FlowModel", "FlowError", "VERSION", "Diagnostic", "Member", "Sequence",
           "Connection", "Node", "from_legacy"]
