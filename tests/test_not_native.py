"""A draft that writes the unit back in Python (or hides it from counting) is rejected, however well it compares."""
import json
import tempfile
import unittest
from pathlib import Path

from portgauge.adapters.python_src import whole as W

UNIT = {"source": "class R:\n    def read(self): pass\n    alias = staticmethod(len)\n"}


class NotNativeTest(unittest.TestCase):
    def check(self, code, counts):
        with tempfile.TemporaryDirectory() as d:
            rec, cf = Path(d, "record.json"), Path(d, "counts.json")
            rec.write_text(json.dumps({"episodes": [{"ops": [{"n": "__init__"}, {"n": "read"}, {"n": "alias"}]}]}), encoding="utf-8")
            cf.write_text(json.dumps({"counts": counts}), encoding="utf-8")
            return W.not_native(UNIT, code, rec, [cf])

    def test_native_draft_passes(self):      # control; `alias` is not a def of the original, so it is not required
        self.assertEqual(self.check('#[pymethods] impl R { fn read(&self) {} }\nlet x = py.import("builtins")?.getattr("len")?;', {"R.read": 3}), [])

    def test_python_text_is_rejected(self):
        self.assertTrue(self.check('builtins.getattr("exec")?.call1((SRC, &ns))?;\nconst SRC: &str = "\nclass R:\n    def read(self): pass";', {"R.read": 3}))

    def test_one_line_constant_is_allowed(self):
        self.assertEqual(self.check('builtins.getattr("eval")?.call1(("lambda s: s",))?;', {"R.read": 3}), [])

    def test_uncounted_method_is_rejected(self):
        self.assertTrue(self.check("", {}))

    def test_error_wording_class(self):
        e = ["raises TypeError: takes 1 argument", ["int:1"], None]
        stable = {"a": e, "b": e, "c": e, "d": ["raises ValueError: x", [], None]}
        got = {"a": ["raises TypeError: takes 1 arguments", ["int:1"], None], "b": ["raises ValueError: takes 1 argument", ["int:1"], None],
               "c": ["raises TypeError: other", ["int:2"], None], "d": ["raises ValueError: y", [], None]}
        self.assertEqual(W.judge(stable, got), (["b", "c", "d"], ["a"]))

    def test_model_failure_is_not_a_wrong_answer(self):
        from unittest import mock
        from portgauge.models import CliModel
        m = CliModel.__new__(CliModel)
        m.command, m.extra, m.prompt_via = ["x"], [], "arg"
        fail = mock.Mock(status="ok", returncode=0, stdout="error: RESOURCE_EXHAUSTED", stderr="")
        good = mock.Mock(status="ok", returncode=0, stdout="```rust\nfn a() {}\n```", stderr="")
        with mock.patch("portgauge.models.model_adapter", return_value=m), mock.patch.object(W.shutil, "which", return_value="x"), tempfile.TemporaryDirectory() as d:
            ask = W.model_ask("agy")
            with mock.patch.object(W.L, "run_limited", return_value=good):
                self.assertIn("fn a", ask(d, "p"))
            with mock.patch.object(W.L, "run_limited", return_value=fail), self.assertRaises(W.A.PortGaugeError):
                ask(d, "p")


if __name__ == "__main__":
    unittest.main()
