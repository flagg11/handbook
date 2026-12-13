"""Regression for a PDF table with a merged cell and an open bottom edge."""
import sys
import unittest
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import docparse


class GridTest(unittest.TestCase):
    def test_partial_rules_and_wrapped_lines(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for y in (50, 90, 130):
                for x in (50, 160, 300):
                    page.draw_rect((x, y, x + .5, y + 39.5), color=None, fill=(0, 0, 0))
                page.draw_rect((160 if y == 130 else 50, y - .5, 300, y), color=None, fill=(0, 0, 0))
            page.insert_text((55, 66), "First\ncolumn")
            page.insert_text((165, 66), "Second")
            page.insert_text((55, 105), "Merged")
            page.insert_text((165, 105), "A")
            page.insert_text((165, 145), "B\ncontinued")
            result = docparse._ruled_grid(page.get_drawings(), pymupdf.Rect(50, 50, 300, 130),
                                         page.get_text("words"), 2)
            self.assertEqual(result["rows"], [["First column", "Second"], ["Merged", "A"], ["", "B continued"]])
            self.assertEqual(result["layout"]["spans"], [[1, 0, 2]])
            self.assertAlmostEqual(sum(result["layout"]["widths"]), 1)


if __name__ == "__main__":
    unittest.main()
