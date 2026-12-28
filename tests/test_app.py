"""Whole-program comparison: the same program written differently passes, each kind of wrong port is caught and named, and a comparison that compared
nothing never passes. Both sides are small Python programs."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from portgauge.core import app
from portgauge.core.db import PortGaugeError

ROOT = Path(__file__).resolve().parent.parent
EXE = sys.executable
ORIGINAL = '''import sys
def main():
    if len(sys.argv) != 3:
        print("usage: tool FILE LIMIT", file=sys.stderr)
        return 2
    try:
        limit = int(sys.argv[2])
    except ValueError:
        print("LIMIT is not a number", file=sys.stderr)
        return 2
    try:
        rows = open(sys.argv[1], encoding="utf-8").read().split("\\n")
    except (OSError, UnicodeDecodeError):
        print("cannot read " + sys.argv[1], file=sys.stderr)
        return 3
    keep = [r for r in rows if r and len(r) <= limit]
    with open("kept.txt", "w", encoding="utf-8", newline="\\n") as f:
        f.write("\\n".join(keep))
    print(len(keep), "of", len(rows), "in", sys.argv[1])
    return 0
sys.exit(main())
'''
SAME = ORIGINAL.replace("keep = [r for r in rows if r and len(r) <= limit]", "keep = list(filter(lambda r: 0 < len(r) <= limit, rows))")
WRONG = {      # what is wrong -> (old, new, where it shows, a given case shows it)
    "output": ('"of"', '"from"', "output", True),
    "exit code": ("return 3", "return 1", "exit code", False),
    "message": ("LIMIT is not a number", "limit is not a number", "error output", False),
    "message in the wrong place": ('print("cannot read " + sys.argv[1], file=sys.stderr)', 'print("cannot read " + sys.argv[1])', "output", False),
    "file": ('f.write("\\n".join(keep))', 'f.write("\\n".join(keep) + "\\n")', "files", True),
    "file name": ('"kept.txt"', '"kept.TXT.txt"', "files", True),
    "only with a byte order mark": ('encoding="utf-8").read()', 'encoding="utf-8-sig").read()', "files", False),
    "only with other line ends": ('encoding="utf-8").read()', 'encoding="utf-8", newline="").read()', "files", False),
    "bytes instead of characters": ("len(r) <= limit", "len(r.encode()) <= limit", "output", True),
}
CASES = {"cases": [{"name": "plain", "args": ["{dir}/in.txt", "4"], "files": {"in.txt": "ab\nabcdef\n\u4e2d\u6587\n\nxyz 1\n"}}]}


class App(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.original = self.program("original", ORIGINAL)

    def program(self, name, text):
        p = Path(self.tmp.name) / (name + ".py")
        p.write_text(text, encoding="utf-8")
        return [EXE, str(p)]

    def check(self, port, spec=CASES, name="port"):
        return app.check(self.original, self.program(name, port), spec)

    def test_the_same_program_written_differently_passes(self):
        r = self.check(SAME)
        self.assertTrue(r["matches"], json.dumps(r["differences"][:3]))
        self.assertGreater(r["traps"], 25)
        self.assertEqual((r["compared"], r["not_comparable"], r["canary_missed"]), (r["cases"] + r["traps"], [], 0))
        self.assertTrue(any("stdin" in x for x in r["not_tested"]))

    def test_each_wrong_port_is_caught_where_it_is_wrong(self):
        for what, (old, new, where, plain) in WRONG.items():
            with self.subTest(what):
                self.assertEqual(ORIGINAL.count(old), 1)
                r = self.check(ORIGINAL.replace(old, new))
                self.assertFalse(r["matches"])
                self.assertTrue(any(where in d["in"] for d in r["differences"]), r["difference_kinds"])
                self.assertEqual(any(d["trap"] is None for d in r["differences"]), plain, "seen by the given case, or only by a trap")

    def test_a_port_that_runs_the_original_is_seen(self):
        body = f"import subprocess, sys\np = subprocess.run({self.original!r} + sys.argv[1:])\nsys.exit(p.returncode)\n"
        r = self.check(body)
        self.assertEqual(r["differences"], [])
        self.assertEqual(bool(r["starts_more_programs"]), os.name == "nt")
        self.assertEqual(r["matches"], os.name != "nt")

    def test_mistyped_command_lines(self):
        body = """import sys
given, rest = {}, sys.argv[1:]
while rest:
    a = rest.pop(0)
    if a == '--text' and rest:
        given[a] = rest.pop(0)
    STRICT
open('out.txt', 'w').write(given.get('--text', 'default'))
print('ok')
"""
        loose = body.replace("STRICT", "")
        strict = body.replace("STRICT", "else: sys.exit('not known: ' + a)")
        equals = body.replace("STRICT", "elif a.startswith('--text='): given['--text'] = a[7:]\n    else: sys.exit('not known')")
        spec = {"cases": [{"name": "c", "args": ["--text", "hello"]}], "stderr": "ignore"}
        self.original = self.program("original", loose)
        r = self.check(loose, spec)
        self.assertTrue(r["matches"], "the same as the original")
        self.assertEqual({x.split(" / ")[1].split(":")[0] for x in r["careless"]}, set(app.MISTYPED))
        self.assertFalse(self.check(loose, dict(spec, strict_args=True))["matches"])
        for port in (strict, equals):
            r = self.check(port, dict(spec, strict_args=True))
            self.assertEqual(r["careless"], [])
            self.assertTrue(r["stricter"])
        r = self.check(strict, dict(spec, strict_args=True))
        self.assertTrue(all(d["trap"] not in app.MISTYPED for d in r["differences"]), r["difference_kinds"])
        writes_first = "open('out.txt', 'w').write('x')\n" + strict
        r = self.check(writes_first, dict(spec, strict_args=True))
        self.assertTrue(any(d["trap"] in app.MISTYPED for d in r["differences"]), "stopping after a file was written is not stopping")

    def test_input_and_environment_reach_both(self):
        prog = "import os, sys\nd = sys.stdin.buffer.read()\nprint(len(d), os.environ.get('MODE'))\n"
        self.original = self.program("original", prog)
        spec = {"cases": [{"name": "in", "stdin": "a 1\nb 2\n", "env": {"MODE": "x"}}]}
        self.assertTrue(self.check(prog.replace("len(d)", "sum(1 for _ in d)"), spec)["matches"])
        r = self.check(prog.replace("len(d)", "len(d.replace(b'\\r', b''))"), spec)
        self.assertEqual({d["trap"] for d in r["differences"]}, {"input other line ends", "input old line ends"} if os.name != "nt" else {d["trap"] for d in r["differences"]})
        self.assertTrue(r["differences"])

    def test_what_the_original_does_not_repeat_is_not_comparable_and_never_a_pass(self):
        self.original = self.program("original", "import time\nprint(time.time_ns())\n")
        r = self.check("import time\nprint(time.time_ns())\n", {"cases": [{"name": "t"}], "traps": False})
        self.assertEqual((r["compared"], r["not_comparable"], r["matches"]), (0, ["t"], False))
        r = self.check("import time\nprint(time.time_ns())\n", {"cases": [{"name": "t"}], "traps": False, "normalize": [[r"\d{15,}", "N", "the clock"]]})
        self.assertTrue(r["matches"])
        self.assertEqual(r["allowed_to_differ"][0]["why"], "the clock")

    def test_commands_in_the_spec_may_name_the_case_folder(self):
        spec = {"cases": [{"name": "a", "files": {"t/tool.py": "import sys\nprint(open(sys.argv[1]).read())\n", "x.txt": "hello"}}], "traps": False,
                "original": [EXE, "{dir}/t/tool.py", "{dir}/x.txt"], "port": [EXE, "-c", "print('hello')"]}
        self.assertTrue(app.check(None, None, spec)["matches"])
        with self.assertRaises(PortGaugeError):
            app.check(None, None, {"cases": spec["cases"]})

    def test_wording_of_messages_may_be_let_go_but_not_the_message(self):
        reworded = ORIGINAL.replace("LIMIT is not a number", "limit?")
        silent = ORIGINAL.replace('print("LIMIT is not a number", file=sys.stderr)', "pass")
        self.assertTrue(self.check(reworded, dict(CASES, stderr="said"))["matches"])
        r = self.check(silent, dict(CASES, stderr="said"))
        self.assertEqual({tuple(d["in"]) for d in r["differences"]}, {("error output",)})
        self.assertFalse(r["matches"])
        self.assertTrue(self.check(silent, dict(CASES, stderr="ignore"))["matches"])

    def test_nothing_to_compare_is_an_error(self):
        for spec in ({"cases": []}, {}, {"cases": [{"args": []}]}, {"cases": [{"name": "a"}, {"name": "a"}]}, {"cases": [{"name": "a"}], "normalize": [["x", "y", ""]]}):
            with self.assertRaises(PortGaugeError):
                self.check(SAME, spec)

    def test_a_broken_comparison_is_noticed(self):
        real = app.compare
        app.compare = lambda a, b, stderr="same": [c for c in real(a, b, stderr) if c != "files"]
        try:
            r = self.check(SAME)
        finally:
            app.compare = real
        self.assertGreater(r["canary_missed"], 0)
        self.assertFalse(r["matches"])

    def test_stricter_is_only_a_clean_stop_where_the_original_went_on(self):
        py = [sys._base_executable]
        went_on = "import sys, os\na = sys.argv[1:]\nprint('set', a[0] if a else '')\n"
        check = "import sys, os\na = sys.argv[1:]\nif a and a[-1] in ('extra', '--no-such-option'):\n    {}\nprint('set', a[0] if a else '')\n"
        usage = check.format("print('usage', file=sys.stderr); sys.exit({})")
        for what, original, port in (("leaves a folder", went_on, check.format("os.mkdir('left'); sys.exit(2)")),
                                     ("crashes", went_on, check.format("raise RuntimeError('boom')")),
                                     ("both stop, another exit code", usage.format(2), usage.format(9))):
            r = app.check(py + self.program(what + " o", original)[1:], py + self.program(what + " p", port)[1:],
                          {"cases": [{"name": "plain", "args": ["x"]}], "strict_args": True})
            self.assertFalse(r["matches"], what)
            self.assertEqual(r["stricter"], [], what)
        # negative control: a clean stop is still accepted when the case has files in folders
        r = app.check(py + self.program("folders o", went_on)[1:], py + self.program("folders p", usage.format(2))[1:],
                      {"cases": [{"name": "plain", "args": ["x"], "files": {"a/b/c.txt": "x", "d.txt": "y"}}], "strict_args": True})
        self.assertTrue(r["matches"], r["differences"])
        self.assertTrue(r["stricter"])

    def test_command_line(self):
        cases = Path(self.tmp.name) / "cases.json"
        cases.write_text(json.dumps(CASES), encoding="utf-8")
        for text, code in ((SAME, 0), (ORIGINAL.replace('"of"', '"from"'), 1)):
            p = subprocess.run([EXE, "-X", "utf8", "-m", "portgauge", "app", "--cases", str(cases), "--original", *self.original, "--port", *self.program("cli", text)],
                               cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(p.returncode, code, p.stdout + p.stderr)
            self.assertIn("not tested:", p.stdout)


if __name__ == "__main__":
    unittest.main()
