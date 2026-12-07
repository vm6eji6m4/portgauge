"""A run that dies inside _promote (power loss, Ctrl-C, any non-PortGaugeError exception) must not leave the project file holding an
unverified body that the next run mistakes for a hand-written one. Stuck rows get a retry rule (gap 3)."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from portgauge.core import convert as CV  # noqa: E402

SKELETON = "pub fn f(x: i64) -> i64 {\n    todo!()\n}\n"
BODY = "pub fn f(x: i64) -> i64 {\n    x + 1\n}\n"


class FakeT:
    def __init__(self, boom):
        self.boom = boom

    def target_file(self, ws, key):
        return os.path.join(ws, "f.rs")

    def ensure_target(self, ws, name):
        return None

    def check(self, *a):
        raise self.boom

    @staticmethod
    def is_skeleton(path):
        return "todo!(" in open(path, encoding="utf-8").read()


class Recovery(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="pgrec_")
        self.p = os.path.join(self.d, "f.rs")
        with open(self.p, "w", encoding="utf-8", newline="\n") as f:
            f.write(SKELETON)
        self.cfg = {"target_workspace": self.d}

    def read(self):
        return open(self.p, encoding="utf-8").read()

    def test_unexpected_exception_restores_the_skeleton(self):
        with self.assertRaises(RuntimeError):
            CV._promote(self.cfg, None, FakeT(RuntimeError("disk gone")), "k", BODY)
        self.assertEqual(self.read(), SKELETON, "the project file must be put back, whatever the exception")
        self.assertFalse(os.path.exists(self.p + CV.PENDING))

    def test_interrupt_restores_the_skeleton(self):
        with self.assertRaises(KeyboardInterrupt):
            CV._promote(self.cfg, None, FakeT(KeyboardInterrupt()), "k", BODY)
        self.assertEqual(self.read(), SKELETON)

    def test_killed_run_is_recovered_by_the_next_run(self):
        """Simulate a hard kill: body written, sidecar left behind, no cleanup ran."""
        with open(self.p + CV.PENDING, "w", encoding="utf-8", newline="\n") as f:
            f.write(SKELETON)
        with open(self.p, "w", encoding="utf-8", newline="\n") as f:
            f.write(BODY)
        self.assertFalse(FakeT.is_skeleton(self.p), "precondition: the file now looks hand-written")
        self.assertTrue(CV._recover(FakeT(None), self.cfg, "k"))
        self.assertEqual(self.read(), SKELETON)
        self.assertFalse(os.path.exists(self.p + CV.PENDING))

    def test_recover_without_sidecar_touches_nothing(self):
        with open(self.p, "w", encoding="utf-8", newline="\n") as f:
            f.write(BODY)
        self.assertFalse(CV._recover(FakeT(None), self.cfg, "k"))
        self.assertEqual(self.read(), BODY, "a genuinely hand-written body is never overwritten")


class StuckRows(unittest.TestCase):
    def test_stuck_rows_are_listed_and_retry_includes_them(self):
        import sqlite3
        c = sqlite3.connect(":memory:")
        c.execute("create table functions(key_text, target_replace, status, note2, id integer primary key autoincrement)")
        c.executemany("insert into functions(key_text,target_replace,status,note2) values (?,?,?,?)",
                      [("a", "yes", "", ""), ("b", "yes", "stuck", "fingerprint x: wrong sign"), ("c", "yes", "row-passed", "")])
        self.assertEqual(CV.select_batch(c), ["a"])
        self.assertEqual(CV.select_batch(c, retry_stuck=True), ["a", "b"])
        self.assertEqual(CV.stuck_rows(c), [("b", "fingerprint x: wrong sign")])


if __name__ == "__main__":
    unittest.main()
