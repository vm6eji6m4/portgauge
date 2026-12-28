"""A wrong-typed call to a plain function excuses nothing after it, and the shrinker does not move to another kind of input."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from portgauge.adapters.python_src import autoprep as A
from portgauge.adapters.python_src import explain as X
from portgauge.adapters.python_src import whole as W


class Review(unittest.TestCase):
    def test_a_wrong_call_of_a_plain_function_excuses_nothing_later(self):
        # no object: state is None. seats("x", 1) returns on both, then hits() really differs
        stable = {"a#0": ["str:'x'", [], None], "a#1": ["int:1", [], None]}
        got = {"a#0": ["str:'x'", [], None], "a#1": ["int:2", [], None]}
        bad, _ = W.judge(stable, got)
        self.assertEqual(W.excused(bad, {"a#0": "asked is annotated int"}, stable, got), {})

    def test_shrinking_keeps_the_kind_of_answer(self):
        given, odd = "int:0", "raises IndexError: tuple index out of range"
        step = [{"id": "e", "ops": [{"n": "best"}]}]

        def replay(python, unit, spec, d, tag, fq, **kw):
            eps = json.loads(Path(fq).read_text(encoding="utf-8"))["variants"]
            return {f"{e['id']}#0": [(odd if e["id"] == "small" else given) if tag != "n" else "other", [], None] for e in eps}, None

        def run(python, args, root, timeout):
            Path(args[-1]).write_text(json.dumps({"given": ["best(rows)"], "smaller": [[0, {"id": "small", "ops": [{"n": "best"}]}, "best([()])"]]}), encoding="utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            q = Path(tmp) / "q.json"
            q.write_text(json.dumps({"episodes": step, "variants": []}), encoding="utf-8")
            with mock.patch.object(A, "replay_outcomes", replay), mock.patch.object(A, "_run", run), mock.patch.object(A, "_spec", lambda *a, **k: "spec"):
                out = X.shrink("py", tmp, {"root": tmp}, "native", q, ["e#0"])
        self.assertEqual(out[0]["input"], "best(rows)")


if __name__ == "__main__":
    unittest.main()
