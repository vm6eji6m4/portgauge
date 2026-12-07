"""Model adapters for `convert`. A model adapter turns a prompt into text, nothing more: `complete(prompt, timeout_s, ctx) -> dict`.

The tool never trusts an adapter's own success signal. Whether a conversion worked is decided only by the scan, the compile
check and the golden comparison. An empty answer, a timeout or a missing program is a failed round with a stated reason.
Adapters: `claude`, `agy` (local CLI programs on a subscription; no API key is read or stored), `cmd:<name>` (any program
configured in portgauge.toml [convert.<name>]), `fake` (scripted, for tests). `ollama` is reserved.
"""
import json
import shutil
import subprocess
import time

from ..core.db import PortGaugeError

PRESETS = {
    "claude": {"command": ["claude", "-p", "--output-format", "json"], "prompt_via": "stdin"},
    "agy": {"command": ["agy", "-p"], "prompt_via": "arg"},
}


class CliModel:
    def __init__(self, name, command, prompt_via="stdin", extra_args=None):
        self.name, self.command, self.prompt_via = name, list(command), prompt_via
        self.extra = list(extra_args or [])

    def complete(self, prompt, timeout_s, ctx=None):
        exe = shutil.which(self.command[0])
        if not exe:
            raise PortGaugeError(f"model adapter {self.name!r}: program {self.command[0]!r} not found on PATH", 2)
        cmd = [exe] + self.command[1:] + self.extra
        t0 = time.time()
        try:
            if self.prompt_via == "arg":
                p = subprocess.run(cmd + [prompt], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_s)
            else:
                p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return {"text": "", "seconds": round(time.time() - t0, 2), "usage": {"chars_in": len(prompt)}, "error": "timeout"}
        out = p.stdout or ""
        tokens = {}
        if "--output-format" in cmd and cmd[cmd.index("--output-format") + 1] == "json":
            out, tokens = _unwrap_claude_json(out)           # numbers are copied as reported; nothing is estimated
        err = "" if (p.returncode == 0 and out.strip()) else f"exit {p.returncode}, {len(out.strip())} chars of output: {(p.stderr or '').strip()[-200:]}"
        return {"text": out, "seconds": round(time.time() - t0, 2),
                "usage": {"chars_in": len(prompt), "chars_out": len(out), **tokens}, "error": err}


def _unwrap_claude_json(raw):
    """`claude -p --output-format json` prints one JSON object: the answer in `result`, counts in `usage`. Anything else: keep the raw text, no numbers."""
    try:
        j = json.loads(raw)
        u = j.get("usage") or {}
        keep = {k: u[k] for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens") if k in u}
        if "num_turns" in j:
            keep["num_turns"] = j["num_turns"]
        return str(j.get("result", "")), keep
    except (ValueError, AttributeError):
        return raw, {"tokens": "unavailable"}


def model_adapter(name, cfg=None):
    if name == "fake":
        from .fake import FakeModel
        return FakeModel()
    if name == "ollama":
        raise PortGaugeError("model adapter 'ollama' is reserved and not implemented yet", 2)
    conf = ((cfg or {}).get("convert", {}).get("adapters", {}) or {}).get(name.split(":", 1)[-1], {})
    if name in PRESETS or name.startswith("cmd:"):
        base = dict(PRESETS.get(name, {}))
        base.update(conf)
        if not base.get("command"):
            raise PortGaugeError(f"model adapter {name!r} has no command (set [convert.adapters.{name.split(':', 1)[-1]}] command = [...])", 2)
        return CliModel(name, base["command"], base.get("prompt_via", "stdin"), base.get("extra_args"))
    raise PortGaugeError(f"unknown model adapter {name!r} (claude, agy, cmd:<name>, fake)", 2)
