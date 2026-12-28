"""Runs inside the project's interpreter, standard library only, always on questions that already exist:
    asked    what the questions reach in the original: lines never run, kinds of argument, parameters never given, whether it ever raised
    smaller  simpler versions of a question (one step each), smallest first; explain.py keeps those on which the two still differ"""
import importlib
import inspect
import json
import linecache
import sys
import types

import recorder as R

PER_QUESTION = 150


def codes_of(obj):
    """[(name, code, signature or None)] of a function or of the methods written in a class."""
    if isinstance(obj, type):
        out = []
        for name, attr in obj.__dict__.items():
            fns = [attr.fget, attr.fset, attr.fdel] if isinstance(attr, property) else [getattr(attr, "__func__", attr)]
            for f in fns:
                f = inspect.unwrap(f) if callable(f) else None
                if isinstance(f, types.FunctionType):
                    out.append((name, f.__code__, None if isinstance(attr, property) else inspect.signature(f)))
        return out
    f = inspect.unwrap(obj)
    return [(getattr(f, "__name__", "?"), f.__code__, inspect.signature(f))] if isinstance(f, types.FunctionType) else []


def nested(code):
    yield code
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            yield from nested(c)


def asked(points, questions, resolve):
    units = {}
    for pt in points:
        obj = getattr(importlib.import_module(pt["module"]), pt["attr"])
        for name, code, sig in codes_of(obj):
            units[name if isinstance(obj, type) else pt.get("native", pt["attr"])] = (code, sig)
    want = {c: (name, set()) for name, (code, _) in units.items() for c in nested(code)}

    def trace(frame, event, _arg):
        hit = want.get(frame.f_code)
        if hit is None:
            return None
        hit[1].add(frame.f_lineno)

        def line(fr, _event, _a, seen=hit[1]):
            seen.add(fr.f_lineno)
            return line
        return line
    out = {n: {"kinds": {}, "given": set(), "raised": 0, "calls": 0} for n in units}
    old = sys.gettrace()
    for qf in questions:
        with open(qf, encoding="utf-8") as f:
            data = json.load(f)
        eps = data["episodes"] + data["variants"]
        # a call of a wrong type says nothing about what was tried; without an object nothing later depends on it, so it is not run
        wrong = data.get("wrong_type", {})
        eps = [ep if any(op["k"] == "init" for op in ep["ops"]) else
               dict(ep, ops=[op for i, op in enumerate(ep["ops"]) if f"{ep['id']}#{i}" not in wrong]) for ep in eps]
        eps = [ep for ep in eps if ep["ops"]]
        for ep in eps:
            for op in ep["ops"][-1:] if ep.get("variant") else ep["ops"]:
                name = "__init__" if op["k"] == "init" else op["n"]
                u = out.get(name)
                if u is None:
                    continue
                u["calls"] += 1
                try:
                    args, kw = R.loads(op["a"], {})
                except Exception:      # noqa: BLE001  refers to an instance of the unit
                    continue
                sig = units[name][1]
                names = [p for p in (sig.parameters if sig else ())]
                if name in ("__init__",) or (names[:1] == ["self"]):
                    names = names[1:]
                for i, v in enumerate(args):
                    key = names[i] if i < len(names) else f"argument {i + 1}"
                    u["kinds"].setdefault(key, set()).add(type(v).__name__)
                    u["given"].add(key)
                for k, v in kw.items():
                    u["kinds"].setdefault(k, set()).add(type(v).__name__)
                    u["given"].add(k)
        sys.settrace(trace)
        try:
            got = R.replay(eps, resolve)
        finally:
            sys.settrace(old)
        ops = {f"{ep['id']}#{i}": "__init__" if op["k"] == "init" else op["n"] for ep in eps for i, op in enumerate(ep["ops"])}
        for q, v in got.items():
            if v[0].startswith("raises") and ops.get(q) in out:
                out[ops[q]]["raised"] += 1
    res = {}
    for name, (code, sig) in units.items():
        lines = []
        for c in nested(code):
            have = {n for _, _, n in c.co_lines() if n is not None and n > c.co_firstlineno}
            lines += [[n, linecache.getline(c.co_filename, n).strip()[:80]] for n in sorted(have - want[c][1])]
        optional = [p for p, v in sig.parameters.items() if v.default is not v.empty and p not in out[name]["given"]] if sig else []
        res[name] = {"calls": out[name]["calls"], "raised": out[name]["raised"], "kinds": {k: sorted(v) for k, v in out[name]["kinds"].items()},
                     "never_given": optional, "lines_not_run": sorted(lines)}
    return res


# ---- smaller inputs --------------------------------------------------------------------------------------------------------------------------------
def simpler(v, depth=0):
    """Values one step simpler than v, boldest step first."""
    t, out = type(v), []
    if t is int:
        n, sign = abs(v).bit_length(), 1 if v > 0 else -1
        out = [0, 1, -1, sign * (abs(v) >> n // 2), sign * (abs(v) >> n // 4), sign * (abs(v) >> n // 8), sign * 10 ** (len(str(abs(v))) - 1), sign * (abs(v) // 2), v - sign]
        out += [-v] if v < 0 else []
        out += [sign * (abs(v) - (abs(v) >> k)) for k in range(2, min(n, 60))]      # ever smaller steps: the edge is found by halving
        out = [x for x in out if abs(x) < abs(v) or x == -v > 0]
    elif t is float:
        out = [0.0, 1.0, 0.5] + ([float(int(v)), float(int(v)) + 0.5, float(int(v / 2)), abs(v)] if v == v and abs(v) < 1e300 else [])
        out = [x for x in out if len(repr(x)) < len(repr(v)) or (v != 0 and v == v and abs(x) < abs(v))]
    elif t in (str, bytes, bytearray, list, tuple):
        n, k = len(v), 1
        while n and k <= n and k <= 16:      # leave out one k-th of it, for k = 1, 2, 4 ...
            step = -(-n // k)
            out += [v[:i] + v[i + step:] for i in range(0, n, step)]
            k *= 2
        if t is str:
            out += [v[:i] + "a" + v[i + 1:] for i in range(min(n, 24)) if v[i] != "a"] + ([] if set(v) <= {"a"} else ["a" * n])
        elif t in (list, tuple) and depth < 3:
            out += [v[:i] + t([e]) + v[i + 1:] for i in range(min(n, 12)) for e in simpler(v[i], depth + 1)]
    elif t is dict:
        out = [{a: b for a, b in v.items() if a != k} for k in v] + ([{**v, k: e} for k in v for e in simpler(v[k], depth + 1)] if depth < 3 else [])
    elif t in (set, frozenset):
        out = [t(x for x in v if x is not e) for e in v]
    return out


def text(ep):
    calls = []
    for op in ep["ops"]:
        try:
            args, kw = R.loads(op["a"], {})
            inside = [repr(a) for a in args] + [f"{k}={v!r}" for k, v in kw.items()]
        except Exception:      # noqa: BLE001
            inside = ["..."]
        calls.append(f"{'new object' if op['k'] == 'init' else op['n']}({', '.join(inside)})")
    s = "; then ".join(calls)
    return s if len(s) <= 400 else s[:300] + f" ... [{len(s)} characters]"


def smaller(eps):
    """[[question number, episode, text]], for each question the ones with the least to them first."""
    out = []
    for q, ep in enumerate(eps):
        ops, new, seen = ep["ops"], [], set()
        for i in range(len(ops) - 1):      # an earlier call that is not needed (the one that makes the object is)
            if ops[i]["k"] != "init":
                new.append(ops[:i] + ops[i + 1:])
        for i in range(len(ops) - 1, max(len(ops) - 6, -1), -1):
            try:
                args, kw = R.loads(ops[i]["a"], {})
            except Exception:      # noqa: BLE001
                continue
            changed = [[args[:p] + [e] + args[p + 1:], kw] for p in range(len(args)) for e in simpler(args[p])]
            changed += [[args, {k: v for k, v in kw.items() if k != name}] for name in kw] + [[args, {**kw, name: e}] for name in kw for e in simpler(kw[name])]
            for c in changed:
                try:
                    new.append(ops[:i] + [dict(ops[i], a=R.dumps(c, {}, None))] + ops[i + 1:])
                except Exception:      # noqa: BLE001
                    continue
        unique = []
        for o in new:
            key = json.dumps([x["a"] for x in o]) + str(len(o))
            if key not in seen:
                seen.add(key)
                unique.append(o)
        unique.sort(key=lambda o: (len(o), sum(len(x["a"]) for x in o)))
        for n, o in enumerate(unique[:PER_QUESTION]):
            e = {"id": f"small/{q}/{n}", "variant": True, "ops": o}
            out.append([q, e, text(e)])
    return out


def main(spec, rest, resolve):
    """rest = [asked OUT QUESTIONS...] or [smaller IN OUT] (IN: list of episodes; OUT also says how the given ones read)"""
    if rest[0] == "asked":
        res = asked(spec["points"], rest[2:], resolve)
    else:
        with open(rest[1], encoding="utf-8") as f:
            eps = json.load(f)
        res = {"given": [text(e) for e in eps], "smaller": smaller(eps)}
    with open(rest[1] if rest[0] == "asked" else rest[2], "w", encoding="utf-8") as f:
        json.dump(res, f)
    return 0
