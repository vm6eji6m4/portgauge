"""`portgauge run`: one command to a short report; killed at three points and resumed it must reach the same set of passed rows as an
uninterrupted run, never block a row as hand-written, and never pay twice for an answer it already has. Needs cargo (offline, std only)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK = os.path.join(ROOT, "scripts", "check_report.py")
SRC = '''def shift(n: int) -> int:
    return n % 7 + 1


def clip(n: int) -> int:
    return max(0, min(n, 10))


def tag(word: str) -> str:
    return word.strip().lower() + "!"


def untyped(x):
    return x
'''
BODIES = {
    "shift": "pub fn shift(n: i64) -> i64 {\n    n.rem_euclid(7) + 1\n}\n",
    "clip": "pub fn clip(n: i64) -> i64 {\n    n.clamp(0, 10)\n}\n",
    "tag": "pub fn tag(word: String) -> String {\n    format!(\"{}!\", word.trim().to_lowercase())\n}\n",
}


def script():
    return {"default": {"cheap": []}, **{f"src/m.py::{k}": {"cheap": ["```rust\n" + v + "```"]} for k, v in BODIES.items()}}


class Project:
    def __init__(self, fake_script=None):
        self.d = tempfile.mkdtemp(prefix="pgrun_")
        os.makedirs(os.path.join(self.d, "src"))
        with open(os.path.join(self.d, "src", "m.py"), "w", encoding="utf-8", newline="\n") as f:
            f.write(SRC)
        sc = os.path.join(self.d, "fake.json")
        with open(sc, "w", encoding="utf-8") as f:
            json.dump(fake_script if fake_script is not None else script(), f)
        self.env = dict(os.environ, PYTHONPATH=ROOT, PYTHONIOENCODING="utf-8", PG_FAKE_SCRIPT=sc, PG_ABORT_DIR=self.d,
                        PATH=os.environ["PATH"] + os.pathsep + os.path.join(os.path.expanduser("~"), ".cargo", "bin"))
        self.pg("init")

    def pg(self, *a, env=None):
        return subprocess.run([sys.executable, "-X", "utf8", "-m", "portgauge", "--json", *a], cwd=self.d, env={**self.env, **(env or {})},
                              capture_output=True, text=True, encoding="utf-8", timeout=280)

    def run(self, *a, env=None):
        return self.pg("run", "--per-function", "--adapter", "fake", *a, env=env)

    def state(self):
        return json.load(open(os.path.join(self.d, ".portgauge", "run_state.json"), encoding="utf-8"))

    def done(self):
        return json.load(open(os.path.join(self.d, ".portgauge", "done.json"), encoding="utf-8"))

    def report(self):
        return os.path.join(self.d, ".portgauge", "report.jsonl")

    def statuses(self):
        import sqlite3
        c = sqlite3.connect(os.path.join(self.d, "portgauge.db"))
        try:
            return dict(c.execute("select key_text, status from functions"))
        finally:
            c.close()

    def cache_files(self):
        d = os.path.join(self.d, ".portgauge", "cache")
        return len([f for f in os.listdir(d) if f.endswith(".json")]) if os.path.isdir(d) else 0

    def wrote_by_hand(self):
        return "hand-written" in (self.pg("convert", "--batch").stdout)

    def cleanup(self):
        shutil.rmtree(self.d, ignore_errors=True)


def passed(p):
    return sorted(k for k, v in p.statuses().items() if v in ("row-passed", "swapped"))


class RunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.control = Project()
        r = cls.control.run()
        assert r.returncode in (0, 1), r.stdout + r.stderr
        cls.want = passed(cls.control)

    @classmethod
    def tearDownClass(cls):
        cls.control.cleanup()

    def test_control_run_and_report(self):
        self.assertEqual(self.want, ["src/m.py::clip", "src/m.py::shift", "src/m.py::tag"])
        d = self.control.done()
        self.assertEqual(d["end"], "PARTIAL", "the untyped function is refused, so the run is partial, not complete")
        r = subprocess.run([sys.executable, CHECK, self.control.report(), "--max-lines", "40", "--max-bytes", "2048"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        first = json.loads(open(self.control.report(), encoding="utf-8").readline())
        self.assertGreater(first["refused_ratio"], 0, "the first line carries the refused share")
        self.assertIn("python", first["versions"])

    def test_report_checker_rejects_bad_reports(self):
        bad = os.path.join(self.control.d, "bad.jsonl")
        with open(bad, "w", encoding="utf-8") as f:
            f.write(json.dumps({"kind": "item"}) + "\n")
        self.assertEqual(subprocess.run([sys.executable, CHECK, bad], capture_output=True, text=True).returncode, 1)
        with open(bad, "w", encoding="utf-8") as f:
            f.write("")
        self.assertEqual(subprocess.run([sys.executable, CHECK, bad], capture_output=True, text=True).returncode, 3, "an empty report is not a pass")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps({"kind": "x"}) for _ in range(60)) + "\n")
        self.assertEqual(subprocess.run([sys.executable, CHECK, bad, "--max-lines", "40"], capture_output=True, text=True).returncode, 1)

    def test_budget_then_resume_does_not_repay(self):
        p = Project()
        try:
            r = p.run("--budget-cheap", "1")
            self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
            self.assertEqual(p.done()["end"], "BUDGET")
            self.assertEqual(p.cache_files(), 1)
            self.assertNotIn("stuck", p.statuses().values(), "a stop never marks rows stuck")
            r = p.run("--resume")
            self.assertIn(r.returncode, (0, 1), r.stdout + r.stderr)
            self.assertEqual(passed(p), self.want)
            self.assertGreaterEqual(p.done()["cache_hits"], 1, "the answer paid for before the stop is reused")
        finally:
            p.cleanup()

    def test_kill_while_promoting(self):
        p = Project()
        try:
            r = p.run(env={"PG_ABORT_AT": "promote"})
            self.assertEqual(r.returncode, 137, r.stdout + r.stderr)
            self.assertTrue(os.path.exists(os.path.join(p.d, ".pg_abort_promote")))
            r = p.run("--resume")
            self.assertIn(r.returncode, (0, 1), r.stdout + r.stderr)
            self.assertEqual(passed(p), self.want)
            self.assertNotIn("hand-written", r.stdout + r.stderr, "no row is blocked as hand-written after the kill")
            self.assertNotIn("blocked", p.statuses().values())
        finally:
            p.cleanup()

    def test_kill_before_second_model_call(self):
        p = Project()
        try:
            # one job at a time: with parallel rows the first call's answer could still be in flight when the second call kills the process
            r = p.run("--jobs", "1", env={"PG_ABORT_AT": "model", "PG_ABORT_MODEL_AFTER": "2"})
            self.assertEqual(r.returncode, 137, r.stdout + r.stderr)
            answered = p.cache_files()
            self.assertGreaterEqual(answered, 1)
            r = p.run("--resume")
            self.assertIn(r.returncode, (0, 1), r.stdout + r.stderr)
            self.assertEqual(passed(p), self.want)
            self.assertEqual(p.done()["cache_hits"], answered, "cache hits equal the answers received before the kill")
        finally:
            p.cleanup()

    def test_kill_while_writing_report(self):
        p = Project()
        try:
            r = p.run(env={"PG_ABORT_AT": "report"})
            self.assertEqual(r.returncode, 137, r.stdout + r.stderr)
            self.assertFalse(os.path.exists(p.report()), "a half-written report is never left under the final name")
            r = p.run("--resume")
            self.assertIn(r.returncode, (0, 1), r.stdout + r.stderr)
            self.assertEqual(subprocess.run([sys.executable, CHECK, p.report()], capture_output=True, text=True).returncode, 0)
            self.assertEqual(passed(p), self.want)
        finally:
            p.cleanup()

    def test_empty_model_stops_after_three(self):
        p = Project({"default": {"cheap": []}})
        try:
            r = p.run("--jobs", "1")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            d = p.done()
            self.assertEqual(d["end"], "BLOCKED")
            self.assertEqual(d["model_calls"], 3, "the model stage stops after three empty answers")
            self.assertNotIn("stuck", p.statuses().values())
        finally:
            p.cleanup()


if __name__ == "__main__":
    unittest.main()
