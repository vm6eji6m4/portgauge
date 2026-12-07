"""build_card feeds the types and ops tables into the card: a matching type or called operation yields a sourced line, a miss yields nothing."""
import os
import sqlite3
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from portgauge.core import kb  # noqa: E402
from portgauge.core.convert import type_op_lines  # noqa: E402

CFG = {"source_lang": "python", "target_lang": "rust"}
DIRS = [kb.bundled_dir("py-rust")]


def conn(symbols):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("create table extlib_calls(file text, in_function text, symbol text)")
    for s in symbols:
        c.execute("insert into extlib_calls values ('a.py','f',?)", (s,))
    return c


ROW = {"file": "a.py", "qualname": "f"}


class Lines(unittest.TestCase):
    def test_type_line_with_source(self):
        out = type_op_lines(CFG, conn([]), ROW, {"params": [{"name": "x", "type": "f64"}], "returns": "String"}, DIRS)
        text = "\n".join(out)
        self.assertIn("`float`", text)
        self.assertIn("`str`", text)
        self.assertIn("https://", text)

    def test_op_line_only_for_called_symbol(self):
        out = type_op_lines(CFG, conn(["np.linspace"]), ROW, {"params": [], "returns": ""}, DIRS)
        self.assertTrue(any("Array::linspace" in x for x in out))
        self.assertFalse(any("Array::linspace" in x for x in type_op_lines(CFG, conn(["np.lin"]), ROW, {"params": [], "returns": ""}, DIRS)))

    def test_nothing_for_unknown_type_or_other_pair(self):
        self.assertEqual(type_op_lines(CFG, conn([]), ROW, {"params": [{"name": "x", "type": "Zzz"}], "returns": ""}, DIRS), [])
        self.assertEqual(type_op_lines({"source_lang": "rust", "target_lang": "python"}, conn(["np.linspace"]), ROW, {"params": [], "returns": "f64"}, DIRS), [])


if __name__ == "__main__":
    unittest.main()
