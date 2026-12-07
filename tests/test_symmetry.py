"""The core must not know any language; slugs must not collide; older databases keep their human fields."""
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import ROOT, SAMPLE, portgauge  # noqa: E402

sys.path.insert(0, ROOT)
from portgauge.core.golden import slug  # noqa: E402


class Boundary(unittest.TestCase):
    FORBIDDEN = re.compile(r"\bimport ast\b|\bcargo\b|\brustc\b|rust_dst|python_src|\bRust\b|\bcrate\b", re.I)

    def files(self):
        out = [os.path.join(ROOT, "portgauge", n) for n in ("cli.py", "config.py")]
        for dp, _, fn in os.walk(os.path.join(ROOT, "portgauge", "core")):
            out += [os.path.join(dp, f) for f in fn if f.endswith(".py")]
        return out

    def test_core_cli_config_name_no_language(self):
        for p in self.files():
            for n, line in enumerate(open(p, encoding="utf-8"), 1):
                if re.search(r"legacy|older databases|_BUILTIN|\"rust\"|rust_workspace|rust_side|py_side", line, re.I):
                    continue
                self.assertIsNone(self.FORBIDDEN.search(line), f"{os.path.basename(p)}:{n}: {line.strip()}")

    def test_negative_control_the_scan_does_catch_a_language_word(self):
        self.assertIsNotNone(self.FORBIDDEN.search("import ast"))
        self.assertIsNotNone(self.FORBIDDEN.search("subprocess cargo check"))

    def test_registry_is_symmetric(self):
        from portgauge.adapters import source_adapter, target_adapter
        self.assertEqual(source_adapter("python").NAME, "python")
        self.assertTrue(hasattr(target_adapter("rust"), "check"))
        with self.assertRaises(Exception):
            target_adapter("python")        # a Python target is documented in ADAPTER.md but not implemented yet


class Slug(unittest.TestCase):
    def test_old_colliding_keys_get_different_slugs(self):
        a, b = slug("a/b_c.py::x"), slug("a/b/c.py::x")
        self.assertNotEqual(a, b)
        self.assertEqual(a, slug("a/b_c.py::x"))      # stable

    def test_safe_file_name(self):
        self.assertRegex(slug("src/m.py::C.m"), r"^[a-z0-9_]+$")


class LegacyDb(unittest.TestCase):
    def test_old_column_names_are_read_on_rebuild(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "src"))
        with open(os.path.join(d, "src", "m.py"), "w", encoding="utf-8") as f:
            f.write(SAMPLE)
        portgauge(d, "init")
        p = os.path.join(d, "portgauge.toml")
        with open(p, encoding="utf-8") as f:
            t = f.read().replace('scan_dirs = ["."]', 'scan_dirs = ["src"]')
        with open(p, "w", encoding="utf-8") as f:
            f.write(t)
        portgauge(d, "inventory", "build")
        con = sqlite3.connect(os.path.join(d, "portgauge.db"))
        con.execute("update functions set target_replace='yes' where key_text='src/m.py::add'")
        for tb in ("functions", "env_config", "extlib_calls"):
            con.execute(f"alter table {tb} rename column target_replace to rust_replace")
            con.execute(f"alter table {tb} rename column target_card to rust_card")
        con.commit()
        con.close()
        rc, _, err = portgauge(d, "inventory", "build")
        self.assertEqual(rc, 0, err)
        _, out, _ = portgauge(d, "--json", "inventory", "sql", "select target_replace from functions where key_text='src/m.py::add'")
        self.assertEqual(json.loads(out)["rows"], [["yes"]])


class Kb(unittest.TestCase):
    def test_direction_column_and_reverse_lookup_column(self):
        from portgauge.core import kb
        cfg = {"source_lang": "python", "target_lang": "rust", "knowledge": ""}
        pair, dirs = kb.dirs_for(cfg)
        rows, _ = kb.load("semantics", dirs)
        self.assertEqual(pair, "py-rust")
        self.assertTrue(all(r["direction"] for r in rows))
        self.assertEqual(kb.dirs_for({"source_lang": "rust", "target_lang": "python", "knowledge": ""})[0], "py-rust")
        self.assertEqual(kb.source_col({"source_lang": "rust"}), "rust_side")
        hit = kb.lookup("equivalents", dirs, "serde_json", "rust_side")
        self.assertTrue(hit["found"])


if __name__ == "__main__":
    unittest.main()
