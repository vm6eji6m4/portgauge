"""A call of a wrong type does not count as having tried anything."""
import json
import unittest
from pathlib import Path

from test_reach import Reach, op, reach, sys


class Item7(Reach):
    def test_a_wrong_typed_call_hides_nothing_from_the_not_tested_list(self):
        q = Path(self.tmp.name) / "q.json"
        eps = [{"id": "e0", "ops": [op("fn", "pick", [1])]}, {"id": "e1", "ops": [op("fn", "pick", "ab", -1)]}]
        q.write_text(json.dumps({"episodes": eps, "variants": [], "wrong_type": {"e1#0": "xs is annotated list"}}), encoding="utf-8")
        before = sys.gettrace()
        r = reach.asked([{"module": "pg_reach_sample", "attr": "pick", "native": "pick"}], [q], lambda name=None: getattr(self.mod, "pick"))["pick"]
        self.assertIs(sys.gettrace(), before)
        self.assertEqual((r["kinds"]["xs"], r["raised"], r["calls"]), (["list"], 0, 1))
        self.assertIn('raise ValueError("n")', [t for _, t in r["lines_not_run"]])


del Reach

if __name__ == "__main__":
    unittest.main()
