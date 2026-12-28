"""Runs inside the project's own interpreter (standard library only): puts the native module in place of the original class/function, then runs
pytest or a driver script.

    python launch.py SPEC.json pytest <pytest args...>
    python launch.py SPEC.json run DRIVER.py [driver args...]

SPEC (json): {"paths": [dirs for sys.path], "native_dir": dir holding pg_native, "patches": [{"module","attr","native"}] (empty = the original
code, the control), "plant": "Class.method" or "func" (its return value is corrupted), "count_out": file that receives call counts per name}
"""
import atexit
import functools
import importlib
import json
import os
import runpy
import sys
import time


_N = [0]      # a different amount every call: a constant shift of e.g. a hash would be invisible


def corrupt(v):
    """Returns (new value, changed?). Objects of other kinds come back as None (a different value); a None result means the planted method skips its call."""
    _N[0] += 1
    if isinstance(v, bool):
        return (not v), True
    if isinstance(v, int):
        return v + _N[0] * 7919, True
    if isinstance(v, float):
        return v + _N[0] * 1.5, True
    if isinstance(v, str):
        return v + "x" * (_N[0] % 5 + 1), True
    if isinstance(v, bytes):
        return v + b"x", True
    if isinstance(v, list):
        return v + [None], True
    if isinstance(v, dict):
        return dict(v, __plant__=1), True
    if isinstance(v, tuple):
        return v + (None,), True
    if isinstance(v, (set, frozenset)):
        return type(v)(list(v) + [object()]), True
    if v is NotImplemented:
        return v, False
    return None, True


WATCH = [None]             # guard.Watch in the runs whose answers count (not in speed runs)
FLUSH = [lambda: None]      # set in main: writes the count file at once, so a run killed by a timeout (the plant made it loop) still leaves its evidence


def watched(label, thunk):
    return WATCH[0].run(label, thunk) if WATCH[0] else thunk()


def make_caller(label, counts, effects, plant, nones=None, skip=False):
    """call(thunk): counts the call and records whether any result was not None. Planted: result corrupted, or, for a method that only ever returns
    None (spec "skip"), the original call is skipped so its state change does not happen."""
    def call(thunk):
        counts[label] = counts.get(label, 0) + 1
        if plant != label:
            r = watched(label, thunk)
            if nones is not None and r is not None:
                nones.add(label)
            return r
        if skip:
            effects[label] = effects.get(label, 0) + 1
            FLUSH[0]()
            return None
        r = thunk()
        new, changed = corrupt(r)
        if changed:
            effects[label] = effects.get(label, 0) + 1
            FLUSH[0]()
        return new
    return call


def wrap_value(fn, label, call):
    
    @functools.wraps(fn)
    def inner(*a, **k):
        return call(lambda: fn(*a, **k))
    return inner


KINDS_METHOD = ("method_descriptor", "wrapper_descriptor", "builtin_function_or_method", "function", "method-wrapper")
KEEP_DUNDER = ("__getitem__", "__setitem__", "__delitem__", "__contains__", "__len__", "__iter__", "__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__",
               "__hash__", "__str__", "__repr__", "__bool__", "__reversed__", "__class_getitem__")


def wrap_class(obj, label_prefix, counts, effects, plant, problems, shell, nones, skip):
    """Walks the MRO (not only obj.__dict__): a method defined on a native parent is wrapped by a shadowing wrapper on obj (a Python heap type, settable)."""
    seen = set()
    for dc in obj.__mro__:
        if dc is object:
            continue
        for name, attr in list(dc.__dict__.items()):
            if name in seen:
                continue
            if name.startswith("__") and name not in KEEP_DUNDER:
                continue
            seen.add(name)
            kind = type(attr).__name__
            label = f"{label_prefix}.{name}"
            call = make_caller(label, counts, effects, plant, nones, skip)
            try:
                if kind == "function":
                    if dc is obj or dc.__module__ == obj.__module__:
                        shell.append(f"{dc.__name__}.{name}")        # Python code: not counted as native, reported
                    continue
                if kind in ("staticmethod",):
                    f = attr.__func__ if hasattr(attr, "__func__") else attr.__get__(None, obj)
                    if type(f).__name__ == "function":
                        shell.append(f"{dc.__name__}.{name}")
                        continue
                    setattr(obj, name, staticmethod(wrap_value(f, label, call)))
                elif kind in ("classmethod", "classmethod_descriptor"):
                    inner_f = attr.__func__ if kind == "classmethod" else None
                    if kind == "classmethod" and type(inner_f).__name__ == "function":
                        shell.append(f"{dc.__name__}.{name}")
                        continue
                    setattr(obj, name, classmethod(lambda cls, *a, _at=attr, _c=call, **k: _c(lambda: _at.__get__(None, cls)(*a, **k))))
                elif kind in ("property", "getset_descriptor", "member_descriptor"):
                    fget = (lambda self, _at=attr, _c=call: _c(lambda: _at.__get__(self, type(self))))
                    fset = (lambda self, v, _at=attr: _at.__set__(self, v)) if hasattr(attr, "__set__") else None
                    setattr(obj, name, property(fget, fset))
                elif kind in KINDS_METHOD:
                    setattr(obj, name, (lambda self, *a, _at=attr, _c=call, **k: _c(lambda: _at.__get__(self, type(self))(*a, **k))))
                else:
                    continue
            except (TypeError, AttributeError) as e:      # a type that cannot be changed cannot be counted or planted: said, not hidden
                problems.append(f"{label}: {type(e).__name__}")


def do_record(spec, rest):
    """Runs the original tests with the unit instrumented; writes episodes (operations per test), variants and statistics. rest = [OUT.json, pytest args...]"""
    import pytest
    import recorder as R
    out, pargs = rest[0], rest[1:]
    rec = R.Recorder()
    done = {}
    for pt in spec["points"]:
        mod = importlib.import_module(pt["module"])
        obj = getattr(mod, pt["attr"])
        if id(obj) not in done:
            if isinstance(obj, type):
                R.instrument(rec, obj)
                done[id(obj)] = obj
            else:
                done[id(obj)] = R.wrap_function(rec, obj, pt.get("native", pt["attr"]))
        setattr(mod, pt["attr"], done[id(obj)])

    class Plugin:
        def pytest_runtest_setup(self, item):
            rec.begin(item.nodeid)
    code = pytest.main(pargs, plugins=[Plugin()])
    eps = [{"id": k, "ops": v} for k, v in rec.episodes.items() if v]
    var = R.variants(rec.episodes)
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"episodes": eps, "variants": var, "skipped": rec.skipped, "stats": rec.stats, "ops": rec.total_ops, "pytest_exit": int(code)}, f)
    return 0


PERF_MIN_S, PERF_MAX_WALL_S = 1.0, 60.0


def do_replay(spec, rest):
    """rest = [QUESTIONS.json, OUT.json, (perf)]. Replays the episodes against the (possibly patched) unit."""
    import recorder as R
    qf, out = rest[0], rest[1]
    data = json.load(open(qf, encoding="utf-8"))
    def resolve(name=None):      # a module unit has one point per function: a recorded call names its function
        pt = next((p for p in spec["points"] if p.get("native") == name), spec["points"][0])
        return getattr(importlib.import_module(pt["module"]), pt["attr"])
    eps = data["episodes"] + data["variants"]
    if len(rest) > 2 and rest[2] == "perf":
        # only the time inside the unit's calls counts (not loading arguments or describing answers); the workload is repeated until that is >= 1 s
        total, passes, calls, wall0 = 0.0, 0, 0, time.perf_counter()
        while total < PERF_MIN_S and time.perf_counter() - wall0 < PERF_MAX_WALL_S:
            tm = []
            R.replay(data["episodes"], resolve, tm, answers=False)
            total += sum(tm)
            passes += 1
            calls = len(tm)
        json.dump({"seconds": total / passes, "calls": calls, "passes": passes, "unit_s": total}, open(out, "w"))
        return 0
    if len(rest) > 2 and rest[2] == "profile":
        import cProfile
        import pstats
        pr = cProfile.Profile()
        pr.enable()
        for _ in range(5):
            R.replay(data["episodes"], resolve)
        pr.disable()
        st = pstats.Stats(pr)
        roots = [os.path.normcase(os.path.abspath(p)) for p in spec["paths"]]
        mine = other = 0.0
        for (fn, _ln, _name), (cc, nc, tt, ct, callers) in st.stats.items():
            if any(os.path.normcase(os.path.abspath(fn)).startswith(r) for r in roots):
                mine += tt
            elif "recorder" not in fn:
                other += tt
        json.dump({"project_self_s": mine, "other_self_s": other, "total_s": st.total_tt}, open(out, "w"))
        return 0
    res = R.replay(eps, resolve)
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=True)
    return 0


def main():
    spec = json.load(open(sys.argv[1], encoding="utf-8"))
    mode, rest = sys.argv[2], sys.argv[3:]
    for p in reversed(spec.get("paths", [])):
        sys.path.insert(0, p)
    counts, effects, plant, nones, skip = {}, {}, spec.get("plant", ""), set(), bool(spec.get("skip"))
    problems, shell, wrapped = [], [], {}
    if spec.get("patches"):
        sys.path.insert(0, spec["native_dir"])
        native = importlib.import_module("pg_native")
        if spec.get("count_out") and not plant:
            import guard
            originals = [getattr(importlib.import_module(pt["module"]), pt["attr"]) for pt in spec["patches"]]
            files = {getattr(sys.modules.get(getattr(o, "__module__", None)), "__file__", None) for o in originals}
            WATCH[0] = guard.Watch(originals, files, spec.get("paths", []), foreign=mode != "pytest")
        for pt in spec["patches"]:
            obj = getattr(native, pt["native"])
            key = id(obj)
            if spec.get("plain"):      # speed runs: the native object goes in as it is, no counting wrappers
                pass
            elif key in wrapped:      # the same object patched under a second module name: wrap once (a second pass would see our own wrappers)
                obj = wrapped[key]
            elif isinstance(obj, type):
                wrap_class(obj, pt["native"], counts, effects, plant, problems, shell, nones, skip)
                wrapped[key] = obj
            elif callable(obj):
                call = make_caller(pt["native"], counts, effects, plant, nones, skip)
                obj = wrap_value(obj, pt["native"], call)
                wrapped[key] = obj
            mod = importlib.import_module(pt["module"])
            setattr(mod, pt["attr"], obj)
    if spec.get("count_out"):
        def dump():
            with open(spec["count_out"], "w", encoding="utf-8") as f:
                json.dump({"counts": counts, "effects": effects, "problems": problems, "shell": sorted(set(shell)), "returns_value": sorted(nones),
                           "watch": WATCH[0].notes if WATCH[0] else {}}, f)
        atexit.register(dump)
        if plant:
            first = []

            def flush_once():
                if not first:      # the first effect is enough evidence that the plant was in place; the exit dump overwrites with the full counts
                    first.append(1)
                    dump()
            FLUSH[0] = flush_once
    if mode == "cases":
        import cases
        raise SystemExit(cases.main(spec, rest))
    if mode in ("edges", "reach"):
        inside = importlib.import_module(mode)

        def resolve(name=None):
            pt = next((p for p in spec["points"] if p.get("native") == name), spec["points"][0])
            return getattr(importlib.import_module(pt["module"]), pt["attr"])
        raise SystemExit(inside.main(spec, rest, resolve))
    if mode == "record":
        raise SystemExit(do_record(spec, rest))
    if mode == "replay":
        raise SystemExit(do_replay(spec, rest))
    if mode == "pytest":
        import pytest
        raise SystemExit(pytest.main(rest))
    if mode == "profile_tests":      # rest = [out.prof, pytest args...]: the original tests under cProfile (4c-2: which units really take the time)
        import cProfile
        import pytest
        pr = cProfile.Profile()
        pr.enable()
        rc = pytest.main(rest[1:])
        pr.disable()
        pr.dump_stats(rest[0])
        raise SystemExit(rc)
    sys.argv = rest
    runpy.run_path(rest[0], run_name="__main__")


main()
