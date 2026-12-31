"""Private logical architecture comparison through the existing P4/P5 pipeline."""
import json
from pathlib import Path
from time import perf_counter

from ..contracts import normalize
from ..errors import GenerationError


def prepare(analysis):
    """Translate complete logical facts only. No render, fixture or legacy driver lookup."""
    receipt = analysis["receipt"]
    if (receipt["action"], receipt["planned_engine"], receipt["topology"]) != (
            "READY_FOR_COMPARE", "P.layout", "COMPLETE"):
        raise ValueError("需要已核实的完整架构关系")
    q = analysis["normalized"]
    content = q["content"]
    nodes, edges = content["nodes"], content["edges"]
    gaps = []
    if content.get("title"):
        gaps.append("content.title 缺少 P4 页标题几何")
    groups = content.get("groups", [])
    if groups:
        modes = sorted({g["mode"] for g in groups})
        gaps.append("content.groups 分组与嵌套未适配 (" + ", ".join(modes) + ")")
    if any("role" in e for e in edges):
        gaps.append("content.edges[].role 业务类别没有无损 P5 角色映射")
    for section in ("layout_intent", "visual_intent"):
        for key, value in q.get(section, {}).items():
            if value:
                gaps.append(f"{section}.{key} 未适配 ({len(value) if isinstance(value, list) else value})")
    if not edges or any(e["from"] == e["to"] for e in edges):
        gaps.append("需要逻辑连线，空边或自环未验证")
    if gaps:
        raise ValueError("；".join(gaps))

    # A role-free P5 topology. 'intent' would inject a spurious main role.
    payload = {"schema": "visio.diagram/1.0", "page": {"splitPolicy": "single_sheet"},
               "layout": {"mode": "auto"},
               "nodes": [dict(id=n["id"], kind="box", text=n["text"], fontSize=11) for n in nodes],
               "edges": [{**{k: e[k] for k in ("id", "from", "to")},
                          **({"text": e["label"]} if "label" in e else {})} for e in edges]}
    try:
        normalize(payload)
    except GenerationError as exc:
        raise ValueError(str(exc)) from exc
    return payload


def _geometry(nodes, *, phases=None):
    from .._layout_model.budget import BudgetTracker, ExecutionBudget
    from .._layout_model.combinations import CandidateOption, StructureComplexity
    from .._layout_model.coordinates import Offset
    from .._layout_model.geometry_scene import LayoutRequest, RootPlacement, build_geometry_scene
    from .._layout_model.goal_execution import compile_size_plan, execute_size_plan
    from .._layout_model.grids import GridPadding
    from .._layout_model.layout_plan import LayoutPlan
    from .._layout_model.measurement import FontContext, MeasurementSession
    from .._layout_model.model import (BasicElement, GeometryProperty, LayoutModel, MemberRef,
                                       RefKind, Source, SourceKind)
    from .._layout_model.size_groups import SizeMinimum, build_size_plan, size_relation
    from .._layout_model.sizing import initial_size

    model = LayoutModel(tuple(BasicElement(n["id"], n["text"], Source(SourceKind.AGENT, f"$.content.nodes[{i}]"))
                              for i, n in enumerate(nodes)))
    tracker = BudgetTracker(ExecutionBudget(1, 8, 200, 10, 0))
    with MeasurementSession() as session:
        sizes = tuple(initial_size(el, FontContext("Microsoft YaHei", n["fontSize"]), session=session)
                      for el, n in zip(model.elements, nodes))
    if not all(s.measured for s in sizes):
        raise ValueError(f"P2 文字实测失败 {[s.element_id for s in sizes if not s.measured]}")
    minima = {s.element_id: SizeMinimum(s.width, s.height) for s in sizes}
    prefix = "row_"
    while any(i.startswith((prefix, "p3:execute:" + prefix)) for i in minima):
        prefix += "_"
    relations = tuple(size_relation(model, minima, relation_id=prefix + prop.value, element_ids=tuple(minima),
                                    property=prop, reason="单行逻辑组件按实测最大值统一尺寸")
                      for prop in (GeometryProperty.WIDTH, GeometryProperty.HEIGHT))
    plan = build_size_plan(model, relations)
    dims = execute_size_plan(model, plan, minima, tracker=tracker, measurement_evidence=sizes)
    if not dims.feasible:
        raise ValueError(f"P3 尺寸计算失败 {dims.diagnostics}")
    compiled = compile_size_plan(plan)
    model = model.with_computation(compiled.groups, compiled.goals)

    # Reuse a computation Group as the coordinate owner. No visible Block is introduced.
    owner = MemberRef(RefKind.GROUP, compiled.groups[0].id)
    source = Source(SourceKind.ALGORITHM, "single horizontal row in request order")
    candidate = CandidateOption("row", source, 0, None, None, (), True, StructureComplexity(1, 0, 1, 0))
    gap = max(s.gap_x for s in sizes)
    row = LayoutPlan(owner, candidate.id, "row_frame", compiled.groups[0].members, "horizontal", source,
                     direction_x="right", direction_y="down", gap_x=gap, gap_y=gap, align_y="center")
    request = LayoutRequest(owner, (candidate,), (row,))
    root = RootPlacement(owner, Offset(0, 0))
    geometry = build_geometry_scene(model, (request,), (root,), dims.overlay, tracker=tracker,
                                    model_revision="logical", completed_goal_ids=dims.applied_goal_ids,
                                    canvas_padding=GridPadding(gap, gap, gap, gap), model_unit="in")
    if not geometry.complete:
        raise ValueError(f"P4 几何不完整 {geometry.diagnostics}")
    if phases is not None:
        # Retain the actual measured minima and writers for P6 property events.
        from .._layout_incremental.state import PhaseRecord
        phases.extend((PhaseRecord("P1", "AVAILABLE", model),
                       PhaseRecord("P2", "AVAILABLE", dict(initial_sizes=sizes)),
                       PhaseRecord("P3", "AVAILABLE", dict(dimensions=dims, size_plan=plan)),
                       PhaseRecord("P4", "AVAILABLE", geometry)))
    return geometry


def _offline(report):
    if report["generation_status"] != "GENERATED" or not report["geometry_read_only"]["unchanged"]:
        return "FAIL"
    return _output_status(report, ("adapter", "routing", "labels", "page", "writer"))


def _output_status(report, steps):
    inspection = report.get("inspection", {})
    gate = report.get("deliveryGate", {}).get("groups", {})
    state = [inspection.get(key, {}).get("status") for key in ("structure", "scenecheck", "topologyConstraints")]
    state.extend(gate.get(key, {}).get("status") for key in ("G1", "G2", "G3", "G4"))
    state.append(next((c["status"] for c in gate.get("G5", {}).get("checks", []) if c["id"] == "G5.1"), None))
    state.extend(report["stages"].get(k, {}).get("status") for k in steps)
    if ("FAIL" in state or "FAILED" in state or report["generation_status"] != "GENERATED"
            or inspection.get("status") == "FAIL"):
        return "FAIL"
    return "PASS" if all(s == "PASS" for s in state) and not inspection.get("diagnostics") else "UNKNOWN"


def generate(payload, out_dir: Path):
    """One P solve and one experimental writer. G5.2 remains separately unverified."""
    from .._layout_render.pipeline import generate_experimental

    start = perf_counter()
    geometry = _geometry(payload["nodes"])
    solved = perf_counter()
    report = generate_experimental(geometry, payload, out_dir, desktop=False)
    end = perf_counter()
    artifacts = report["artifacts"]
    timing = {"solve": solved-start, "P5": end-solved, "total": end-start, "desktop": "NOT_RUN"}
    if "events" in artifacts:
        marks = json.loads(Path(artifacts["events"]).read_bytes()) + [{"elapsedSeconds": report["elapsed_seconds"]}]
        timing.update({a["stage"]: b["elapsedSeconds"] - a["elapsedSeconds"] for a, b in zip(marks, marks[1:])})
    return {"file": artifacts.get("vsdx"), "offline": _offline(report),
            "detail": artifacts.get("report", report), "timing": timing}
