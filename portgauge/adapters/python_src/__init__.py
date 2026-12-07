"""Python source front-end: enumerates functions, environment/config reads and external-library calls with the stdlib AST."""
import ast
import os
import re
import sys
from ...core.db import PortGaugeError
from .analyze import classify_state, neutral_from_value as value_type   # noqa: F401  (value_type: neutral type name of a value)

NAME = "python"


def _iter_files(cfg):
    root = cfg["source_root"]
    skip = set(cfg["exclude_dirs"])
    for sd in cfg["scan_dirs"]:
        top = os.path.normpath(os.path.join(root, sd))
        for dp, dn, fn in os.walk(top):
            dn[:] = sorted(d for d in dn if d not in skip and not d.startswith("_trash_"))
            for f in sorted(fn):
                if f.endswith(".py"):
                    yield os.path.join(dp, f)


def _rel(root, p):
    return os.path.relpath(p, root).replace(os.sep, "/")


def _unparse(n):
    try:
        return ast.unparse(n)
    except Exception:
        return ""


CONFIG_WORDS = ("cfg", "conf", "setting", "param", "opt", "profile", "manifest", "meta")     # variable-name hints for config-key reads
CONFIG_LOADERS = {"json.load", "json.loads", "tomllib.load", "tomllib.loads", "tomli.load", "tomli.loads", "yaml.safe_load", "yaml.load",
                  "configparser.ConfigParser.read"}


def _label(n):
    """Dotted text of a Name / attribute chain (`x`, `self._tabs`), else None."""
    parts = []
    while isinstance(n, ast.Attribute):
        parts.append(n.attr)
        n = n.value
    if isinstance(n, ast.Name):
        parts.append(n.id)
        return ".".join(reversed(parts))
    return None


class _Walker(ast.NodeVisitor):
    """Besides plain calls it follows OBJECTS that come from an external call: `m = Lib.Model(); m.run()` is recorded as
    `Lib.Model(instance).run` (a `self.x` target keeps its text: `Lib.Model(self.x).run`). Objects returned by a local helper
    count too (`m = load()` where `load` returns an external object), and so does a call on the result of an external call."""

    def __init__(self, rel, local_tops):
        self.rel, self.stack, self.kinds, self.local_tops = rel, [], [], local_tops
        self.funcs, self.calls, self.env, self.ext = [], [], [], []
        self.alias = {}
        self.vars = {}        # (scope, label) -> external base symbol; scope "" = file-wide (self.* attributes)
        self.alts = {}        # external base symbol -> every base bound to the same variable name (reassigned from different calls)
        self.ret = {}         # local function short name -> external base symbol it returns

    # ---- pre-pass: aliases, then tracked variables and helper returns (two rounds so helpers and chains resolve)
    def prepare(self, tree):
        fallback = set()                      # imports inside `except` handlers: only a fallback for a name the normal path already binds
        for h in ast.walk(tree):
            if isinstance(h, ast.ExceptHandler):
                fallback.update(id(x) for b in h.body for x in ast.walk(b))
        late = []
        for n in ast.walk(tree):
            if isinstance(n, (ast.Import, ast.ImportFrom)) and id(n) in fallback:
                late.append(n)
                continue
            self._bind_import(n)
        for n in late:
            self._bind_import(n, only_new=True)
        for _ in range(2):
            self._collect(tree, [])

    def _bind_import(self, n, only_new=False):
        pairs = []
        if isinstance(n, ast.Import):
            pairs = [(a.asname or a.name.split(".")[0], a.name if a.asname else a.name.split(".")[0]) for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
            pairs = [(a.asname or a.name, f"{n.module}.{a.name}") for a in n.names]
        for k, v in pairs:
            if not (only_new and k in self.alias):
                self.alias[k] = v

    def _bind_var(self, key, base):
        old = self.vars.get(key)
        if old and old != base:               # same name assigned from different external calls: remember every base
            self.alts.setdefault(old, {old}).add(base)
            self.alts.setdefault(base, {base}).update(self.alts[old])
            for b in self.alts[old]:
                self.alts[b] = self.alts[old]
        self.vars[key] = base

    def _is_ext(self, full):
        return bool(full) and full.split(".")[0] not in sys.stdlib_module_names and full.split(".")[0] not in self.local_tops

    def base_of(self, expr, scope):
        """External base symbol an expression evaluates to an object of, or None."""
        if not isinstance(expr, ast.Call):
            return None
        f = expr.func
        full = self._resolve(f)
        if self._is_ext(full):
            return full
        lab = _label(f)
        if lab:
            b = self.vars.get((scope, lab)) or self.vars.get(("", lab))
            if b:
                return b                       # calling a tracked object (`pipe(...)`) gives the same kind of object
            short = lab.split(".")[-1]
            if short in self.ret and ("." not in lab or lab.startswith("self.")):
                return self.ret[short]
        return None

    def _collect(self, node, stack):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self._collect(ch, stack + [ch.name])
                if not isinstance(ch, ast.ClassDef):
                    for r in ast.walk(ch):
                        if isinstance(r, ast.Return) and r.value is not None:
                            b = self.base_of(r.value, ".".join(stack + [ch.name]))
                            if b:
                                self.ret[ch.name] = b
                continue
            scope = ".".join(stack) if stack else "<module>"
            targets, value = [], None
            if isinstance(ch, ast.Assign):
                targets, value = ch.targets, ch.value
            elif isinstance(ch, ast.AnnAssign) and ch.value is not None:
                targets, value = [ch.target], ch.value
            elif isinstance(ch, ast.NamedExpr):
                targets, value = [ch.target], ch.value
            b = self.base_of(value, scope) if value is not None else None
            if b:
                flat = []
                for t in targets:
                    flat += [] if isinstance(t, (ast.Tuple, ast.List)) else [t]   # unpacking: which element is which object is unknown
                for t in flat:
                    lab = _label(t)
                    if lab:
                        self._bind_var(("" if lab.startswith("self.") else scope, lab), b)
            if isinstance(ch, (ast.With, ast.AsyncWith)):
                for it in ch.items:
                    bb = self.base_of(it.context_expr, scope)
                    lab = _label(it.optional_vars) if it.optional_vars is not None else None
                    if bb and lab:
                        self._bind_var((scope, lab), bb)
            self._collect(ch, stack)

    def _scope(self):
        return ".".join(self.stack) if self.stack else "<module>"

    def _in_function(self):
        return ".".join(self.stack) if self.stack else "<module>"

    def _def(self, node, kind):
        q = ".".join(self.stack + [node.name])
        args = ""
        if hasattr(node, "args"):
            args = _unparse(node.args)
        self.funcs.append({"file": self.rel, "line": node.lineno, "end_line": getattr(node, "end_lineno", node.lineno),
                           "kind": kind, "qualname": q, "args": args,
                           "decorators": "; ".join(_unparse(d) for d in node.decorator_list)})
        self.stack.append(node.name)
        self.kinds.append(kind)
        self.generic_visit(node)
        self.kinds.pop()
        self.stack.pop()

    def visit_FunctionDef(self, n):
        self._def(n, "method" if self.kinds and self.kinds[-1] == "class" else "function")

    def visit_AsyncFunctionDef(self, n):
        self._def(n, "async_function")

    def visit_ClassDef(self, n):
        self._def(n, "class")

    def visit_Import(self, n):
        for a in n.names:
            top = a.name.split(".")[0]
            self._import(n, a.name)           # aliases were bound by prepare() (a fallback import never overrides the normal one)

    def visit_ImportFrom(self, n):
        if n.level or not n.module:
            return
        for a in n.names:
            full = f"{n.module}.{a.name}"
            self._import(n, full)

    def _import(self, n, dotted):
        top = dotted.split(".")[0]
        if top in sys.stdlib_module_names or top in self.local_tops:
            return
        self.ext.append({"file": self.rel, "line": n.lineno, "in_function": self._in_function(), "kind": "import",
                         "symbol": dotted, "positional_args": "", "keyword_args": "", "note": ""})

    def _resolve(self, f):
        parts = []
        while isinstance(f, ast.Attribute):
            parts.append(f.attr)
            f = f.value
        if isinstance(f, ast.Name):
            parts.append(f.id)
            parts.reverse()
            base = self.alias.get(parts[0])
            if base:
                return ".".join([base] + parts[1:])
        return None

    def visit_Call(self, n):
        f = n.func
        name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
        if name:
            self.calls.append((name, f"{self.rel}:{n.lineno}({self._in_function()})"))
        full = self._resolve(f)
        txt = _unparse(f)
        if txt in ("os.getenv", "os.environ.get") and n.args:
            self.env.append({"file": self.rel, "line": n.lineno, "in_function": self._in_function(), "kind": "env-read",
                             "key": _unparse(n.args[0]), "default_val": _unparse(n.args[1]) if len(n.args) > 1 else "",
                             "expr": _unparse(n)})
        if full in CONFIG_LOADERS:
            self.env.append({"file": self.rel, "line": n.lineno, "in_function": self._in_function(), "kind": "config-file-load",
                             "key": full, "default_val": "", "expr": _unparse(n)})
        elif txt in ("os.putenv", "os.environ.setdefault", "os.environ.update"):
            self.env.append({"file": self.rel, "line": n.lineno, "in_function": self._in_function(), "kind": "env-write",
                             "key": _unparse(n.args[0]) if n.args else "", "default_val": "", "expr": _unparse(n)})
        elif isinstance(f, ast.Attribute) and f.attr == "get" and n.args and isinstance(n.args[0], ast.Constant) \
                and isinstance(n.args[0].value, str) and self._config_name(f.value):
            self.env.append({"file": self.rel, "line": n.lineno, "in_function": self._in_function(), "kind": "config-key(heuristic)",
                             "key": _unparse(n.args[0]), "default_val": _unparse(n.args[1]) if len(n.args) > 1 else "", "expr": _unparse(n)})
        sym, kind_note = None, ""
        if self._is_ext(full):
            sym = full
        else:
            scope = self._scope()
            if isinstance(f, ast.Attribute):
                obj = self._obj(f.value, scope)
                if obj:
                    sym = f"{obj}.{f.attr}"
            else:
                lab = _label(f)
                base = (self.vars.get((scope, lab)) or self.vars.get(("", lab))) if lab else None
                if base:
                    sym = f"{base}(instance)"
        if sym:
            syms = [sym]
            if sym != full:                   # a name bound to more than one external object: one row per possible object
                for b, group in self.alts.items():
                    if sym.startswith(b + "(") and len(group) > 1:
                        syms = [x + sym[len(b):] for x in sorted(group)]
                        break
            for sy in syms:
                self.ext.append({"file": self.rel, "line": n.lineno, "in_function": self._in_function(), "kind": "call",
                                 "symbol": sy, "positional_args": "; ".join(_unparse(a) for a in n.args),
                                 "keyword_args": "; ".join(f"{k.arg}={_unparse(k.value)}" for k in n.keywords),
                                 "note": "object returned by an external call" if sy != full else ""})
        self.generic_visit(n)

    def _obj(self, v, scope):
        """Text for an expression that is an object coming from an external call, or None.
        `m` (tracked)            -> Base(instance)        `self.x` (tracked)   -> Base(self.x)
        `self.btn.clicked`       -> Base(self.btn).clicked (attributes of a tracked object)
        `ext.f(a).g(b)` receiver -> ext.f(instance).g(instance)"""
        lab = _label(v)
        if lab:
            parts = lab.split(".")
            for i in range(len(parts), 0, -1):
                pre = ".".join(parts[:i])
                b = self.vars.get((scope, pre)) or self.vars.get(("", pre))
                if b:
                    return f"{b}({'instance' if '.' not in pre else pre})" + "".join("." + p for p in parts[i:])
            return None
        if isinstance(v, ast.Call):
            b = self.base_of(v, scope)
            if b:
                return f"{b}(instance)"
            if isinstance(v.func, ast.Attribute):
                inner = self._obj(v.func.value, scope)
                if inner:
                    return f"{inner}.{v.func.attr}(instance)"
        return None

    @staticmethod
    def _config_name(node):
        if isinstance(node, ast.Call):                 # `config.load().get("k")`: judge by the called name
            lab = (_label(node.func) or "").lower()
            return bool(lab) and any(w in lab for w in CONFIG_WORDS)
        lab = (_label(node) or "").lower()
        return bool(lab) and any(w in lab.split(".")[-1] for w in CONFIG_WORDS)

    def visit_Subscript(self, n):
        if _unparse(n.value) == "os.environ":
            self.env.append({"file": self.rel, "line": n.lineno, "in_function": self._in_function(),
                             "kind": "env-write" if isinstance(n.ctx, ast.Store) else "env-read",
                             "key": _unparse(n.slice), "default_val": "", "expr": _unparse(n)})
        elif self._config_name(n.value) and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str):
            self.env.append({"file": self.rel, "line": n.lineno, "in_function": self._in_function(), "kind": "config-key(heuristic)",
                             "key": _unparse(n.slice), "default_val": "", "expr": _unparse(n)})
        self.generic_visit(n)


def lib_defaults(package, function, file=None):
    """Parameter defaults of `function` (Class.method or func) from the installed package source. The package is located
    on sys.path without importing it. Returns [(name, default_text)] for every parameter that has a default."""
    import importlib.util
    spec = importlib.util.find_spec(package.split(".")[0])
    if not spec or not spec.submodule_search_locations:
        raise ValueError(f"package {package!r} not found (is it installed in this interpreter?)")
    base = list(spec.submodule_search_locations)[0]
    if file is None:
        sub = package.split(".")[1:]
        file = os.path.join(*sub, "__init__.py") if sub else "__init__.py"
    path = os.path.join(base, file)
    tree = ast.parse(open(path, encoding="utf-8").read())
    want = function.split(".")
    scope, found = tree.body, None
    for i, nm in enumerate(want):
        found = next((n for n in scope if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == nm), None)
        if found is None:
            raise ValueError(f"{function!r} not found in {path}")
        scope = found.body
    if isinstance(found, ast.ClassDef):
        init = next((n for n in found.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None)
        if init is None:   # dataclass-style: annotated class attributes that carry a default value
            fields = [(n.target.id, _unparse(n.value)) for n in found.body
                      if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None]
            if not fields:
                raise ValueError(f"{function!r} is a class with neither __init__ nor defaulted fields in {path}")
            return fields, path
        found = init
    a = found.args
    pos = a.posonlyargs + a.args
    out = [(x.arg, _unparse(d)) for x, d in zip(pos[len(pos) - len(a.defaults):], a.defaults)]
    out += [(x.arg, _unparse(d)) for x, d in zip(a.kwonlyargs, a.kw_defaults) if d is not None]
    return out, path


def enumerate_source(cfg):
    """Return (rows_by_table, report). A file that fails to parse is reported, never skipped silently."""
    root = cfg["source_root"]
    files = list(_iter_files(cfg))
    local_tops = set()
    for sd in cfg["scan_dirs"]:
        top = os.path.normpath(os.path.join(root, sd))
        if os.path.isdir(top):
            for e in os.listdir(top):
                local_tops.add(e[:-3] if e.endswith(".py") else e)
    local_tops |= {os.path.basename(root)} | {os.path.basename(os.path.normpath(sd)) for sd in cfg["scan_dirs"] if sd not in (".", "")}
    funcs, env, ext, calls, failed = [], [], [], [], []
    for p in files:
        rel = _rel(root, p)
        try:
            tree = ast.parse(open(p, encoding="utf-8").read(), filename=rel)
        except (SyntaxError, UnicodeDecodeError, ValueError) as e:
            failed.append({"file": rel, "error": repr(e)[:120]})
            continue
        w = _Walker(rel, local_tops)
        w.prepare(tree)
        w.visit(tree)
        st, st_per = classify_state(tree)
        for f in w.funcs:
            if f["qualname"] in st_per:
                f["state_note"] = _state_note(st, f["qualname"], st_per)
        funcs += w.funcs
        env += w.env
        ext += w.ext
        calls += w.calls
    by_name = {}
    for name, where in calls:
        by_name.setdefault(name, []).append(where)
    defs = {}
    for fn in funcs:
        defs[fn["qualname"].split(".")[-1]] = defs.get(fn["qualname"].split(".")[-1], 0) + 1
    for fn in funcs:
        short = fn["qualname"].split(".")[-1]
        cs = by_name.get(short, [])
        fn["n_callers"] = len(cs)
        fn["callers"] = "; ".join(cs[:20])
        fn["note"] = "; ".join(x for x in (f"{defs[short]} same-name definitions" if defs[short] > 1 else "", fn.get("state_note", "")) if x)
    report = {"files_scanned": len(files), "files_failed": failed}
    return {"functions": funcs, "env_config": env, "extlib_calls": ext}, report


def analyze(source_root, file, qualname):
    """Describe one function for `prepare` (types, examples, call-site literals, module state); see analyze.py."""
    from .analyze import analyze as _a
    return _a(source_root, file, qualname)


def _state_note(st, qualname, per):
    d = per[qualname]
    parts = [f"{n}({'mutates' if n in d['mutates'] else 'reads'} {st[n]['kind']} {st[n]['py_kind']})" for n in sorted(set(d["reads"]) | set(d["mutates"]))]
    return "module state: " + ", ".join(parts) if parts else ""


KEEP_ENV = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
            "PG_ALLOW_NET")   # Windows needs the system variables to start Python and load DLLs; nothing else (no keys, tokens, proxies, user profile) is passed on


def sandbox_env():
    """Environment for running someone else's code: everything cleared except what the interpreter needs (no keys, no tokens, no proxies)."""
    env = {k: v for k, v in os.environ.items() if k.upper() in KEEP_ENV}
    env["PYTHONUTF8"] = "1"            # the child reads and prints UTF-8 whatever the console code page is
    return env


def call_function(source_root, file, qualname, inputs, fresh=False, python=None, limit_s=None, limit_mb=None):
    """Call file::qualname on each positional-argument list in `inputs`; return [{'ok':..,'value'|'error':..}, ...].
    fresh=True re-imports the module for every input (module-level state starts from its initial value each time);
    fresh=False runs all inputs in one process, in order (state carries over from case to case).
    python: the project's own interpreter (its virtual environment); default is the interpreter running portgauge. The working directory is
    always the project's source root. Neither is a security boundary: see runner.py for what the isolation does and does not do."""
    import json
    import sys
    import tempfile
    from ... import limits as _lim
    from ...limits import run_limited
    limit_s, limit_mb = limit_s or _lim.DEFAULT_TIMEOUT_S, limit_mb or _lim.DEFAULT_MEM_MB
    runner = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runner.py")

    def once(chunk, timeout_s):
        with tempfile.TemporaryDirectory() as td:
            ip = os.path.join(td, "inputs.json")
            with open(ip, "w", encoding="utf-8") as f:
                json.dump(chunk, f)
            return run_limited([python or sys.executable, "-I", runner, source_root, file, qualname, ip] + (["fresh"] if fresh else []),
                               cwd=source_root, env=sandbox_env(), timeout_s=timeout_s, mem_mb=limit_mb)
    p = once(inputs, limit_s)
    if p.status != "ok":
        # a limit was hit and we do not know by which input: run them one at a time, each with its own limits; the ones that hit a limit are
        # recorded as "resource limit exceeded, not compared" (neither a pass nor a fail) and the others keep their results
        out = []
        for one in inputs:
            q = once([one], min(limit_s, 30))
            if q.status != "ok":
                out.append({"ok": False, "limit": q.status, "error": q.reason(min(limit_s, 30), limit_mb) + " (input not compared)"})
                continue
            try:
                out.append(json.loads(q.stdout)["results"][0])
            except (TypeError, ValueError, KeyError, IndexError):
                raise PortGaugeError(f"source function {qualname} gave no readable result on a single input (exit {q.returncode})", 1)
        return out
    if p.returncode != 0:
        raise PortGaugeError(f"source function {qualname} could not be loaded/called (exit {p.returncode}): "
                             + (((p.stderr or p.stdout or "").strip().splitlines()) or ["no output"])[-1], 1)
    try:
        results = json.loads(p.stdout)["results"]
    except (TypeError, ValueError, KeyError) as e:
        raise PortGaugeError(f"source function {qualname} gave no readable result ({type(e).__name__}); its output may not be text", 1)
    for i, r in enumerate(results):            # the source failed to allocate under our limit: that is the limit, not an exception of the source
        if not r.get("ok") and r.get("exc") == "MemoryError":
            results[i] = {"ok": False, "limit": "memory", "error": f"resource limit exceeded: memory reached {limit_mb} MB (input not compared)"}
    return results


def canonical_body(source_text):
    """Name-independent form of one function: parameters renamed P0.., docstring dropped, statements re-printed by ast.unparse.
    Returns {"params": [names], "body": text} or None when the text does not parse (never guessed)."""
    import textwrap
    try:
        tree = ast.parse(textwrap.dedent(source_text))
    except SyntaxError:
        return None
    fn = next((n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
    if fn is None:
        return None
    names = [a.arg for a in fn.args.posonlyargs + fn.args.args]
    if fn.args.vararg or fn.args.kwarg or fn.args.kwonlyargs or fn.args.defaults:
        return None
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    ren = {n: f"P{i}" for i, n in enumerate(names)}

    class R(ast.NodeTransformer):
        def visit_Name(self, node):
            return ast.copy_location(ast.Name(id=ren.get(node.id, node.id), ctx=node.ctx), node)
    mod = ast.Module(body=[R().visit(s) for s in body], type_ignores=[])
    return {"params": names, "body": ast.unparse(ast.fix_missing_locations(mod))}


def ops_template(py_op, rust_op, canon_body, nparams):
    """Step 4: the `ops` row is one concrete example `f(<literals>) -> <rust expression>`. When the canonical body is `return f(P0, ..)` with the
    same callee and arity, and every literal of the example appears (as a whole token) in the target expression, the literals become the
    parameters. Returns the target-language body with {P0}.. placeholders, or None when the row does not describe this call."""
    if " or " in py_op or " or " in rust_op:
        return None                               # several alternatives in one cell: no safe choice
    try:
        ex = ast.parse(py_op.strip(), mode="eval").body
        body = ast.parse(canon_body).body
    except SyntaxError:
        return None
    if len(body) != 1 or not isinstance(body[0], ast.Return) or not isinstance(body[0].value, ast.Call) or not isinstance(ex, ast.Call):
        return None
    call = body[0].value
    if ast.dump(ex.func) != ast.dump(call.func) or call.keywords or ex.keywords or len(ex.args) != len(call.args) or len(call.args) != nparams:
        return None
    if not all(isinstance(a, ast.Name) and re.fullmatch(r"P\d+", a.id) for a in call.args) or len({a.id for a in call.args}) != len(call.args):
        return None
    if not all(isinstance(a, (ast.Constant, ast.List, ast.Tuple, ast.UnaryOp)) for a in ex.args):
        return None
    out, pos = "", 0
    for i, a in enumerate(ex.args):
        lit = ast.get_source_segment(py_op.strip(), a)
        m = re.compile(r"(?<![\w.])" + re.escape(lit) + r"(?![\w])").search(rust_op, pos)
        if not lit or not m:
            return None
        out += rust_op[pos:m.start()].replace("{", "{{").replace("}", "}}") + "{" + call.args[i].id + "}"
        pos = m.end()
    return (out + rust_op[pos:].replace("{", "{{").replace("}", "}}")).strip()


def versions():
    """Interpreter version for the run report."""
    import sys
    return {"python": sys.version.split()[0]}


# ---- hybrid build: shell, hashes, running the original tests --------------------------------------------------------------------

def shim_file():
    """The stdlib-only shell that is copied next to the native module (see shim.py)."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "shim.py")


def module_info(source_root, file):
    """(dotted module name, directory that must be on sys.path) for a source file."""
    from .runner import package_module
    path = os.path.join(source_root, file.replace("/", os.sep))
    name, d = package_module(path)
    if name:
        return name, d
    return os.path.splitext(os.path.basename(path))[0], os.path.dirname(path)


def function_hash(source_root, file, qualname):
    from .shim import fn_sha
    with open(os.path.join(source_root, file.replace("/", os.sep)), encoding="utf-8") as f:
        return fn_sha(f.read(), qualname)


def run_tests(interpreter, test_args, cwd, pkgdir, extra_paths, junit, off, plant=None, timeout_s=900, runner_module="pytest", mem_mb=4096):
    """Run the project's ORIGINAL tests (`python shim.py --box -m pytest ...`) with the native module on (off=False) or every function
    left to the source (off=True, the control). Network and process spawning are blocked; the environment is cleared. Returns
    {rc, seconds, junit, stats, problems, tail}."""
    import glob
    import json
    import subprocess
    import time
    for f in glob.glob(os.path.join(pkgdir, "stats_*.json")):
        os.remove(f)
    if os.path.isfile(junit):
        os.remove(junit)
    env = sandbox_env()
    env.update({"PG_HYBRID_DIR": pkgdir, "PG_SYS_PATH": os.pathsep.join(extra_paths), "PG_ROOT": os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
                "PYTHONDONTWRITEBYTECODE": "1"})
    if off:
        env["PG_HYBRID_OFF"] = "1"
    if plant:
        env["PG_HYBRID_PLANT"] = plant
    cmd = [interpreter, os.path.join(pkgdir, "portgauge_shim.py"), "--box", "-m", runner_module, "-q", "-p", "no:cacheprovider", f"--junitxml={junit}"] + list(test_args)
    t0 = time.time()
    from ...limits import run_limited
    p = run_limited(cmd, cwd=cwd, env=env, timeout_s=timeout_s, mem_mb=mem_mb)
    rc, tail = p.returncode, (p.stdout + p.stderr).strip().splitlines()[-6:]
    if p.status != "ok":
        rc, tail = 124, [p.reason(timeout_s, mem_mb)]
    secs = time.time() - t0
    stats, problems = {}, []
    for f in glob.glob(os.path.join(pkgdir, "stats_*.json")):
        d = json.load(open(f, encoding="utf-8"))
        problems += d["problems"]
        for k, v in d["stats"].items():
            tot = stats.setdefault(k, {})
            for kk, vv in v.items():
                tot[kk] = tot.get(kk, 0) + vv
    return {"rc": rc, "seconds": round(secs, 2), "junit": junit if os.path.isfile(junit) else None, "stats": stats, "problems": problems, "tail": tail}


def run_probe(interpreter, cwd, pkgdir, extra_paths, base, timeout_s=600, plant=None, mem_mb=4096):
    """Boundary probe (probe.py) inside the project's interpreter through the shim: original vs swapped function on boundary inputs.
    base: {key: [args]} starting arguments. Returns {key: {probed, differences, ...}}; a probe that leaves no result is an error."""
    import json
    import subprocess
    probe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe.py")
    bp, out = os.path.join(pkgdir, "probe_base.json"), os.path.join(pkgdir, "probe_out.json")
    with open(bp, "w", encoding="utf-8") as f:
        json.dump(base, f)
    if os.path.isfile(out):
        os.remove(out)
    env = sandbox_env()
    env.update({"PG_HYBRID_DIR": pkgdir, "PG_SYS_PATH": os.pathsep.join(extra_paths), "PYTHONDONTWRITEBYTECODE": "1", "PG_PROBE_BASE": bp, "PG_PROBE_OUT": out,
                "PG_ROOT": os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))})
    if plant:
        env["PG_HYBRID_PLANT"] = plant
    from ...limits import run_limited
    p = run_limited([interpreter, os.path.join(pkgdir, "portgauge_shim.py"), "--box", probe], cwd=cwd, env=env, timeout_s=timeout_s, mem_mb=mem_mb)
    if p.status != "ok":
        raise PortGaugeError("boundary probe: " + p.reason(timeout_s, mem_mb), 1)
    if not os.path.isfile(out):
        raise PortGaugeError("boundary probe left no result: " + ((p.stdout + p.stderr).strip().splitlines() or ["no output"])[-1][:200], 1)
    with open(out, encoding="utf-8") as f:
        return json.load(f)


def read_test_results(junit):
    """junit xml -> {test id: passed|failed|error|skipped}. A missing or unreadable file is an error, not an empty result."""
    import xml.etree.ElementTree as ET
    if not junit or not os.path.isfile(junit):
        raise PortGaugeError("test run produced no result file: " + str(junit), 1)
    out = {}
    for tc in ET.parse(junit).getroot().iter("testcase"):
        tid = (tc.get("classname") or "") + "::" + (tc.get("name") or "")
        n = 1
        while tid in out:
            n += 1
            tid = f"{(tc.get('classname') or '')}::{tc.get('name') or ''}#{n}"
        kids = {c.tag for c in tc}
        out[tid] = "error" if "error" in kids else "failed" if "failure" in kids else "skipped" if "skipped" in kids else "passed"
    return out
