"""The self-test of the judge (scripts/selftest_judge.py, some minutes, needs cargo) was passed with exactly these files."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import selftest_judge as S  # noqa: E402


class Stamp(unittest.TestCase):
    def test_the_files_that_decide_are_the_ones_that_passed(self):
        done, now = json.loads(S.STAMP.read_text(encoding="utf-8")), S.fingerprint()
        self.assertEqual([n for n in now if done["sha256"].get(n) != now[n]], [], "run scripts/selftest_judge.py again: these files decide what is called correct")
        self.assertEqual(done["versions"], len(S.ALL))

    def test_every_version_can_be_written(self):
        """A version whose edit no longer fits lib.rs would be judged wrong for the wrong reason."""
        with tempfile.TemporaryDirectory() as d:
            texts = {v: S.version(v, Path(d) / "work", Path(d), "python") for v in S.ALL}
        self.assertEqual(texts["G1"], texts["T1"])
        self.assertEqual(texts["B1"], texts["T2"])
        self.assertEqual(len(set(texts.values())), len(S.ALL) - 2)


if __name__ == "__main__":
    unittest.main()
