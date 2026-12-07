"""Guard around any model adapter: response cache, call budget, empty-answer breaker.

- Cache: every non-empty answer is written to <cache_dir>/<sha256(adapter name + prompt)>.json the moment it arrives (atomic rename), so a
  run that dies and is resumed does not pay twice for a prompt it already got an answer to.
- Budget: at most `budget` UNCACHED calls per run; the next call raises RunStopped("BUDGET"). Nothing is marked stuck by a stop.
- Breaker: `empty_limit` consecutive empty or failed answers raise RunStopped("BLOCKED"): the model stage is not retried forever.
  The limit is NOT exactly `empty_limit`: with `--jobs N` calls already in flight when the breaker trips still return, so the number of empty
  answers can reach `empty_limit` + N (stated bound; one fewer is the usual worst case). With one job it is exactly `empty_limit`.
A RunStopped is not a failed round; the row stays untouched and a later `--resume` continues it.
"""
import hashlib
import json
import os
import threading

from ..core import abortpoint
from ..core.db import PortGaugeError


class RunStopped(PortGaugeError):
    def __init__(self, end, message):
        super().__init__(message, 5)
        self.end = end


class Guarded:
    def __init__(self, inner, name, cache_dir, budget=None, empty_limit=3):
        self.inner, self.name, self.cache_dir = inner, name, cache_dir
        self.budget, self.empty_limit = budget, empty_limit
        self.calls = self.hits = self.empty_run = 0
        self.tripped = ""          # breaker message once open; calls already in flight with --jobs N can add up to N-1 more answers
        self.lock = threading.Lock()
        os.makedirs(cache_dir, exist_ok=True)

    def _path(self, prompt):
        return os.path.join(self.cache_dir, hashlib.sha256((self.name + "\0" + prompt).encode("utf-8")).hexdigest() + ".json")

    def complete(self, prompt, timeout_s, ctx=None):
        p = self._path(prompt)
        with self.lock:
            if os.path.isfile(p):
                with open(p, encoding="utf-8") as f:
                    got = json.load(f)
                self.hits += 1
                return {"text": got["text"], "seconds": 0.0, "usage": {"cached": True, "chars_in": len(prompt)}, "error": ""}
            if self.tripped:
                raise RunStopped("BLOCKED", self.tripped)
            if self.budget is not None and self.calls >= self.budget:
                raise RunStopped("BUDGET", f"model call budget of {self.budget} used up")
            abortpoint.hit("model", self.calls)
            self.calls += 1
        res = self.inner.complete(prompt, timeout_s, ctx)
        with self.lock:
            if (res.get("text") or "").strip() and not res.get("error"):
                self.empty_run = 0
                tmp = p + ".tmp"
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    json.dump({"text": res["text"], "model": self.name}, f, ensure_ascii=False)
                os.replace(tmp, p)
            else:
                self.empty_run += 1
                if self.empty_run >= self.empty_limit:
                    self.tripped = (f"{self.empty_run} empty or failed model answers in a row ({res.get('error') or 'empty'}); "
                                    "model stage stopped")
                    raise RunStopped("BLOCKED", self.tripped)
        return res
