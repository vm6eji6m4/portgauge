"""golden / pair / row-pass: positive and negative controls. Needs cargo (a missing cargo FAILS here, never skips)."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_rust import w, cargo_env  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
PY = '''import json


def add(a, b):
    return a + b


def rep(a):
    return json.dumps({"b": 2, "a": a})


def ratio(a, b):
    return a / b
'''
ADD = "src/m.py::add"
REP = "src/m.py::rep"
RATIO = "src/m.py::ratio"
from portgauge.core.golden import slug  # noqa: E402
MOD = {k: slug(k) for k in (ADD, REP, RATIO)}


def pg(cwd, *args):
    p = subprocess.run([sys.executable, "-m", "portgauge", "--json", *args], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", env=dict(cargo_env(), PYTHONPATH=ROOT, PYTHONIOENCODING="utf-8"))
    return p.returncode, p.stdout, p.stderr


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        w(os.path.join(self.d, "src", "m.py"), PY)
        pg(self.d, "init")
        p = os.path.join(self.d, "portgauge.toml")
        with open(p, encoding="utf-8") as f:
            t = f.read().replace('scan_dirs = ["."]', 'scan_dirs = ["src"]')
        with open(p, "w", encoding="utf-8") as f:
            f.write(t)
        self.assertEqual(pg(self.d, "inventory", "build")[0], 0)
        rs = os.path.join(self.d, "rust")
        w(os.path.join(rs, "Cargo.toml"), '[package]\nname = "pg_core"\nversion = "0.0.0"\nedition = "2021"\n[dependencies]\nserde_json = "1"\n')
        w(os.path.join(rs, "src", "lib.rs"), "".join(f"pub mod {m};\n" for m in MOD.values()))
        for k, m in MOD.items():
            w(os.path.join(rs, "src", m + ".rs"), "")
        self.rs = rs

    def rust(self, key, body):
        w(os.path.join(self.rs, "src", MOD[key] + ".rs"), body)

    def graph(self, key, fn, params, returns):
        w(os.path.join(self.d, "graph", MOD[key] + ".json"),
          json.dumps({"target_lang": "rust", "target_fn": fn, "params": [{"name": n, "type": t} for n, t in params], "returns": returns}))

    def golden(self, key, inputs, *extra):
        w(os.path.join(self.d, "in.json"), json.dumps(inputs))
        return pg(self.d, "golden", "record", "--key", key, "--inputs", os.path.join(self.d, "in.json"), *extra)

    def pair(self, key, *extra):
        return pg(self.d, "pair", "--key", key, *extra)

    # 10 cases, 8 with a negative b: whatever way they split into the visible and the hidden half, at least 3 negative ones are visible
    NEG = [[1, 2], [3, 4]] + [[10 + i, -3 - i] for i in range(8)]

    def setup_add(self, body="pub fn add(a: i64, b: i64) -> i64 { a + b }\n", inputs=None):
        self.graph(ADD, "add", [("a", "i64"), ("b", "i64")], "i64")
        self.rust(ADD, body)
        rc, _, err = self.golden(ADD, inputs or [[1, 2], [10, -3]])
        self.assertEqual(rc, 0, err)


class Pair(Base):
    def test_green(self):
        self.setup_add()
        rc, out, err = self.pair(ADD)
        self.assertEqual(rc, 0, err + out)
        j = json.loads(out)
        self.assertEqual((j["cases_total"], j["cases_passed"]), (2, 2))

    def test_wrong_body_is_red_and_first_diff_points_at_case(self):
        self.setup_add("pub fn add(a: i64, b: i64) -> i64 { if b < 0 { a - b } else { a + b } }\n", self.NEG)
        rc, out, _ = self.pair(ADD)
        j = json.loads(out)
        self.assertEqual(rc, 1)
        self.assertEqual(j["cases_total"], 10)
        self.assertEqual(j["cases_passed"], 2, "only the two cases with a non-negative b pass")
        d = j["first_diff"]
        self.assertTrue(d["case"].startswith("case_"))
        with open(os.path.join(self.d, "golden", MOD[ADD], d["case"]), encoding="utf-8") as f:
            case = json.load(f)
        self.assertEqual(case["split"], "train", "only a visible case is ever described")
        self.assertEqual(d["expected"], str(case["expected"]))

    def test_altered_golden_file_is_detected(self):
        self.setup_add()
        p = os.path.join(self.d, "golden", MOD[ADD], "case_001.json")
        with open(p, encoding="utf-8") as f:
            t = f.read()
        with open(p, "w", encoding="utf-8") as f:
            f.write(t.replace('"expected": 3', '"expected": 4'))
        rc, _, err = self.pair(ADD)
        self.assertEqual(rc, 1)
        self.assertIn("hash mismatch", err)

    def test_int_vs_float_exact_is_red(self):
        self.graph(RATIO, "ratio", [("a", "i64"), ("b", "i64")], "i64")
        self.rust(RATIO, "pub fn ratio(a: i64, b: i64) -> i64 { a / b }\n")
        self.assertEqual(self.golden(RATIO, [[6, 3]])[0], 0)       # python 6/3 == 2.0 (float)
        rc, out, _ = self.pair(RATIO)
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["first_diff"]["expected"], "2.0")

    def test_float_tol_green(self):
        self.graph(RATIO, "ratio", [("a", "f64"), ("b", "f64")], "f64")
        self.rust(RATIO, "pub fn ratio(a: f64, b: f64) -> f64 { a / b + 1e-12 }\n")
        self.assertEqual(self.golden(RATIO, [[1, 3]], "--compare", "float_tol", "--tol", "1e-9")[0], 0)
        self.assertEqual(self.pair(RATIO)[0], 0)

    def test_parsed_json_ignores_key_order_but_exact_does_not(self):
        self.graph(REP, "rep", [("a", "i64")], "String")
        self.rust(REP, 'pub fn rep(a: i64) -> String { format!("{{\\"a\\":{},\\"b\\":2}}", a) }\n')
        self.assertEqual(self.golden(REP, [[1]], "--compare", "parsed_json")[0], 0)
        self.assertEqual(self.pair(REP)[0], 0)
        self.assertEqual(self.golden(REP, [[1]], "--compare", "exact")[0], 0)
        self.assertEqual(self.pair(REP)[0], 1)

    def test_zero_cases_exit3(self):
        self.graph(ADD, "add", [("a", "i64"), ("b", "i64")], "i64")
        self.assertEqual(self.golden(ADD, [])[0], 3)
        self.assertEqual(self.pair(ADD)[0], 3)

    def test_cheating_body_fails_on_the_other_case(self):
        self.setup_add("pub fn add(_a: i64, _b: i64) -> i64 { 3 }\n")
        rc, out, _ = self.pair(ADD)
        j = json.loads(out)
        self.assertEqual((rc, j["cases_passed"]), (1, 1))

    def test_stale_golden_after_source_change(self):
        self.setup_add()
        with open(os.path.join(self.d, "src", "m.py"), "w", encoding="utf-8") as f:
            f.write(PY.replace("return a + b", "return a + b + 0"))
        pg(self.d, "inventory", "build")
        rc, _, err = self.pair(ADD)
        self.assertEqual(rc, 1)
        self.assertIn("re-record", err)

    def test_panic_is_a_failed_case_not_an_aborted_run(self):
        self.setup_add("pub fn add(a: i64, b: i64) -> i64 { if b < 0 { panic!(\"x\") } else { a + b } }\n", self.NEG)
        rc, out, _ = self.pair(ADD)
        j = json.loads(out)
        self.assertEqual((rc, j["cases_passed"], j["first_diff"]["status"]), (1, 2, "panic"))

    def test_missing_graph_is_an_error(self):
        self.rust(ADD, "pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        self.assertEqual(self.golden(ADD, [[1, 2]])[0], 0)
        rc, _, err = self.pair(ADD)
        self.assertEqual(rc, 1)
        self.assertIn("no graph file", err)


class RowPass(Base):
    def status(self, key):
        c = sqlite3.connect(os.path.join(self.d, "portgauge.db"))
        try:
            return c.execute("select status from functions where key_text=?", (key,)).fetchone()[0]
        finally:
            c.close()

    def greens(self):
        self.setup_add()
        self.assertEqual(pg(self.d, "check", "--key", ADD, "--record")[0], 0)
        self.assertEqual(self.pair(ADD, "--record")[0], 0)

    def test_green_check_and_pair_allow_row_pass(self):
        self.greens()
        self.assertEqual(pg(self.d, "row-pass", "--key", ADD)[0], 0)
        self.assertEqual(self.status(ADD), "row-passed")

    def test_pair_missing_refuses(self):
        self.setup_add()
        self.assertEqual(pg(self.d, "check", "--key", ADD, "--record")[0], 0)
        rc, _, err = pg(self.d, "row-pass", "--key", ADD)
        self.assertEqual(rc, 1)
        self.assertIn("no pair verification", err)

    def test_rust_file_changed_after_green_refuses(self):
        self.greens()
        self.rust(ADD, "pub fn add(a: i64, b: i64) -> i64 { a + b + 0 }\n")
        rc, _, err = pg(self.d, "row-pass", "--key", ADD)
        self.assertEqual(rc, 1)
        self.assertIn("different target file", err)
        self.assertEqual(self.status(ADD), "")

    def test_source_changed_after_green_refuses(self):
        self.greens()
        with open(os.path.join(self.d, "src", "m.py"), "w", encoding="utf-8") as f:
            f.write(PY.replace("return a + b", "return a + b + 0"))
        pg(self.d, "inventory", "build")
        rc, _, err = pg(self.d, "row-pass", "--key", ADD)
        self.assertEqual(rc, 1)
        self.assertIn("different source body", err)

    def test_scan_hit_refuses(self):
        self.setup_add("pub fn add(a: i64, b: i64) -> i64 { let x: Option<i64> = Some(a + b); x.unwrap() }\n")
        self.assertEqual(pg(self.d, "check", "--key", ADD, "--record")[0], 0)
        self.assertEqual(self.pair(ADD, "--record")[0], 0)
        rc, _, err = pg(self.d, "row-pass", "--key", ADD)
        self.assertEqual(rc, 1)
        self.assertIn("scan hits", err)

    def test_status_cannot_be_set_by_hand(self):
        rc, out, _ = pg(self.d, "inventory", "sql", "select id from functions order by id")
        rid = str(json.loads(out)["rows"][0][0])
        rc, _, err = pg(self.d, "inventory", "set", "functions", rid, "status=row-passed", "--by", "t")
        self.assertEqual(rc, 1)
        self.assertIn("only be set by its gate", err)


if __name__ == "__main__":
    unittest.main()
