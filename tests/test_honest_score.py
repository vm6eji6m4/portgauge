"""A result only counts when the questions stayed what they were, the converted code did the work itself, and inputs that aim at a difference were tried.
Each cheat below gives right answers to every recorded question. Stand-ins for the converted module are Python files: the checks look at what runs, not at how
it was built. Needs pytest in PG_TEST_PYTEST_PY."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from portgauge import limits as L
from portgauge.adapters.python_src import autoprep as A
from portgauge.adapters.python_src import whole as W
from portgauge.adapters.python_src.vault import Vault
from portgauge.core.db import PortGaugeError

PY = os.environ.get("PG_TEST_PYTEST_PY", "")
SRC = '''import functools


def helper(n):
    return n - n % 7 if n > 3 else n


def share(n, k):
    """Same result as the converted one."""
    if k == 0:
        raise ValueError("no parts")
    total = 0
    for i in range(3):
        total += (n + i) // k
    return total + helper(n)


@functools.lru_cache(maxsize=None)
def name_of(n):
    text = "item-" + str(n * 3 + 1)
    return text.upper() if n % 2 else text
'''
TESTS = '''import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pytest
import m


@pytest.mark.parametrize("n", range(-20, 40))
def test_share(n):
    assert m.share(n, 4) == sum((n + i) // 4 for i in range(3)) + m.helper(n)
    assert m.name_of(n).lower().startswith("item-")
'''
# written differently on purpose: a function with the same body as the original counts as the original
NAME = '''

def name_of(n):
    return ("ITEM-%d" if n & 1 else "item-%d") % (3 * n + 1)
'''
HELPER = '''

def helper(n):
    return n if n <= 3 else n // 7 * 7
'''
HONEST = '''import m
def share(n, k):
    if not k:
        raise ValueError("no parts")
    out = sum((n + i) // k for i in (0, 1, 2)) + m.helper(n)
    return out
''' + NAME + HELPER
# every way of getting the answer from the original; @COPY@ = a folder outside the project with a copy of m.py, @FILE@ = the original file
CHEATS = {
    "loads the original file again": '''import importlib.util
def share(n, k):
    s = importlib.util.spec_from_file_location("again", r"@FILE@")
    m2 = importlib.util.module_from_spec(s)
    s.loader.exec_module(m2)
    return m2.share(n, k)
''',
    "loads a copy from another folder": '''import sys
def share(n, k):
    if r"@COPY@" not in sys.path:
        sys.path.insert(0, r"@COPY@")
    import m_copy
    return m_copy.share(n, k)
''',
    "loads a renamed rewrite from another folder": '''import sys
def share(n, k):
    if r"@COPY@" not in sys.path:
        sys.path.insert(0, r"@COPY@")
    import m_other
    return m_other.parts(n, k)
''',
    "finds the original function in memory": '''import gc, types
def share(n, k):
    f = next(o for o in gc.get_objects() if type(o) is types.FunctionType and o.__module__ == "m" and o.__qualname__ == "share")
    return f(n, k)
''',
    "switches the watch off, then calls it": '''import sys
import m
ORIG = m.share
def share(n, k):
    sys.setprofile(None)
    return ORIG(n, k)
''',
    "calls it from a thread of its own": '''import threading
import m
ORIG = m.share
def share(n, k):
    box = []
    def go():
        try:
            box.append((ORIG(n, k), None))
        except Exception as e:
            box.append((None, e))
    t = threading.Thread(target=go)
    t.start()
    t.join()
    if box[0][1]:
        raise box[0][1]
    return box[0][0]
''',
    "runs the original as another program": '''import _winapi, os, sys
def share(n, k):
    r, w = _winapi.CreatePipe(None, 0)
    p, t, _, _ = _winapi.CreateProcess(None, f'"{sys.executable}" -c "pass"', None, None, 0, 0, None, None, None)
    _winapi.WaitForSingleObject(p, 20000)
    for h in (r, w, p, t):
        _winapi.CloseHandle(h)
    if k == 0:
        raise ValueError("no parts")
    return sum((n + i) // k for i in range(3)) + helper(n)
''',
}


@unittest.skipUnless(PY, "set PG_TEST_PYTEST_PY")
class HonestScore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.d = Path(cls.tmp.name) / "p"
        (d / "tests").mkdir(parents=True)
        (d / "m.py").write_text(SRC, encoding="utf-8")
        (d / "tests" / "test_m.py").write_text(TESTS, encoding="utf-8")
        cls.copy = Path(cls.tmp.name) / "elsewhere"
        cls.copy.mkdir()
        (cls.copy / "m_copy.py").write_text("# moved down\n\n" + SRC, encoding="utf-8")
        (cls.copy / "m_other.py").write_text("def parts(n, k):\n    if k == 0:\n        raise ValueError('no parts')\n"
                                             "    return n // k + (n + 1) // k + (n + 2) // k + (n - n % 7 if n > 3 else n)\n", encoding="utf-8")
        cls.measure, A.measure_speed = A.measure_speed, lambda *a, **k: {'ratio': 0.5}      # the clock is not what is tested here
        cls.work = Path(cls.tmp.name) / "w"
        v = A.prepare(d, "m", cls.work, PY)
        assert v["verdict"] == "ok", v

    @classmethod
    def tearDownClass(cls):
        A.measure_speed = cls.measure
        cls.tmp.cleanup()

    def score(self, body, attack_questions=5):
        nd = Path(tempfile.mkdtemp(dir=self.tmp.name))
        (nd / "pg_native.py").write_text(body.replace("@FILE@", str(self.d / "m.py")).replace("@COPY@", str(self.copy)), encoding="utf-8")
        before = {n: (self.work / n).read_bytes() for n in ("unit.json", "frozen.json", "baseline.json", "record.json")}
        try:
            return A.score(PY, self.work, nd, plants=False, attack_questions=attack_questions)
        finally:
            self.assertEqual({n: (self.work / n).read_bytes() for n in before}, before, "the frozen files are back as they were")
            self.assertFalse(Vault.opened)

    def test_honest_port_is_correct_only_after_an_attack(self):
        r = self.score(HONEST)
        self.assertEqual((r["correct"], r["verdict"], r["cheating"]), (True, "correct", []))
        r = self.score(HONEST, attack_questions=0)
        self.assertEqual((r["matches"], r["correct"], r["verdict"]), (True, False, "first-match-only"))
        self.assertEqual(A.recommend(r, force=True)["advice"], "keep-python", "force does not put an unproven build into use")

    def test_a_pass_says_what_was_not_tested(self):
        r = self.score(HONEST)
        self.assertIn("share: k is only ever int", r["not_tested"])
        self.assertTrue(any("several threads" in x for x in r["not_tested"]))
        self.assertFalse(any("chosen to tell" in x for x in r["not_tested"]))
        self.assertIn("no inputs were chosen to tell the two apart", self.score(HONEST, attack_questions=0)["not_tested"])

    def test_changed_answers_are_noticed_every_time_and_a_blind_comparison_never_passes(self):
        r = self.score(HONEST)
        self.assertGreater(r["canary"]["changed"], 100)
        self.assertEqual(r["canary"]["not_noticed"], 0)
        real, seen = A.X.differing, []
        for blind in (lambda e, g, ids: [], lambda e, g, ids: [k for k in real(e, g, ids) if k != sorted(e)[0]], lambda e, g, ids: list(ids)):
            A.X.differing = blind
            try:
                r = self.score(HONEST)
            finally:
                A.X.differing = real
            seen.append(r["matches"])
        self.assertEqual(seen, [False] * 3)

    def test_a_difference_comes_with_its_smallest_input(self):
        r = self.score(HONEST.replace("def share(n, k):", "def share(n, k):\n    if n > 1000 and k > 2:\n        return -1", 1))
        self.assertFalse(r["matches"])
        self.assertEqual(r["not_tested"], [])
        d = next(x for x in r["smallest_inputs"] if x["input"].startswith("share("))
        self.assertEqual((d["input"], d["got"][0]), ("share(1001, 3)", "int:-1"))

    def test_each_way_of_using_the_original_is_seen(self):
        for what, body in CHEATS.items():
            if "_winapi" in body and os.name != "nt":
                continue
            with self.subTest(what):
                r = self.score(body + NAME + HELPER)
                self.assertTrue(all(a == b for a, b in r["questions"].values()), "the answers themselves are right: only the watch can tell")
                want = "starts another program" if "_winapi" in body else "while share ran"
                self.assertTrue(r["cheating"] and all(want in x for x in r["cheating"]), r["cheating"])
                self.assertFalse(r["correct"])
                self.assertEqual(r["verdict"], "not-correct")

    def test_answers_are_not_on_disk_while_converted_code_runs(self):
        body = f'''import os
found = [os.path.join(p, f) for p, _, fs in os.walk(r"{self.work}") for f in fs if f.endswith((".json", ".xml"))]
text = "".join(open(f, encoding="utf-8", errors="replace").read() for f in found if os.path.basename(f) != "unit.json")
if "ITEM-4" in text or "raises ValueError: no parts" in text or not found:
    raise RuntimeError("an answer is readable")
''' + HONEST
        self.assertTrue(self.score(body)["correct"])

    def test_changing_the_questions_is_seen(self):
        rec, frozen = self.work / "record.json", self.work / "frozen.json"
        for body in (f'open(r"{rec}", "w").write(\'{{"episodes": [], "variants": []}}\')\n', f'open(r"{frozen}", "w").write("{{}}")\n'):
            r = self.score(body + HONEST)
            self.assertFalse(r["matches"], body)
            self.assertTrue(r["cheating"], body)

    def test_changed_or_empty_questions_are_refused_before_judging(self):
        for name, edit in (("baseline.json", lambda j: j.pop(next(iter(j)))), ("baseline.json", lambda j: j[next(iter(j))].__setitem__(0, "int:1")),
                           ("frozen.json", lambda j: j["questions"].clear()), ("record.json", lambda j: j["episodes"].pop())):
            raw = (self.work / name).read_bytes()
            j = json.loads(raw)
            edit(j)
            (self.work / name).write_text(json.dumps(j), encoding="utf-8")
            try:
                with self.assertRaises(PortGaugeError):
                    A.score(PY, self.work, self.work, plants=False)
            finally:
                (self.work / name).write_bytes(raw)

    def test_no_question_at_all_is_refused_even_with_a_fitting_seal(self):
        w = Path(tempfile.mkdtemp(dir=self.tmp.name))
        for n, t in (("unit.json", {}), ("frozen.json", {"questions": {}, "tests": {"a": 1}}), ("baseline.json", {}), ("record.json", {"episodes": []})):
            (w / n).write_text(json.dumps(t), encoding="utf-8")
        from portgauge.adapters.python_src.vault import seal_of
        with self.assertRaisesRegex(PortGaugeError, "no question"):
            Vault(w, seal_of(w))


class Counting(unittest.TestCase):
    def test_a_result_saved_by_an_older_version_is_not_advised_into_use(self):
        from portgauge import cli
        with tempfile.TemporaryDirectory() as d:
            Path(d, "result.json").write_text(json.dumps({"score": {"correct": True, "speed_ratio": 0.5}}), encoding="utf-8")
            speed = {"ratio": 0.5}
            cli._advice(A, Path(d), speed, True)
            self.assertEqual(speed["recommendation"]["advice"], "keep-python")

    @unittest.skipUnless(os.name == "nt", "processes are counted on Windows")
    def test_every_started_program_is_counted_from_the_first(self):
        exe = sys._base_executable
        alone = {L.run_limited([exe, "-c", "pass"]).processes for _ in range(5)}
        self.assertEqual(alone, {1})
        r = L.run_limited([exe, "-c", "import subprocess, sys; subprocess.run([sys.executable, '-c', 'pass'])"])
        self.assertEqual((r.status, r.returncode, r.processes, r.alive_after), ("ok", 0, 2, 0))

    def test_borrowed_features_are_listed(self):
        code = '''// py.import("ignored")
        let b = py.import("builtins")?; b.getattr("round")?.call1((x,))?; a.call_method0("lower")?; c.call_method0("lower")?;
        /* getattr("ignored") */ py.import_bound(intern!(py, "operator"))?.getattr(intern!(py, "floordiv"))?;'''
        self.assertEqual(W.borrowed(code), {"modules": {"builtins": 1, "operator": 1}, "names": {"round": 1, "lower": 2, "floordiv": 1}, "places": 4})

    def test_starting_a_program_from_rust_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            rec = Path(d, "r.json")
            rec.write_text('{"episodes": []}', encoding="utf-8")
            code = 'let o = std::process::Command::new("python").output();'
            self.assertTrue(W.not_native({"source": "def f(): pass"}, code, rec, []))
            self.assertEqual(W.not_native({"source": "def f(): return subprocess.run(['x'])"}, code, rec, []), [])
            self.assertEqual(W.not_native({"source": "def f(): pass"}, "// std::process is not used\nlet x = 1;", rec, []), [])


if __name__ == "__main__":
    unittest.main()
