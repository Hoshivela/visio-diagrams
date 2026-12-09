"""Regression tests for word-preserving soft wraps and text frame sizing."""
from collections import Counter
import unittest

from visio_core.errors import GenerationError
from visio_core.intent_layout import frame_group, leaf_sizes
from visio_core.layout import size_node, size_positioned_node
from visio_core.text_layout import fit_node_text, text_frame, wrap_text


class FixedWidthFont:
    family = "test"

    def measure(self, text, points, bold):
        return len(text) * .1, .15

    def check_glyphs(self, text, points, bold):
        return None


class WordWrapTests(unittest.TestCase):
    def setUp(self):
        self.font = FixedWidthFont()

    def wrap(self, text, width):
        return wrap_text(self.font, text, 11, False, width, "node a.text")["text"]

    def test_mixed_language_label_keeps_the_word_and_author_paragraphs(self):
        self.assertEqual(self.wrap("资源类型（kind）？\r\nnext", .79), "资源类型\n（kind）？\nnext")
        self.assertEqual(self.wrap("Deploy\nment", .79), "Deploy\nment")
        self.assertEqual(self.wrap("确认 Deployment", 1.09), "确认 \nDeployment")

    def test_identifier_wraps_at_separators_or_camel_boundaries(self):
        for text in ("HTTPServer", "Deployment_Pod", "Pod-Service", "apiServer"):
            with self.subTest(text=text):
                width = 1.09 if "Deployment" in text else .79
                wrapped = self.wrap(text, width)
                self.assertEqual(wrapped.replace("\n", ""), text)
                self.assertIn("\n", wrapped)
                protected = {"HTTPServer": ("HTTP", "Server"), "Deployment_Pod": ("Deployment", "Pod"),
                             "Pod-Service": ("Pod", "Service"), "apiServer": ("api", "Server")}
                for word in protected[text]:
                    self.assertIn(word, wrapped)

    def test_automatic_sizes_expand_for_a_long_word_while_a_hard_size_reports_context(self):
        token = "interoperabilityidentifier"
        for positioned in (False, True):
            node = {"kind": "diamond", "id": "a", "text": token, "x": 0, "y": 0}
            if positioned:
                size_positioned_node(node, self.font)
            else:
                size_node(node, self.font, Counter(), width_limit=.95)
            fit_node_text(self.font, node, text_frame(node))
            self.assertEqual(node["text"], token)
        node["size"] = {"width": 1.0, "height": 4.0}
        size_node(node, self.font, Counter())
        with self.assertRaises(GenerationError) as caught:
            fit_node_text(self.font, node, text_frame(node))
        issue = caught.exception.diagnostic
        self.assertEqual(issue["code"], "TEXT_TOO_WIDE")
        self.assertEqual(issue["path"], "node a.text")
        self.assertEqual(issue["details"]["token"], token)
        self.assertGreater(issue["details"]["requiredWidth"], issue["details"]["availableWidth"])
        self.assertEqual((node["w"], node["h"]), (1.0, 4.0))

    def test_derived_detail_and_group_widths_allow_the_protected_word(self):
        node = dict(id="a", kind="box", text="检查", detail="Deployment", x=0, y=0)
        leaf_sizes({"a": node}, [], self.font, width_cap=.95, use_draft=False)
        fit_node_text(self.font, node, text_frame(node))
        self.assertEqual(node["detail"], "Deployment")
        group = frame_group({"id": "g", "title": "Documentation", "members": ["a"]}, {"a": node}, self.font)
        self.assertEqual(group["text"], "Documentation")


if __name__ == "__main__":
    unittest.main()
