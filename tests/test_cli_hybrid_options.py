import unittest

from portgauge.cli import _options_after_sub, build_parser


class HybridOptions(unittest.TestCase):
    def parse(self, *argv):
        a = build_parser().parse_args(["hybrid", *argv])
        _options_after_sub(a)
        return a

    def test_options_after_the_sub_command(self):
        a = self.parse("check", "--python", "py", "--plant", "--path=src", "--plant-limit", "2", "tests", "-q")
        self.assertEqual((a.python, a.plant, a.path, a.plant_limit, a.rest), ("py", True, ["src"], 2, ["tests", "-q"]))
        self.assertEqual(self.parse("build", "--python", "p", "--maturin", "m").maturin, "m")

    def test_runner_options_are_left_alone(self):
        a = self.parse("--python", "p", "check", "--tb=short", "tests")
        self.assertEqual((a.python, a.rest), ("p", ["--tb=short", "tests"]))


if __name__ == "__main__":
    unittest.main()
