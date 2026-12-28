"""Real calls instead of test calls. The user's own command is run with the converted functions wrapped.

    record:  keeps the arguments of each call in <work>/real/ (real data: it stays there, git ignores that folder, and nothing reads it into a model prompt; delete it to remove)
    shadow:  the original answers as usual; the native function gets a copy of the arguments and only the comparison is kept: counts and, per differing
             call, function name, a hash and length of the arguments and where the two descriptions first differ. No contents are written.

Only functions (not classes), without side effects, whose arguments can be copied. Standard library only inside the hook."""
import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAX_CALLS, MAX_DIFFS = 20000, 50
HOOK = """import os, sys
if os.environ.get("PG_LIVE"):
    sys.path.append(os.environ["PG_LIVE_CODE"])
    import live
    live.install(os.environ["PG_LIVE"])
"""


def install(config):
    """Runs inside the user's process at start-up: wraps the unit's functions in place."""
    import atexit
    import importlib
    cfg = json.loads(Path(config).read_text(encoding="utf-8"))
    import recorder as R
    sys.path[:0] = [p for p in cfg["paths"] if p not in sys.path]
    ops, stats, diffs = [], {"calls": 0, "compared": 0, "different": 0, "error_wording": 0, "not_copyable": 0}, []
    native = None
    if cfg["mode"] == "shadow":
        sys.path.append(cfg["native_dir"])
        native = importlib.import_module("pg_native")

    def describe(fn, args, kw):
        res = exc = None
        try:
            res = fn(*args, **kw)
        except Exception as e:      # noqa: BLE001
            exc = e
        return res, exc, R.outcome(res, exc, args, kw, None, "fn", {}, None)

    def wrap(name, original):
        def call(*args, **kw):
            stats["calls"] += 1
            try:
                a, k = copy.deepcopy((args, kw))
            except Exception:      # noqa: BLE001
                stats["not_copyable"] += 1
                return original(*args, **kw)
            if cfg["mode"] == "record":
                if len(ops) < MAX_CALLS:
                    try:
                        ops.append({"n": name, "a": R.dumps([list(a), k], {}, None), "o": None, "k": "fn"})
                    except Exception:      # noqa: BLE001
                        stats["not_copyable"] += 1
                return original(*args, **kw)
            res, exc, want = describe(original, args, kw)
            try:
                got = describe(getattr(native, name), a, k)[2]
            except BaseException as e:      # noqa: BLE001  a panic in the native code must not reach the user's program
                got = ["raises " + type(e).__name__, [], None]
            stats["compared"] += 1
            if got != want:
                worded = got[1:] == want[1:] and all(o[0].startswith("raises TypeError: ") for o in (want, got))
                stats["error_wording" if worded else "different"] += 1
                if not worded and len(diffs) < MAX_DIFFS:
                    x, y = json.dumps(want), json.dumps(got)
                    at = next((i for i, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y)))
                    text = json.dumps(want[1])
                    diffs.append({"function": name, "args_sha256": hashlib.sha256(text.encode()).hexdigest()[:16], "args_length": len(text),
                                  "first_difference_at": at, "lengths": [len(x), len(y)]})
            if exc is not None:
                raise exc
            return res
        call.__name__, call.__doc__, call.__wrapped__ = getattr(original, "__name__", name), original.__doc__, original
        return call

    for pt in cfg["points"]:
        mod = importlib.import_module(pt["module"])
        setattr(mod, pt["attr"], wrap(pt.get("native", pt["attr"]), getattr(mod, pt["attr"])))

    def dump():
        if not stats["calls"]:
            return
        out = Path(cfg["out"]) / f"{cfg['mode']}_{os.getpid()}.json"
        body = {"episodes": [{"id": f"real/{os.getpid()}/{i}", "ops": [op]} for i, op in enumerate(ops)], "variants": []} if cfg["mode"] == "record" else {"diffs": diffs}
        out.write_text(json.dumps(dict(body, stats=stats)), encoding="utf-8")
    atexit.register(dump)


def run(workdir, mode, command):
    """-> {"returncode", "stats", ...}. `command` is the user's own command; it must start a Python process."""
    workdir = Path(workdir)
    unit = json.loads((workdir / "unit.json").read_text(encoding="utf-8"))
    if unit["kind"] == "class":
        raise ValueError("record/shadow work on functions only, not on a class")
    if mode == "shadow" and not (workdir / "native_final").is_dir():
        raise ValueError("no converted build: run `portgauge run` first")
    out = workdir / ("real" if mode == "record" else "shadow")
    out.mkdir(exist_ok=True)
    (out / ".gitignore").write_text("*\n", encoding="utf-8")      # what lands here comes from the user's real run: never into their git
    for old in out.glob(f"{mode}_*.json"):
        old.unlink()
    (out / "sitecustomize.py").write_text(HOOK, encoding="utf-8")
    paths = [str((Path(unit["root"]) / p).resolve()) for p in unit.get("paths") or ["."]]
    cfg = {"mode": mode, "paths": paths, "points": unit["points"], "out": str(out), "native_dir": str(workdir / "native_final")}
    (out / "live.json").write_text(json.dumps(cfg), encoding="utf-8")
    # the whole environment on purpose: the user's own program, started by the user's own command, needs its own settings
    env = dict(os.environ, PG_LIVE=str(out / "live.json"), PG_LIVE_CODE=str(HERE),
               PYTHONPATH=str(out) + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""))
    code = subprocess.run(command, env=env).returncode      # the user's own program: no limits, its output goes where it always goes
    stats, episodes, diffs = {}, [], []
    for f in out.glob(f"{mode}_*.json"):
        j = json.loads(f.read_text(encoding="utf-8"))
        for k, v in j["stats"].items():
            stats[k] = stats.get(k, 0) + v
        episodes += j.get("episodes", [])
        diffs += j.get("diffs", [])
    res = {"returncode": code, "stats": stats}
    if mode == "record":
        (out / "record.json").write_text(json.dumps({"episodes": episodes, "variants": []}), encoding="utf-8")
        res["recorded"] = len(episodes)
    else:
        res["differences"] = diffs[:MAX_DIFFS]
    return res


if __name__ == "__main__":
    sys.exit("use `portgauge record` or `portgauge shadow`")
