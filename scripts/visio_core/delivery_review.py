"""Final-file quality review and the production adapter to desktop Visio."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic

from .delivery_gate import _attest_native, evaluate_delivery


def _open_owned_process(pid):
    """Use the Windows API directly; the standard core deliberately runs -S."""
    import ctypes
    from ctypes import wintypes
    from datetime import datetime, timedelta, timezone
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.TerminateProcess.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x100001 | 0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())

    class OwnedProcess:
        def creation(self):
            values = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(v) for v in values)):
                raise ctypes.WinError(ctypes.get_last_error())
            ticks = (values[0].dwHighDateTime << 32) | values[0].dwLowDateTime
            # pywin32 records CreationTime at millisecond precision, in UTC.
            return (datetime(1601, 1, 1, tzinfo=timezone.utc) +
                    timedelta(milliseconds=ticks // 10000)).isoformat()

        def exited(self, timeout_ms):
            result = kernel.WaitForSingleObject(handle, timeout_ms)
            if result == 0xffffffff:
                raise ctypes.WinError(ctypes.get_last_error())
            return result == 0

        def terminate(self):
            if not kernel.TerminateProcess(handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())

        def close(self):
            kernel.CloseHandle(handle)

    return OwnedProcess()


def _owned_visio_cleanup(owner_path, worker_pid, deadline, clock):
    """Close only the exact DispatchEx process registered by this worker."""
    if not owner_path.is_file():
        return {"status": "UNKNOWN", "reason": "OWNERSHIP_RECORD_MISSING"}
    try:
        owner = json.loads(owner_path.read_text(encoding="utf-8"))
        if (owner.get("workerPid") != worker_pid or not owner.get("owned")
                or owner.get("origin") != "DispatchEx Visio.InvisibleApp"):
            return {"status": "UNKNOWN", "reason": "OWNERSHIP_NOT_PROVEN", "record": owner}
        try:
            handle = _open_owned_process(int(owner["pid"]))
        except Exception as error:
            if getattr(error, 'winerror', None) == 87:
                return {"status": "PASS", "pid": owner['pid'], "alreadyExited": True}
            raise
        try:
            actual = handle.creation()
            if actual != owner.get('created'):
                return {"status": "PASS", "pid": owner['pid'], "originalExited": True,
                        "reusedPidLeftUntouched": True}
            if handle.exited(0):
                return {"status": "PASS", "pid": owner['pid'], "alreadyExited": True}
            handle.terminate()
            timeout_ms = max(0, int((deadline - clock() - .2) * 1000))
            exited = handle.exited(timeout_ms)
            return {"status": "PASS" if exited else "INCOMPLETE", "pid": owner['pid'],
                    "forcedTermination": True, "exitConfirmed": exited}
        finally:
            handle.close()
    except Exception as error:
        return {"status": "INCOMPLETE", "reason": "OWNED_PROCESS_CLEANUP_FAILED", "error": str(error)}


def _native_process(command, folder, *, deadline=None, clock=monotonic):
    """Bound waiting, termination and result collection by one absolute deadline."""
    started = clock()
    # Standalone supplementary validation retains its old limit. Generation
    # supplies its existing absolute deadline and never starts another budget.
    terminal = deadline if deadline is not None else started + 120.
    available = terminal - started
    info = {"deadline": terminal, "remainingAtStartSeconds": max(0., available)}
    if available < 5.:
        return {"status": "UNKNOWN", "scope": "Desktop Visio COM", "errorCode": "TIME_LIMIT",
                "stage": "native-not-started", "error": "Insufficient remaining time for native work and cleanup",
                "process": info, "cleanup": {"status": "PASS", "started": False}}
    folder = Path(folder)
    owner_path, native_path = folder / 'owner.json', folder / 'native.json'
    command = [*command, '--deadline', str(terminal), '--owner-path', str(owner_path),
               '--report', str(native_path), '--evidence-dir', str(folder),
               '--preview-path', str(folder / 'native-preview.png'),
               '--roundtrip-path', str(folder / 'roundtrip.vsdx')]
    environment = dict(os.environ, TEMP=str(folder), TMP=str(folder))
    process = None
    timed_out = False
    problem = None
    with (folder.joinpath('worker.stdout.txt').open('wb') as out,
          folder.joinpath('worker.stderr.txt').open('wb') as err):
        try:
            process = subprocess.Popen(command, stdout=out, stderr=err, env=environment)
            info['pid'] = process.pid
            info['waitLimitSeconds'] = max(0., terminal - clock() - 2.)
            process.wait(timeout=info['waitLimitSeconds'])
        except subprocess.TimeoutExpired:
            timed_out = True
        except Exception as error:
            problem = str(error)
        finally:
            if process is not None and process.poll() is None:
                try:
                    process.kill()
                    process.wait(timeout=max(0., terminal - clock() - 1.))
                except Exception as error:
                    problem = 'Worker cleanup: ' + str(error)
    cleanup = {"status": "PASS", "workerExited": process is None or process.poll() is not None}
    if not cleanup['workerExited']:
        cleanup['status'] = 'INCOMPLETE'
    if process is not None and owner_path.is_file():
        cleanup['visio'] = _owned_visio_cleanup(owner_path, process.pid, terminal, clock)
        if cleanup['visio']['status'] != 'PASS':
            cleanup['status'] = 'INCOMPLETE'
    elif process is not None and (timed_out or problem):
        cleanup.update(status='INCOMPLETE', visio={"status":"UNKNOWN", "reason":"OWNERSHIP_RECORD_MISSING"})
    try:
        receipt = json.loads(native_path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        try:
            receipt = json.loads(folder.joinpath('worker.stdout.txt').read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            receipt = {"status": "UNKNOWN", "scope": "Desktop Visio COM", "stage":"native-result"}
            problem = problem or 'Native worker did not produce a complete result'
    if timed_out or clock() >= terminal:
        receipt.update(status='UNKNOWN', errorCode='TIME_LIMIT', error='Native validation exceeded its remaining work allowance')
    elif problem or cleanup['status'] != 'PASS':
        receipt.update(status='UNKNOWN', errorCode='NATIVE_PROCESS_INCOMPLETE',
                       error=problem or 'Native process cleanup was not confirmed')
    elif process is not None and process.returncode != 0 and receipt.get('status') == 'PASS':
        receipt.update(status='UNKNOWN', errorCode='NATIVE_PROCESS_FAILED', error='Native worker exited unsuccessfully')
    info.update(exitCode=process.returncode if process else None, elapsedSeconds=clock()-started,
                remainingAtReturnSeconds=max(0., terminal-clock()), timedOut=timed_out)
    receipt.update(process=info, cleanup=cleanup)
    native_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    return receipt


def _lane_geometry(scene):
    """Express final planned native lane frames in the validator's top-down coordinates."""
    rows = scene["swimlanes"]
    height = scene["page"]["height"]
    vertical = rows[0]["orientation"] == "vertical"
    first = rows[0]
    if vertical:
        spec = {"top": height - first["frameIn"][3], "bottom": height - first["frameIn"][1],
                "headerBottom": height - first["headingFrameIn"][1]}
    else:
        spec = {"left": first["frameIn"][0], "right": first["frameIn"][2], "headerRight": first["headingFrameIn"][2]}
    lanes = []
    for row in rows:
        left, bottom, right, top = row["frameIn"]
        limits = dict(left=left, right=right) if vertical else dict(top=height-top, bottom=height-bottom)
        lanes.append({**limits, "id": row["id"], "members": row["members"], "title": row["title"]})
    return dict(spec, orientation=first["orientation"], lanes=lanes)


def review_files(vsdx, source, scene_path, *, lanes=None, minimum_pt=None,
                 target_width_mm=None, target_height_mm=None, desktop=True, color_fill="spec",
                 legacy_com=False, deadline=None, clock=monotonic, evidence_dir=None):
    """Evaluate the actual output. Only the validator started here supplies native evidence."""
    scene_path = Path(scene_path)
    scene = json.loads(scene_path.read_bytes().decode("utf-8-sig"))
    if lanes:
        lane_spec = json.loads(Path(lanes).read_bytes().decode("utf-8-sig"))
        source = dict(source, lanes=lane_spec)
    evidence = {}

    def validate(path):
        program = Path(__file__).resolve().parent.parent / "validate-vsdx.py"
        cmd = [sys.executable, "-E", "-B", "-X", "utf8", str(program),
               "--vsdx", str(path), "--planned", str(scene_path)]
        if scene.get("nodes") and not scene.get("edges"):
            cmd.extend(["--move-node", scene["nodes"][0]["id"]])
        try:
            from contextlib import nullcontext
            if evidence_dir is not None:
                Path(evidence_dir).mkdir(parents=True, exist_ok=False)
            context = (nullcontext(str(Path(evidence_dir).resolve())) if evidence_dir is not None
                       else tempfile.TemporaryDirectory(prefix="gate-native-"))
            with context as folder:
                if scene.get("swimlanes"):
                    geometry = Path(folder) / "lanes.json"
                    geometry.write_text(json.dumps(_lane_geometry(scene)), encoding="utf-8")
                    cmd.extend(["--swimlanes", str(geometry)])
                receipt = _native_process(cmd, folder, deadline=deadline, clock=clock)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            receipt = {"status": "UNKNOWN", "scope": "Desktop Visio COM", "error": str(exc)}
        evidence.update(receipt)
        return _attest_native(receipt)

    result = evaluate_delivery(vsdx, source, scene, native=validate if desktop and not legacy_com else None,
                               minimum_pt=minimum_pt, target_width_mm=target_width_mm,
                               target_height_mm=target_height_mm, color_fill=color_fill, legacy_com=legacy_com)
    result["constraints"] = {"min_font_pt": minimum_pt, "target_width_mm": target_width_mm,
                             "target_height_mm": target_height_mm, "color_fill": color_fill}
    if evidence:
        result["nativeEvidence"] = evidence
    return result


def _review_options(args, source, scene_path):
    """Bind a supplementary check to its authored inputs and original display constraints."""
    existing = json.loads(args.vsdx.with_suffix(".validation.json").read_bytes().decode("utf-8-sig"))
    identity = existing.get("identity", {})
    expected = existing.get("inputSha256") or identity.get("inputSha256")
    raw_input = args.input.read_bytes()
    if identity.get("inputEncoding") == "canonical-json":
        raw_input = json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if not expected or hashlib.sha256(raw_input).hexdigest() != expected:
        raise ValueError("The original input does not match the generation receipt")
    if hashlib.sha256(scene_path.read_bytes()).hexdigest() != existing.get("hashes", {}).get("scene"):
        raise ValueError("The expected scene does not match the generation receipt")
    lane_hash = existing.get("laneSpecSha256")
    if lane_hash and (not args.lanes or hashlib.sha256(args.lanes.read_bytes()).hexdigest() != lane_hash):
        raise ValueError("Recheck requires the original separate swimlane input")
    constraints = existing.get("deliveryGate", {}).get("constraints", {})
    options = {}
    for key in ("min_font_pt", "target_width_mm", "target_height_mm", "color_fill"):
        requested, saved = getattr(args, key), constraints.get(key)
        if requested is not None and key in constraints and requested != saved:
            raise ValueError("The requested review changes the original delivery constraint " + key)
        value = saved if requested is None else requested
        options["minimum_pt" if key == "min_font_pt" else key] = value
    options["color_fill"] = options["color_fill"] or "spec"
    if existing.get("backend") == "com":
        if hashlib.sha256(args.vsdx.read_bytes()).hexdigest() != existing.get("hashes", {}).get("vsdx"):
            raise ValueError("The legacy writer identity is unverified for the changed file")
        options["legacy_com"] = True
    return options


def split_review(source, specs, gates, pins):
    """Reconnect paired references and compare the projected pages to original business relations."""
    nodes = Counter()
    edges = Counter()
    originals = {item["id"]: item for item in source["nodes"]}
    actual_nodes = {}
    actual_edges = {}
    problems = []
    group_members = set()
    lanes = set()
    pin_nodes = {(p[k], prefix + p["pinId"]) for p in pins
                 for k, prefix in (("fromPage", "pin_out_"), ("toPage", "pin_in_"))}
    def group_key(group):
        return group["id"], group.get("title", "").removesuffix("（续）")

    for page, spec in enumerate(specs, 1):
        for group in spec.get("layout", {}).get("groups", []):
            group_members.update((*group_key(group), m) for m in group["members"])
        for lane in spec.get("lanes", []):
            lanes.update((lane["id"], lane["title"], m) for m in lane["members"] if (page, m) not in pin_nodes)
        for node in spec["nodes"]:
            key = (page, node["id"])
            if key in actual_nodes:
                problems.append({"duplicate": key})
            actual_nodes[key] = node
            nodes[node["id"]] += 1
            authored = originals.get(node["id"])
            if authored:
                expected_text = "\n".join(filter(None, (authored.get("text"), authored.get("detail"))))
                actual_text = "\n".join(filter(None, (node.get("text"), node.get("detail"))))
                if authored.get("kind") == "container" and actual_text == expected_text + "（续）":
                    actual_text = expected_text
                if (actual_text != expected_text or node.get("parent") != authored.get("parent")
                        or node.get("kind", "box") != authored.get("kind", "box")):
                    problems.append({"changedNode": key})
        for edge in spec["edges"]:
            key = (page, edge["id"])
            if key in actual_edges:
                problems.append({"duplicate": key})
            actual_edges[key] = edge
    for pin in pins:
        pid, eid = pin["pinId"], pin["edgeId"]
        left, right = pin["fromPage"], pin["toPage"]
        out_node, in_node = "pin_out_" + pid, "pin_in_" + pid
        halves = [actual_edges.pop((left, eid + "__out_" + pid), {}),
                  actual_edges.pop((right, eid + "__in_" + pid), {})]
        for page, nid in ((left, out_node), (right, in_node)):
            if actual_nodes.get((page, nid), {}).get("text") != pid:
                problems.append({"pin": pid, "page": page})
            nodes[nid] -= 1
        if halves[0].get("to") != out_node or halves[1].get("from") != in_node:
            problems.append({"brokenPin": pid})
        edges[eid, halves[0].get("from"), halves[1].get("to"), halves[0].get("text", "")] += 1
    for edge in actual_edges.values():
        edges[edge["id"], edge["from"], edge["to"], edge.get("text", "")] += 1
    expected = Counter((e["id"], e["from"], e["to"], e.get("text", "")) for e in source["edges"])
    original_groups = {(*group_key(g), m) for g in source.get("layout", {}).get("groups", []) for m in g["members"]}
    original_lanes = {(g["id"], g["title"], m) for g in source.get("lanes", []) for m in g["members"]}
    for label, wanted, seen in (("groupMembers", original_groups, group_members), ("laneMembers", original_lanes, lanes)):
        if wanted != seen:
            problems.append({label: {"missing": sorted(wanted - seen), "extra": sorted(seen - wanted)}})
    for key in nodes.keys() | originals.keys():
        # A container can be repeated on each of its continuation sheets.
        valid = nodes[key] >= 1 if originals.get(key, {}).get("kind") == "container" else nodes[key] == int(key in originals)
        if not valid:
            problems.append({"node": key, "copies": nodes[key]})
    for key in sorted(expected.keys() | edges.keys(), key=repr):
        if expected[key] != edges[key]:
            problems.append({"edge": key, "expected": expected[key], "actual": edges[key]})
    statuses = [g["status"] for g in gates]
    status = ("FAIL" if problems or "FAIL" in statuses else
              "PASS" if len(gates) == len(specs) >= 2 and all(s == "PASS" for s in statuses) else "UNKNOWN")
    return {"version": gates[0]["version"] if gates else None, "status": status, "deliverable": status == "PASS",
            "decision": {"PASS": "ACCEPT", "UNKNOWN": "VERIFY", "FAIL": "REPAIR"}[status],
            "projectionDefects": problems,
            "parts": [{"page": i, "sha256": g["sha256"], "status": g["status"]}
                      for i, g in enumerate(gates, 1)]}


def gate_main(argv):
    import argparse
    parser = argparse.ArgumentParser(description="Recheck one final drawing, including actual Visio editing.")
    parser.add_argument("input", type=Path)
    parser.add_argument("vsdx", type=Path)
    parser.add_argument("--planned", type=Path)
    parser.add_argument("--lanes", type=Path)
    parser.add_argument("--min-font-pt", type=float)
    parser.add_argument("--target-width-mm", type=float)
    parser.add_argument("--target-height-mm", type=float)
    parser.add_argument("--color-fill", choices=("spec","on","off"))
    args = parser.parse_args(argv)
    from .contracts import load
    from .errors import GenerationError
    try:
        scene_path = args.planned or args.vsdx.with_suffix(".planned.json")
        source = load(args.input)
        result = review_files(args.vsdx, source, scene_path, lanes=args.lanes,
                              **_review_options(args, source, scene_path))
    except (GenerationError, OSError, ValueError, KeyError) as exc:
        result = {"status": "UNKNOWN", "deliverable": False, "decision": "VERIFY", "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "PASS" else 1
