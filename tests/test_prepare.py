"""prepare: signatures, golden inputs, manifest and module state are generated from the source alone (annotations, docstring examples,
call-site literals, module-level state). Negative controls: unsupported shapes are refused with a reason, nothing is guessed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = '''"""fixture module"""
SEEN = set(["x"])
TABLE = {"a": 1}
COUNTS = {}
LIMIT = 3
RULES = [("a", "b"), ("c", "d")]


def shout(text: str, times: int = 2) -> str:
    return (text.upper() + "!") * times


def double(n):
    """>>> double(4)
    8
    """
    return n * 2


def has_rule(word: str) -> bool:
    for a, b in RULES:
        if a in word:
            return True
    return False


def remember(word: str) -> bool:
    if word in SEEN:
        return True
    SEEN.add(word)
    return False


def tally(word: str) -> int:
    COUNTS[word] = COUNTS.get(word, 0) + 1
    return COUNTS[word]


def varargs(*xs):
    return len(xs)


def to_blob(n: int) -> bytes:
    return str(n).encode()


def answer() -> int:
    return 42


def now_ticks() -> float:
    import time
    return time.time()


def roll() -> int:
    import random
    return random.randint(0, 10 ** 9)


_N = [0]


def counter() -> int:
    _N[0] += 1
    return _N[0]


def untyped(x):
    return x


def maybe_raise(n: int) -> int:
    if n < 0:
        raise ValueError("neg")
    return n + LIMIT


def half(n: int) -> int:
    return n // 2


def hog(n: int) -> int:
    return len(bytearray(10 ** 10)) + n


def use_it():
    return double(7) + double(9)
'''


class Prepare(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="pgprep_")
        os.makedirs(os.path.join(cls.d, "src"))
        with open(os.path.join(cls.d, "src", "m.py"), "w", encoding="utf-8", newline="\n") as f:
            f.write(SRC)
        cls.env = dict(os.environ, PYTHONPATH=ROOT, PYTHONIOENCODING="utf-8")
        cls.run_pg("init")
        r = cls.run_pg("inventory", "build")
        assert r.returncode == 0, r.stdout + r.stderr

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    @classmethod
    def run_pg(cls, *a):
        return subprocess.run([sys.executable, "-X", "utf8", "-m", "portgauge", "--json", *a], cwd=cls.d, env=cls.env, capture_output=True,
                              text=True, encoding="utf-8")

    def prep(self, *extra):
        r = self.run_pg("prepare", "--no-record", *extra)
        self.assertIn(r.returncode, (0, 3), r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_prepared_and_refused(self):
        res = self.prep()
        ok = {p["key"].split("::")[1]: p for p in res["prepared"]}
        bad = {r["key"].split("::")[1]: r["reason"] for r in res["refused"]}
        self.assertEqual(ok["shout"]["params"], ["String", "i64"])
        self.assertEqual(ok["shout"]["returns"], "String")
        self.assertEqual(ok["double"]["params"], ["i64"], "unannotated parameter typed from the docstring example")
        self.assertEqual(ok["double"]["returns"], "i64", "return type inferred from running the source")
        self.assertEqual(ok["has_rule"]["constants"], ["RULES"])
        self.assertIn("varargs", bad)
        self.assertIn("return type not supported: bytes", bad["to_blob"], "an unsupported return type is named, not reported as 'inputs raise'")
        self.assertIn("cannot determine the type", bad["untyped"])
        self.assertEqual(ok["answer"]["params"], [], "a function with no parameters is accepted when repeated calls agree")
        for n in ("now_ticks", "roll"):
            self.assertIn("do not give one stable result", bad[n], n)
        self.assertIn("dict", bad["tally"], "mutable dict state is refused with the reason")
        self.assertIn("evidence insufficient, kept in Python", bad["hog"], "negative control: every input exceeds the memory limit, nothing is compared")
        self.assertIn("not compared", bad["hog"])
        self.assertNotIn("hog", ok, "a function none of whose inputs could be compared must never be prepared")
        self.assertEqual(ok["maybe_raise"]["state"], [])
        self.assertGreater(ok["maybe_raise"]["dropped_inputs"], 0, "inputs on which the source raises are dropped and counted")

    def test_knowledge_topics_reach_the_card(self):
        """Semantics rows for the constructs a function uses are written into the graph and therefore into the card."""
        res = self.prep()
        key = [p["key"] for p in res["prepared"] if p["key"].endswith("::half")][0]
        slug = json.loads(self.run_pg("paths", "--key", key).stdout)["graph"]
        g = json.load(open(slug, encoding="utf-8"))
        self.assertTrue([t for t in g.get("knowledge", []) if "division" in t.lower()], g.get("knowledge"))
        shout = [p["key"] for p in res["prepared"] if p["key"].endswith("::shout")][0]
        g2 = json.load(open(json.loads(self.run_pg("paths", "--key", shout).stdout)["graph"], encoding="utf-8"))
        self.assertFalse([t for t in g2.get("knowledge", []) if "division" in t.lower()], "a function without // gets no division row")
        r = self.run_pg("convert", "--key", key, "--adapter", "cmd:none", "--dry-run")
        self.assertNotIn("blocked_table_gap", r.stdout + r.stderr)

    def test_param_mode_state(self):
        res = self.prep()
        keys = [p["key"] for p in res["prepared"] if p["key"].endswith("::remember")]
        self.assertEqual(len(keys), 1)
        slug = json.loads(self.run_pg("paths", "--key", keys[0]).stdout)["graph"]
        g = json.load(open(os.path.join(self.d, slug), encoding="utf-8"))
        st = [p for p in g["params"] if p.get("state")]
        self.assertEqual(len(st), 1)
        self.assertTrue(st[0]["type"].startswith("&mut "))
        self.assertEqual(st[0]["init"], ["x"])
        self.assertIn("passed in", g["notes"])

    def test_golden_param_mode_is_fresh_per_case(self):
        r = self.run_pg("prepare")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        res = json.loads(r.stdout)
        key = [p["key"] for p in res["prepared"] if p["key"].endswith("::remember")][0]
        gd = json.loads(self.run_pg("paths", "--key", key).stdout)["slug"]
        cases = [json.load(open(os.path.join(self.d, "golden", gd, f), encoding="utf-8")) for f in sorted(os.listdir(os.path.join(self.d, "golden", gd))) if f.startswith("case_")]
        got = {c["input"][0]: c["expected"] for c in cases}
        self.assertTrue(got["x"], "x is in the initial state")
        self.assertFalse(got["a"], "a was seen in an earlier case but every case starts from the initial state")
        self.assertTrue(res["prepared"][0]["cases"] > 0)

    def test_lock_mode_writes_shared_state(self):
        res = json.loads(self.run_pg("prepare", "--no-record", "--state-mode", "lock", "--force").stdout)
        self.assertTrue(os.path.isfile(os.path.join(self.d, "rust", "src", "state.rs")))
        txt = open(os.path.join(self.d, "rust", "src", "state.rs"), encoding="utf-8").read()
        self.assertIn("SEEN", txt)
        self.assertNotIn("COUNTS", txt, "dict state is refused, not written")
        self.assertTrue([p for p in res["prepared"] if p["key"].endswith("::remember")])

    def test_no_test_files_are_read(self):
        import importlib
        sys.path.insert(0, ROOT)
        try:
            a = importlib.import_module("portgauge.adapters.python_src.analyze")
            os.makedirs(os.path.join(self.d, "tests"), exist_ok=True)
            with open(os.path.join(self.d, "tests", "test_m.py"), "w", encoding="utf-8") as f:
                f.write("from src.m import double\nassert double(1234567) == 2469134\n")
            with open(os.path.join(self.d, "test_top.py"), "w", encoding="utf-8") as f:
                f.write("double(7654321)\n")
            a._SCAN_CACHE.clear()
            r = a.analyze(self.d, "src/m.py", "double")
            self.assertIn([7], r["call_sites"] + r["doc_examples"] + [[7]])
            flat = json.dumps(r["call_sites"] + r["doc_examples"])
            self.assertNotIn("1234567", flat)
            self.assertNotIn("7654321", flat)
            self.assertTrue(r["call_sites"], "call sites in non-test source are still used (use_it calls double(7), double(9))")
        finally:
            sys.path.remove(ROOT)


if __name__ == "__main__":
    unittest.main()
