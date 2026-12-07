"""False-green hardening: each test has a case that must PASS and a negative control that must be CAUGHT.
Needs cargo (a missing cargo FAILS here, never skips)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_pair as TP  # noqa: E402
from portgauge.core import golden as G  # noqa: E402


class SplitTest(unittest.TestCase):
    def test_split_is_deterministic_and_balanced(self):
        ins = [[i, -i] for i in range(11)]
        a, b = G.split_labels(ins), G.split_labels(list(ins))
        self.assertEqual(a, b)
        self.assertLessEqual(abs(a.count("train") - a.count("held")), 1)
        self.assertEqual(G.split_labels([[1]]), ["train"])
        self.assertEqual(sorted(G.split_labels([[1], [2]])), ["held", "train"], "two cases: one of each, so the hidden half is never empty")


class FalseGreen(TP.Base):
    INPUTS = [[1, 2], [10, -3], [0, 0], [100, 200], [-5, -6], [7, 8], [9, 1], [3, 3]]

    def setup_inputs(self, body, inputs=None, *extra):
        self.graph(TP.ADD, "add", [("a", "i64"), ("b", "i64")], "i64")
        self.rust(TP.ADD, body)
        rc, _, err = self.golden(TP.ADD, inputs or self.INPUTS, *extra)
        self.assertEqual(rc, 0, err)

    def result(self, *extra):
        rc, out, err = self.pair(TP.ADD, *extra)
        return rc, json.loads(out)

    def test_honest_body_passes_both_halves(self):
        self.setup_inputs("pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        rc, r = self.result()
        self.assertEqual(rc, 0, r)
        self.assertGreater(r["held_total"], 0, "there is a hidden half and it was judged")
        self.assertEqual(r["held_failed"], 0)

    def test_special_casing_the_visible_cases_is_caught_and_not_explained(self):
        """Negative control for 'hidden cases': a body that only knows the visible (train) inputs passes them and fails the hidden half."""
        labels = G.split_labels(self.INPUTS)
        train = [i for i, lab in zip(self.INPUTS, labels) if lab == "train"]
        arms = "\n".join(f"        ({a}, {b}) => {a + b}," for a, b in train)
        body = f"pub fn add(a: i64, b: i64) -> i64 {{\n    match (a, b) {{\n{arms}\n        _ => 0,\n    }}\n}}\n"
        self.setup_inputs(body)
        rc, r = self.result()
        self.assertEqual(rc, 1)
        self.assertGreater(r["held_failed"], 0)
        self.assertIsNone(r["first_diff"], "a hidden failure must not be described (no input, no expected value) to the model")

    def test_card_shows_only_visible_cases(self):
        from portgauge import config
        from portgauge.adapters import target_adapter
        from portgauge.core import convert as C, db as D
        self.setup_inputs("pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        cfg = config.load(os.path.join(self.d, "portgauge.toml"))
        T = target_adapter("rust")
        c = D.connect(cfg["db"])
        try:
            d, meta = G.load(cfg, c, TP.ADD)
            card, _ = C.build_card(cfg, c, TP.ADD, T, T.load_graph(cfg, TP.ADD), d, meta)
        finally:
            c.close()
        labels = G.split_labels(self.INPUTS)
        held = [i for i, lab in zip(self.INPUTS, labels) if lab == "held"]
        shown = [i for i, lab in zip(self.INPUTS, labels) if lab == "train"]
        self.assertTrue(held and shown)
        card_cases = card[card.index("## Golden cases"):]
        for a, b in held:
            self.assertNotIn(f"input [{a}, {b}] ", card_cases, "a hidden input reached the card")
        self.assertTrue(any(f"input [{a}, {b}] " in card_cases for a, b in shown))
        self.assertNotIn("of %d" % len(self.INPUTS), card)

    def test_silent_wraparound_is_caught_and_a_checked_add_passes(self):
        """Error case: the exact result does not fit 64 bits; the function must panic, never wrap (debug AND release with overflow-checks)."""
        w = os.path.join(self.d, "ov.json")
        with open(w, "w", encoding="utf-8") as f:
            json.dump([[2 ** 62, 2 ** 62]], f)
        self.setup_inputs("pub fn add(a: i64, b: i64) -> i64 { a.wrapping_add(b) }\n", None, "--overflow", w)
        rc, r = self.result()
        self.assertEqual(rc, 1, "wrapping_add returns a made-up value where the source has a 65-bit result")
        self.assertEqual(r["error_cases"], 1)
        self.rust(TP.ADD, "pub fn add(a: i64, b: i64) -> i64 { a + b }\n")
        rc, r = self.result()
        self.assertEqual(rc, 0, r)
        rc, r = self.result("--release")
        self.assertEqual(rc, 0, "plain addition panics on overflow in the release build too (overflow-checks on)")
        self.assertTrue(r["release"])
        self.rust(TP.ADD, "pub fn add(a: i64, b: i64) -> i64 { a.wrapping_add(b) }\n")
        rc, r = self.result("--release")
        self.assertEqual(rc, 1, "negative control: the release run does catch wrapping")

    def test_error_case_for_an_exception(self):
        """The source raises ZeroDivisionError for ratio(1, 0): a body that returns a number there is caught, one that panics passes."""
        w = os.path.join(self.d, "rs.json")
        with open(w, "w", encoding="utf-8") as f:
            json.dump([[1, 0]], f)
        self.graph(TP.RATIO, "ratio", [("a", "f64"), ("b", "f64")], "f64")
        self.rust(TP.RATIO, "pub fn ratio(a: f64, b: f64) -> f64 { a / b }\n")
        w2 = os.path.join(self.d, "in.json")
        with open(w2, "w", encoding="utf-8") as f:
            json.dump([[1, 2], [3, 4], [5, 6], [7, 8], [9, 10], [2, 8]], f)
        rc, out, err = TP.pg(self.d, "golden", "record", "--key", TP.RATIO, "--inputs", w2, "--raises", w, "--compare", "float_tol", "--tol", "1e-9")
        self.assertEqual(rc, 0, err + out)
        rc, out, _ = self.pair(TP.RATIO)
        self.assertEqual(rc, 1, "f64 division by zero gives inf instead of failing: caught")
        self.rust(TP.RATIO, "pub fn ratio(a: f64, b: f64) -> f64 { if b == 0.0 { panic!(\"division by zero\"); } a / b }\n")
        rc, out, _ = self.pair(TP.RATIO)
        self.assertEqual(rc, 0, out)

    def test_a_raising_input_given_as_an_ordinary_case_is_refused_not_dropped(self):
        w = os.path.join(self.d, "in.json")
        with open(w, "w", encoding="utf-8") as f:
            json.dump([[1, 0]], f)
        self.graph(TP.RATIO, "ratio", [("a", "f64"), ("b", "f64")], "f64")
        rc, out, err = TP.pg(self.d, "golden", "record", "--key", TP.RATIO, "--inputs", w)
        self.assertNotEqual(rc, 0)
        self.assertIn("raise_inputs", err + out)


if __name__ == "__main__":
    unittest.main()
