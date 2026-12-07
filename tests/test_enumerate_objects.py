"""Enumeration follows objects from external calls and finds config reads; things that are NOT such objects stay out (negative controls)."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from portgauge.adapters.python_src import enumerate_source  # noqa: E402

SRC = '''import json
import os
import mylib
from other import Model as M


def load():
    return M("x")


class W:
    def __init__(self):
        self.btn = mylib.Button()
        self.btn.clicked.connect(self.go)

    def go(self):
        m = load()
        m.run(1)
        r = mylib.thing(2).value()
        cfg = json.loads("{}")
        cfg["k"] = cfg.get("z", 1)
        os.environ["A"] = "1"
        plain = len([1])
        plain.append(2)
        scheme, host = mylib.parse(4)
        host.startswith('x')
        n = notlib_local(3)
        n.run()


def notlib_local(x):
    return x
'''


class Enum(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "src"))
        with open(os.path.join(d, "src", "m.py"), "w", encoding="utf-8") as f:
            f.write(SRC)
        cfg = {"source_root": d, "scan_dirs": ["src"], "exclude_dirs": []}
        rows, _ = enumerate_source(cfg)
        self.syms = {r["symbol"] for r in rows["extlib_calls"] if r["kind"] == "call"}
        self.env = [(r["kind"], r["key"]) for r in rows["env_config"]]

    def test_object_from_helper_and_attribute_and_chain(self):
        self.assertIn("other.Model(instance).run", self.syms)              # m = load(); m.run()
        self.assertIn("mylib.Button(self.btn).clicked.connect", self.syms)  # self.btn tracked, attribute chain
        self.assertIn("mylib.thing(instance).value", self.syms)            # call on the result of an external call

    def test_non_external_objects_are_not_followed(self):                  # negative control
        self.assertFalse(any(s.endswith(".append") or "notlib_local" in s for s in self.syms))

    def test_unpacked_elements_are_not_taken_for_the_whole_result(self):    # negative control: host is one element, not the parse() result
        self.assertIn("mylib.parse", self.syms)
        self.assertFalse(any("mylib.parse(instance)" in s for s in self.syms))

    def test_config_reads_and_env_write(self):
        kinds = {k for k, _ in self.env}
        self.assertTrue({"config-file-load", "config-key(heuristic)", "env-write"} <= kinds)
        self.assertEqual(sum(1 for k, _ in self.env if k == "config-key(heuristic)"), 2)    # cfg["k"] and cfg.get("z")


def _enum(src):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "src"))
    with open(os.path.join(d, "src", "m.py"), "w", encoding="utf-8") as f:
        f.write(src)
    rows, _ = enumerate_source({"source_root": d, "scan_dirs": ["src"], "exclude_dirs": []})
    return {r["symbol"] for r in rows["extlib_calls"] if r["kind"] == "call"}


class Rebinding(unittest.TestCase):
    def test_same_name_from_two_external_calls_keeps_both(self):
        syms = _enum("import liba\nimport libb\n\n\ndef f(flag):\n    x = liba.make()\n    x.go()\n    x = libb.build()\n    x.go()\n")
        self.assertIn("liba.make(instance).go", syms)
        self.assertIn("libb.build(instance).go", syms)

    def test_one_external_base_is_not_duplicated(self):                     # negative control: same base twice gives no extra rows
        syms = _enum("import liba\n\n\ndef f():\n    x = liba.make()\n    x.go()\n    x = liba.make()\n    x.go()\n")
        self.assertEqual({s for s in syms if s.endswith(".go")}, {"liba.make(instance).go"})

    def test_fallback_import_alias_stays_with_the_normal_import(self):
        src = "try:\n    import threading\nexcept ImportError:\n    import dummy_threading as threading\n\nt = threading.Thread()\n"
        self.assertFalse(any("threading" in s for s in _enum(src)))          # stdlib, not an external call

    def test_fallback_import_does_not_hide_an_external_first_choice(self):   # negative control
        src = "try:\n    import ujson as js\nexcept ImportError:\n    import json as js\n\njs.loads('1')\n"
        self.assertIn("ujson.loads", _enum(src))


if __name__ == "__main__":
    unittest.main()
