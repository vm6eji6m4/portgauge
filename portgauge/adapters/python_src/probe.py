"""Boundary probe of the hybrid build: for every swapped function, call the ORIGINAL function and the swapped wrapper on the same boundary
inputs and compare everything that can differ (stdlib only; runs inside the project's own interpreter through shim.py, so the wrapper is
the real one).

    python shim.py --box probe.py          (env PG_HYBRID_DIR, PG_PROBE_BASE = json {key: base args}, PG_PROBE_OUT = result file)

Compared per input: (1) the outcome: value (with its exact Python type) or the exception type; (2) the arguments after the call
(a list changed in place); (3) the module's own variables after the call (JSON-able values). Inputs: 0, negative, huge, beyond 64 bits,
bool-as-int, empty, whitespace only, Chinese + emoji, NaN, infinities, lone surrogate, very long text, empty and long lists. One parameter
is varied at a time (the others keep the base values), plus all parameters moved to the same position of their lists.
"""
import copy
import importlib
import json
import os
import sys

BIG = 2 ** 63 - 1
INTS = [0, 1, -1, 2, 7, 2 ** 31, -2 ** 31, 2 ** 53, 2 ** 62, BIG, -BIG - 1, BIG + 1, -BIG - 2, 2 ** 100, -2 ** 100, True, False]
FLOATS = [0.0, -0.0, 1.5, -1.5, 1e300, -1e300, 5e-324, float("nan"), float("inf"), float("-inf"), 7, True]
BOOLS = [True, False, 1, 0, None]
STRS = ["", " ", "   ", "\t\n", " ", "a", "A", "Ab Cd", "中文😀", "\U0001F468‍\U0001F469‍\U0001F467", "é", "é", "\x00",
        "\ud83d", "x" * 5000, "line1\nline2", "7", " 7 ", "-1", "ß", "İ", 7, None, b"bytes"]


def values_for(t):
    if t == "i64":
        return INTS
    if t == "f64":
        return FLOATS
    if t == "bool":
        return BOOLS
    if t == "String":
        return STRS
    if t.startswith("Vec<"):
        inner = values_for(t[4:-1])
        good = [v for v in inner if v is not None]
        return [[], [good[0]], good[:4], good[:50], [good[0]] * 1000, (good[0],), None, "text"]
    return [None]


def snapshot(g):
    out = {}
    for k, v in list(g.items()):
        if k.startswith("__") or callable(v) or isinstance(v, type(os)):
            continue
        try:
            out[k] = json.dumps(v, sort_keys=True, ensure_ascii=True, default=lambda o: "<" + type(o).__name__ + ">")
        except (TypeError, ValueError):
            out[k] = "<unserialisable " + type(v).__name__ + ">"
    return out


def describe(v):
    return type(v).__name__ + ":" + repr(v)[:200]


def outcome(fn, args, g):
    a = copy.deepcopy(args)
    before = snapshot(g)
    try:
        r = ("value", describe(fn(*a)))
    except BaseException as e:      # noqa: B902  every kind of failure is an outcome to compare
        if type(e).__name__ == "PanicException":
            r = ("native-panic-leaked", str(e)[:80])
        else:
            r = ("raises", type(e).__name__)
    return {"result": r, "args_after": describe(a), "state_after": snapshot(g) == before}


def main():
    pkg = os.environ["PG_HYBRID_DIR"]
    man = json.load(open(os.path.join(pkg, "manifest.json"), encoding="utf-8"))
    base = json.load(open(os.environ["PG_PROBE_BASE"], encoding="utf-8"))
    sys.setrecursionlimit(5000)
    report = {}
    for it in man["items"]:
        key = it["key"]
        rec = {"probed": 0, "differences": [], "not_installed": False}
        report[key] = rec
        try:
            mod = importlib.import_module(it["module"])
            wrapper = mod
            for part in it["qualname"].split("."):
                wrapper = getattr(wrapper, part)
        except Exception as e:      # noqa: BLE001
            rec["not_installed"], rec["error"] = True, f"{type(e).__name__}: {e}"
            continue
        orig = getattr(wrapper, "__wrapped__", None)
        if orig is None or not hasattr(wrapper, "__portgauge_native__"):
            rec["not_installed"] = True
            continue
        types = [p["type"] for p in it["params"]]
        b = base.get(key) or [(values_for(t)[1] if values_for(t)[1:2] else values_for(t)[0]) for t in types]
        cases = []
        for i, t in enumerate(types):
            for v in values_for(t):
                x = list(b)
                x[i] = v
                cases.append(x)
        lens = [len(values_for(t)) for t in types]
        for j in range(max(lens) if lens else 0):
            cases.append([values_for(t)[j % len(values_for(t))] for t in types])
        if not types:
            cases = [[]]
        for args in cases:
            g = getattr(orig, "__globals__", {})
            o, h = outcome(orig, args, g), outcome(wrapper, args, g)
            rec["probed"] += 1
            if o != h and len(rec["differences"]) < 5:
                rec["differences"].append({"input": describe(args)[:160], "source": o, "swapped": h})
            elif o != h:
                rec["more_differences"] = rec.get("more_differences", 0) + 1
    json.dump(report, open(os.environ["PG_PROBE_OUT"], "w", encoding="utf-8"), ensure_ascii=True)


main()
