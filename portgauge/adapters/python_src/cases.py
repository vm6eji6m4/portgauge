"""Turns model-proposed attack inputs into comparison questions. Runs inside the project's interpreter, standard library only.

The inputs are DATA, never executed: each argument list is parsed with `ast` and only literals, a few safe constructors and `rec(i)` (a value recorded
while the project's own tests ran) are allowed. Anything else rejects the case and is counted.

CASES (json): {"cases": [{"steps": [{"call": "__init__" | method | function name, "args": "(1, 'a')", "kwargs": "{}"}]}]}"""
import ast
import io
import json

import recorder as R

MAX_CASES, MAX_STEPS, MAX_ARG_CHARS, CATALOG = 120, 12, 4000, 60
CTORS = {"StringIO": io.StringIO, "BytesIO": io.BytesIO, "bytearray": bytearray, "set": set, "frozenset": frozenset, "float": float, "object": object}


def value(node, catalog):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Tuple):
        return tuple(value(e, catalog) for e in node.elts)
    if isinstance(node, ast.List):
        return [value(e, catalog) for e in node.elts]
    if isinstance(node, ast.Set):
        return {value(e, catalog) for e in node.elts}
    if isinstance(node, ast.Dict) and all(k is not None for k in node.keys):
        return {value(k, catalog): value(v, catalog) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) and type(node.operand.value) in (int, float):
        return -node.operand.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        args = [value(a, catalog) for a in node.args]
        if node.func.id == "rec":
            return catalog[args[0]]
        if node.func.id in CTORS:
            return CTORS[node.func.id](*args)
    raise ValueError("not an allowed expression: " + ast.dump(node)[:80])


def parse(text, catalog):
    if len(text) > MAX_ARG_CHARS:
        raise ValueError("argument text too long")
    return value(ast.parse(text, mode="eval").body, catalog)


def catalog_of(record):
    """Distinct recorded argument values (by repr), in recording order: what `rec(i)` refers to."""
    out, seen = [], set()
    for ep in record["episodes"]:
        for op in ep["ops"]:
            try:
                args, _ = R.loads(op["a"], {})
            except Exception:      # noqa: BLE001  an argument that refers to an instance cannot be reused
                continue
            for a in args:
                s = R.show(a)
                if s not in seen and not isinstance(a, (int, float, bool, type(None))):
                    seen.add(s)
                    out.append(a)
                    if len(out) >= CATALOG:
                        return out
    return out


def build(cases, target, record, names=()):
    """-> ({"episodes", "variants": []}, rejected reasons)."""
    cat = catalog_of(record)
    episodes, rejected = [], []
    for ci, case in enumerate(cases[:MAX_CASES]):
        try:
            ops, made = [], False
            for step in case["steps"][:MAX_STEPS]:
                name = step["call"]
                args = parse(step.get("args") or "()", cat)
                kw = parse(step.get("kwargs") or "{}", cat)
                if not isinstance(args, (tuple, list)) or not isinstance(kw, dict) or not all(isinstance(k, str) for k in kw):
                    raise ValueError("args must be a tuple, kwargs a dict with text keys")
                op = {"n": name, "a": R.dumps([list(args), kw], {}, None), "o": None}
                if not isinstance(target, type):
                    if names and name not in names:
                        raise ValueError(f"no function {name!r}")
                    op["k"] = "fn"
                elif name == "__init__":
                    op.update(k="init", o=1)
                    made = True
                elif isinstance(next((c.__dict__[name] for c in target.__mro__ if name in c.__dict__), None), (classmethod, staticmethod)):
                    op["k"] = "scall"
                elif made and any(name in c.__dict__ for c in target.__mro__):
                    op.update(k="call", o=1)
                else:
                    raise ValueError(f"no method {name!r}, or no __init__ step before it")
                ops.append(op)
            if ops:
                episodes.append({"id": f"attack/{ci}", "ops": ops})
        except Exception as e:      # noqa: BLE001
            rejected.append(f"case {ci}: {type(e).__name__}: {str(e)[:120]}")
    return {"episodes": episodes, "variants": []}, rejected


def fits(v, hint, depth=0):
    """Is v of the annotated type? None: cannot be told (then it counts as one)."""
    import collections.abc as C
    import types
    import typing
    origin, inner = typing.get_origin(hint), typing.get_args(hint)
    if hint in (typing.Any, object) or isinstance(hint, (str, typing.TypeVar)):
        return None
    if origin is typing.Annotated:
        return fits(v, inner[0], depth)
    if origin in (typing.Union, getattr(types, "UnionType", typing.Union)):
        got = [fits(v, h, depth) for h in inner]
        return True if True in got else None if None in got else False
    if origin is typing.Literal:
        return any(type(v) is type(x) for x in inner)
    if hint is None or hint is type(None):
        return v is None
    base = origin or hint
    if not isinstance(base, type):
        return None
    if base is float:
        return isinstance(v, (int, float))
    if base is complex:
        return isinstance(v, (int, float, complex))
    try:
        ok = isinstance(v, base)
    except TypeError:
        return None
    if not ok or not inner or depth > 4:
        return ok
    if base is tuple:
        if len(inner) == 2 and inner[1] is Ellipsis:
            parts = [(x, inner[0]) for x in v]
        elif len(v) != len(inner) and inner != ((),):
            return False
        else:
            parts = list(zip(v, inner))
    elif isinstance(v, C.Mapping) and len(inner) == 2:
        parts = [(k, inner[0]) for k in v] + [(x, inner[1]) for x in v.values()]
    elif isinstance(v, (list, set, frozenset, tuple)) and len(inner) == 1:
        parts = [(x, inner[0]) for x in v]
    else:
        return ok
    got = [fits(x, h, depth + 1) for x, h in parts[:200]]
    return False if False in got else None if None in got else True


def kind(v, depth=0):
    """The type of v with the types of what is inside it; int and float count as one, nothing in the tests says that a number has to be whole."""
    if type(v) in (int, float):
        return "number"
    if depth < 3 and isinstance(v, dict):
        return type(v).__name__, frozenset(kind(k, depth + 1) for k in v), frozenset(kind(x, depth + 1) for x in v.values())
    if depth < 3 and isinstance(v, (list, tuple, set, frozenset)):
        return type(v).__name__, frozenset(kind(x, depth + 1) for x in v)
    return type(v).__name__


def like(k, known):
    """The same outer type as a recorded value, and inside it only types that were recorded inside such values."""
    if not isinstance(k, tuple):
        return k in known
    same = [x for x in known if isinstance(x, tuple) and x[0] == k[0]]
    return bool(same) and all(like(e, set().union(*(x[i] for x in same))) for i in range(1, len(k)) for e in k[i])


class Types:
    """Which arguments are of a type the function is made for: its annotations decide, without one the types the recorded calls gave (and the default's)."""

    def __init__(self, points, load, record):
        import inspect
        import typing
        import reach
        self.sig, self.hints, self.seen = {}, {}, {}
        for pt in points:
            obj = getattr(load(pt["module"]), pt["attr"])
            for name, _, sig in reach.codes_of(obj):
                if sig is None:
                    continue
                key, ps = (name if isinstance(obj, type) else pt.get("native", pt["attr"])), list(sig.parameters.values())
                raw = inspect.getattr_static(obj, name, None) if isinstance(obj, type) else obj
                bound = isinstance(obj, type) and not isinstance(raw, staticmethod)
                self.sig[key] = sig.replace(parameters=ps[1:] if bound else ps)
                try:
                    self.hints[key] = typing.get_type_hints(inspect.unwrap(getattr(raw, "__func__", raw)))
                except Exception:      # noqa: BLE001  a name in an annotation that does not exist when the program runs
                    self.hints[key] = {}
        for ep in record["episodes"]:
            for op in ep["ops"]:
                try:
                    given = self.bound(op, *R.loads(op["a"], {}))
                except Exception:      # noqa: BLE001
                    continue
                for p, v in given:
                    self.seen.setdefault((op["n"], p), set()).add(kind(v))

    def bound(self, op, args, kw):
        sig = self.sig.get(op["n"])
        if sig is None:
            return [*enumerate(args), *kw.items()]
        out = []
        for p, v in sig.bind(*args, **kw).arguments.items():
            star = sig.parameters[p].kind
            out += [(p, x) for x in v] if star == 2 else [(p, x) for x in v.values()] if star == 4 else [(p, v)]
        return out

    def wrong(self, op):
        """None, or why the call is not one the function is made for."""
        try:
            args, kw = R.loads(op["a"], {})
        except Exception:      # noqa: BLE001
            return None
        try:
            given = self.bound(op, args, kw)
        except TypeError as e:
            return f"the call does not fit the signature: {e}"
        for p, v in given:
            hint = self.hints.get(op["n"], {}).get(p)
            if hint is not None:
                if fits(v, hint) is False:
                    return f"{p} is annotated {getattr(hint, '__name__', None) if isinstance(hint, type) else hint}, given {type(v).__name__}"
                continue
            known = set(self.seen.get((op["n"], p), ()))
            sig = self.sig.get(op["n"])
            default = sig.parameters[p].default if sig and p in sig.parameters else None
            if sig and p in sig.parameters and default is not sig.parameters[p].empty:
                known.add(kind(default))
            if known and known != {"NoneType"} and not like(kind(v), known):
                return f"{p} was never given {type(v).__name__} by the tests"
        return None


def main(spec, rest):
    """rest = [catalog OUT] or [build CASES.json RECORD.json OUT]"""
    import importlib
    if rest[0] == "catalog":
        record = json.load(open(rest[1], encoding="utf-8"))
        json.dump([R.show(v) for v in catalog_of(record)], open(rest[2], "w", encoding="utf-8"))
        return 0
    pt = spec["points"][0]
    target = getattr(importlib.import_module(pt["module"]), pt["attr"])
    cases = json.load(open(rest[1], encoding="utf-8"))["cases"]
    data, rejected = build(cases, target, json.load(open(rest[2], encoding="utf-8")), [p.get("native", p["attr"]) for p in spec["points"]])
    data["rejected"] = rejected
    types = Types(spec["points"], importlib.import_module, json.load(open(rest[2], encoding="utf-8")))
    data["wrong_type"] = {f"{ep['id']}#{i}": why for ep in data["episodes"] for i, why in enumerate(map(types.wrong, ep["ops"])) if why}
    json.dump(data, open(rest[3], "w", encoding="utf-8"))
    return 0
