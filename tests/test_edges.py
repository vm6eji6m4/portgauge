"""Edge questions made without a model: they contain what they promise, they see mistakes the project's tests miss, inputs the original does not survive are
dropped and counted, and a difference late in a long value is a difference. The stand-ins for converted code are Python files."""
import base64
import json
import math
import os
import pickle
import sys
import tempfile
import unittest
from pathlib import Path

from portgauge.adapters.python_src import autoprep as A

sys.path.insert(0, str(A.HERE))
import edges as E  # noqa: E402
import recorder as R  # noqa: E402

PY = os.environ.get("PG_TEST_PYTEST_PY", "")
SRC = '''RATE = 700


def grade(score: int):
    """12345 in a docstring is not a constant of the program"""
    return "high" if score > RATE else "low"


def tag(text: str, mark: str):
    return text.strip() + mark


def wait(n: int):
    while n > 10 ** 6:
        n = n
    return n


def merge(pairs: list):
    out = {}
    for k, v in pairs:
        out[k] = v
    return sorted(out.items())


def top(rows: list):
    return [r["name"] for r in sorted(rows, key=lambda r: -r["score"])]


def total(text: str):
    return sum(int(x) for x in text.split(",")) if text else 0


def fields(text: str):
    return text.split()


def count(d: dict):
    return sum(1 for k, v in d.items() if v and k)


def die(n: int):
    if n == 2:
        import os
        os._exit(3)
    return n
'''
TESTS = '''import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import m


def test_all():
    for i in range(20):
        assert m.grade(i) == "low"
        assert m.tag("a" * i, "!") == "a" * i + "!"
        assert m.wait(i) == i
        assert m.die(i + 5) == i + 5
    assert m.merge([("a", 1), ("b", 2)]) == [("a", 1), ("b", 2)]
    assert m.top([{"name": "x", "score": 1}, {"name": "y", "score": 5}]) == ["y", "x"]
    assert m.total("3,14") == 17
    assert m.fields("one two") == ["one", "two"]
    assert m.count({"a": 1, "b": 2}) == 2
'''
GOOD = '''import m
def grade(score):
    return "low" if score <= 700 else "high"
def tag(text, mark):
    return "".join((text.strip(), mark))
def wait(n):
    return n + 0
def die(n):
    return 0 + n
def merge(pairs):
    return sorted({k: v for k, v in pairs}.items())
def top(rows):
    return [r["name"] for r in sorted(rows, key=lambda r: -r["score"])]
def total(text):
    return sum(map(int, text.split(","))) if text else 0
def fields(text):
    return [x for x in text.split()]
def count(d):
    return len([1 for k, v in d.items() if k and v])
'''
WRONG = {
    "one number next to a constant": ("score <= 700", "score < 700"),
    "one length": ('"".join((text.strip(), mark))', '"".join((text.strip(), mark)) if len(text) != 83 else mark'),
    "one kind of space": ("text.strip()", 'text.strip(" \\t\\r\\n")'),
    "the first of two pairs with one key wins": ("for k, v in pairs}", "for k, v in pairs[::-1]}"),
    "rows of equal score change places": ('sorted(rows, key=lambda r: -r["score"])', 'sorted(rows, key=lambda r: r["score"])[::-1]'),
    "digits with an underscore are refused": ('sum(map(int, text.split(",")))', 'sum(int(x if "_" not in x else "?") for x in text.split(","))'),
    "only ASCII digits": ('sum(map(int, text.split(",")))', 'sum(int(x if x.isascii() else "?") for x in text.split(","))'),
    "a control character Python takes for a space": ("in text.split()", 'in text.replace("\\x1f", "?").split()'),
    "a zero value in a dict": ("if k and v", "if k and v is not None"),
    "an empty key in a dict": ("if k and v", "if v"),
    "a number that wraps at 64 bits": ("return 0 + n", "return (n + 2 ** 63) % 2 ** 64 - 2 ** 63"),
}


def blob(*args):
    return R.dumps([list(args), {}], {}, None)


def asked(eps, name):
    return [pickle.loads(base64.b64decode(e["ops"][-1]["a"]))[0] for e in eps if e["ops"][-1]["n"] == name]


class Made(unittest.TestCase):
    def test_constants_leave_docstrings_out(self):
        nums, texts = E.constants(SRC)
        self.assertIn(700, nums)
        self.assertNotIn(12345, nums)
        self.assertEqual(texts, [",", "high", "low", "name", "score"])
        self.assertEqual(E.constants("### m :: RATE\n```python\nRATE = 700\n```\n\n### m :: f\n```python\nx = 'k'\n```\n"), ([700], ["k"]))
        with self.assertRaises(SyntaxError):
            E.constants("not python at all")

    def test_each_kind_of_edge_is_there(self):
        rec = {"episodes": [{"id": "t", "ops": [{"k": "fn", "n": n, "a": blob(*a), "o": None, "out": 1} for n, a in
                                                (("i", (5,)), ("f", (1.25,)), ("s", ("Ab",)), ("l", ([1, 2],)), ("ss", ("Ab", "cd")), ("si", ("Ab", 3)), ("ii", (4, 9)))]}]}
        eps = E.make(rec, "LIMIT = 4096\n")
        i = [a[0] for a in asked(eps, "i")]
        for v in (4095, 4096, 4097, -4096, 2 ** 63, -2 ** 63 - 1, 2 ** 64 + 1, 2 ** 128, -2 ** 128):
            self.assertIn(v, i)
        f = [a[0] for a in asked(eps, "f")]
        self.assertTrue({0.5, 1.5, 2.5, -0.5, 4096.5, math.inf, -math.inf} <= set(f))
        self.assertTrue(any(v != v for v in f))
        self.assertTrue(any(v == 0 and math.copysign(1, v) < 0 for v in f))
        s = [a[0] for a in asked(eps, "s")]
        self.assertTrue(set(range(E.SWEEP + 1)) | {4095, 4096, 4097} <= {len(x) for x in s})
        self.assertTrue(any(len(x) != len(x.encode()) for x in s))
        got = [a[0] for a in asked(eps, "l")]
        self.assertTrue(set(range(E.SWEEP + 1)) <= {len(x) for x in got})
        self.assertIn([2 ** 63, 2 ** 63], got)
        self.assertTrue(any(a != b and not a.isascii() and a.lower() == b.lower() for a, b in asked(eps, "ss")))
        self.assertTrue(any(n == len(t) + 2 ** 64 or n == len(t) for t, n in asked(eps, "si")))
        self.assertTrue(any(a < 0 < b for a, b in asked(eps, "ii")) and any(b < 0 < a for a, b in asked(eps, "ii")))
        self.assertTrue(all("out" not in e["ops"][-1] for e in eps))
        self.assertEqual(len({e["id"] for e in eps}), len(eps))

    def test_rows_dicts_spaces_and_numerals(self):
        rec = {"episodes": [{"id": "t", "ops": [{"k": "fn", "n": n, "a": blob(*a), "o": None, "out": 1} for n, a in
                                                (("p", ([("a", 1), ("b", 2)],)), ("r", ([{"n": "x", "s": 1}],)), ("d", ({"a": 1, "b": 2},)), ("s", ("a 12",)), ("e", ([()],)), ("m", ([[1, 2], [3]],)),
                                                 ("set", ({1, 2},)), ("t", (("a", [1]),)))]}]}
        eps = E.make(rec, "")
        p = [a[0] for a in asked(eps, "p")]
        self.assertTrue(any(len(x) > 1 and x[0][0] == x[1][0] and x[0][1] != x[1][1] for x in p), "one key, two values")
        self.assertTrue(any(len(x) > 2 and x[0][0] == x[2][0] != x[1][0] and x[0][1] != x[2][1] for x in p), "the same, apart")
        self.assertTrue(any(len(x) > 1 and x[0][1] == x[1][1] and x[0][0] != x[1][0] for x in p), "two keys, one value")
        self.assertTrue(any(len(x) == 2 and x[0].get("s", 0) == x[1].get("s", 1) and x[0].get("n") != x[1].get("n") for x in [a[0] for a in asked(eps, "r")]))
        d = [a[0] for a in asked(eps, "d")]
        self.assertTrue({} in d and {"a": 1} in d and any(0 in x.values() for x in d) and any("" in x for x in d))
        s = {a[0] for a in asked(eps, "s")}
        self.assertEqual({"a\x1f12", "\x1ca 12\x1c", "a 1_2", "a +12", "a 0x12", "1_4"} - s, set())
        for size in (2, 3, 4):
            self.assertTrue(any(x[2:].isdecimal() and x.startswith("a ") and len(x[2:]) == 2 and len(x[2:].encode()) == 2 * size for x in s), f"digits of {size} bytes each")
        for n in ("e", "m", "set", "t"):
            self.assertTrue(asked(eps, n), n)

    def test_the_characters_come_from_the_tables(self):
        c = E.classes()
        every = [chr(n) for n in range(sys.maxunicode + 1)]
        self.assertEqual(set(c["space"]), {x for x in every if x.isspace()})
        have = set(E.characters())
        for what, test in (("digit that is not decimal", lambda x: x.isdigit() and not x.isdecimal()), ("control character that is no space", lambda x: ord(x) < 32 and not x.isspace()),
                           ("two capitals", lambda x: len(x.upper()) > 1), ("wide", lambda x: E.unicodedata.east_asian_width(x) == "W"), ("combining", lambda x: E.unicodedata.combining(x))):
            self.assertTrue(any(map(test, have)), what)
        self.assertLess(len(have), 400)

    def test_what_is_deep_inside_and_what_is_given_by_name_changes_too(self):
        def f(a, mode="fast", *, size=10, other=None):
            return a
        named = {"f": (["a", "mode", "size", "other"], {"mode": "fast", "size": 10, "other": None})}
        kw = R.dumps([[("k", {"n": [1, 2]})], {"mode": "slow"}], {}, None)
        eps = E.make({"episodes": [{"id": "t", "ops": [{"k": "fn", "n": "f", "a": kw, "o": None}]}]}, "", named)
        calls = [pickle.loads(base64.b64decode(e["ops"][-1]["a"])) for e in eps]
        deep = [a[0] for a, _ in calls]
        self.assertTrue(any(t[0] == "k" and type(t[1]) is dict and t[1].get("n") not in ([1, 2], None) for t in deep), "a list in a dict in a tuple")
        self.assertTrue(any(t[0] != "k" for t in deep))
        self.assertTrue(any(k["mode"] not in ("slow", "fast") for _, k in calls), "given by name")
        self.assertTrue(any(k.get("size", 10) != 10 for _, k in calls), "never given by a test")
        self.assertTrue(all("other" not in k for _, k in calls), "a default of None does not say what it takes")

    def test_a_call_late_in_its_test_is_a_base_too(self):
        early = [{"k": "init", "n": "__init__", "a": blob(), "oid": 1}, *[{"k": "call", "n": "add", "a": blob(i), "o": 1} for i in range(60)]]
        rec = {"episodes": [{"id": "t", "ops": [*early, {"k": "fn", "n": "f", "a": blob("x"), "o": None}, {"k": "call", "n": "late", "a": blob("x"), "o": 1},
                                                {"k": "init", "n": "__init__", "a": blob(), "oid": 2}, {"k": "call", "n": "short", "a": blob("x"), "o": 2}]}]}
        eps = E.make(rec, "")
        by = {n: next(e["ops"] for e in eps if e["ops"][-1]["n"] == n) for n in ("f", "late", "short", "add")}
        self.assertEqual(len(by["f"]), 1)
        self.assertEqual((len(by["late"]), by["late"][0]["k"]), (E.PREFIX + 1, "init"))
        self.assertEqual([o["n"] for o in by["short"]], ["__init__", "short"])

    def test_the_limit_cuts_every_argument_not_the_last_one(self):
        rec = {"episodes": [{"id": "t", "ops": [{"k": "fn", "n": "f", "a": blob("Ab 1", "cd 2", "ef 3", [("a", 1)], 5), "o": None, "out": 1}]}]}
        eps = asked(E.make(rec, "X = 9\n"), "f")
        self.assertEqual(len(eps), E.PER_CALL)
        for i, v in enumerate(("Ab 1", "cd 2", "ef 3", [("a", 1)], 5)):
            self.assertGreater(sum(a[i] != v for a in eps), 60, i)

    def test_a_late_difference_in_a_long_value_is_seen(self):
        a, b = "x" * 500 + "a", "x" * 500 + "b"
        self.assertNotEqual(R.show(a), R.show(b))
        self.assertEqual(R.show(a), R.show("x" * 500 + "a"))
        self.assertLess(len(R.show(a)), 300)
        self.assertNotEqual(R.outcome(None, ValueError(a), (), {}, None, "fn", {}, None), R.outcome(None, ValueError(b), (), {}, None, "fn", {}, None))
        self.assertEqual(R.show("short"), "str:'short'")


@unittest.skipUnless(PY, "set PG_TEST_PYTEST_PY")
class Used(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name) / "p"
        (d / "tests").mkdir(parents=True)
        (d / "m.py").write_text(SRC, encoding="utf-8")
        (d / "tests" / "test_m.py").write_text(TESTS, encoding="utf-8")
        cls.work, cls.limit = Path(cls.tmp.name) / "w", A.EDGE_LIMIT_S
        A.EDGE_LIMIT_S = 1
        cls.v = A.prepare(d, "m", cls.work, PY)
        cls.unit = json.loads((cls.work / "unit.json").read_text(encoding="utf-8"))
        cls.base = json.loads((cls.work / "baseline.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        A.EDGE_LIMIT_S = cls.limit
        cls.tmp.cleanup()

    def differs(self, body):
        nd = Path(tempfile.mkdtemp(dir=self.tmp.name))
        (nd / "pg_native.py").write_text(body, encoding="utf-8")
        got, _ = A.replay_outcomes(PY, self.unit, A._spec(nd, "w", self.unit, nd, plain=True), nd, "w", self.work / "record.json")
        return [k for k, v in self.base.items() if got.get(k) != v]

    def test_mistakes_the_tests_miss_are_seen_and_a_good_version_is_not_blamed(self):
        self.assertEqual(self.differs(GOOD), [])
        for what, (old, new) in WRONG.items():
            self.assertEqual(GOOD.count(old), 1, what)
            bad = self.differs(GOOD.replace(old, new))
            self.assertTrue(bad, what)
            self.assertTrue(any(k.startswith("edge/") for k in bad), what)      # the older variants of a recorded call find some of them too

    def test_inputs_the_original_does_not_survive_are_dropped_and_counted(self):
        e = self.v["edge_questions"]
        self.assertEqual(self.v["verdict"], "ok", self.v)
        self.assertEqual(e["none_for"], [])
        self.assertGreater(e["asked"], 300)
        self.assertGreaterEqual(e["dropped_on_original"], A.EDGE_DROPS + 1, "wait() never returns for large numbers, die(2) ends the process")
        self.assertGreater(e["not_tried"], 0, "the rest of wait() is given up, and said")
        self.assertTrue(any(k.startswith("edge/die/") for k in self.base), "the function after it is still asked")


if __name__ == "__main__":
    unittest.main()
