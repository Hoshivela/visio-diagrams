"""Private, scoped layout intent for experimental calls; not a public input schema."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from copy import deepcopy

from .errors import GenerationError


@dataclass(frozen=True)
class LayoutIntent:
    source: str
    confidence: float
    binding: str
    group_intents: tuple
    macro_relations: tuple
    reading_order: tuple
    overall_aspect_preference: str | None = None
    protection_mode: str = "A"
    regions: tuple = ()
    region_constraints: tuple = ()

    @classmethod
    def from_dict(cls, raw):
        def check(item):
            if item.get("source", "default") not in ("explicit", "inferred", "default"):
                raise GenerationError("LAYOUT_INTENT_INVALID", "Unknown source", "$.experimentalIntent")
            if item.get("binding", "soft") not in ("hard", "soft"):
                raise GenerationError("LAYOUT_INTENT_INVALID", "Unknown binding", "$.experimentalIntent")
            c = item.get("confidence", 1.0)
            if not isinstance(c, (int, float)) or not 0 <= c <= 1:
                raise GenerationError("LAYOUT_INTENT_INVALID", "Confidence must be in [0, 1]", "$.experimentalIntent")
        check(raw)
        for item in [*raw.get("groupIntents", []), *raw.get("macroRelations", [])]:
            check(item)
        if raw.get("protectionMode", "A") not in ("A", "B", "C"):
            raise GenerationError("LAYOUT_INTENT_INVALID", "Unknown feedback protection mode", "$.experimentalIntent")
        from .region_extent import validate_definitions
        regions = deepcopy(raw.get("regions", []))
        spatial = deepcopy(raw.get("spatialConstraints", []))
        validate_definitions(regions, spatial)
        return cls(raw.get("source", "default"), float(raw.get("confidence", 1)), raw.get("binding", "soft"),
                   tuple(deepcopy(raw.get("groupIntents", []))), tuple(deepcopy(raw.get("macroRelations", []))),
                   tuple(raw.get("readingOrder", [])), raw.get("overallAspectPreference"), raw.get("protectionMode", "A"),
                   tuple(regions), tuple(spatial))


_intent = ContextVar("experimental_group_layout_intent", default=None)


@contextmanager
def experimental_layout(intent):
    token = _intent.set(intent)
    try:
        yield
    finally:
        _intent.reset(token)


def current_intent():
    return _intent.get()
