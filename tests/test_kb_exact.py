"""kb.lookup matches names exactly (a short name must not hit longer names that merely contain it)."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from portgauge.core import kb  # noqa: E402

DIRS = [kb.bundled_dir("py-rust")]


class Exact(unittest.TestCase):
    def py(self, term):
        return {r["py_side"].lower() for r in kb.lookup("equivalents", DIRS, term)["rows"]}

    def test_short_name_does_not_inflate(self):
        self.assertEqual(self.py("re"), set() if "re" not in {r["py_side"].lower() for r in kb.load("equivalents", DIRS)[0]} else {"re"})
        self.assertNotIn("requests", self.py("re"))               # old substring match: "re" hit anything containing the token
        self.assertEqual(self.py("tom"), set())

    def test_case_and_separators_fold(self):
        self.assertEqual(self.py("NumPy"), {"numpy"})
        self.assertEqual(self.py("scikit_learn"), self.py("scikit-learn"))

    def test_dotted_term_finds_root_package(self):
        self.assertEqual(self.py("numpy.linalg.norm"), {"numpy"})

    def test_ops_match_the_called_name(self):
        rows = kb.lookup("ops", DIRS, "numpy.linspace")["rows"]
        self.assertTrue(rows and all("linspace" in r["py_op"] for r in rows))
        self.assertFalse(kb.lookup("ops", DIRS, "np.lin")["found"])        # negative control: a prefix is not a match

    def test_types_exact(self):
        self.assertTrue(kb.lookup("types", DIRS, "int")["found"])
        self.assertFalse(kb.lookup("types", DIRS, "in")["found"])

    def test_semantics_still_phrase_match(self):
        self.assertTrue(kb.lookup("semantics", DIRS, "round()")["found"])


if __name__ == "__main__":
    unittest.main()
