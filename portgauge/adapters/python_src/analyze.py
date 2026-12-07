"""Python source analysis for `portgauge prepare` (source adapter, role: describe one function without looking at any test).

Sources used, in this order of trust: type annotations, default values, docstring examples (doctest `>>> f(...)`), literal arguments at call
sites inside the scanned source. Test files are never read (files named test_*.py / *_test.py / conftest.py and directories named
tests, test, docs are skipped). Types are language-neutral names: str, int, float, bool, list[T]. Anything else is reported as unsupported
with a reason, never guessed.

classify_state(tree): module-level names with their initial value and whether any function mutates them, plus per-function reads/mutations.
"""
import ast
import doctest
import os
import re

MUTATORS = {"append", "add", "update", "extend", "remove", "pop", "clear", "discard", "insert", "setdefault", "popitem", "sort", "reverse",
            "appendleft", "popleft", "extendleft"}
SCALARS = {"str": "str", "int": "int", "float": "float", "bool": "bool"}


def neutral_from_annotation(node):
    """ast annotation -> neutral type name, or None when it is not one of the supported shapes."""
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(node, ast.Name) and node.id in SCALARS:
        return SCALARS[node.id]
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id in ("list", "List"):
        inner = neutral_from_annotation(node.slice)
        return f"list[{inner}]" if inner else None
    return None


def neutral_from_value(v):
    """Neutral type of a Python value, or None (None, dict, tuple, set, bytes, mixed lists ... are not supported shapes)."""
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list) and v:
        ts = {neutral_from_value(x) for x in v}
        return f"list[{next(iter(ts))}]" if len(ts) == 1 and None not in ts else None
    return None


def _literal(node):
    try:
        return True, ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False, None


def _find_def(tree, qualname):
    cur = tree
    for p in qualname.split("."):
        nxt = next((n for n in getattr(cur, "body", []) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == p), None)
        if nxt is None:
            return None
        cur = nxt
    return cur if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)) else None


def _doc_example_args(doc, short):
    """Argument lists of every doctest example that calls `short(...)` with literal positional arguments only."""
    out = []
    if not doc:
        return out
    for ex in doctest.DocTestParser().get_examples(doc):
        try:
            tree = ast.parse(ex.source.strip(), mode="eval")
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute)) and not n.keywords \
                    and (n.func.id if isinstance(n.func, ast.Name) else n.func.attr) == short:
                got = [_literal(a) for a in n.args]
                if all(ok for ok, _ in got):
                    out.append([v for _, v in got])
    return out


def module_state(tree):
    """{name: {name, line, kind: const, init (JSON-able, sets become sorted lists), py_kind, mutated_by: []}} for module-level names whose
    value is a literal or set()/frozenset()/dict()/list() of a literal."""
    names = {}
    for n in tree.body:
        tgt = val = None
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            tgt, val = n.targets[0].id, n.value
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
            tgt, val = n.target.id, n.value
        if not tgt or tgt.startswith("__"):
            continue
        py_kind, init, ok = None, None, False
        if isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id in ("set", "frozenset", "dict", "list") and not val.keywords:
            if not val.args:
                ok, init, py_kind = True, ({} if val.func.id == "dict" else []), val.func.id
            else:
                ok, v = _literal(val.args[0])
                if ok:
                    init, py_kind = v, val.func.id
        else:
            ok, v = _literal(val)
            if ok:
                py_kind = {list: "list", dict: "dict", set: "set", tuple: "tuple"}.get(type(v), "scalar")
                init = v
        if ok:
            if isinstance(init, (set, frozenset)):
                init = sorted(init, key=repr)
            names[tgt] = {"name": tgt, "line": n.lineno, "kind": "const", "init": init, "py_kind": py_kind, "mutated_by": []}
    return names


def _refs(fn):
    """Names loaded / mutated in one function body: (loaded, mutated)."""
    loaded, mutated, declared_global = set(), set(), set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Global):
            declared_global |= set(n.names)
    for n in ast.walk(fn):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            loaded.add(n.id)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in MUTATORS and isinstance(n.func.value, ast.Name):
            mutated.add(n.func.value.id)
        if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
            tg = n.targets if isinstance(n, (ast.Assign, ast.Delete)) else [n.target]
            for t in tg:
                if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name):
                    mutated.add(t.value.id)
                if isinstance(t, ast.Name) and t.id in declared_global:
                    mutated.add(t.id)
    return loaded, mutated


def classify_state(tree):
    """(state, per_function). state: module_state() with kind=mutable and mutated_by filled where some function mutates the name.
    per_function: {qualname: {reads, mutates, calls}}; a function that calls (by plain name) another function of the module that touches
    state also gets that state (indirect use), repeated until nothing changes."""
    st = module_state(tree)
    per = {}

    def walk(body, prefix):
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                q = ".".join(prefix + [n.name])
                loaded, mut = _refs(n)
                per[q] = {"reads": sorted(loaded & set(st)), "mutates": sorted(mut & set(st)),
                          "calls": sorted({c.func.id for c in ast.walk(n) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)})}
                for s in per[q]["mutates"]:
                    st[s]["mutated_by"].append(q)
                    st[s]["kind"] = "mutable"
            elif isinstance(n, ast.ClassDef):
                walk(n.body, prefix + [n.name])
    walk(tree.body, [])
    for _ in range(len(per) + 1):
        changed = False
        for q, d in per.items():
            for c in d["calls"]:
                o = per.get(c)
                if not o:
                    continue
                for key in ("reads", "mutates"):
                    new = set(d[key]) | set(o[key])
                    if new != set(d[key]):
                        d[key] = sorted(new)
                        changed = True
        if not changed:
            break
    return st, per


def state_note(tree, qualname):
    """Short inventory note for one function, or ''. Used by enumerate_source so `inventory` shows who touches module state."""
    st, per = classify_state(tree)
    d = per.get(qualname)
    if not d:
        return ""
    parts = [f"{n}({'mutates' if n in d['mutates'] else 'reads'} {st[n]['kind']} {st[n]['py_kind']})" for n in sorted(set(d["reads"]) | set(d["mutates"]))]
    return "module state: " + ", ".join(parts) if parts else ""


def analyze(source_root, file, qualname):
    """Describe one function. Never reads tests. Returns
    {params: [{name, type|None, annotated, has_default, default}], returns|None, returns_annotated, raises: [names], doc_examples: [[args]],
     call_sites: [[args]], imports: [module names], state: [{name, kind, init, py_kind, neutral, access, line}], unsupported: reason|None}"""
    path = os.path.join(source_root, file.replace("/", os.sep))
    tree = ast.parse(open(path, encoding="utf-8").read())
    fn = _find_def(tree, qualname)
    if fn is None:
        return {"unsupported": f"{qualname} is a method, nested or class-level definition (instance/closure state is not converted)"}
    short = fn.name
    a = fn.args
    why = None
    if a.vararg or a.kwarg or a.kwonlyargs:
        why = "uses *args / **kwargs / keyword-only parameters"
    elif fn.decorator_list:
        why = "decorated function (wrapper behaviour is not described)"
    elif isinstance(fn, ast.AsyncFunctionDef):
        why = "async function"
    elif any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(fn)):
        why = "generator"
    pos = a.posonlyargs + a.args
    defaults = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
    params = []
    for p, d in zip(pos, defaults):
        t = neutral_from_annotation(p.annotation)
        ok, dv = _literal(d) if d is not None else (False, None)
        params.append({"name": p.arg, "type": t, "annotated": p.annotation is not None, "has_default": d is not None, "default": dv if ok else None})
        if d is not None and not ok and not why:
            why = f"parameter {p.arg} has a non-literal default"
    call_sites = []
    for p2 in _scanned_sources(source_root):
        try:
            t2 = ast.parse(open(p2, encoding="utf-8").read())
        except (SyntaxError, UnicodeDecodeError):
            continue
        for n in ast.walk(t2):
            if isinstance(n, ast.Call) and not n.keywords and isinstance(n.func, (ast.Name, ast.Attribute)) \
                    and (n.func.id if isinstance(n.func, ast.Name) else n.func.attr) == short:
                got = [_literal(x) for x in n.args]
                if got and all(ok for ok, _ in got):
                    call_sites.append([v for _, v in got])
    imports = sorted({(n.names[0].name if isinstance(n, ast.Import) else (n.module or "")).split(".")[0]
                      for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))} - {"", "__future__", "typing"})
    st, per = classify_state(tree)
    mine = per.get(qualname, {"reads": [], "mutates": []})
    state = []
    for name in sorted(set(mine["reads"]) | set(mine["mutates"])):
        s = st[name]
        state.append({"name": name, "kind": s["kind"], "init": s["init"], "py_kind": s["py_kind"],
                      "neutral": neutral_from_value(s["init"]) if s["py_kind"] in ("list", "set", "frozenset", "scalar") else None,
                      "access": "mutate" if name in mine["mutates"] else "read", "line": s["line"]})
    raises = sorted({(n.exc.func.id if isinstance(n.exc, ast.Call) and isinstance(n.exc.func, ast.Name) else getattr(n.exc, "id", "?"))
                     for n in ast.walk(fn) if isinstance(n, ast.Raise) and n.exc is not None})
    return {"params": params, "returns": neutral_from_annotation(fn.returns), "returns_annotated": fn.returns is not None, "raises": raises,
            "doc_examples": _doc_example_args(ast.get_docstring(fn) or "", short), "call_sites": call_sites, "imports": imports,
            "state": state, "unsupported": why, "constructs": constructs(fn)}


OP_TERMS = {ast.FloorDiv: "integer division", ast.Mod: "modulo", ast.Pow: "pow", ast.LShift: "left shift", ast.RShift: "right shift",
            ast.Invert: "bitwise not", ast.Div: "float precision"}
BUILTIN_TERMS = {"round": "round", "divmod": "divmod", "pow": "pow", "sorted": "sorted", "int": "int", "float": "float", "abs": "abs",
                 "sum": "sum", "any": "any", "all": "all", "zip": "zip", "enumerate": "enumerate", "min": "max min", "max": "max min",
                 "chr": "chr", "hex": "hex", "bin": "bin", "repr": "repr", "bool": "bool", "len": "string length", "reversed": "reverse"}


def constructs(fn):
    """Search phrases for the language constructs a function uses (operators, builtin calls, method names, slicing), for the knowledge-table
    lookup. A term that matches nothing is simply ignored; a match only adds a hint to the card."""
    out = set()
    for n in ast.walk(fn):
        if isinstance(n, (ast.BinOp, ast.AugAssign)) and type(n.op) in OP_TERMS:
            out.add(OP_TERMS[type(n.op)])
        elif isinstance(n, ast.UnaryOp) and type(n.op) in OP_TERMS:
            out.add(OP_TERMS[type(n.op)])
        elif isinstance(n, ast.Call):
            if isinstance(n.func, ast.Attribute):
                out.add(n.func.attr)
            elif isinstance(n.func, ast.Name) and n.func.id in BUILTIN_TERMS:
                out.add(BUILTIN_TERMS[n.func.id])
        elif isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Slice):
            out.add("slice")
    return sorted(out)


_SCAN_CACHE = {}


def _scanned_sources(source_root):
    """All .py files under source_root except test files and virtualenv-like directories (tests are never read)."""
    if source_root in _SCAN_CACHE:
        return _SCAN_CACHE[source_root]
    out = []
    for dp, dn, fn in os.walk(source_root):
        dn[:] = [d for d in dn if d not in (".git", "venv", ".venv", "site-packages", "__pycache__", "target", "node_modules", "tests", "test", "docs",
                                            "build", "dist", "golden", "graph", "rust") and not d.startswith("_trash_")]
        for f in fn:
            if f.endswith(".py") and not re.match(r"(test_.*|.*_test|conftest)\.py$", f):
                out.append(os.path.join(dp, f))
    _SCAN_CACHE[source_root] = out
    return out
