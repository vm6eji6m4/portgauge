"""Ladder step 4: an `ops` example row becomes a Rust body when the canonical body is the same call with parameters in place of the literals."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from portgauge.adapters.python_src import ops_template  # noqa: E402


class Ops(unittest.TestCase):
    def test_literals_become_parameters(self):
        self.assertEqual(ops_template("np.linspace(0., 10., 11)", "Array::linspace(0., 10., 11)", "return np.linspace(P0, P1, P2)", 3),
                         "Array::linspace({P0}, {P1}, {P2})")

    def test_braces_in_rust_are_escaped(self):
        self.assertEqual(ops_template("f(3)", "g({ 3 })", "return f(P0)", 1), "g({{ {P0} }})")

    # negative controls: each of these must NOT produce a template
    def test_other_callee(self):
        self.assertIsNone(ops_template("np.zeros(3)", "Array::zeros(3)", "return np.ones(P0)", 1))

    def test_arity_differs(self):
        self.assertIsNone(ops_template("np.zeros(3)", "Array::zeros(3)", "return np.zeros(P0, P1)", 2))

    def test_literal_missing_in_rust(self):
        self.assertIsNone(ops_template("np.zeros(3)", "Array::zeros(n)", "return np.zeros(P0)", 1))

    def test_literal_inside_a_token(self):
        self.assertIsNone(ops_template("f(2)", "g(2_f64.sqrt())", "return f(P0)", 1))

    def test_alternatives_in_one_cell(self):
        self.assertIsNone(ops_template("np.arange(3) or np.r_[:3]", "Array::range(3)", "return np.arange(P0)", 1))

    def test_not_a_plain_return_call(self):
        self.assertIsNone(ops_template("f(3)", "g(3)", "x = f(P0)\nreturn x", 1))

    def test_argument_is_not_a_parameter(self):
        self.assertIsNone(ops_template("f(3)", "g(3)", "return f(1)", 1))


if __name__ == "__main__":
    unittest.main()
