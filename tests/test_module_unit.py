"""A whole module as one unit: every public function recorded, replayed under its own name, and a wrong replacement of one is seen. Needs pytest (PG_TEST_PYTEST_PY)."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from portgauge.adapters.python_src import autoprep as A

PY = os.environ.get("PG_TEST_PYTEST_PY", "")


@unittest.skipUnless(PY, "set PG_TEST_PYTEST_PY")
class ModuleUnit(unittest.TestCase):
    def test_two_functions(self):
        d = Path(tempfile.mkdtemp())
        (d / "m.py").write_text("def double(x: int):\n    return x * 2\n\n\ndef pair(s):\n    return (s, s) if s else None\n", encoding="utf-8")
        (d / "tests").mkdir()
        (d / "tests" / "test_m.py").write_text("import os, sys\nsys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\nimport m\n\n"
                                               "def test_a():\n    assert m.double(3) == 6\n    assert m.pair('a') == ('a', 'a')\n    for i in range(60):\n        m.double(i)\n", encoding="utf-8")
        v = A.prepare(d, "m", d / "work", PY)
        self.assertEqual(v["verdict"], "ok", v)
        unit = json.loads((d / "work" / "unit.json").read_text(encoding="utf-8"))
        self.assertEqual((unit["kind"], unit["names"]), ("module", ["double", "pair"]))
        base = json.loads((d / "work" / "baseline.json").read_text(encoding="utf-8"))
        self.assertIn("tuple:('a', 'a')", [v[0] for v in base.values()])
        wrong = d / "wrong"
        wrong.mkdir()
        (wrong / "pg_native.py").write_text("def double(x):\n    return x * 2\n\ndef pair(s):\n    return [s, s] if s else None\n", encoding="utf-8")
        got, _ = A.replay_outcomes(PY, unit, A._spec(d / "work", "w", unit, wrong, plain=True), d / "work", "w", d / "work" / "record.json")
        bad = {k for k in base if got[k] != base[k]}
        self.assertTrue(bad)
        self.assertTrue(all(base[k][0].startswith("tuple") for k in bad))


if __name__ == "__main__":
    unittest.main()
