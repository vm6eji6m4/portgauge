"""claude adapter: --output-format json is unwrapped (answer text + reported token counts); non-JSON output keeps the raw text and says tokens are unavailable."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from portgauge.models import CliModel, PRESETS  # noqa: E402


def fake(body):
    d = tempfile.mkdtemp()
    p = os.path.join(d, "fake_agent.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write("import sys\nsys.stdin.read()\n" + body)
    return p


class JsonUnwrap(unittest.TestCase):
    def run_cli(self, body):
        script = fake(body)
        # shutil.which needs a program on PATH: the interpreter's absolute path works
        m = CliModel("t", [sys.executable, script, "--output-format", "json"])
        return m.complete("hi", 20)

    def test_tokens_and_text_extracted(self):
        r = self.run_cli('print(\'{"result":"fn x(){}","num_turns":1,"usage":{"input_tokens":5,"output_tokens":7,'
                         '"cache_creation_input_tokens":100,"cache_read_input_tokens":3}}\')\n')
        self.assertEqual(r["text"].strip(), "fn x(){}")
        self.assertEqual((r["usage"]["input_tokens"], r["usage"]["output_tokens"], r["usage"]["cache_creation_input_tokens"]), (5, 7, 100))
        self.assertEqual(r["error"], "")

    def test_non_json_keeps_text_and_marks_tokens_unavailable(self):          # negative control
        r = self.run_cli("print('plain text answer')\n")
        self.assertIn("plain text answer", r["text"])
        self.assertEqual(r["usage"]["tokens"], "unavailable")

    def test_preset_asks_for_json(self):
        self.assertIn("json", PRESETS["claude"]["command"])


if __name__ == "__main__":
    unittest.main()
