"""Smoke + negative-control tests. Run: python -m unittest discover -s tests"""
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = textwrap.dedent('''
    import os
    import requests

    def add(a, b):
        return a + b

    def run(url):
        key = os.environ.get("API_KEY", "x")
        r = requests.get(url, timeout=3)
        return add(1, 2), r, key
''')


def portgauge(cwd, *args):
    p = subprocess.run([sys.executable, "-m", "portgauge", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       env=dict(os.environ, PYTHONPATH=ROOT, PYTHONIOENCODING="utf-8"))
    return p.returncode, p.stdout, p.stderr


class Flow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "src"))
        with open(os.path.join(self.d, "src", "m.py"), "w", encoding="utf-8") as f:
            f.write(SAMPLE)
        portgauge(self.d, "init")
        t = open(os.path.join(self.d, "portgauge.toml"), encoding="utf-8").read().replace('scan_dirs = ["."]', 'scan_dirs = ["src"]')
        open(os.path.join(self.d, "portgauge.toml"), "w", encoding="utf-8").write(t)

    def test_build_and_human_fields_survive_rebuild(self):
        rc, out, err = portgauge(self.d, "--json", "inventory", "build")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["counts"]["functions"], 2)
        key = "src/m.py::add"
        rc, out, _ = portgauge(self.d, "--json", "inventory", "sql", "select id from functions where key_text='%s'" % key)
        rid = json.loads(out)["rows"][0][0]
        self.assertEqual(portgauge(self.d, "inventory", "set", "functions", str(rid), "target_replace=yes", "--by", "t")[0], 0)
        self.assertEqual(portgauge(self.d, "verify", key, "kind=golden", "result=pass", "--by", "t")[0], 0)
        self.assertEqual(portgauge(self.d, "stale")[1].strip(), "(no stale verifications)")
        # change the body of add(): the verification must turn stale
        p = os.path.join(self.d, "src", "m.py")
        open(p, "w", encoding="utf-8").write(SAMPLE.replace("return a + b", "return a + b + 0"))
        rc, out, err = portgauge(self.d, "--json", "inventory", "build")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["human_rows_lost"], [])
        _, out, _ = portgauge(self.d, "--json", "inventory", "sql", "select target_replace,last_by from functions where key_text='%s'" % key)
        self.assertEqual(json.loads(out)["rows"][0], ["yes", "t"])
        self.assertIn(key, portgauge(self.d, "stale")[1])

    def test_coverage_reference_survives_rebuild_and_flags_gap(self):
        portgauge(self.d, "inventory", "build")
        _, out, _ = portgauge(self.d, "--json", "status")
        self.assertEqual(json.loads(out)["coverage"]["functions"]["state"], "unmeasured")
        portgauge(self.d, "inventory", "reference", "functions", "5", "indep")
        portgauge(self.d, "inventory", "build")
        _, out, _ = portgauge(self.d, "--json", "status")
        self.assertEqual(json.loads(out)["coverage"]["functions"]["state"], "INCOMPLETE")

    def test_lib_defaults_internals_and_rebuild(self):
        pyrs_ = portgauge
        pyrs_(self.d, "inventory", "build")
        rc, out, err = pyrs_(self.d, "--json", "lib", "defaults", "json", "dumps")
        self.assertEqual(rc, 0, err)
        self.assertGreaterEqual(json.loads(out)["params"], 5)
        self.assertEqual(pyrs_(self.d, "lib", "defaults", "json", "no_such_fn")[0], 1)          # negative: unknown function
        # internals: matching anchor accepted, wrong anchor rejected
        with open(os.path.join(self.d, "src", "int.tsv"), "w", encoding="utf-8", newline="") as f:
            f.write("key_text\tbehavior\tanchor_file\tanchor_line\tanchor_text\tstep\n")
            f.write("i1\tadds\tsrc/m.py\t6\treturn a + b\tS1\n")
        rc, out, _ = pyrs_(self.d, "--json", "lib", "internals", os.path.join(self.d, "src", "int.tsv"), "--root", self.d)
        self.assertEqual(rc, 0)
        with open(os.path.join(self.d, "src", "int.tsv"), "a", encoding="utf-8", newline="") as f:
            f.write("i2\twrong\tsrc/m.py\t6\tnot on that line\tS1\n")
        rc, out, _ = pyrs_(self.d, "--json", "lib", "internals", os.path.join(self.d, "src", "int.tsv"), "--root", self.d)
        self.assertEqual(rc, 1)
        self.assertEqual(len(json.loads(out)["rejected_anchor_mismatch"]), 1)
        # human field on a lib row survives a full rebuild
        _, out, _ = pyrs_(self.d, "--json", "inventory", "sql", "select id from lib_defaults where param='indent'")
        rid = json.loads(out)["rows"][0][0]
        self.assertEqual(pyrs_(self.d, "inventory", "set", "lib_defaults", str(rid), "target_value=None", "--by", "t")[0], 0)
        self.assertEqual(pyrs_(self.d, "inventory", "build")[0], 0)
        _, out, _ = pyrs_(self.d, "--json", "inventory", "sql", "select target_value,last_by from lib_defaults where param='indent'")
        self.assertEqual(json.loads(out)["rows"][0], ["None", "t"])
        self.assertEqual(pyrs_(self.d, "lib", "internals", "--check", "--root", self.d)[0], 0)
        open(os.path.join(self.d, "src", "m.py"), "w", encoding="utf-8").write(SAMPLE.replace("return a + b", "return b + a"))
        self.assertEqual(pyrs_(self.d, "lib", "internals", "--check", "--root", self.d)[0], 1)   # drift is reported

    def test_kb_lookup_and_gap(self):
        rc, out, _ = portgauge(self.d, "--json", "kb", "semantics", "round")
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["found"])
        rc, out, _ = portgauge(self.d, "--json", "kb", "semantics", "nonexistent topic xyz")
        self.assertEqual(rc, 1)                                                                    # gap is not silent
        self.assertIn("TABLE GAP", json.loads(out)["note"])
        rc, out, _ = portgauge(self.d, "--json", "kb", "search", "UTF-8 byte offset")
        self.assertEqual(rc, 0)
        self.assertEqual(portgauge(self.d, "--json", "kb", "search", "zzzqqq")[0], 1)

    def test_status_layers_count_separately(self):
        portgauge(self.d, "inventory", "build")
        _, out, _ = portgauge(self.d, "--json", "inventory", "sql", "select id from functions order by id")
        ids = [r[0] for r in json.loads(out)["rows"]]
        import sqlite3   # these two words are gate-only, so the test writes them directly
        con = sqlite3.connect(os.path.join(self.d, "portgauge.db"))
        con.execute("update functions set status='row-passed' where id=?", (ids[0],))
        con.commit()
        con.close()
        portgauge(self.d, "inventory", "set", "functions", str(ids[1]), "status=done-ish", "--by", "t")   # unknown word must not count as a layer
        _, out, _ = portgauge(self.d, "--json", "status")
        lay = json.loads(out)["layers"]
        self.assertEqual((lay["row-passed"], lay["swapped"], lay["other"]), (1, 0, {"done-ish": 1}))

    def test_negative_empty_scan_fails(self):
        t = open(os.path.join(self.d, "portgauge.toml"), encoding="utf-8").read().replace('scan_dirs = ["src"]', 'scan_dirs = ["nothing_here"]')
        open(os.path.join(self.d, "portgauge.toml"), "w", encoding="utf-8").write(t)
        rc, _, err = portgauge(self.d, "inventory", "build")
        self.assertEqual(rc, 3, err)

    def test_negative_unparsable_file_is_reported(self):
        open(os.path.join(self.d, "src", "bad.py"), "w", encoding="utf-8").write("def (:\n")
        rc, out, _ = portgauge(self.d, "--json", "inventory", "build")
        self.assertEqual(rc, 1)
        self.assertEqual(len(json.loads(out)["scan"]["files_failed"]), 1)

    def test_manual_row_survives(self):
        portgauge(self.d, "inventory", "build")
        self.assertEqual(portgauge(self.d, "inventory", "add", "extlib_calls", "key_text=src/m.py::run::numpy.dot", "file=src/m.py", "--by", "t")[0], 0)
        portgauge(self.d, "inventory", "build")
        _, out, _ = portgauge(self.d, "--json", "inventory", "sql", "select source from extlib_calls where key_text='src/m.py::run::numpy.dot'")
        self.assertEqual(json.loads(out)["rows"], [["manual"]])


class Boundary(unittest.TestCase):
    def test_core_does_not_know_a_language(self):
        bad = re.compile(r"\bimport ast\b|\bcargo\b|\brustc\b")
        for dp, _, fn in os.walk(os.path.join(ROOT, "portgauge", "core")):
            for f in fn:
                if f.endswith(".py"):
                    self.assertIsNone(bad.search(open(os.path.join(dp, f), encoding="utf-8").read()), f)


if __name__ == "__main__":
    unittest.main()
