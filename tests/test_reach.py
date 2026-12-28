"""What the questions do not reach, and simpler inputs: inside.py-side functions called directly, no other interpreter needed."""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "portgauge" / "adapters" / "python_src"
sys.path.insert(0, str(HERE))
import reach  # noqa: E402
import recorder as R  # noqa: E402

SOURCE = '''def pick(xs, n=2, *, strict=False):
    if n < 0:
        raise ValueError("n")
    if len(xs) > 100:
        return None
    keep = [x for x in xs if x]
    return keep[:n]


class Box:
    def __init__(self, v):
        self.v = v

    @property
    def twice(self):
        return self.v * 2

    def add(self, w):
        if w is None:
            return self
        self.v += w
        return self.v

    @staticmethod
    def zero():
        return 0
'''


def op(kind, name, *args, o=None, **kw):
    return {"k": kind, "n": name, "a": R.dumps([list(args), kw], {}, None), "o": o}


class Reach(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        f = Path(self.tmp.name) / "pg_reach_sample.py"
        f.write_text(SOURCE, encoding="utf-8")
        self.mod = types.ModuleType("pg_reach_sample")
        exec(compile(SOURCE, str(f), "exec"), self.mod.__dict__)
        sys.modules["pg_reach_sample"] = self.mod
        self.addCleanup(sys.modules.pop, "pg_reach_sample")

    def asked(self, attr, episodes):
        q = Path(self.tmp.name) / "q.json"
        q.write_text(json.dumps({"episodes": [{"id": f"e{i}", "ops": ops} for i, ops in enumerate(episodes)], "variants": []}), encoding="utf-8")
        before = sys.gettrace()
        res = reach.asked([{"module": "pg_reach_sample", "attr": attr, "native": attr}], [q], lambda name=None: getattr(self.mod, attr))
        self.assertIs(sys.gettrace(), before)
        return res

    def test_function(self):
        r = self.asked("pick", [[op("fn", "pick", [1, 0, 2])], [op("fn", "pick", (1,), 5)]])["pick"]
        self.assertEqual([t for _, t in r["lines_not_run"]], ['raise ValueError("n")', "return None"])
        self.assertEqual((r["kinds"], r["never_given"], r["raised"], r["calls"]), ({"xs": ["list", "tuple"], "n": ["int"]}, ["strict"], 0, 2))
        r = self.asked("pick", [[op("fn", "pick", [0] * 200, 1, strict=True)], [op("fn", "pick", [1], -1)], [op("fn", "pick", [1])]])["pick"]
        self.assertEqual((r["lines_not_run"], r["never_given"], r["raised"]), ([], [], 1))

    def test_class(self):
        r = self.asked("Box", [[op("init", "__init__", 3, o=1), op("call", "add", 4, o=1)]])
        self.assertEqual([t for _, t in r["add"]["lines_not_run"]], ["return self"])
        self.assertEqual((r["add"]["kinds"], r["__init__"]["kinds"], r["zero"]["calls"], r["twice"]["calls"]), ({"w": ["int"]}, {"v": ["int"]}, 0, 0))

    def test_simpler_ends_at_the_edge_and_never_goes_back_up(self):
        def shrink(v, bad):
            for _ in range(200):
                v2 = next((x for x in reach.simpler(v) if bad(x)), None)
                if v2 is None:
                    return v
                v = v2
            self.fail(f"no end: {v!r}")
        self.assertEqual(shrink(2 ** 128 + 5, lambda x: x > 1000), 1001)
        self.assertEqual(shrink(-9 ** 40, lambda x: x < -77), -78)
        self.assertEqual(shrink("xyz \u00e9 h\u00e9llo " * 30, lambda s: "\u00e9" in s and len(s) > 5), "aaa\u00e9aa")
        self.assertEqual(shrink([5, "abc", [9, 8, 700]], lambda v: any(type(e) is list and sum(e) > 99 for e in v)), [[100]])
        self.assertEqual(shrink({"a": 1, "b": [1, 2, 3]}, lambda d: len(d.get("b", ())) > 1), {"b": [0, 0]})
        for v in (0, 0.0, "", b"", [], (), {}, None, True, float("nan"), float("inf"), object()):
            self.assertIs(shrink(v, lambda x: False), v)

    def test_smaller_drops_calls_that_are_not_needed_but_keeps_the_object(self):
        ep = {"id": "x", "ops": [op("init", "__init__", 3, o=1), op("call", "add", 4, o=1), op("call", "add", 5, o=1)]}
        got = reach.smaller([ep])
        self.assertTrue(all(e["ops"][0]["k"] == "init" for _, e, _ in got))
        self.assertEqual(min(len(e["ops"]) for _, e, _ in got), 2)
        self.assertEqual(reach.text(ep), "new object(3); then add(4); then add(5)")


if __name__ == "__main__":
    unittest.main()
