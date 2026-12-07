"""Hybrid build: the project's own tests run twice (all Python / native swapped in) and must give the same per-test outcomes.

Needs an interpreter that has pytest and a maturin; both come from the environment (PG_TEST_PYTEST_PY, PG_TEST_MATURIN) and the test
skips, saying why, when either is missing: a skipped test is never a pass.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_run as TR  # noqa: E402

PYTEST_PY = os.environ.get("PG_TEST_PYTEST_PY", "")
MATURIN = os.environ.get("PG_TEST_MATURIN", "")

TESTS = '''import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from m import shift, clip, tag, untyped


def test_shift():
    assert [shift(n) for n in range(-3, 6)] == [n % 7 + 1 for n in range(-3, 6)]


def test_clip():
    assert clip(-5) == 0 and clip(50) == 10 and clip(4) == 4


def test_tag():
    assert tag("  Hi ") == "hi!"


def test_untyped():
    assert untyped(3) == 3


def test_big_int_falls_back():
    assert shift(10 ** 30) == 10 ** 30 % 7 + 1
'''


@unittest.skipUnless(PYTEST_PY and os.path.isfile(PYTEST_PY) and MATURIN and os.path.isfile(MATURIN),
                     "set PG_TEST_PYTEST_PY (interpreter with pytest) and PG_TEST_MATURIN to run the hybrid test")
class HybridTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = TR.Project()
        r = cls.p.run()
        assert json.loads(r.stdout)["end"] == "PARTIAL", r.stdout[-400:]   # the fixture refuses one function on purpose
        os.makedirs(os.path.join(cls.p.d, "tests"), exist_ok=True)
        with open(os.path.join(cls.p.d, "tests", "test_m.py"), "w", encoding="utf-8", newline="\n") as f:
            f.write(TESTS)
        b = cls.p.pg("hybrid", "--python", PYTEST_PY, "--maturin", MATURIN, "build")
        assert b.returncode == 0, (b.stdout + b.stderr)[-600:]

    def check(self, *extra):
        c = self.p.pg("hybrid", "--python", PYTEST_PY, "--path", "src", *extra, "check", "tests")
        return c, json.loads(c.stdout)

    def test_same_outcomes_and_functions_called(self):
        c, res = self.check()
        self.assertEqual(c.returncode, 0, c.stdout[-800:])
        self.assertTrue(res["ok"])
        self.assertEqual(res["missing_tests"], [])
        self.assertEqual(res["extra_tests"], [])
        self.assertEqual(res["changed_outcomes"], [])
        self.assertTrue(any(v["exercised"] for v in res["functions"].values()))

    def test_planted_errors_are_noticed(self):
        c, res = self.check("--plant")
        self.assertEqual(res["planted"]["not_watched"], [])
        self.assertTrue(res["planted"]["watched"])

    def test_big_int_is_counted_as_fallback_not_silent(self):
        _, res = self.check()
        falls = sum(v["fallback_type"] + v["fallback_overflow"] for v in res["functions"].values())
        self.assertGreaterEqual(falls, 1)


if __name__ == "__main__":
    unittest.main()
