"""Replay the four archived v1.0.3 inputs with an independently extracted v1.0.4 release."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZipFile


CASES = ("gray-release", "pod-creation", "gray-release-free-direction", "pod-creation-free-direction")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def flat(value):
    return (value or "").replace("\n", "").replace("\r", "")


def native_signature(drawing, spec):
    with ZipFile(drawing) as z:
        page = ET.fromstring(z.read("visio/pages/page1.xml"))
    shapes = list(page.find("{*}Shapes"))
    names = {s.attrib["ID"]: s.attrib["NameU"] for s in shapes}
    actual, fonts = {}, {}
    for s in shapes:
        name = s.attrib["NameU"]
        text = s.find("{*}Text")
        if text is not None:
            actual[name] = flat("".join(text.itertext()))
        fonts[name] = [tuple(sorted((c.get("N"), c.get("V")) for c in row))
                       for row in s.findall("{*}Section[@N='Character']/{*}Row")]
    expected = {"diagram_title": flat(spec["page"]["title"])}
    expected.update({"node_" + n["id"]: flat(n["text"]) + flat(n.get("detail")) for n in spec["nodes"]})
    links = {}
    for i, edge in enumerate(spec["edges"], 1):
        links[f"edge_{i}", "BeginX"] = "node_" + edge["from"]
        links[f"edge_{i}", "EndX"] = "node_" + edge["to"]
        if edge.get("text"):
            expected[f"edge_label_{i}"] = flat(edge["text"])
    require(expected.items() <= actual.items(), "Missing or altered native title, node, detail or branch label")
    require(set(names.values()) == expected.keys() | {s for s, _ in links}, "Unexpected native object inventory")
    native_links = page.findall("{*}Connects/{*}Connect")
    connected = {(names[r.get("FromSheet")], r.get("FromCell")): names[r.get("ToSheet")] for r in native_links}
    require(links == connected and len(native_links) == len(links), "Missing or altered native glue")
    return fonts, len(shapes), len(links)


def read_drawing(folder, stem, spec, signature):
    vsdx = folder / (stem + ".vsdx")
    planned = folder / (stem + ".planned.json")
    report = load(folder / (stem + ".validation.json"))
    require(report["identity"]["inputSha256"] == signature, "Input hash differs from generation receipt")
    require(report["hashes"]["vsdx"] == digest(vsdx) and report["hashes"]["scene"] == digest(planned),
            "Drawing or scene hash differs from generation receipt")
    require(report["status"] == "GENERATED" and report["structure"]["status"] == "PASS", str(report["diagnostics"]))
    for check in ("scene", "vsdx"):
        require(report["checks"][check]["status"] == "PASS", f"{check} validation failed")
    scene = load(planned)
    with ZipFile(vsdx) as z:
        sheet = ET.fromstring(z.read("visio/pages/pages.xml")).find("{*}Page/{*}PageSheet")
        for axis, cell in (("width", "PageWidth"), ("height", "PageHeight")):
            physical = float(sheet.find(f"{{*}}Cell[@N='{cell}']").attrib["V"])
            require(math.isclose(scene["page"][axis], physical, rel_tol=1e-8), f"Incorrect native {cell}")
    for key, fields in (("nodes", ("id", "kind", "text", "detail", "parent", "fill")),
                        ("edges", ("id", "from", "to", "text", "role"))):
        def contents(items):
            return sorted(tuple(flat(i.get(f)) for f in fields) for i in items)
        require(contents(scene[key]) == contents(spec[key]), f"{key} did not preserve input content")
    require(report["routing"]["crossings"] == report["routing"]["overlaps"] == 0,
            "The four archived workflows must retain clean routes")
    return scene, report, native_signature(vsdx, spec)


def metrics(scene, report, bounds):
    left, top, right, bottom = bounds(scene)
    delivery = report["deliveryLayout"]
    fit = scene.get("page_fit", {})
    return {"tier": fit.get("tier"), "orientation": fit.get("orientation"),
            "content_size_in": [right-left, bottom-top],
            "page_size_in": [scene["page"]["width"], scene["page"]["height"]],
            "a4_scale_ratio": fit.get("a4_scale_ratio"), "minimumEffectivePt": delivery["minimumEffectivePt"],
            "readabilityStatus": delivery.get("readabilityStatus"), "belowTargetCount": delivery["belowTargetCount"],
            "crossings": report["routing"]["crossings"], "totalBends": report["routing"]["totalBends"],
            "anti_degradation_triggered": fit.get("anti_degradation_triggered"),
            "decision_reason": fit.get("decision_reason")}


def write_table(rows, output):
    header = ("| 用例 | 版本 | 层级 | 纸向 | 内容宽×高 (in) | 绘图页宽×高 (in) | A4 比例 | 最小有效字号 / 阅读状态 | "
              "交叉 / 转折 | 例外 / 选型理由 |")
    lines = ["# 四图页面选型对照", "", "旧版的完整内容范围按 rc8 口径从归档场景重算。旧版字号及阅读状态来自当时的"
             "展示评估，未记录的纸向、层级、打印比例和防倒退决定均用「—」标示。新版比例为程序计算值，"
             "打印与 PDF 的实测结果另见对应回执。", "", header, "|" + "---|" * 10]
    for case, row in rows.items():
        for tag in ("v1.0.3", "v1.0.4"):
            m = row[tag]
            size = lambda dims: " × ".join(f"{v:.3f}" for v in dims)
            scale = "—" if m["a4_scale_ratio"] is None else f"{m['a4_scale_ratio']:.4f}"
            reason = ("—" if m["anti_degradation_triggered"] is None else
                      ("是" if m["anti_degradation_triggered"] else "否") + " / " + m["decision_reason"])
            lines.append(f"| {case} | {tag} | {m['tier'] or '—'} | {m['orientation'] or '—'} | "
                         f"{size(m['content_size_in'])} | {size(m['page_size_in'])} | {scale} | "
                         f"{m['minimumEffectivePt']:.3f} pt / {m['readabilityStatus']} | "
                         f"{m['crossings']} / {m['totalBends']} | {reason.replace('|', '/')} |")
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


def check_examples(program, work):
    """Exercise the values presented to Skill users with the extracted public CLI."""
    cases = (
        ("font-alone", {}, ["--min-font-pt", "9"], "default_a4", None),
        ("custom-page", {"width": 13.333333, "height": 7.5}, [], "explicit_target", None),
        ("landscape-and-display", {}, ["--paper-orientation", "landscape", "--target-width-mm", "297",
                                       "--target-height-mm", "210"], "explicit_a4", "landscape"),
        ("width-alone", {}, ["--target-width-mm", "240"], "explicit_target", None),
    )
    checked = {}
    for name, page, args, source, orientation in cases:
        spec = {"schema": "visio.diagram/1.0", "page": page, "layout": {"mode": "intent"},
                "nodes": [{"id": "request", "text": "登记申请"}, {"id": "handle", "text": "办理"}],
                "edges": [{"from": "request", "to": "handle"}]}
        request, drawing = work / (name + ".json"), work / (name + ".vsdx")
        request.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        subprocess.run([sys.executable, "-E", "-s", "-S", "-B", program, request, drawing, *args],
                       cwd=work, capture_output=True, check=True, timeout=60)
        result = load(drawing.with_suffix(".validation.json"))
        fit, target = result["page_fit"], result["deliveryLayout"]["target"]
        require(result["status"] == "GENERATED" and fit["policy_source"] == source, f"{name}: wrong policy")
        if orientation:
            require(fit["orientation"] == orientation, f"{name}: paper lock was ignored")
        if name == "font-alone":
            require(target["minimumPt"] == 9, "Requested floor was ignored")
        if name == "custom-page":
            require(fit["page_size_in"] == [13.333333, 7.5] and fit["a4_scale_ratio"] is None,
                    "Custom page was overridden")
        if name == "width-alone":
            require(target["widthMm"] == 240 and target["heightMm"] is None, "Explicit width was overridden")
        checked[name] = {"args": args, "policy": source, "tier": fit["tier"], "orientation": fit["orientation"],
                         "target": target, "status": result["status"]}
    return checked


def replay(bundle, old_drawings, output):
    output.mkdir(parents=True, exist_ok=False)
    rows = {}
    with TemporaryDirectory(prefix="visio-fit-release-") as tmp:
        work = Path(tmp)
        with ZipFile(bundle) as z:
            require(z.testzip() is None, "Invalid ZIP")
            z.extractall(work)
        scripts = work / "visio-diagrams/scripts"
        sys.path.insert(0, str(scripts))
        from visio_core.page_fit import content_bounds
        env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
                   PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        for case in CASES:
            old = old_drawings / case
            source, = old.glob("*_spec.json")
            stem = source.name.replace("_spec.json", "_flow")
            spec, signature = load(source), digest(source)
            old_scene, old_report, old_native = read_drawing(old, stem, spec, signature)
            folder = work / "outputs" / case
            folder.mkdir(parents=True)
            request = folder / source.name
            shutil.copyfile(source, request)
            command = [sys.executable, "-E", "-s", "-B", "-X", "utf8",
                       scripts / "run.py", "core", request, folder / (stem + ".vsdx")]
            proc = subprocess.run(command, cwd=folder, env=env, capture_output=True, timeout=300)
            require(proc.returncode == 0, (proc.stdout + proc.stderr)[-3000:].decode("utf-8", "replace"))
            scene, report, native = read_drawing(folder, stem, spec, signature)
            require(old_native == native, "Native character formatting or object/endpoint counts changed")
            fit = report["page_fit"]
            require(scene["page_fit"] == fit, "Plan and receipt disagree")
            before, after = metrics(old_scene, old_report, content_bounds), metrics(scene, report, content_bounds)
            for key in ("page_size_in", "content_size_in"):
                require(all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(fit[key], after[key], strict=True)),
                        f"Incorrect reported {key}")
            scale = min(1, *(a/b for a, b in zip(fit["safe_area_in"], fit["page_size_in"]))) if (
                fit["tier"] == "OVERSIZED_SCALED") else 1
            require(math.isclose(scale, fit["a4_scale_ratio"], abs_tol=1e-8), "Incorrect reported A4 print ratio")
            runs = report["deliveryLayout"]["textRuns"]
            require(all(math.isclose(r["effectivePt"], r["originalPt"] * scale, abs_tol=1e-6) for r in runs),
                    "Effective type size does not match output scale")
            require(digest(request) == signature, "Fixture input modified")
            target = output / "drawings" / case
            target.parent.mkdir(exist_ok=True)
            shutil.copytree(folder, target)
            rows[case] = {"inputSha256": signature, "vsdxSha256": report["hashes"]["vsdx"],
                          "sourceStatus": report["status"], "nativeShapes": native[1], "gluedEndpoints": native[2],
                          "v1.0.3": before, "v1.0.4": after}
            print(case, fit["tier"], report["deliveryLayout"]["readabilityStatus"], flush=True)
        options = check_examples(scripts / "render_native.py", work)
    summary = {"package": bundle.name, "packageSha256": digest(bundle), "runtime": sys.version.split()[0],
               "baselineContent": "Recomputed from v1.0.3 planned scene using v1.0.4 bounds; historical reading "
                                  "metrics use the original report. Print and PDF measurement are separate.",
               "cases": rows, "documentedOptions": options}
    (output / "comparison.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    write_table(rows, output / "四图对照.md")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("bundle", type=Path)
    p.add_argument("v103_drawings", type=Path)
    p.add_argument("fresh_output", type=Path)
    args = p.parse_args()
    replay(args.bundle.resolve(), args.v103_drawings.resolve(), args.fresh_output.resolve())
