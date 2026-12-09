"""Replay byte-pinned requests through an installed Skill and collect final-file evidence."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import time


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def materials(catalog, case):
    paths = {}
    for kind, item in case["materials"].items():
        path = catalog.parent / item["path"]
        if digest(path) != item["sha256"]:
            raise ValueError(f"{case['id']} {kind} differs from the registered bytes")
        paths[kind] = path.resolve()
    return paths


def manual_time(events, final_hash):
    """Record measured, non-overlapping human work on this final revision, in seconds."""
    duration = 0.0
    previous_end = None
    for event in events:
        if not final_hash or event["finalSha256"] != final_hash or not event["action"].strip():
            raise ValueError("Manual work must identify the action and the reviewed revision")
        start, end = (datetime.fromisoformat(event[key]) for key in ("started", "ended"))
        if (not start.tzinfo or not end.tzinfo or end < start
                or previous_end is not None and start < previous_end):
            raise ValueError("Manual work intervals must use UTC offsets and be ordered without overlap")
        duration += (end - start).total_seconds()
        previous_end = end
    return duration if events else None


def event_times(timing, start, end, first_probe=None):
    """Python's monotonic performance counter is shared across processes on Windows."""
    if timing.get("clock") != "perf_counter":
        return {"candidateReady": None, "gatePassed": None}
    times = {}
    for key in ("candidateReady", "gatePassed"):
        stamp = timing.get(key)
        valid = isinstance(stamp, (int, float)) and math.isfinite(stamp) and start <= stamp <= end
        times[key] = round(stamp - start, 4) if valid else None
    if all(t is not None for t in times.values()) and times["gatePassed"] < times["candidateReady"]:
        raise ValueError("Recorded full gate pass precedes the candidate's structure check")
    if (first_probe and first_probe.get("decision") == "CONTINUE" and
            first_probe.get("candidateReady") is not None and
            first_probe["candidateReady"] == timing.get("candidateReady")):
        times["candidateRejected"] = True
    return times


def time_fields(duration, gate, manual, output_exists, times):
    groups = gate.get("groups", {})
    structurally_usable = (output_exists and
                           all(groups.get(key, {}).get("status") == "PASS" for key in ("G1", "G5"))
                           and all(groups.get(key, {}).get("status") in {"PASS", "UNKNOWN"}
                                   for key in ("G2", "G3", "G4")))
    passed = (output_exists and gate.get("status") == "PASS" and gate.get("deliverable") is True
              and all(groups.get(key, {}).get("status") == "PASS" for key in ("G1", "G2", "G3", "G4", "G5")))
    return {"T_generation": duration,
            "T_first_usable": times["candidateReady"] if structurally_usable and not times.get("candidateRejected") else None,
            "T_gate_pass": times["gatePassed"] if passed else None, "T_manual": manual,
            "T_delivery": duration + manual if passed and manual is not None else None}


def group_summary(rows):
    summaries = {}
    for case_id in sorted({r["case"] for r in rows}):
        cases = [r for r in rows if r["case"] == case_id]
        durations = [r["seconds"]["T_generation"] for r in cases]
        summaries[case_id] = {
            "runs": len(cases), "gateStatuses": dict(Counter(r["gateStatus"] for r in cases)),
            "generationSeconds": {"min": min(durations), "median": statistics.median(durations),
                                  "max": max(durations), "range": round(max(durations) - min(durations), 4)},
            "observedQualityVariants": len({json.dumps(r["metrics"], sort_keys=True) for r in cases}),
            "manualInterventions": sum(r["manualInterventions"] for r in cases)}
    return summaries


def split_evidence(directory, receipt):
    parts = sorted(directory.glob("drawing-p*.vsdx"))
    if not parts:
        return {}
    return {
        "failure": "UNSUPPORTED_SPLIT_BENCHMARK: single-canvas metrics do not aggregate separate page files.",
        "observedParts": [{"name": p.name, "sha256": digest(p)} for p in parts],
        "multiFileGateStatus": receipt.get("deliveryGate", {}).get("status"),
    }


def replay(runner, case, paths, directory):
    from visio_core.channel_analysis import analyze_vsdx

    directory.mkdir(parents=True, exist_ok=False)
    source = read(paths["source"])
    out = directory / "drawing.vsdx"
    command = [sys.executable, "-B", "-X", "utf8", str(runner), case["workflow"], str(paths["source"])]
    if "lanes" in paths:
        command.append(str(paths["lanes"]))
    command.append(str(out))
    if case["workflow"] == "core":
        command.append("--verify-delivery")
    flags = {"minimum_pt": "--min-font-pt", "target_width_mm": "--target-width-mm",
             "target_height_mm": "--target-height-mm"}
    for key, value in case["options"].items():
        command.extend([flags[key], str(value)])
    started_utc = datetime.now(timezone.utc).isoformat()
    start = time.perf_counter()
    child = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    end = time.perf_counter()
    elapsed = round(end - start, 4)
    (directory / "stdout.json").write_bytes(child.stdout)
    (directory / "stderr.txt").write_bytes(child.stderr)
    write(directory / "command.json", command)
    receipt_path = out.with_suffix(".validation.json")
    receipt = read(receipt_path) if receipt_path.exists() else {}
    try:
        short = json.loads(child.stdout.decode("utf-8-sig"))
    except (UnicodeError, ValueError):
        short = {}
    gate = receipt.get("deliveryGate", {})
    artifact_hash = digest(out) if out.is_file() else None
    if not artifact_hash or gate.get("sha256") != artifact_hash:
        gate = {}
    channels = analyze_vsdx(out, source) if artifact_hash else {}
    if channels:
        if channels["source"]["sha256"] != artifact_hash:
            raise ValueError("Channel evidence and final artifact differ")
        write(directory / "channels.json", channels)
    metrics = gate.get("metrics", {})
    summary = channels.get("summary", {})
    routing = receipt.get("routing") or {}
    if artifact_hash and not routing and out.with_suffix(".planned.json").is_file():
        routing = read(out.with_suffix(".planned.json")).get("_routingValidation", {})
    measured = summary.get("measuredCapacityChannels")
    metric_keys = ("nodeCount", "connectorCount", "nodeOverlapCount", "crossingCount", "textClippingCount",
                   "severeDetourCount", "minimumEffectivePt", "canvasIn")
    measurements = {key: metrics.get(key) for key in metric_keys}
    measurements.update(routeLengthIn=routing.get("routeLengthIn"), bends=routing.get("totalBends"),
                        confirmedCapacityShortfalls=summary.get("capacityShortfalls") if measured else None,
                        confirmedSpaceConflicts=summary.get("spaceConflicts"), unknownChannels=summary.get("unknownChannels"),
                        measuredCapacityChannels=measured)
    times = event_times(receipt.get("deliveryTiming", {}), start, end, receipt.get("earlyAcceptance"))
    native = gate.get("nativeEvidence") or receipt.get("native") or {}
    status = gate.get("status", "UNKNOWN")
    reasons = list(dict.fromkeys(d["code"] for d in gate.get("defects", []) if "code" in d))
    observation = {
        "case": case["id"], "directory": directory.name, "exitCode": child.returncode,
        "startedUtc": started_utc,
        "generationStatus": receipt.get("status", short.get("status", "UNKNOWN")),
        "gateStatus": status, "gateVersion": gate.get("version"),
        "groups": {k: v["status"] for k, v in gate.get("groups", {}).items()},
        "gateDefectCodes": reasons, "fileSha256": artifact_hash, "nativeStatus": native.get("status", "UNKNOWN"),
        "humanVisualReview": "HUMAN_REVIEW_PENDING", "manualInterventions": 0, "manualWork": [],
        "channelStatus": channels.get("status", "UNKNOWN"), "metrics": measurements,
        "demand": {"inputNodeCount": len(source["nodes"]), "inputConnectorCount": len(source["edges"])},
        "observedEventsSeconds": times,
        "seconds": time_fields(elapsed, gate, None, bool(artifact_hash), times),
    }
    split = split_evidence(directory, receipt)
    if split:
        observation.update(split)
    elif not gate:
        observation["failure"] = short.get("error") or short.get("failure") or short.get("diagnostics") or (
            "No current VSDX or no matching final-file gate. See stdout, stderr and any failure receipt.")
    write(directory / "observation.json", observation)
    return observation


def register_manual(args):
    """Append an operator's measured work to a separate copy of the measured result."""
    prior = read(args.results)
    by_run = {r["directory"]: r for r in prior["runs"]}
    ledger = read(args.events)
    if set(ledger) - by_run.keys():
        raise ValueError("Unmatched human-work entries")
    for name, events in ledger.items():
        r = by_run[name]
        vsdx = args.results.parent / name / "drawing.vsdx"
        gate = read(vsdx.with_suffix(".validation.json"))["deliveryGate"]
        if digest(vsdx) != gate["sha256"] or gate["sha256"] != r["fileSha256"]:
            raise ValueError("Changed file requires full verification and a new measured run")
        seconds = manual_time(events, gate["sha256"])
        if events and datetime.fromisoformat(events[-1]["ended"]) > datetime.fromisoformat(r["startedUtc"]):
            raise ValueError("These manual work intervals must precede this final verified generation")
        r["manualInterventions"], r["manualWork"] = len(events), events
        r["seconds"] = time_fields(r["seconds"]["T_generation"], gate, seconds, True, r["observedEventsSeconds"])
    prior["summary"] = group_summary(prior["runs"])
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(prior, f, ensure_ascii=False, indent=2)
        f.write("\n")


def review_repair(args):
    """Review edited final bytes against the originally registered demand."""
    sys.path.insert(0, str(args.runner.resolve(strict=True).parent))
    from visio_core.delivery_review import review_files
    from visio_core.channel_analysis import analyze_vsdx

    observations = [read(path) for path in args.prior]
    ids = {r["case"] for r in observations}
    if len(ids) != 1:
        raise ValueError("Prior observations must belong to one case")
    case = next(c for c in read(args.catalog)["cases"] if c["id"] in ids)
    inputs = materials(args.catalog, case)
    intervals = []
    cumulative = 0.0
    for path, row in zip(args.prior, observations):
        original = path.parent / "drawing.vsdx"
        if row["fileSha256"] and digest(original) != row["fileSha256"]:
            raise ValueError("A referenced prior artifact has changed")
        started = datetime.fromisoformat(row["startedUtc"]).timestamp()
        elapsed = row["seconds"]["T_generation"]
        intervals.append((started, started + elapsed))
        cumulative += elapsed
    events = read(args.events)
    new_hash = digest(args.vsdx)
    manual_seconds = manual_time(events, new_hash)
    for event in events:
        intervals.append(tuple(datetime.fromisoformat(event[k]).timestamp() for k in ("started", "ended")))
    ordered = sorted(intervals)
    if any(next_start < end for (_, end), (next_start, _) in zip(ordered, ordered[1:])):
        raise ValueError("The lineage contains overlapping or duplicate measured work")
    start_wall = time.time()
    if ordered[-1][1] > start_wall:
        raise ValueError("The supplied work is not complete")
    args.output.mkdir(parents=True, exist_ok=False)
    drawing = args.output / "drawing.vsdx"
    planned = drawing.with_suffix(".planned.json")
    shutil.copyfile(args.vsdx, drawing)
    shutil.copyfile(args.planned, planned)
    source = read(inputs["source"])
    if "lanes" in inputs:
        source["lanes"] = read(inputs["lanes"])["lanes"]
    begin = time.perf_counter()
    gate = review_files(drawing, source, planned, lanes=inputs.get("lanes"), **case["options"])
    review_duration = time.perf_counter() - begin
    reviewed_at = time.time()
    if gate["sha256"] != new_hash or digest(drawing) != new_hash:
        raise ValueError("The complete gate does not match the revised final file")
    channels = analyze_vsdx(drawing, source)
    if channels["source"]["sha256"] != new_hash:
        raise ValueError("Channel analysis and final file differ")
    write(args.output / "channels.json", channels)
    write(args.output / "delivery-gate.json", gate)
    # The manual revision's first verified event is the completed final-file review.
    origin = ordered[0][0]
    final_offset = round(reviewed_at - origin, 4)
    result = {
        "case": case["id"], "sourceSha256": digest(inputs["source"]), "fileSha256": new_hash,
        "priorRuns": [{"run": r["directory"], "sha256": r["fileSha256"], "generationSeconds": r["seconds"]["T_generation"]}
                      for r in observations],
        "manualWork": events, "manualInterventions": len(events), "finalReviewSeconds": round(review_duration, 4),
        "gateStatus": gate["status"], "metrics": gate["metrics"], "channels": channels["summary"],
        "seconds": time_fields(round(cumulative + review_duration, 4), gate, manual_seconds, True,
                               {"candidateReady": final_offset, "gatePassed": final_offset}),
    }
    write(args.output / "revision.json", result)
    return result


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["review-repair"]:
        parser = argparse.ArgumentParser(description="Fully verify a revised file against the fixed original demand")
        for name in ("runner", "catalog", "vsdx", "planned", "events", "output"):
            parser.add_argument("--" + name, type=Path, required=True)
        parser.add_argument("--prior", type=Path, action="append", required=True, help="Measured observation.json")
        return review_repair(parser.parse_args(argv[1:]))
    if argv[:1] == ["record-manual"]:
        parser = argparse.ArgumentParser(description="Attach timed upstream human repairs to their verified final output")
        parser.add_argument("results", type=Path)
        parser.add_argument("events", type=Path)
        parser.add_argument("output", type=Path)
        return register_manual(parser.parse_args(argv[1:]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner", required=True, type=Path, help="Installed Skill scripts/run.py")
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="New directory for this benchmark")
    parser.add_argument("--case", action="append", help="Restrict to specific catalog case IDs")
    args = parser.parse_args(argv)
    catalog_path, runner = args.catalog.resolve(), args.runner.resolve(strict=True)
    sys.path.insert(0, str(runner.parent))
    catalog = read(catalog_path)
    cases = catalog["cases"]
    if args.case:
        names = {c["id"] for c in cases}
        if set(args.case) - names:
            parser.error("Unknown case IDs")
        cases = [c for c in cases if c["id"] in args.case]
    frozen = {c["id"]: materials(catalog_path, c) for c in cases}
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    for case in cases:
        for number in range(1, case["repeats"] + 1):
            directory = output / f"{case['id']}-{number:02d}"
            row = replay(runner, case, frozen[case["id"]], directory)
            rows.append(row)
            print(directory.name, row["generationStatus"], row["gateStatus"], row["seconds"], flush=True)
    write(output / "results.json", {
        "catalogSha256": digest(catalog_path), "python": sys.version, "platform": platform.platform(),
        "runnerSha256": digest(runner), "runs": rows, "summary": group_summary(rows),
        "unavailable": catalog.get("unavailable", []),
    })


if __name__ == "__main__":
    main()
