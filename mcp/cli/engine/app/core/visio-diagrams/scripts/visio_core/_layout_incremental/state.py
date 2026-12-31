"""Explicit P1-P6 snapshot sidecars; runtime handles are never persisted."""
from dataclasses import dataclass
import json


@dataclass(frozen=True)
class PhaseRecord:
    name: str
    status: str
    value: object = None
    reason: str | None = None

    def __post_init__(self):
        if self.status not in ("AVAILABLE", "NOT_AVAILABLE", "NOT_EXECUTED", "PARTIAL", "FAILED"):
            raise ValueError("Unknown phase availability")
        if self.status in ("NOT_AVAILABLE", "NOT_EXECUTED") and (self.value is not None or not self.reason):
            raise ValueError("Unavailable phases require a reason and no fabricated value")


@dataclass(frozen=True)
class LayoutSnapshot:
    geometry: object
    description_json: str
    phases: tuple = ()
    render_scene_json: str | None = None
    render_source_json: str | None = None
    provenance_json: str = "[]"
    routing_evidence_json: str | None = None
    p5_report_json: str | None = None
    render_options_json: str = '{"font_family":"Microsoft YaHei"}'
    execution_json: str | None = None

    def __post_init__(self):
        object.__setattr__(self,"phases",tuple(self.phases))
        if len({p.name for p in self.phases}) != len(self.phases):
            raise ValueError("Duplicate phase record")
        for name in ("description_json","render_scene_json","render_source_json","provenance_json",
                     "routing_evidence_json","p5_report_json","render_options_json","execution_json"):
            value=getattr(self,name)
            if value is not None: json.loads(value)

    @property
    def description(self): return json.loads(self.description_json)
    @property
    def render_scene(self): return json.loads(self.render_scene_json) if self.render_scene_json else None
    @property
    def render_options(self): return json.loads(self.render_options_json)
    def phase(self,name):
        return next((p for p in self.phases if p.name==name),PhaseRecord(name,"NOT_AVAILABLE",reason="Not supplied by the original computation"))
