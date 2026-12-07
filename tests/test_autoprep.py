"""Automatic preparation: unit, replacement points and dependencies found from the source; calls recorded at the boundary while the original
tests run; replayed as questions; halves frozen. Negative controls: no tests, tests that never reach the unit (evidence insufficient), a non-deterministic
call (removed and counted, not compared), a worth-check on a unit with no Python work of its own.

Needs an interpreter with pytest (PG_TEST_PYTEST_PY); skips, saying why, when it is missing."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from portgauge.adapters.python_src import autoprep as A

PY = os.environ.get("PG_TEST_PYTEST_PY", "")

PKG_INIT = "from .core import Box, scale, noisy\n"
CORE = '''import random

LIMIT = 100


class Box:
    def __init__(self, n=0):
        self.n = n

    def add(self, k):
        self.n = min(self.n + k, LIMIT)
        return self.n

    def __eq__(self, other):
        return isinstance(other, Box) and self.n == other.n

    def __repr__(self):
        return f"Box({self.n})"


def scale(x, f=2):
    return x * f + LIMIT


def noisy():
    return random.random()
'''
TESTS = '''import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from pk import Box, scale, noisy


def test_box():
    b = Box(5)
    assert b.add(3) == 8
    assert b.add(500) == 100
    assert b == Box(100)
    c = Box()
    assert c.add(1) == 1


def test_scale():
    assert scale(3) == 106
    assert scale(3, 10) == 130
    assert scale(1.5) == 103.0


def test_noisy():
    assert 0 <= noisy() < 1
'''


def project(root, tests=TESTS):
    root = Path(root)
    (root / "src" / "pk").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "pk" / "__init__.py").write_text(PKG_INIT, encoding="utf-8")
    (root / "src" / "pk" / "core.py").write_text(CORE, encoding="utf-8")
    if tests is not None:
        (root / "tests" / "test_pk.py").write_text(tests, encoding="utf-8")
    return root


@unittest.skipUnless(PY, "set PG_TEST_PYTEST_PY (an interpreter with pytest) to run the automatic preparation tests")
class AutoPrep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = project(Path(self.tmp.name) / "p")
        self.work = Path(self.tmp.name) / "w"

    def test_discovery_finds_points_and_dependencies(self):
        u = A.discover(self.root, "Box")
        self.assertEqual(u["kind"], "class")
        self.assertEqual({(p["module"], p["attr"]) for p in u["points"]}, {("pk.core", "Box"), ("pk", "Box")})
        self.assertIn("LIMIT", u["source"])                 # a module constant the class uses comes along
        self.assertIn("pk.core::LIMIT", u["dependencies"])
        self.assertEqual(A.discover(self.root, "scale")["kind"], "function")

    def test_class_prepared_without_hand_written_files(self):
        v = A.prepare(self.root, "Box", self.work, PY)
        self.assertEqual(v["verdict"], "insufficient", v)    # tiny suite: too few questions is refused, not passed
        self.assertIn("evidence insufficient, kept in Python", v["why"])
        self.assertGreater(v["questions"], 5)
        fz = json.loads((self.work / "frozen.json").read_text(encoding="utf-8"))
        self.assertEqual({q["half"] for q in fz["questions"].values()}, {"A", "B"})
        self.assertTrue(all(t["half"] in "AB" for t in fz["tests"].values()))
        self.assertEqual(sorted(fz["tests"]), ["tests.test_pk::test_box"])        # only the test that reaches the unit is scored
        self.assertGreaterEqual(fz["tests_not_reaching_unit"], 2)
        # a replay of the frozen baseline on the original is identical: the baseline is the original's own answer
        base = json.loads((self.work / "baseline.json").read_text(encoding="utf-8"))
        self.assertIn("tests/test_pk.py::test_box#1", base)
        self.assertEqual(base["tests/test_pk.py::test_box#1"][0], "int:8")        # b.add(3) on Box(5)

    def test_function_recorded_with_boundary_variants(self):
        v = A.prepare(self.root, "scale", self.work, PY)
        base = json.loads((self.work / "baseline.json").read_text(encoding="utf-8"))
        self.assertTrue(any(k.startswith("var/") for k in base), "boundary variants were added")
        self.assertTrue(any(v_[0].startswith("int:") for k, v_ in base.items() if k.startswith("var/")))
        self.assertEqual(v["not_comparable"]["nondeterministic_on_replay"], 0)

    def test_nondeterministic_call_is_removed_and_counted(self):
        v = A.prepare(self.root, "noisy", self.work, PY)
        self.assertGreaterEqual(v["not_comparable"]["nondeterministic_on_replay"] + v["not_comparable"]["differs_from_recording"], 1, v)
        self.assertEqual(v["questions"], 0)
        self.assertEqual(v["verdict"], "insufficient")

    def test_no_tests_is_refused(self):
        root = project(Path(self.tmp.name) / "q", tests=None)
        (root / "tests").rmdir()
        self.assertEqual(A.prepare(root, "Box", self.work, PY)["verdict"], "no-tests")

    def test_worth_check_on_unit_with_no_python_work(self):
        w = A.worth(PY, self._prepared("scale"))
        self.assertIn("share_own_python", w)
        self.assertTrue(w["convert"])      # 4b only warns since 4c-2
        self.assertEqual(bool(w["warning"]), w["share_own_python"] < A.WORTH_MIN_SHARE)
        forced = A.worth(PY, self.work, force=True)
        self.assertTrue(forced["convert"])

    def _prepared(self, target):
        A.prepare(self.root, target, self.work, PY)
        return self.work


if __name__ == "__main__":
    unittest.main()
