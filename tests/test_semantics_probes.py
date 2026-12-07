"""The probe checker rejects wrong expectations, broken Rust, a bad URL host and duplicate topics; it keeps a correct row (needs rustc)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "verify_semantics_probes.py")
URL = "https://doc.rust-lang.org/std/"


def row(topic, pyp="-7 // 2", pye="-4", rsp="(-7i64).div_euclid(2)", rse="-4", url=URL):
    return "\t".join([topic, "py text", "rust text", "pitfall text", url, pyp, pye, rsp, rse])


class Probes(unittest.TestCase):
    def test_keep_good_reject_bad(self):
        d = tempfile.mkdtemp()
        src = os.path.join(d, "in.txt")
        rows = [row("good row"), row("wrong python expectation", pye="-3"), row("wrong rust expectation", rse="-3"),
                row("rust does not compile", rsp="(-7i64).nope(2)"), row("bad host", url="https://example.com/x"),
                row("good row"), row("unicode", pyp="'é'", pye="'é'", rsp="'é'", rse="'é'")]
        with open(src, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(rows) + "\n")
        out = os.path.join(d, "out.tsv")
        p = subprocess.run([sys.executable, "-I", SCRIPT, src, "--out", out, "--no-url"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p.returncode, 0, p.stderr)
        rep = json.load(open(out + ".report.json", encoding="utf-8"))
        why = {r["topic"]: r["why"] for r in rep["rejected"]}
        self.assertEqual(rep["kept"], 3)                                   # good row, bad host (url check is off), unicode
        self.assertIn("python probe printed", why["wrong python expectation"])
        self.assertIn("rust probe printed", why["wrong rust expectation"])
        self.assertIn("COMPILE ERROR", why["rust does not compile"])
        self.assertEqual(why["good row"], "duplicate topic")

    def test_url_host_check(self):
        d = tempfile.mkdtemp()
        src = os.path.join(d, "in.txt")
        open(src, "w", encoding="utf-8").write(row("bad host", url="https://example.com/x") + "\n")
        out = os.path.join(d, "out.tsv")
        subprocess.run([sys.executable, "-I", SCRIPT, src, "--out", out], capture_output=True, text=True, encoding="utf-8")
        rep = json.load(open(out + ".report.json", encoding="utf-8"))
        self.assertEqual(rep["kept"], 0)
        self.assertIn("host not allowed", rep["rejected"][0]["why"])


if __name__ == "__main__":
    unittest.main()
