"""Python shell of the hybrid build: runs UNCHANGED project code (tests, scripts, entry points) with chosen functions answered by the
native module. This file is copied next to the native module (stdlib only: it runs inside the project's own interpreter).

    python <dir>/portgauge_shim.py [--box] -m pytest <args>          run a module the way `python -m` would
    python <dir>/portgauge_shim.py [--box] script.py <args>

How it works: after a module named in manifest.json finishes importing, each converted function in it is replaced by a wrapper.
The wrapper binds the call to the original signature (defaults applied) and calls the native function only when every argument has exactly
the converted type (not a subclass, bool is not int, int fits 64 bits). Anything else, an arithmetic overflow, or a native panic goes to
the original Python function, and is counted (stats_<pid>.json) so a fallback is never silent. A function whose source no longer matches
the one that was converted (ast hash) is left alone and reported.

Switches: switch.json {"default": "native"|"python", "<key>": "native"|"python"}; env PG_HYBRID_OFF=1 = everything stays Python (control run).
Other env: PG_HYBRID_DIR (this directory, set by the runner), PG_ROOT (PortGauge location, only for --box).
"""
import ast
import atexit
import functools
import hashlib
import importlib
import importlib.abc
import importlib.util
import inspect
import json
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_I64 = 2 ** 63 - 1
STATS = {}
PROBLEMS = []


def fn_sha(source_text, qualname):
    """Hash of one function's syntax tree (comments and layout do not count). None when the function is not found."""
    tree = ast.parse(source_text)
    node = tree
    for part in qualname.split("."):
        for n in getattr(node, "body", []):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == part:
                node = n
                break
        else:
            return None
    # hash the TEXT of the definition (the same on every interpreter version; ast.dump is not). A comment edit counts as a change: conservative.
    lines = source_text.splitlines()[node.lineno - 1: node.end_lineno]
    text = "\n".join(x.rstrip() for x in lines)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _exact(value, want):
    """want: 'i64' | 'f64' | 'bool' | 'String' | 'Vec<..>'. True only for the exact Python type that converts without any change of meaning."""
    if want == "i64":
        return type(value) is int and -MAX_I64 - 1 <= value <= MAX_I64
    if want == "f64":
        return type(value) is float and value - value == 0.0       # finite only: NaN and infinity go to the source (JSON cannot carry them either)
    if want == "bool":
        return type(value) is bool
    if want == "String":
        return type(value) is str
    if want.startswith("Vec<") and want.endswith(">"):
        return type(value) is list and all(_exact(v, want[4:-1]) for v in value)
    return False


def _stat(key):
    return STATS.setdefault(key, {"native": 0, "python_by_switch": 0, "fallback_type": 0, "fallback_overflow": 0, "fallback_panic": 0})


def _spoil(v):
    if type(v) is bool:
        return not v
    if type(v) is int:
        return v + 1
    if type(v) is float:
        return v + 1.0
    if type(v) is str:
        return v + "~"
    if type(v) is list:
        return v[::-1] if len(v) > 1 and v != v[::-1] else v + [v[0]] if v else [0]
    return v


def make_wrapper(orig, native, item, enabled):
    sig = inspect.signature(orig)
    names = [p["name"] for p in item["params"]]
    wants = [p["type"] for p in item["params"]]
    key = item["key"]
    st = _stat(key)

    @functools.wraps(orig)
    def wrapper(*args, **kwargs):
        if not enabled():
            st["python_by_switch"] += 1
            return orig(*args, **kwargs)
        try:
            b = sig.bind(*args, **kwargs)
        except TypeError:
            return orig(*args, **kwargs)           # Python raises its own TypeError
        b.apply_defaults()
        vals = [b.arguments.get(n) for n in names]
        if len(b.arguments) != len(names) or any(n not in b.arguments for n in names) or not all(_exact(v, w) for v, w in zip(vals, wants)):
            st["fallback_type"] += 1
            return orig(*args, **kwargs)
        try:
            out = native(*vals)
        except (OverflowError, UnicodeError, TypeError):      # the value does not fit / cannot be converted: the source decides
            st["fallback_overflow"] += 1
            return orig(*args, **kwargs)
        except BaseException as e:                  # noqa: B902  a panic in native code arrives as PanicException (a BaseException)
            if type(e).__name__ == "PanicException":
                st["fallback_panic"] += 1
                return orig(*args, **kwargs)
            raise
        st["native"] += 1
        if os.environ.get("PG_HYBRID_PLANT") == key:      # negative control: a deliberately wrong answer; the original tests must notice
            out = _spoil(out)
        return out

    wrapper.__portgauge_native__ = key
    return wrapper


class _Loader(importlib.abc.Loader):
    def __init__(self, inner, patch):
        self.inner, self.patch = inner, patch

    def create_module(self, spec):
        return self.inner.create_module(spec) if hasattr(self.inner, "create_module") else None

    def exec_module(self, module):
        self.inner.exec_module(module)
        self.patch(module)


class _Finder(importlib.abc.MetaPathFinder):
    def __init__(self, by_module, patch):
        self.by_module, self.patch, self.busy = by_module, patch, set()

    def find_spec(self, name, path, target=None):
        if name not in self.by_module or name in self.busy:
            return None
        self.busy.add(name)
        try:
            spec = importlib.util.find_spec(name)
        finally:
            self.busy.discard(name)
        if spec is None or spec.loader is None:
            return None
        spec.loader = _Loader(spec.loader, self.patch)
        return spec


def install(directory=None):
    d = directory or os.environ.get("PG_HYBRID_DIR") or HERE
    with open(os.path.join(d, "manifest.json"), encoding="utf-8") as f:
        man = json.load(f)
    sw = {}
    sp = os.path.join(d, "switch.json")
    if os.path.isfile(sp):
        with open(sp, encoding="utf-8") as f:
            sw = json.load(f)
    off_all = os.environ.get("PG_HYBRID_OFF") == "1"
    if d not in sys.path:
        sys.path.insert(0, d)
    native_mod = importlib.import_module(man["native_module"])
    by_module = {}
    for it in man["items"]:
        by_module.setdefault(it["module"], []).append(it)

    def patch(module):
        for it in by_module.get(module.__name__, []):
            st = _stat(it["key"])
            try:
                orig = getattr(module, it["qualname"])
                native = getattr(native_mod, it["slug"])
                src = open(module.__file__, encoding="utf-8").read()
                if not inspect.isfunction(orig):
                    raise RuntimeError("not a plain function")
                if fn_sha(src, it["qualname"]) != it["ast_sha"]:
                    raise RuntimeError("source changed since conversion (ast hash differs)")
            except Exception as e:                  # noqa: BLE001  recorded, never silent
                PROBLEMS.append({"key": it["key"], "problem": f"{type(e).__name__}: {e}"})
                st["not_installed"] = 1
                continue
            on = lambda k=it["key"]: (not off_all) and sw.get(k, sw.get("default", "native")) == "native"   # noqa: E731
            setattr(module, it["qualname"], make_wrapper(orig, native, it, on))

    sys.meta_path.insert(0, _Finder(by_module, patch))
    for name in list(by_module):                    # modules imported before the hook was installed
        if name in sys.modules:
            patch(sys.modules[name])

    def dump():
        out = os.path.join(d, f"stats_{os.getpid()}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"stats": STATS, "problems": PROBLEMS, "off_all": off_all}, f)
    atexit.register(dump)


def main(argv):
    box = False
    if argv and argv[0] == "--box":
        box, argv = True, argv[1:]
    if not argv:
        print(__doc__)
        return 2
    if box:                                         # same interpreter-level block as the source adapter's runner; foreign tests get no network
        import asyncio, concurrent.futures, multiprocessing, logging.handlers, http.client  # noqa: E401,F401  subclass Popen/socket at import
        try:
            import _pytest.pytester, _pytest.legacypath  # noqa: F401,E401
        except ImportError:
            pass
        sys.path.insert(0, os.environ["PG_ROOT"])
        from portgauge.adapters.python_src import runner
        runner.block_network_and_processes()
    install()
    for extra in reversed([x for x in os.environ.get("PG_SYS_PATH", "").split(os.pathsep) if x]):
        sys.path.insert(0, extra)                   # where the project's own packages live (src layout etc.)
    cwd = os.getcwd()
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    if argv[0] == "-m":
        sys.argv = [argv[1]] + argv[2:]
        runpy.run_module(argv[1], run_name="__main__", alter_sys=True)
    else:
        sys.argv = argv
        runpy.run_path(argv[0], run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
