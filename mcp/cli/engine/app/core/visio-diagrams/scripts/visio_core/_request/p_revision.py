"""In-memory P6 candidates. Only the outer version transaction may publish."""
from datetime import datetime, timezone
import json
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from .._layout_incremental.dependencies import PropertyKey, create_event
from .._layout_incremental.pipeline import initialize_snapshot, revise_version
from .._layout_incremental.state import LayoutSnapshot
from .._layout_model.budget import ExecutionBudget
from .._layout_model.model import Source, SourceKind
from . import p_adapter


class _Attempt:
    """P6 normally records even failed edits. Capture its output in memory only."""

    def __init__(self, ctx):
        self.ctx = ctx

    def load_version(self, version_id):
        if version_id != self.ctx["base"]:
            raise ValueError("P6_PARENT_MISMATCH")
        return dict(state=self.ctx["parent"], metadata=dict(branch_id=self.ctx["branch"]))

    def save_version(self, state, *, parent_version_id, events, select, statuses, **kwargs):
        if select or parent_version_id != self.ctx["base"]:
            raise ValueError("P6_ATTEMPT_SCOPE")
        self.ctx.update(state=state, events=events)
        return dict(parent_version_id=parent_version_id, statuses=statuses, stored=False)


def _events(ctx):
    old = ctx["parent"].description
    nodes = {n["id"]: n for n in old["nodes"]}
    edges = {e["id"]: e for e in old["edges"]}
    for i, change in enumerate(ctx["changes"]):
        field, key = change["field"], change["id"]
        if field == "text":
            kind, before = "element", nodes[key]["text"]
        elif field == "to":
            kind, before = "edge", edges[key]["to"]
        else:
            raise ValueError("UNSUPPORTED_P6_CHANGE")
        yield create_event(uuid4().hex, PropertyKey(kind, key, field), before, change["value"],
                           source=Source(SourceKind.AGENT, f"$.changes[{i}]"),
                           base_version_id=ctx["base"], intent=f"revise {key}.{field}",
                           sequence=i, created_at=datetime.now(timezone.utc).isoformat())


def generate(payload, target, ctx):
    started = perf_counter()
    if ctx["parent"] is None:
        phases = []
        geometry = p_adapter._geometry(payload["nodes"], phases=phases)
        snapshot = LayoutSnapshot(geometry, json.dumps(payload, ensure_ascii=False), phases)
        state, report = initialize_snapshot(snapshot, target, desktop=False)
        ctx.update(state=state, events=(), mode="P_FULL")
        offline = p_adapter._offline(report)
    else:
        ctx["mode"] = "P6_INCREMENTAL"
        result = revise_version(_Attempt(ctx), ctx["base"], tuple(_events(ctx)), target,
                                branch_id=ctx["branch"], budget=ExecutionBudget(1, 8, 200, 10, 0))
        report = result["report"]
        offline = "FAIL"
        if report["generation_status"] == "GENERATED":
            states = result["execution"]["final_plan"]["states"]
            # Only the output task may still await ReviewRound's native gate.
            if (ctx["state"].description != payload or report["diagnostics"]
                    or report["execution_status"] not in ("PASS", "UNKNOWN")
                    or any(s["state"] != "CLEAN" for s in states if s["id"] != "output:scene")
                    or result["execution"]["outcomes"]["output:scene"]["status"] not in ("PASS", "UNKNOWN")):
                raise ValueError("P6_INCOMPLETE_ATTEMPT")
            # P6 emits source.json. ReviewRound reads the same bytes under the P5 name.
            source = Path(report["artifacts"]["source"])
            with source.with_name("source-view.json").open("xb") as stream:
                stream.write(source.read_bytes())
            offline = p_adapter._output_status(report, ("writer", "preview"))
    artifacts = report["artifacts"]
    return dict(file=artifacts.get("vsdx"), offline=offline, detail=artifacts.get("report", report),
                timing=dict(total=perf_counter()-started, desktop="NOT_RUN"))
