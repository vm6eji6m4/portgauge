"""scan-rust and check: positive and negative controls. Needs cargo (a missing cargo is a FAILURE here, not a skip)."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import SAMPLE, portgauge  # noqa: E402

KEY = "src/m.py::add"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portgauge.core.golden import slug  # noqa: E402
MOD = slug(KEY)


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def cargo_env():
    cb = os.path.join(os.path.expanduser("~"), ".cargo", "bin")
    return dict(os.environ, PATH=os.environ.get("PATH", "") + os.pathsep + cb)


class ScanRust(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.rs = os.path.join(self.d, "rust")
        os.makedirs(os.path.join(self.rs, "src"))
        portgauge(self.d, "init")

    def scan(self, *extra):
        return portgauge(self.d, "--json", "scan", *extra)

    def test_todo_hits_exit1(self):
        w(os.path.join(self.rs, "src", "a.rs"), "pub fn f() -> i64 { todo!() }\n")
        rc, out, _ = self.scan()
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["hits"][0]["rule"], "todo")

    def test_clean_file_passes_and_counts_files(self):
        w(os.path.join(self.rs, "src", "a.rs"), "pub fn f() -> i64 { 1 }\n")
        rc, out, _ = self.scan()
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["files_scanned"], 1)

    def test_unwrap_allowlist_on_and_off(self):
        w(os.path.join(self.rs, "src", "a.rs"), "pub fn f(x: Option<i64>) -> i64 {\n    x.unwrap()\n}\n")
        self.assertEqual(self.scan()[0], 1)
        w(os.path.join(self.rs, "scan_allow.toml"), '[[allow]]\nfile = "src/a.rs"\nline = 2\nreason = "invariant: caller checked"\n')
        rc, out, _ = self.scan()
        self.assertEqual(rc, 0)
        self.assertEqual(len(json.loads(out)["allowed"]), 1)
        os.remove(os.path.join(self.rs, "scan_allow.toml"))
        self.assertEqual(self.scan()[0], 1)

    def test_allow_entry_without_reason_is_an_error(self):
        w(os.path.join(self.rs, "src", "a.rs"), "pub fn f(x: Option<i64>) -> i64 { x.unwrap() }\n")
        w(os.path.join(self.rs, "scan_allow.toml"), '[[allow]]\nfile = "src/a.rs"\nline = 1\nreason = ""\n')
        self.assertEqual(self.scan()[0], 2)

    def test_empty_dir_exit3(self):
        shutil.rmtree(os.path.join(self.rs, "src"))
        os.makedirs(os.path.join(self.rs, "src"))
        self.assertEqual(self.scan()[0], 3)

    def test_allow_attribute_hits(self):
        w(os.path.join(self.rs, "src", "a.rs"), "#[allow(dead_code)]\npub fn f() {}\n")
        rc, out, _ = self.scan()
        self.assertEqual((rc, json.loads(out)["hits"][0]["rule"]), (1, "allow-attr"))

    def test_string_and_comment_are_suspected_not_hits(self):
        w(os.path.join(self.rs, "src", "a.rs"), '// unsafe here\npub fn f() -> &\'static str { "todo!() and unsafe" }\n')
        rc, out, _ = self.scan()
        j = json.loads(out)
        self.assertEqual((rc, len(j["hits"])), (0, 0))
        self.assertGreaterEqual(len(j["suspected"]), 2)

    def test_unwrap_or_is_not_a_hit(self):
        w(os.path.join(self.rs, "src", "a.rs"), "pub fn f(x: Option<i64>) -> i64 { x.unwrap_or(0) }\n")
        self.assertEqual(self.scan()[0], 0)


class Check(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        w(os.path.join(self.d, "src", "m.py"), SAMPLE)
        portgauge(self.d, "init")
        p = os.path.join(self.d, "portgauge.toml")
        t = open(p, encoding="utf-8").read().replace('scan_dirs = ["."]', 'scan_dirs = ["src"]')
        open(p, "w", encoding="utf-8").write(t)
        self.assertEqual(portgauge(self.d, "inventory", "build")[0], 0)
        self.rs = os.path.join(self.d, "rust")
        w(os.path.join(self.rs, "Cargo.toml"), '[package]\nname = "pg_core"\nversion = "0.0.0"\nedition = "2021"\n')
        w(os.path.join(self.rs, "src", "lib.rs"), f"pub mod {MOD};\npub mod other;\n")
        w(os.path.join(self.rs, "src", "other.rs"), "pub fn o() -> i64 { 1 }\n")
        self.row = os.path.join(self.rs, "src", MOD + ".rs")

    def check(self, *extra, env=None):
        import subprocess
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = subprocess.run([sys.executable, "-m", "portgauge", "--json", "check", "--key", KEY, *extra], cwd=self.d,
                           capture_output=True, text=True, encoding="utf-8",
                           env=dict(env or cargo_env(), PYTHONPATH=root, PYTHONIOENCODING="utf-8"))
        return p.returncode, p.stdout, p.stderr

    def test_green(self):
        w(self.row, "pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        rc, out, err = self.check()
        self.assertEqual(rc, 0, err + out)
        self.assertTrue(json.loads(out)["ok"])

    def test_type_error_in_this_file_is_red_and_located(self):
        w(self.row, "pub fn add(a: i64, b: i64) -> i64 {\n    let x: i64 = \"s\";\n    a + b + x\n}\n")
        rc, out, _ = self.check()
        j = json.loads(out)
        self.assertEqual(rc, 1)
        self.assertFalse(j["ok"])
        self.assertTrue(j["diagnostics"][0]["at"].endswith(MOD + ".rs:2"), j["diagnostics"])

    def test_other_file_error_does_not_leak_into_this_row(self):
        w(self.row, "pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        w(os.path.join(self.rs, "src", "other.rs"), "pub fn o() -> i64 { \"x\" }\n")
        rc, out, _ = self.check()
        j = json.loads(out)
        self.assertEqual(rc, 0)
        self.assertTrue(j["ok"])
        self.assertGreater(j["other_file_errors"], 0)

    def test_same_error_twice_same_fingerprint_and_hint(self):
        w(self.row, "pub fn add(a: i64, b: i64) -> i64 { let x: i64 = \"s\"; a + b + x }\n")
        r1 = json.loads(self.check("--record", "--round", "1")[1])
        r2 = json.loads(self.check("--record", "--round", "2")[1])
        self.assertEqual(r1["fingerprint"], r2["fingerprint"])
        self.assertTrue(r1["fingerprint"])
        self.assertIn("hint", r2)
        self.assertNotIn("hint", r1)

    def test_green_with_record_writes_check_verification(self):
        w(self.row, "pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        self.assertEqual(self.check("--record")[0], 0)
        _, out, _ = portgauge(self.d, "--json", "inventory", "sql", "select kind, result, body_sha256 from verifications")
        self.assertEqual(json.loads(out)["rows"][0][:2], ["check", "pass"])

    def test_missing_cargo_is_exit2_not_green(self):
        w(self.row, "pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        env = dict(os.environ, PATH=os.path.dirname(sys.executable), USERPROFILE=self.d, HOME=self.d)
        rc, out, err = self.check(env=env)
        self.assertEqual(rc, 2, out + err)
        self.assertIn("cargo not found", err)

    def test_row_file_not_declared_in_lib_is_an_error_not_green(self):
        w(self.row, "pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        w(os.path.join(self.rs, "src", "lib.rs"), "pub mod other;\n")
        rc, _, err = self.check()
        self.assertEqual(rc, 1)
        self.assertIn("does not declare", err)


if __name__ == "__main__":
    unittest.main()
