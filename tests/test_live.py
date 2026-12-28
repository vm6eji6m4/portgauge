"""record / shadow on a hand-made unit; the "native" build is a Python stand-in so no compiler is needed. A planted wrong answer must be seen."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

from portgauge.adapters.python_src import live as L

SOURCE = "def double(x):\n    return [x, x]\n"


class LiveTest(unittest.TestCase):
    def project(self, d, native):
        d = Path(d)
        (d / "proj").mkdir()
        (d / "proj" / "mymod.py").write_text(SOURCE, encoding="utf-8")
        (d / "proj" / "main.py").write_text("import mymod\nfor v in ('secretword', 2, 3):\n    print(mymod.double(v))\n", encoding="utf-8")
        w = d / "work"
        (w / "native_final").mkdir(parents=True)
        (w / "native_final" / "pg_native.py").write_text(native, encoding="utf-8")
        (w / "unit.json").write_text(json.dumps({"kind": "module", "root": str(d / "proj"), "paths": ["."],
                                                 "points": [{"module": "mymod", "attr": "double", "native": "double"}]}), encoding="utf-8")
        return w, [sys.executable, str(d / "proj" / "main.py")]

    def test_record_keeps_the_real_calls(self):
        with tempfile.TemporaryDirectory() as d:
            w, cmd = self.project(d, SOURCE)
            res = L.run(w, "record", cmd)
            self.assertEqual((res["returncode"], res["recorded"]), (0, 3))
            self.assertEqual(len(json.loads((w / "real" / "record.json").read_text(encoding="utf-8"))["episodes"]), 3)
            self.assertEqual((w / "real" / ".gitignore").read_text(encoding="utf-8"), "*\n")
            first = json.loads((w / "real" / "record.json").read_text(encoding="utf-8"))["episodes"][0]["ops"][0]["a"]
            mark = json.dumps(first)[1:-1]      # the stored form of the first real argument
            holding = {f.relative_to(w).parts[0] for f in w.rglob("*.json") if mark in f.read_text(encoding="utf-8")}
            self.assertEqual(holding, {"real"})      # the real contents exist nowhere else in the work folder

    def test_only_record_and_speed_know_where_the_real_calls_are(self):
        """Model prompts are built from the test record only. A new reader of the real record has to change this test, with an explicit option."""
        package = Path(L.__file__).resolve().parents[2]
        users = {f.name for f in package.rglob("*.py") if any(w in f.read_text(encoding="utf-8") for w in ("real/record", 'out / "record.json"', '"real"'))}
        self.assertEqual(users, {"cli.py", "live.py"})

    def test_shadow_same_and_planted_difference_without_contents(self):
        for native, different in ((SOURCE, 0), ("def double(x):\n    return [x]\n", 3)):
            with tempfile.TemporaryDirectory() as d:
                w, cmd = self.project(d, native)
                res = L.run(w, "shadow", cmd)
                self.assertEqual((res["returncode"], res["stats"]["compared"], res["stats"]["different"]), (0, 3, different))
                self.assertNotIn("secretword", "".join(f.read_text(encoding="utf-8") for f in (w / "shadow").glob("shadow_*.json")))

    def test_real_speed_replaces_the_advice_but_not_correctness(self):
        from portgauge import cli
        from portgauge.adapters.python_src import autoprep as A
        for correct, ratio, advice in ((True, 0.2, "switch"), (True, 0.95, "keep-python"), (False, 0.2, "keep-python")):
            with tempfile.TemporaryDirectory() as d:
                (Path(d) / "result.json").write_text(json.dumps({"score": {"correct": correct, "verdict": "correct" if correct else "not-correct", "speed_ratio": 0.5}}), encoding="utf-8")
                speed = {"ratio": ratio}
                cli._advice(A, Path(d), speed, True)
                self.assertEqual(speed["recommendation"]["advice"], advice)


if __name__ == "__main__":
    unittest.main()
