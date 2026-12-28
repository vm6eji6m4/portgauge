"""Inputs that somebody chose count against the converted code only when they are of a type the code is made for; the others are listed apart."""
import sys
import types
import typing
import unittest
from pathlib import Path

from portgauge.adapters.python_src import autoprep as A
from portgauge.adapters.python_src import whole as W

sys.path.insert(0, str(A.HERE))
import cases as C  # noqa: E402
import recorder as R  # noqa: E402


def op(name, *args, **kw):
    return {"k": "fn", "n": name, "a": R.dumps([list(args), kw], {}, None), "o": None}


def noted(a: int, b: typing.Optional[str] = None, *rest: float, **more: "list[int]"):
    return a


def plain(a, b="x", c=None):
    return a


class Box:
    def __init__(self, size: int):
        self.size = size

    def put(self, pairs: "typing.List[typing.Tuple[str, int]]"):
        return pairs

    @staticmethod
    def make(n):
        return n


class Column(unittest.TestCase):
    def types(self, *ops):
        mod = types.SimpleNamespace(noted=noted, plain=plain)
        return C.Types([{"module": "m", "attr": "noted"}, {"module": "m", "attr": "plain"}], lambda _: mod, {"episodes": [{"id": "t", "ops": list(ops)}]})

    def test_annotations_decide(self):
        t = self.types(op("noted", 1))
        for good in (op("noted", 2 ** 70), op("noted", True), op("noted", 1, None), op("noted", 1, "\u00e9"), op("noted", 1, "a", 1.5, 2), op("noted", a=3, z=[1])):
            self.assertIsNone(t.wrong(good), good)
        for bad in (op("noted", "1"), op("noted", 1.5), op("noted", None), op("noted", 1, b"a"), op("noted", 1, "a", "b"), op("noted", 1, z=["a"]), op("noted"), op("noted", 1, a=2)):
            self.assertIsNotNone(t.wrong(bad), bad)

    def test_without_annotations_the_recorded_types_decide(self):
        t = self.types(op("plain", [("k", 1)]), op("plain", "text"))
        for good in (op("plain", []), op("plain", [("", 2), ("k", 1.5)]), op("plain", ""), op("plain", "a", "other"), op("plain", "a", "b", object)):
            self.assertIsNone(t.wrong(good))
        for bad in (op("plain", 5), op("plain", [["k", 1]]), op("plain", [(b"k", 1)]), op("plain", None), op("plain", "a", 3)):
            self.assertIsNotNone(t.wrong(bad))
        self.assertIsNone(self.types().wrong(op("plain", 5)), "nothing is known: it counts")

    def test_methods(self):
        t = C.Types([{"module": "m", "attr": "Box"}], lambda _: types.SimpleNamespace(Box=Box), {"episodes": [{"id": "t", "ops": [op("make", "x")]}]})
        self.assertIsNone(t.wrong(op("__init__", 3)))
        self.assertIsNotNone(t.wrong(op("__init__", "3")))
        self.assertIsNone(t.wrong(op("put", [("a", 1), ("a", 2)])))
        self.assertIsNotNone(t.wrong(op("put", [("a", "1")])))
        self.assertIsNotNone(t.wrong(op("put", [("a", 1, 2)])))
        self.assertIsNone(t.wrong(op("make", "y")))
        self.assertIsNotNone(t.wrong(op("make", 1)))

    def test_what_a_wrong_call_excuses(self):
        ok, err = ["int:1", [], "Box{}"], ["raises TypeError: no", [], "Box{}"]
        # 0 wrong and taken by the original, 1 right after it; 2: wrong but refused by both, right after it
        stable = {"a#0": ok, "a#1": ok, "b#0": err, "b#1": ok, "c#0": err, "c#1": ok, "d#0": ok}
        got = {"a#0": err, "a#1": err, "b#0": err, "b#1": err, "c#0": ok, "c#1": err, "d#0": err}
        wrong = {"a#0": "w", "b#0": "w", "c#0": "w"}
        bad, _ = W.judge(stable, got)
        out = W.excused(bad, wrong, stable, got)
        self.assertEqual(set(out), {"a#0", "a#1", "c#0", "c#1"})
        self.assertEqual({k for k in bad if k not in out}, {"b#1", "d#0"}, "a call both refuse leaves nothing behind; a call of the right type counts")


if __name__ == "__main__":
    unittest.main()
