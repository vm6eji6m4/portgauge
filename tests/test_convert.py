"""convert: the whole loop driven by a scripted fake model (no real model is ever called).
Positive and negative controls. Needs cargo (a missing cargo FAILS here, never skips)."""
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
from portgauge.core.golden import slug  # noqa: E402

PY = '''def add(a, b):
    s = a + b
    return s


def ratio(a, b):
    return a / b


def neg(a):
    return 0 - a


def sum_a(a, b):
    return a + b


def sum_b(a, b):
    return a + b


def mn(a, b):
    return min(a, b)
'''
ADD, RATIO, NEG = "src/m.py::add", "src/m.py::ratio", "src/m.py::neg"
SUMA, SUMB, MN = "src/m.py::sum_a", "src/m.py::sum_b", "src/m.py::mn"
MOD = {k: slug(k) for k in (ADD, RATIO, NEG, SUMA, SUMB, MN)}
SIG = {ADD: "pub fn add(a: i64, b: i64) -> i64", RATIO: "pub fn ratio(a: f64, b: f64) -> f64", NEG: "pub fn neg(a: i64) -> i64",
       SUMA: "pub fn sum_a(a: i64, b: i64) -> i64", SUMB: "pub fn sum_b(a: i64, b: i64) -> i64", MN: "pub fn mn(a: i64, b: f64) -> f64"}
GOOD = {ADD: "a + b", RATIO: "a / b", NEG: "-a", SUMA: "a + b", SUMB: "a + b", MN: "(a as f64).min(b)"}
GRAPH = {ADD: ("add", [("a", "i64"), ("b", "i64")], "i64"), RATIO: ("ratio", [("a", "f64"), ("b", "f64")], "f64"),
         NEG: ("neg", [("a", "i64")], "i64"), SUMA: ("sum_a", [("a", "i64"), ("b", "i64")], "i64"),
         SUMB: ("sum_b", [("a", "i64"), ("b", "i64")], "i64"), MN: ("mn", [("a", "i64"), ("b", "f64")], "f64")}
INPUTS = {ADD: [[1, 2], [10, -3]], RATIO: [[1, 2], [3, 4]], NEG: [[1], [5]], SUMA: [[1, 2], [4, 5]], SUMB: [[1, 2], [4, 5]], MN: [[3, 2.5], [4, -1.0]]}


def block(key, body):
    return f"```rust\n{SIG[key]} {{ {body} }}\n```"


def good(key):
    return block(key, GOOD[key])


def todo(key):
    return block(key, "todo!()")


def wrong(key):
    return block(key, "0")


class Conv(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        w(os.path.join(self.d, "src", "m.py"), PY)
        self.pg("init")
        p = os.path.join(self.d, "portgauge.toml")
        with open(p, encoding="utf-8") as f:
            t = f.read().replace('scan_dirs = ["."]', 'scan_dirs = ["src"]')
        with open(p, "w", encoding="utf-8") as f:
            f.write(t)
        self.assertEqual(self.pg("inventory", "build")[0], 0)
        self.rs = os.path.join(self.d, "rust")
        w(os.path.join(self.rs, "Cargo.toml"), '[package]\nname = "pg_core"\nversion = "0.0.0"\nedition = "2021"\n[dependencies]\nserde_json = "1"\n')
        w(os.path.join(self.rs, "src", "lib.rs"), "".join(f"pub mod {m};\n" for m in MOD.values()))
        for m in MOD.values():
            w(os.path.join(self.rs, "src", m + ".rs"), "")          # an empty file counts as a skeleton
        self.log = os.path.join(self.d, "fake_log.jsonl")
        self.script = os.path.join(self.d, "fake_script.json")

    # ---- helpers
    def pg(self, *args, env=None):
        e = dict(cargo_env(), PYTHONPATH=ROOT, PYTHONIOENCODING="utf-8")
        e.update(env or {})
        p = subprocess.run([sys.executable, "-m", "portgauge", "--json", *args], cwd=self.d, capture_output=True, text=True,
                           encoding="utf-8", env=e)
        return p.returncode, p.stdout, p.stderr

    def prepare(self, *keys, graph=True, golden=True):
        con = sqlite3.connect(os.path.join(self.d, "portgauge.db"))
        for k in keys:
            con.execute("update functions set target_replace='yes' where key_text=?", (k,))
            fn, params, ret = GRAPH[k]
            if graph:
                w(os.path.join(self.d, "graph", MOD[k] + ".json"), json.dumps(
                    {"target_lang": "rust", "target_fn": fn, "params": [{"name": n, "type": t} for n, t in params], "returns": ret}))
        con.commit()
        con.close()
        if golden:
            for k in keys:
                w(os.path.join(self.d, "in.json"), json.dumps(INPUTS[k]))
                rc, _, err = self.pg("golden", "record", "--key", k, "--inputs", os.path.join(self.d, "in.json"))
                self.assertEqual(rc, 0, err)

    def conv(self, script, *args):
        with open(self.script, "w", encoding="utf-8") as f:
            json.dump(script, f)
        return self.pg("convert", "--adapter", "fake", *args, env={"PG_FAKE_SCRIPT": self.script, "PG_FAKE_LOG": self.log})

    def calls(self):
        if not os.path.isfile(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def status(self, key):
        con = sqlite3.connect(os.path.join(self.d, "portgauge.db"))
        try:
            return con.execute("select status from functions where key_text=?", (key,)).fetchone()[0]
        finally:
            con.close()

    def file(self, key):
        with open(os.path.join(self.rs, "src", MOD[key] + ".rs"), encoding="utf-8") as f:
            return f.read()


class Basics(Conv):
    def test_correct_body_row_passed(self):
        self.prepare(ADD)
        rc, out, err = self.conv({ADD: {"cheap": [good(ADD)]}}, "--key", ADD)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.status(ADD), "row-passed")
        self.assertIn("a + b", self.file(ADD))
        self.assertEqual(len(self.calls()), 1)

    def test_todo_blocked_by_scan_then_fixed_with_feedback(self):
        self.prepare(ADD)
        rc, out, err = self.conv({ADD: {"cheap": [todo(ADD), good(ADD)]}}, "--key", ADD)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["results"][0]["rounds"], 2)
        c = self.calls()
        self.assertIn("Forbidden constructs", c[1]["prompt"])      # the round-1 problem reached the round-2 card
        self.assertNotIn("Forbidden constructs", c[0]["prompt"])

    def test_unwrap_is_blocked_too(self):
        self.prepare(ADD)
        bad = block(ADD, "Some(a + b).unwrap()")
        rc, out, _ = self.conv({ADD: {"cheap": [bad, bad, bad]}}, "--key", ADD)
        self.assertEqual(rc, 1)
        self.assertEqual(self.status(ADD), "stuck")
        self.assertEqual(self.file(ADD), "")                       # nothing reached the real project

    def test_cheating_constant_is_caught_by_golden_and_same_fingerprint_stops_early(self):
        self.prepare(ADD)
        rc, out, _ = self.conv({ADD: {"cheap": [wrong(ADD)] * 3}}, "--key", ADD)
        self.assertEqual(rc, 1)
        self.assertEqual(self.status(ADD), "stuck")
        self.assertEqual(len(self.calls()), 2)                     # same fingerprint twice: no third round
        self.assertEqual(self.file(ADD), "")
        self.assertIn("Golden mismatch", self.calls()[1]["prompt"])

    def test_empty_and_no_block_answers_fail(self):
        self.prepare(ADD)
        rc, out, _ = self.conv({ADD: {"cheap": ["", todo(ADD), good(ADD)]}}, "--key", ADD)
        self.assertEqual(rc, 0)                                    # round 3 is correct; the first two never counted as success
        self.assertEqual(json.loads(out)["results"][0]["rounds"], 3)
        rc, out, _ = self.conv({ADD: {"cheap": ["no code here"] * 3}}, "--key", ADD, "--overwrite")
        self.assertEqual(rc, 0)                                    # already row-passed -> skipped, not re-run
        self.assertEqual(json.loads(out)["results"][0]["status"], "skipped")

    def test_hand_written_file_is_not_overwritten(self):
        self.prepare(ADD)
        w(os.path.join(self.rs, "src", MOD[ADD] + ".rs"), SIG[ADD] + " { a + b }\n")
        rc, out, _ = self.conv({ADD: {"cheap": [good(ADD)]}}, "--key", ADD)
        self.assertEqual(rc, 1)
        self.assertEqual(self.calls(), [])
        self.assertEqual(json.loads(out)["results"][0]["status"], "blocked")
        rc, out, _ = self.conv({ADD: {"cheap": [good(ADD)]}}, "--key", ADD, "--overwrite")
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.calls()), 1)

    def test_missing_graph_or_golden_means_no_model_call(self):
        self.prepare(ADD, graph=False)
        rc, out, _ = self.conv({ADD: {"cheap": [good(ADD)]}}, "--key", ADD)
        self.assertEqual((rc, self.calls()), (1, []))
        self.prepare(RATIO, golden=False)
        rc, out, _ = self.conv({RATIO: {"cheap": [good(RATIO)]}}, "--key", RATIO)
        self.assertEqual((rc, self.calls()), (1, []))
        self.assertEqual(json.loads(out)["results"][0]["status"], "blocked")


class Batch(Conv):
    def test_batch_without_yes_is_dry_run(self):
        self.prepare(ADD, RATIO)
        rc, out, _ = self.conv({"default": {"cheap": ["x"]}}, "--batch")
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual({r["status"] for r in json.loads(out)["results"]}, {"dry-run"})
        self.assertEqual(self.file(ADD), "")

    def test_zero_rows_is_exit_3(self):
        rc, _, err = self.conv({"default": {"cheap": ["x"]}}, "--batch", "--yes")
        self.assertEqual(rc, 3, err)

    def test_missing_adapter_program_is_exit_2(self):
        self.prepare(ADD)
        with open(os.path.join(self.d, "portgauge.toml"), "a", encoding="utf-8") as f:
            f.write('\n[convert.adapters.nope]\ncommand = ["definitely_not_a_program_xyz"]\n')
        rc, out, err = self.pg("convert", "--adapter", "cmd:nope", "--key", ADD)
        self.assertEqual(rc, 2, out + err)
        self.assertNotEqual(self.status(ADD), "row-passed")

    def test_adapter_is_required(self):
        self.prepare(ADD)
        rc, _, err = self.pg("convert", "--key", ADD)
        self.assertEqual(rc, 2)
        self.assertIn("--adapter", err)

    def test_one_stuck_row_does_not_stop_the_others(self):
        self.prepare(ADD, RATIO)
        rc, out, _ = self.conv({ADD: {"cheap": [wrong(ADD)] * 3}, RATIO: {"cheap": [good(RATIO)]}}, "--batch", "--yes")
        self.assertEqual(rc, 1)
        self.assertEqual((self.status(ADD), self.status(RATIO)), ("stuck", "row-passed"))
        j = json.loads(out)
        self.assertEqual((j["passed"], j["stuck"]), (1, 1))

    def test_parallel_rows_use_slot_build_dirs_not_per_row_dirs(self):
        self.prepare(ADD, RATIO, NEG)
        rc, out, _ = self.conv({k: {"cheap": [good(k)]} for k in (ADD, RATIO, NEG)}, "--batch", "--yes", "--jobs", "3")
        self.assertEqual(rc, 0, out)
        names = set(os.listdir(os.path.join(self.rs, ".pg_targets")))
        self.assertTrue(names <= {"main", "slot_1", "slot_2", "slot_3"}, names)
        self.assertEqual(sorted(os.listdir(os.path.join(self.rs, ".jobs"))), sorted(MOD[k] for k in (ADD, RATIO, NEG)))   # one private sandbox per row


class Tiers(Conv):
    def test_decision_consulted_only_in_last_round_and_only_to_write_a_rule(self):
        self.prepare(ADD)
        rc, out, _ = self.conv({ADD: {"cheap": [todo(ADD), wrong(ADD), good(ADD)], "decision": ["Return a plus b as an i64."]}},
                               "--key", ADD, "--decision-adapter", "fake")
        self.assertEqual(rc, 0, out)
        c = self.calls()
        self.assertEqual([(x["role"], x["round"]) for x in c], [("cheap", 1), ("cheap", 2), ("decision", 3), ("cheap", 3)])
        self.assertIn("Return a plus b", c[3]["prompt"])           # the new rule reached the cheap model's last round
        with open(os.path.join(self.d, "knowledge", "rules.tsv"), encoding="utf-8") as f:
            self.assertIn("Return a plus b", f.read())
        self.assertIn("a + b", self.file(ADD))                     # the code came from the cheap adapter

    def test_no_decision_call_when_cheap_round_two_passes(self):
        self.prepare(ADD)
        rc, _, _ = self.conv({ADD: {"cheap": [todo(ADD), good(ADD)], "decision": ["unused"]}}, "--key", ADD, "--decision-adapter", "fake")
        self.assertEqual(rc, 0)
        self.assertEqual([x["role"] for x in self.calls()], ["cheap", "cheap"])

    def test_broadcast_reruns_only_stuck_rows_with_the_same_fingerprint(self):
        self.prepare(ADD, RATIO, NEG)
        script = {ADD: {"cheap": [todo(ADD)] * 3 + [good(ADD)], "decision": ["Never use todo."]},
                  RATIO: {"cheap": [todo(RATIO)] * 3 + [good(RATIO)], "decision": ["Never use todo."]},
                  NEG: {"cheap": [wrong(NEG)] * 4, "decision": [""]}}        # empty decision text -> no rule from this row
        rc, out, _ = self.conv(script, "--batch", "--yes", "--decision-adapter", "fake")
        self.assertEqual(rc, 1)
        self.assertEqual((self.status(ADD), self.status(RATIO), self.status(NEG)), ("row-passed", "row-passed", "stuck"))
        n = {k: sum(1 for x in self.calls() if x["key"] == k and x["role"] == "cheap") for k in (ADD, RATIO, NEG)}
        self.assertEqual(n, {ADD: 4, RATIO: 4, NEG: 3})                     # NEG's fingerprint had no rule: not re-run


class Clean(Conv):
    def test_clean_removes_only_marked_build_dirs(self):
        self.prepare(ADD)
        rc, _, _ = self.conv({ADD: {"cheap": [good(ADD)]}}, "--key", ADD)
        self.assertEqual(rc, 0)
        root = os.path.join(self.rs, ".pg_targets")
        foreign = os.path.join(root, "foreign")                     # not created by portgauge: no marker
        w(os.path.join(foreign, "keep.txt"), "mine")
        own_target = os.path.join(self.rs, "target")                # the user's own cargo target
        w(os.path.join(own_target, "keep.txt"), "mine")
        other = {"src": self.file(ADD), "golden": os.path.join(self.d, "golden"), "db": os.path.join(self.d, "portgauge.db")}
        rc, out, err = self.pg("clean", "--all")
        self.assertEqual(rc, 0, err)
        j = json.loads(out)
        self.assertTrue(j["cleaned"])
        self.assertIn(foreign, j["skipped_not_ours"])
        self.assertTrue(os.path.isfile(os.path.join(foreign, "keep.txt")))
        self.assertTrue(os.path.isfile(os.path.join(own_target, "keep.txt")))
        self.assertEqual(self.file(ADD), other["src"])
        self.assertTrue(os.path.isdir(other["golden"]) and os.path.isfile(other["db"]))
        for x in j["cleaned"]:
            self.assertFalse(os.path.isdir(os.path.join(x["path"], "debug")))

    def test_clean_dry_run_removes_nothing(self):
        self.prepare(ADD)
        self.conv({ADD: {"cheap": [good(ADD)]}}, "--key", ADD)
        rc, out, _ = self.pg("clean", "--all", "--dry-run")
        self.assertEqual(rc, 0)
        j = json.loads(out)
        self.assertTrue(j["cleaned"] and j["dry_run"])
        self.assertTrue(any(os.path.isdir(os.path.join(x["path"], "debug")) for x in j["cleaned"]))


class Ladder(Conv):
    def test_template_and_reuse_solve_rows_with_no_model_call(self):
        self.prepare(SUMA, SUMB)
        rc, out, err = self.conv({"default": {"cheap": ["MUST NOT BE ASKED"]}}, "--batch", "--yes")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.calls(), [])                            # steps 2-5 never reach the model
        j = {r["key"]: r for r in json.loads(out)["results"]}
        self.assertEqual((j[SUMA]["ladder_stage"], j[SUMB]["ladder_stage"]), (5, 2))
        self.assertEqual((self.status(SUMA), self.status(SUMB)), ("row-passed", "row-passed"))
        self.assertIn("fn sum_b", self.file(SUMB))
        rc, out, _ = self.pg("status")
        st = json.loads(out)["ladder"]
        self.assertEqual((st["reuse_rate"], st["no_model_rate"]), (0.5, 1.0))

    def test_failed_template_falls_through_to_the_model_and_is_recorded(self):
        self.prepare(MN)                                              # no min() template compiles for mixed i64/f64
        rc, out, _ = self.conv({MN: {"cheap": [good(MN)]}}, "--key", MN)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(json.loads(out)["results"][0]["ladder_stage"], 6)

    def test_dry_run_reports_free_candidate(self):
        self.prepare(SUMA)
        rc, out, _ = self.conv({"default": {"cheap": ["x"]}}, "--batch")
        self.assertEqual(self.calls(), [])
        r = json.loads(out)["results"][0]
        self.assertEqual((r["ladder_stage"], r["no_model_call"]), (5, True))
        self.assertEqual(self.file(SUMA), "")


class Skeleton(Conv):
    def test_skeleton_is_green_for_check_and_feeds_convert(self):
        self.prepare(ADD)
        for m in MOD.values():
            os.remove(os.path.join(self.rs, "src", m + ".rs"))
        w(os.path.join(self.rs, "src", "lib.rs"), "")            # skeleton must declare the module itself
        rc, out, err = self.pg("skeleton", "--key", ADD)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("pub fn add(a: i64, b: i64) -> i64", self.file(ADD))
        self.assertIn(f"pub mod {MOD[ADD]};", open(os.path.join(self.rs, "src", "lib.rs"), encoding="utf-8").read())
        self.assertEqual(self.pg("check", "--key", ADD)[0], 0)   # the skeleton's own check is green
        self.assertEqual(self.pg("skeleton", "--key", ADD)[0], 0)  # re-run on a skeleton is fine
        rc, _, _ = self.conv({ADD: {"cheap": [good(ADD)]}}, "--key", ADD)
        self.assertEqual(rc, 0)

    def test_skeleton_refuses_filled_body_and_missing_graph(self):
        self.prepare(ADD)
        w(os.path.join(self.rs, "src", MOD[ADD] + ".rs"), SIG[ADD] + " { a + b }\n")
        rc, out, _ = self.pg("skeleton", "--key", ADD)
        self.assertEqual(rc, 1)
        self.assertEqual(self.file(ADD), SIG[ADD] + " { a + b }\n")
        rc, _, _ = self.pg("skeleton", "--key", RATIO)           # no graph written for RATIO
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
