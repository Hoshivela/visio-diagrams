import copy
import json
import math
import tempfile
import shutil
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from render_native import render
from vsdx_writer import STENCIL
from visio_core import GenerationConfig, generate
from visio_core.errors import GenerationError
from visio_core.package_check import check_package
from visio_core.preview import check_preview

ROOT = Path(__file__).resolve().parent.parent
NS = {'v': 'http://schemas.microsoft.com/office/visio/2012/main'}
SVG = '{http://www.w3.org/2000/svg}'


def color_request(mode):
    nodes = [{"id": f"n{i}", "text": f"步骤{i}", "size": {"width": 1.45, "height": .86}} for i in range(4)]
    if mode == "positioned":
        for i, node in enumerate(nodes):
            node["position"] = {"x": 2., "y": 1. + 1.6 * i}
    edges = [{"id": f"e{i}", "from": f"n{i}", "to": f"n{i + 1}",
              "fromPort": "bottom", "toPort": "top"} for i in range(3)]
    edges[2].update(text="复测", dashed=True)
    return {"schema": "visio.diagram/1.0", "layout": {"mode": mode, "direction": "down"},
            "nodes": nodes, "edges": edges}


class EdgeColorInputTests(unittest.TestCase):
    def test_invalid_color_reports_field_and_leaves_no_output(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "diagram.vsdx"
            for mode in ("intent", "positioned"):
                for color in (None, 123456, "green", "2E8B57", "#2E8", "#zzz057", "#2E8B57\n"):
                    with self.subTest(mode=mode, color=color):
                        spec = color_request(mode)
                        spec["edges"][1]["lineColor"] = color
                        result = generate(spec, output)
                        self.assertEqual(result["status"], "FAILED")
                        diagnostic = result["diagnostics"][-1]
                        self.assertEqual(diagnostic["code"], "INVALID_LINE_COLOR")
                        self.assertEqual(diagnostic["path"], "$.edges[1].lineColor")
                        self.assertEqual(list(output.parent.iterdir()), [])


@unittest.skipUnless(Path(STENCIL).is_file(), 'Requires local basic flowchart stencil resource, not Visio COM')
class NativeEntryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.out = Path(self.temp.name)/'output.vsdx'

    def fixture(self, name):
        return json.loads((ROOT/'assets'/f'{name}.json').read_text(encoding='utf-8-sig'))

    def package(self):
        with zipfile.ZipFile(self.out) as package:
            return ET.fromstring(package.read('visio/pages/page1.xml'))

    def test_supported_planner_paths(self):
        for name in ('k8s-activity-example','folded-flow-example','local-adjust-example',
                     'grouped-example','layout-optimized-example','manual-route-example'):
            with self.subTest(name=name):
                report = render(self.fixture(name), self.out.with_name(name+'.vsdx'))
                self.assertEqual(report['structure']['status'], 'PASS')
                self.assertEqual(report['unplannedEdges'], 0)
                self.assertEqual(report['visioAcceptance'], 'NOT_RUN')
                self.assertEqual(report['visualReview'], 'NOT_RUN')
                self.assertIsNone(report['png'])

    def test_fractional_glue_matches_route_coordinates(self):
        render(self.fixture('grouped-example'), self.out)
        plan = json.loads(self.out.with_suffix('.planned.json').read_text(encoding='utf-8'))
        page = self.package()
        shapes = {s.get('NameU'): s for s in page.findall('v:Shapes/v:Shape', NS)}
        seen_fraction = False
        for i, edge in enumerate(plan['edges'], 1):
            for end, cell in (('from', 'BeginX'), ('to', 'EndX')):
                conn = next(c for c in page.findall('v:Connects/v:Connect', NS)
                            if c.get('FromSheet') == shapes[f'edge_{i}'].get('ID') and c.get('FromCell') == cell)
                row_index = int(conn.get('ToCell').split('X')[1])-1
                node = shapes['node_'+edge[end]]
                row = next(r for r in node.findall("v:Section[@N='Connection']/v:Row", NS)
                           if int(r.get('IX')) == row_index)
                cells = {c.get('N'): float(c.get('V')) for c in row.findall('v:Cell', NS) if c.get('N') in ('X','Y')}
                data = next(n for n in plan['nodes'] if n['id'] == edge[end])
                expected = edge['routePoints'][0 if end == 'from' else -1]
                self.assertAlmostEqual(data['x']+cells['X'], expected[0], places=7)
                self.assertAlmostEqual(data['y']+data['h']-cells['Y'], expected[1], places=7)
                if edge.get(end+'Fraction', .5) != .5:
                    seen_fraction = True
                    self.assertGreaterEqual(row_index, 4)
        self.assertTrue(seen_fraction)

    def test_monochrome_preserves_font_sizes(self):
        spec = self.fixture('grouped-example')
        original = copy.deepcopy(spec)
        render(spec, self.out, 'off')
        self.assertEqual(spec, original)
        page = self.package()
        for node in spec['nodes']:
            shape = next(s for s in page.findall('v:Shapes/v:Shape', NS) if s.get('NameU') == 'node_'+node['id'])
            cells = {c.get('N'): c.get('V') for c in shape.findall('v:Cell', NS)}
            self.assertEqual(cells['FillForegnd'], '#FFFFFF')
            size = shape.find("v:Section[@N='Character']/v:Row/v:Cell[@N='Size']", NS)
            self.assertAlmostEqual(float(size.get('V'))*72, node.get('fontSize', 11), places=6)

    def test_existing_target_not_overwritten(self):
        self.out.write_bytes(b'keep this file')
        with self.assertRaises(FileExistsError):
            render(self.fixture('grouped-example'), self.out)
        self.assertEqual(self.out.read_bytes(), b'keep this file')
        self.assertFalse(self.out.with_suffix('.planned.json').exists())

    def test_native_print_metadata_is_checked_after_serialization(self):
        source = {"schema": "visio.diagram/1.0", "page": {"paperOrientation": "portrait"}, "layout": {"mode": "intent"},
                  "nodes": [{"id":"task","text":"检查页面"}], "edges":[]}
        render(source, self.out)
        scene = json.loads(self.out.with_suffix(".planned.json").read_bytes())
        self.assertEqual(scene["page_fit"]["tier"], "A4_PORTRAIT")
        altered = self.out.with_name("altered.vsdx")
        part = "visio/pages/pages.xml"
        with zipfile.ZipFile(self.out) as original, zipfile.ZipFile(altered, "x") as copy_of:
            for item in original.infolist():
                data = original.read(item)
                if item.filename == part:
                    xml = ET.fromstring(data)
                    setting = xml.find("v:Page/v:PageSheet/v:Cell[@N='ScaleX']", NS)
                    self.assertEqual(float(setting.get("V")), 1.)
                    setting.set("V", "0.90")
                    data = ET.tostring(xml, encoding="utf-8")
                copy_of.writestr(item, data)
        with self.assertRaises(GenerationError) as caught:
            check_package(altered, scene)
        self.assertEqual(caught.exception.diagnostic["path"], "ScaleX")

    def test_edge_colors_match_vsdx_and_svg_without_changing_routes(self):
        config = GenerationConfig(time_budget_seconds=12.)
        colors = ("#404040", "#2E8B57", "#E8821C")
        for mode in ("intent", "positioned"):
            with self.subTest(mode=mode):
                spec = color_request(mode)
                plain = self.out.with_name(f"{mode}-plain.vsdx")
                report = generate(spec, plain, config=config)
                self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
                baseline = json.loads(plain.with_suffix(".planned.json").read_bytes())
                spec["edges"][1]["lineColor"] = "#2e8b57"
                spec["edges"][2]["lineColor"] = "#e8821c"
                self.out = self.out.with_name(f"{mode}-color.vsdx")
                report = generate(spec, self.out, config=config)
                self.assertEqual(report["status"], "GENERATED", report.get("diagnostics"))
                self.assertEqual(report["checks"]["svg"]["status"], "PASS")
                scene = json.loads(self.out.with_suffix(".planned.json").read_bytes())
                self.assertEqual(scene["nodes"], baseline["nodes"])
                self.assertEqual(scene["page"], baseline["page"])
                self.assertEqual([{k: v for k, v in e.items() if k != "lineColor"} for e in scene["edges"]],
                                 baseline["edges"])
                self.assertNotIn("lineColor", scene["edges"][0])
                self.assertEqual([e["lineColor"] for e in scene["edges"][1:]], list(colors[1:]))

                page = self.package()
                preview = self.out.with_suffix(".svg")
                svg = ET.parse(preview).getroot()
                for i, color in enumerate(colors):
                    shape = page.find(f"v:Shapes/v:Shape[@NameU='edge_{i + 1}']", NS)
                    data = {cell.get("N"): cell.get("V") for cell in shape.findall("v:Cell", NS)}
                    self.assertEqual(data["LineColor"], color)
                    self.assertEqual(data["LinePattern"], "2" if i == 2 else "1")
                    self.assertEqual(data["EndArrow"], "4")
                    self.assertAlmostEqual(float(data["LineWeight"]) * 72, .75)
                    group = svg.find(f"{SVG}g[@data-edge='e{i}']")
                    line = group.find(f"{SVG}polyline")
                    self.assertEqual(line.get("stroke"), color)
                    self.assertEqual(line.get("stroke-dasharray"), ".075 .04" if i == 2 else None)
                    identity = line.get("marker-end").removeprefix("url(#").removesuffix(")")
                    marker = svg.find(f"{SVG}defs/{SVG}marker[@id='{identity}']")
                    self.assertEqual(marker.find(f"{SVG}path").get("fill"), color)
                    self.assertAlmostEqual(float(marker.get("markerWidth")), .12)
                    if i == 2:
                        self.assertIsNone(group.find(f"{SVG}text").get("fill"))
                        label = page.find("v:Shapes/v:Shape[@NameU='edge_label_3']", NS)
                        label_color = label.find("v:Section[@N='Character']/v:Row/v:Cell[@N='Color']", NS)
                        self.assertEqual(label_color.get("V"), "#000000")

                wrong = copy.deepcopy(scene)
                wrong["edges"][1]["lineColor"] = "#000000"
                with self.assertRaises(GenerationError) as vsdx_error:
                    check_package(self.out, wrong)
                self.assertEqual(vsdx_error.exception.diagnostic["path"], "edge_2.lineColor")
                svg.find(f"{SVG}defs/{SVG}marker[@id='arrow-e8821c']/{SVG}path").set("fill", "#000000")
                tampered = self.out.with_name(f"{mode}-bad-arrow.svg")
                ET.ElementTree(svg).write(tampered, encoding="utf-8")
                with self.assertRaises(GenerationError) as svg_error:
                    check_preview(tampered, scene)
                self.assertEqual(svg_error.exception.diagnostic["path"], "edge e2")

    def test_bad_input_leaves_no_deliverable(self):
        for failure in ('duplicate', 'unsupported', 'nonfinite', 'missing-stencil', 'bad-route'):
            with self.subTest(failure=failure):
                spec = self.fixture('manual-route-example')
                stencil = None
                if failure == 'duplicate': spec['nodes'].append(copy.deepcopy(spec['nodes'][0]))
                if failure == 'unsupported': spec['nodes'][0]['master'] = 'Database'
                if failure == 'nonfinite': spec['nodes'][0]['w'] = float('nan')
                if failure == 'missing-stencil': stencil = str(self.out.parent/'missing.vssx')
                if failure == 'bad-route':
                    spec.pop('localLayout', None)
                    spec['edges'][0]['routePoints'] = [[.1,.1],[.2,.2]]
                with self.assertRaises((ValueError, OSError)):
                    render(spec, self.out, stencil=stencil)
                self.assertEqual(list(self.out.parent.iterdir()), [])

    def test_source_document_metadata_and_thumbnail_not_inherited(self):
        render(self.fixture('grouped-example'), self.out)
        with zipfile.ZipFile(self.out) as package:
            self.assertFalse(any(name.startswith('docProps/') for name in package.namelist()))
            self.assertNotIn('thumbnail', package.read('_rels/.rels').decode())

    def test_inline_labels_use_connector_frame_not_master_cache(self):
        render(self.fixture('layout-optimized-example'), self.out)
        plan = json.loads(self.out.with_suffix('.planned.json').read_text(encoding='utf-8'))
        shapes = {s.get('NameU'): s for s in self.package().findall('v:Shapes/v:Shape', NS)}
        for index, edge in enumerate(plan['edges'], 1):
            shape = shapes[f'edge_{index}']
            self.assertIsNotNone(shape.find('v:Text', NS))
            wanted = ('TxtPinX','TxtPinY','LocPinX','LocPinY','TxtHeight','TxtWidth','TxtLocPinX','PinX','PinY','Angle')
            cells = {c.get('N'): float(c.get('V')) for c in shape.findall('v:Cell', NS) if c.get('N') in wanted}
            dx = cells['TxtPinX'] - cells['LocPinX']
            dy = cells['TxtPinY'] - cells['LocPinY']
            sin, cos = math.sin(cells['Angle']), math.cos(cells['Angle'])
            box = edge['_inlineLabel']
            self.assertAlmostEqual(cells['PinX'] + dx*cos - dy*sin, box['x'] + box['w']/2, places=6)
            self.assertAlmostEqual(plan['page']['height'] - (cells['PinY'] + dx*sin + dy*cos),
                                   box['y'] + box['h']/2, places=6)
            self.assertAlmostEqual(cells['TxtHeight'], box['h'], places=6)
            self.assertAlmostEqual(cells['TxtLocPinX'], cells['TxtWidth']/2, places=6)

    def test_writer_runs_from_relocated_skill_without_source_template(self):
        relocated = self.out.parent/'relocated'
        (relocated/'scripts').mkdir(parents=True)
        shutil.copyfile(ROOT/'scripts'/'render_native.py', relocated/'scripts'/'render_native.py')
        shutil.copytree(ROOT/'scripts'/'visio_core', relocated/'scripts'/'visio_core',
                        ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copyfile(ROOT/'assets'/'grouped-example.json', relocated/'input.json')
        result = subprocess.run([sys.executable, '-E', '-s', '-B', '-X', 'utf8', str(relocated/'scripts'/'render_native.py'),
                                 str(relocated/'input.json'), str(self.out)],
                                cwd=relocated, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.out.is_file())

    def test_nested_containers_write_reciprocal_native_relationships(self):
        spec=self.fixture('nested-architecture-example')
        render(spec,self.out)
        page=self.package()
        shapes={s.get('NameU')[5:]:s for s in page.findall('v:Shapes/v:Shape',NS) if s.get('NameU','').startswith('node_')}
        for node in spec['nodes']:
            shape=shapes[node['id']]
            relation=shape.find("v:Cell[@N='Relationships']",NS)
            if node.get('parent'):
                parent_id=shapes[node['parent']].get('ID')
                self.assertIn(f'DEPENDSON(4,Sheet.{parent_id}!SheetRef())',relation.get('F'))
                parent_rel=shapes[node['parent']].find("v:Cell[@N='Relationships']",NS).get('F')
                self.assertIn(f'Sheet.{shape.get("ID")}!SheetRef()',parent_rel)
            if node.get('kind')=='container':
                marker=shape.find("v:Section[@N='User']/v:Row[@N='msvStructureType']/v:Cell[@N='Value']",NS)
                self.assertEqual(marker.get('V'),'Container')
                self.assertIsNone(shape.find('v:Shapes',NS))


if __name__ == '__main__':
    unittest.main()
