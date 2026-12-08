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
    json.dump(data, open(rest[3], "w", encoding="utf-8"))
    return 0
