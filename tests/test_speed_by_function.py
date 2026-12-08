"""A good total must not hide a function that got slower; the "native" build is a Python stand-in, so no compiler is needed."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

from portgauge.adapters.python_src import autoprep as A
from portgauge.adapters.python_src import live as L

SLOW = "def a(x):\n    return sum(range(20000)) and x\ndef b(x):\n    return x\n"
NATIVE = "def a(x):\n    return x\ndef b(x):\n    sum(range(2000))\n    return x\n"


class ByFunctionTest(unittest.TestCase):
    def test_the_slower_function_is_named(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "mymod.py").write_text(SLOW, encoding="utf-8")
            (d / "main.py").write_text("import mymod\nfor i in range(5):\n    mymod.a(i + 1); mymod.b(i + 1)\n", encoding="utf-8")
            w = d / "work"
            (w / "native_final").mkdir(parents=True)
            (w / "native_final" / "pg_native.py").write_text(NATIVE, encoding="utf-8")
            points = [{"module": "mymod", "attr": n, "native": n} for n in "ab"]
            (w / "unit.json").write_text(json.dumps({"kind": "module", "name": "mymod", "root": str(d), "paths": ["."], "points": points}), encoding="utf-8")
            L.run(w, "record", [sys.executable, str(d / "main.py")])
            got = A.speed_by_function(sys.executable, w, w / "native_final", "real/record.json")
            self.assertLess(got["a"]["ratio"], 0.5)
            self.assertGreater(got["b"]["ratio"], 2)
            self.assertIn("switch on only the faster ones: a; keep the original: b", A.speed_lines(got))
            self.assertEqual(list((w / "real").glob("record.only_*")), [])


if __name__ == "__main__":
    unittest.main()
