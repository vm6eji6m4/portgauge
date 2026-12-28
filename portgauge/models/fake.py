"""Scripted model for tests. PG_FAKE_SCRIPT: JSON {"<key or default>": {"cheap": [text, ...], "decision": [text, ...]}}.
Each call consumes the next scripted text for (key, role); an exhausted script returns an empty answer with an error, never a
made-up one. PG_FAKE_LOG (optional): JSONL file receiving {key, round, role, prompt} for every call."""
import json
import os
import threading
import time

from ..core.db import PortGaugeError


# one for all models of the process: the cheap and the decision model append to the same file, and on Windows two appends at once can lose a line
LOG_LOCK = threading.Lock()


class FakeModel:
    def __init__(self):
        p = os.environ.get("PG_FAKE_SCRIPT")
        if not p:
            raise PortGaugeError("fake model needs PG_FAKE_SCRIPT", 2)
        with open(p, encoding="utf-8") as f:
            self.script = json.load(f)
        self.counts = {}
        self.lock = threading.Lock()
        self.log = os.environ.get("PG_FAKE_LOG")

    def complete(self, prompt, timeout_s, ctx=None):
        ctx = ctx or {}
        key, role = ctx.get("key", ""), ctx.get("role", "cheap")
        with self.lock:
            entry = self.script.get(key) or self.script.get("default") or {}
            seq = entry.get(role, [])
            i = self.counts.get((key, role), 0)
            self.counts[(key, role)] = i + 1
            if self.log:
                with LOG_LOCK, open(self.log, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"key": key, "round": ctx.get("round"), "role": role, "prompt": prompt,
                                        "target_dir": os.environ.get("CARGO_TARGET_DIR", "")}, ensure_ascii=False) + "\n")
        t0 = time.time()
        if i >= len(seq):
            return {"text": "", "seconds": 0.0, "usage": {"chars_in": len(prompt)}, "error": "fake script exhausted"}
        return {"text": seq[i], "seconds": round(time.time() - t0, 3), "usage": {"chars_in": len(prompt), "chars_out": len(seq[i])}, "error": ""}
