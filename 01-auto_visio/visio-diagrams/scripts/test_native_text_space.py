"""Protect the Visio line-end allowance on automatic and fixed label frames."""
import os
import unittest

from visio_core.edge_labels import fit_fixed_label, measure_label
from visio_core.delivery_gate import _Checks, _readability
from visio_core.errors import GenerationError
from visio_core.intent_layout import frame_group
from visio_core.text_layout import TEXT_MARGIN, WindowsFont, wrap_text


@unittest.skipUnless(os.name == "nt", "Requires installed Windows fonts and GDI")
class NativeTextSpaceTests(unittest.TestCase):
    def test_visual_group_titles_reserve_native_line_end_inside_the_group(self):
        for family in ("SimSun", "Microsoft YaHei"):
            with WindowsFont(family) as font:
                for title in ("中心区域", "站点甲", "站点乙", "站点丙", "站点丁", "Mixed API 文字"):
                    with self.subTest(family=family, title=title):
                        nodes = {"item": {"id":"item", "x":2., "y":3., "w":2., "h":.6}}
                        group = frame_group({"id":"group", "title":title, "members":["item"]}, nodes, font)
                        frame = group["_textFrame"]
                        required = max(font.measure(line, 11, True)[0] for line in group["text"].split("\n"))
                        required += 2*TEXT_MARGIN + font.measure(" ", 11, True)[0]
                        self.assertGreaterEqual(frame["w"], required)
                        self.assertLessEqual(frame["x"] + frame["w"], group["x"] + group["w"])
                        self.assertLessEqual(frame["y"] + frame["h"], nodes["item"]["y"])

    def test_group_minimum_width_includes_native_line_end_for_narrow_members(self):
        with WindowsFont("SimSun") as font:
            nodes = {"item": {"id":"item", "x":2., "y":3., "w":.18, "h":.6}}
            group = frame_group({"id":"small", "title":"甲乙", "members":["item"]}, nodes, font)
            self.assertEqual(group["text"].replace("\n", ""), "甲乙")
            self.assertLessEqual(group["_textFrame"]["w"], group["w"])
            self.assertLessEqual(group["_textFrame"]["x"] + group["_textFrame"]["w"], group["x"] + group["w"])

    def test_native_composition_gate_still_rejects_actual_group_overflow(self):
        scene = {"page":{"width":5.,"height":5.}, "fontFamily":"SimSun", "nodes":[], "edges":[]}
        for required, expected in ((.780, "FAIL"), (.730, "PASS")):
            with self.subTest(native_composed_width=required):
                reading = {"availableWidthIn":.740, "availableHeightIn":.3,
                           "composedWidthIn":required, "composedHeightIn":.2, "unwrappedHeightIn":.2}
                native = {"reopened":{"textComposition":{"group_example":reading}}}
                checks, metrics = _Checks(), {}
                _readability(checks, scene, {}, native, metrics, None, None, None, {})
                self.assertEqual(checks.rows["G3.2"]["status"], expected)
                self.assertEqual(any(x["code"] == "NATIVE_TEXT_OVERFLOW" for x in checks.defects), expected == "FAIL")

    def test_measured_variants_reserve_one_space_per_line_at_the_selected_style(self):
        with WindowsFont("Microsoft YaHei") as font:
            for text, pt, bold in (("是", 10, False), ("重试", 10, False), ("Please retry", 8, True),
                                   ("批次 A2，完成 99%！", 14, False), ("字段 1\nAPI #2", 18, True),
                                   ("长文本可换行，保留所有内容 0123456789", 11, False)):
                edge = {"id":"sample", "text":text, "fontSize":pt, "bold":bold}
                with self.subTest(text=text):
                    for variant in measure_label(edge, font):
                        lines = variant["text"]
                        self.assertEqual(lines.replace("\n", ""), text.replace("\n", ""))
                        glyph_frame = wrap_text(font, lines, pt, bold, float("inf"), "sample")
                        self.assertAlmostEqual(variant["width"] - glyph_frame["width"],
                                               font.measure(" ", pt, bold)[0])
                        self.assertAlmostEqual(variant["height"], glyph_frame["height"])

    def test_fixed_frames_report_insufficient_space_and_preserve_authored_rectangle(self):
        with WindowsFont("Microsoft YaHei") as font:
            # 0.256 in is the original failing single-glyph frame at 10 pt.
            for width, height, error in ((.256, .3, "TEXT_TOO_WIDE"), (.31, .15, "TEXT_TOO_TALL"),
                                          (.31, .30, None)):
                edge = {"id":"sample", "text":"是", "fontSize":10, "label":{"w":width, "h":height}}
                with self.subTest(width=width, height=height):
                    if error:
                        with self.assertRaises(GenerationError) as caught:
                            fit_fixed_label(font, edge)
                        self.assertEqual(caught.exception.diagnostic["code"], error)
                    else:
                        fit_fixed_label(font, edge)
                    self.assertEqual(edge["text"], "是")
                    self.assertEqual(edge["label"], {"w":width, "h":height})

    def test_low_gdi_line_height_respects_visio_paragraph_spacing(self):
        with WindowsFont("Arial") as font:
            edge = {"id":"steps", "text":"End\nRetry\nOK", "fontSize":18}
            pitch = 1.2 * 18 / 72
            self.assertLess(font.measure("End", 18, False)[1], pitch)
            layout = measure_label(edge, font)[0]
            self.assertEqual(layout["lineHeight"], pitch)
            self.assertAlmostEqual(layout["height"], 3 * pitch + .05)
            edge["label"] = {"w":1.8, "h":layout["height"] - .01}
            with self.assertRaises(GenerationError) as caught:
                fit_fixed_label(font, edge)
            self.assertEqual(caught.exception.diagnostic["code"], "TEXT_TOO_TALL")


if __name__ == "__main__":
    unittest.main()
