"""The scripted model's call log: two models writing at once lose nothing."""
import json
import os
import tempfile
import threading
import unittest
from unittest import mock

from portgauge.models.fake import FakeModel


class Log(unittest.TestCase):
    def test_two_models_share_one_log(self):
        with tempfile.TemporaryDirectory() as d:
            script, log = os.path.join(d, "s.json"), os.path.join(d, "l.jsonl")
            with open(script, "w", encoding="utf-8") as f:
                json.dump({"default": {"cheap": ["x"] * 900, "decision": ["x"] * 900}}, f)
            with mock.patch.dict(os.environ, {"PG_FAKE_SCRIPT": script, "PG_FAKE_LOG": log}):
                models = [(FakeModel(), "cheap"), (FakeModel(), "decision")]
            ts = [threading.Thread(target=lambda m=m, r=r: [m.complete("p" * 3000, 5, {"key": "k", "role": r}) for _ in range(900)]) for m, r in models]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            with open(log, encoding="utf-8") as f:
                self.assertEqual(sum(1 for _ in f), 1800)


if __name__ == "__main__":
    unittest.main()
