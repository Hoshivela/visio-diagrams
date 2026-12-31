"""Optional low-volume timings for a real installed Visio workflow and its Python workers.

Run this file with --out NEW_DIRECTORY PATH/TO/scripts/run.py core INPUT OUTPUT.
The measured scripts may come from another release. Only the dedicated profiling
process loads these hooks. The normal application does not import this module.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from time import perf_counter_ns, time_ns
from uuid import uuid4


# Boundaries are deliberately coarse. In particular, do not instrument individual
# A* expansions, COM cell reads, font glyphs or cheap candidate score evaluations.
BOUNDARIES = {
    "input_parse": {"contracts": "load"},
    "semantic": {"contracts": "normalize", "swimlane_layout": "_normalize_logical_inputs",
                 "layout": "select_strategy"},
    "initial_layout": {"layout": "place", "intent_layout": "place_intent",
                       "swimlane_layout": "_build_positioned_part", "local_layout": "solve"},
    "candidate_search": {"search": "solve", "swimlane_layout": "plan_logical_swimlanes"},
    "orthogonal_routing": {"routing": "route_auto route_edge", "scene": "route_legacy",
                           "plan_routes": "plan"},
    "path_simplification": {"routing": "Channels.shorter_elbows", "plan_routes": "simplify"},
    "parallel_tracks": {"routing": "resolve_track_conflicts separate_touching_tracks"},
    "line_jumps": {"line_jumps": "bridge_rows", "scene": "improve_dashed_crossings"},
    "text_space": {"edge_labels": "measure_labels", "scene": "prepare_text",
                   "layout": "size_node size_positioned_node", "intent_layout": "leaf_sizes",
                   "swimlane_layout": "_measure_nodes_and_headers", "compat": "prepare_com_text"},
    "vsdx_write": {"vsdx_writer": "write_vsdx", "swimlane_shapes": "write_swimlanes"},
    "png_render": {"native_validation": "_export_preview"},
    "delivery_gate": {"delivery_review": "review_files", "delivery_gate": "evaluate_delivery",
                      "native_validation": "validate_vsdx _Validator.check_drawing _text_composition _move_node",
                      "native_jumps": "inspect_page"},
    "publish": {"service": "publish"},
    "package_check": {"package_check": "check_package"},
    "svg_preview": {"preview": "write_preview check_preview"},
    "repeat_request_guard": {"session_guard": "acquire_call_budget record_call_result"},
}

MODULES = defaultdict(dict)
for category, modules in BOUNDARIES.items():
    for module, names in modules.items():
        qualified = module if module == "swimlane_shapes" else "visio_core." + module
        for name in names.split():
            MODULES[qualified][name] = category

WORKERS = {"render_native.py", "render-swimlane.py", "finalize-swimlane.py", "validate-vsdx.py", "render-visio.py"}


def model_size(value):
    if isinstance(value, dict) and isinstance(value.get("nodes"), list):
        return {k: len(value[k]) for k in ("nodes", "edges", "groups", "lanes")
                if isinstance(value.get(k), list)}
    return None


def request_scale(arguments):
    """Read only profiling metadata; paths and content never enter the trace."""
    result = {}
    for argument in arguments:
        if not isinstance(argument, str) or not argument.lower().endswith(".json"):
            continue
        try:
            path = Path(argument)
            data = path.read_bytes()
            value = json.loads(data.decode("utf-8-sig"))
        except (OSError, ValueError):
            continue
        size = model_size(value)
        if size and "nodes" not in result:
            result.update(size, inputBytes=len(data))
        elif isinstance(value, dict) and isinstance(value.get("lanes"), list):
            result["lanes"] = len(value["lanes"])
    return result


def iso_timestamp(ns):
    return datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat(timespec="microseconds")


def work_item(function, args):
    tail = function.rsplit(".", 1)[-1]
    if tail in ("shorter_elbows", "simplify"):
        return {"vertices": len(args[1] if tail == "shorter_elbows" else args[0])}
    if tail == "measure_labels":
        return {"inputEdges": len(args[0])}
    if tail == "route_edge":
        return {"edges": 1}
    if tail in ("size_node", "size_positioned_node"):
        return {"nodes": 1}
    if tail == "leaf_sizes":
        return {"nodes": len(args[0])}
    if tail in ("_export_preview", "_text_composition", "inspect_page"):
        return {"pages": 1}
    if tail == "_move_node":
        return {"moves": 1}
    if tail == "check_drawing":
        return model_size(args[0].plan)
    return next((model_size(obj) for obj in args if model_size(obj)), {"requests": 1})


def record_result(row, value):
    if not isinstance(value, dict):
        return
    verdict = value.get("status")
    if isinstance(verdict, str):
        row["resultStatus"] = verdict
        if verdict in {"FAIL", "FAILED", "UNKNOWN", "DEGRADED"}:
            row["status"] = verdict
    if row["stage"] == "input_parse" and model_size(value):
        row["objects"] = model_size(value)


class Trace:
    def __init__(self, directory, token, parent, scale):
        self.directory, self.token, self.parent, self.scale = directory, token, parent, scale
        self.rows, self.stack, self.children = [], [], []
        self.anchor = perf_counter_ns()
        self.epoch = time_ns()

    @contextmanager
    def span(self, stage, name, objects):
        serial = f"{self.token}:{len(self.rows)}"
        row = dict(id=serial, parentId=self.stack[-1] if self.stack else self.parent,
                   stage=stage, function=name, inputSize=self.scale, objects=objects,
                   startNs=perf_counter_ns(), status="PASS")
        self.rows.append(row)
        self.stack.append(serial)
        try:
            yield row
        except BaseException as error:
            if not isinstance(error, SystemExit) or error.code not in (None, 0):
                row.update(status="FAIL", exception=type(error).__name__)
            raise
        finally:
            row["endNs"] = perf_counter_ns()
            self.stack.pop()

    def wrap(self, fn, stage):
        name = fn.__module__ + "." + fn.__qualname__
        @wraps(fn)
        def measured(*args, **kwargs):
            counts = work_item(name, args)
            if stage == "publish":
                counts = {"artifacts": 0}
                original = args[0]
                def files():
                    for item in original:
                        counts["artifacts"] += 1
                        yield item
                args = (files(), *args[1:])
            with self.span(stage, name, counts) as row:
                value = fn(*args, **kwargs)
                record_result(row, value)
                return value
        return measured

    def desktop_session(self, fn):
        @wraps(fn)
        def factory(*args, **kwargs):
            inner = fn(*args, **kwargs)
            owns = not (args and args[0] is not None or kwargs.get("application") is not None)
            trace = self
            class Session:
                def __enter__(self):
                    with trace.span("native_session", "desktop.visio_session.enter", {"owned": int(owns)}):
                        return inner.__enter__()
                def __exit__(self, *exc):
                    with trace.span("native_session", "desktop.visio_session.exit", {"owned": int(owns)}):
                        return inner.__exit__(*exc)
            return Session()
        return factory

    @contextmanager
    def install(self, entry):
        load = SourceFileLoader.exec_module
        launch = subprocess.Popen.__init__
        def patched_load(loader, module):
            load(loader, module)
            for name, stage in MODULES.get(module.__name__, {}).items():
                owner = module
                if "." in name:
                    cls, name = name.split(".")
                    owner = getattr(module, cls, None)
                fn = getattr(owner, name, None)
                if fn is not None:
                    setattr(owner, name, self.wrap(fn, stage))
            if module.__name__ == "visio_core.desktop":
                module.visio_session = self.desktop_session(module.visio_session)

        def patched_launch(process, args, *rest, **kwargs):
            if isinstance(args, (list, tuple)) and args and str(args[0]) == sys.executable:
                for i, arg in enumerate(args[1:], 1):
                    if Path(str(arg)).name not in WORKERS:
                        continue
                    target = Path(arg).resolve()
                    if target.parent != entry.parent:
                        break
                    child = uuid4().hex
                    args = [*args[:i], str(Path(__file__).resolve()), "--worker", child,
                            "--parent", self.stack[-1], "--out", str(self.directory), str(target), *args[i+1:]]
                    self.children.append(child)
                    break
            return launch(process, args, *rest, **kwargs)
        SourceFileLoader.exec_module = patched_load
        subprocess.Popen.__init__ = patched_launch
        try:
            yield
        finally:
            SourceFileLoader.exec_module = load
            subprocess.Popen.__init__ = launch

    def save(self):
        for row in self.rows:
            row["elapsedNs"] = row["endNs"] - row["startNs"]
            row["startUtc"] = iso_timestamp(self.epoch + row["startNs"] - self.anchor)
            row["endUtc"] = iso_timestamp(self.epoch + row["endNs"] - self.anchor)
        data = {"process": self.token, "pid": os.getpid(), "children": self.children, "spans": self.rows}
        file = self.directory / f"process-{self.token}.json"
        file.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def covered_ns(children, start, end):
    covered = 0
    last = start
    for child in sorted(children, key=lambda c: c["startNs"]):
        left, right = max(start, child["startNs"], last), min(end, child["endNs"])
        if right > left:
            covered += right-left
            last = right
    return covered


def summarize(directory):
    processes = [json.loads(p.read_bytes()) for p in directory.glob("process-*.json")]
    observed = {p["process"] for p in processes}
    missing = sorted({token for p in processes for token in p["children"]} - observed)
    spans = [row for p in processes for row in p["spans"]]
    children = defaultdict(list)
    for row in spans:
        children[row["parentId"]].append(row)
    root, = children[None]
    stages = {}
    for stage in (*BOUNDARIES, "native_session", "process"):
        rows = [r for r in spans if r["stage"] == stage]
        total = 0
        counts = Counter()
        by_function = defaultdict(lambda: {"calls": 0, "inclusiveNs": 0, "exclusiveNs": 0})
        for row in rows:
            exclusive = row["elapsedNs"] - covered_ns(children[row["id"]], row["startNs"], row["endNs"])
            total += exclusive
            counts.update(row["objects"] or {})
            detail = by_function[row["function"]]
            detail["calls"] += 1
            detail["inclusiveNs"] += row["elapsedNs"]
            detail["exclusiveNs"] += exclusive
        statuses = dict(Counter(row["status"] for row in rows))
        stages[stage] = dict(calls=len(rows), inclusiveNs=sum(row["elapsedNs"] for row in rows), exclusiveNs=total,
                             firstStartUtc=min((r["startUtc"] for r in rows), default=None),
                             lastEndUtc=max((r["endUtc"] for r in rows), default=None),
                             statuses=statuses, objects=dict(counts), functions=dict(by_function),
                             observation="OBSERVED" if rows else "NOT_OBSERVED" if missing else "NOT_RUN")
    result = dict(schema="visio.performance-trace/1", status="PARTIAL" if missing else "COMPLETE",
                  commandExitStatus=root["status"], inputSize=root["inputSize"], rootSpan=root["id"],
                  clock="System-wide perf_counter_ns. UTC is anchored per process. Inclusive times may overlap; exclusive subtracts the union of direct child intervals, including synchronous worker processes.",
                  wallNs=root["elapsedNs"], missingWorkers=missing, stages=stages,
                  processFiles=sorted(p.name for p in directory.glob("process-*.json")))
    (directory/"summary.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    parser.add_argument("--parent", help=argparse.SUPPRESS)
    parser.add_argument("entry", type=Path)
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    opt = parser.parse_args(argv)
    directory, entry = opt.out.resolve(), opt.entry.resolve(strict=True)
    if not opt.worker:
        directory.mkdir(exist_ok=False, parents=True)
    trace = Trace(directory, opt.worker or uuid4().hex, opt.parent, request_scale(opt.arguments))
    sys.argv = [str(entry), *opt.arguments]
    sys.path[0] = str(entry.parent)
    try:
        with trace.span("process", entry.name, {"processes": 1}), trace.install(entry):
            runpy.run_path(str(entry), run_name="__main__")
    finally:
        trace.save()
        if not opt.worker:
            summarize(directory)


if __name__ == "__main__":
    main()
