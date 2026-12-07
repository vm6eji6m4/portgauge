import unittest

from portgauge.adapters.python_src.autoprep import recommend


class Recommend(unittest.TestCase):
    def test_switch_only_when_correct_and_faster(self):
        self.assertEqual(recommend({"correct": True, "speed_ratio": 0.90})["advice"], "switch")
        for r in ({"correct": True, "speed_ratio": 0.91}, {"correct": True, "speed_ratio": None}, {"correct": False, "speed_ratio": 0.1}):
            self.assertEqual(recommend(r)["advice"], "keep-python", r)

    def test_force(self):
        r = recommend({"correct": True, "speed_ratio": 1.5}, force=True)
        self.assertEqual((r["advice"], r["forced"]), ("switch", True))


if __name__ == "__main__":
    unittest.main()
