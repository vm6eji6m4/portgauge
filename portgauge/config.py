"""Project configuration (portgauge.toml). All paths come from here; nothing is hard-coded."""
import os
import tomllib

from .core.db import PortGaugeError

DEFAULT = """# portgauge.toml - project settings for portgauge
[project]
source_lang = "python"
target_lang = "rust"
source_root = "."            # directory holding the source code to convert
# python = "path/to/venv/Scripts/python.exe"   # the project's own interpreter (its virtual environment) for running its code; default: portgauge's own
scan_dirs = ["."]            # sub-directories of source_root to scan
exclude_dirs = [".git", "venv", ".venv", "site-packages", "__pycache__", "target", "node_modules", "tests"]

[paths]
db = "portgauge.db"
golden = "golden"
target_workspace = "rust"      # directory of the generated target-language project
graph = "graph"

[convert]
# cheap = "claude"             # model adapter for rounds 1..N-1 (claude | agy | cmd:<name>)
# decision = "claude"          # optional: consulted once in the last round, only to write a rule
rounds = 3
jobs = 3                       # parallel build slots (one re-used build directory each)
timeout_s = 600
target_limit_gb = 10           # build directories above this total are cleaned (oldest first) after a run
"""


def find(start=None):
    d = os.path.abspath(start or os.getcwd())
    while True:
        p = os.path.join(d, "portgauge.toml")
        if os.path.exists(p):
            return p
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


def load(path=None):
    p = path or find()
    if not p or not os.path.exists(p):
        raise PortGaugeError("portgauge.toml not found (run `portgauge init`)", 2)
    with open(p, "rb") as f:
        raw = tomllib.load(f)
    base = os.path.dirname(os.path.abspath(p))
    prj, paths = raw.get("project", {}), raw.get("paths", {})
    conv = raw.get("convert", {})
    cfg = {
        "convert": {"cheap": conv.get("cheap"), "decision": conv.get("decision"), "rounds": int(conv.get("rounds", 3)),
                    "jobs": int(conv.get("jobs", 3)), "timeout_s": int(conv.get("timeout_s", 600)),
                    "target_limit_gb": float(conv.get("target_limit_gb", 10)), "adapters": conv.get("adapters", {})},
        "base": base,
        "source_lang": prj.get("source_lang", "python"),
        "target_lang": prj.get("target_lang", "rust"),
        "source_root": os.path.normpath(os.path.join(base, prj.get("source_root", "."))),
        "source_python": (os.path.normpath(os.path.join(base, prj["python"])) if prj.get("python") else None),
        "scan_dirs": prj.get("scan_dirs", ["."]),
        "exclude_dirs": prj.get("exclude_dirs", []),
        "db": os.path.normpath(os.path.join(base, paths.get("db", "portgauge.db"))),
        "golden": os.path.normpath(os.path.join(base, paths.get("golden", "golden"))),
        "knowledge": os.path.normpath(os.path.join(base, paths["knowledge"])) if paths.get("knowledge") else "",
        "target_workspace": os.path.normpath(os.path.join(base, paths.get("target_workspace", paths.get("rust_workspace", "rust")))),
        "graph": os.path.normpath(os.path.join(base, paths.get("graph", "graph"))),
    }
    return cfg
