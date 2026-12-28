"""Records calls at a unit's boundary while the ORIGINAL tests run, and replays them as comparison questions.

Runs inside the project's own interpreter, standard library only. Used by launch.py (modes `record` and `replay`).

Unit kinds: a class (calls on instances created through the class itself, exact type only; class-level calls such as classmethods) or a function.
Each call becomes one operation: kind, name, pickled arguments, outcome (result or exception, arguments afterwards, object state afterwards).
Only outermost calls are recorded (a method called by another method of the unit is skipped). Operations are grouped per test (an *episode*) and replayed
on a fresh object table; instances are referred to by number (pickle persistent ids), so an argument that is another instance of the unit works.
Not comparable, and counted instead of hidden: arguments that cannot be pickled, calls on an instance not created inside the same test, call caps.
Boundary variants are added from the recorded calls: each simple argument replaced by values from a fixed table for its type."""
import hashlib
import io
import json
import pickle
import re
import threading
import time
import base64

CAP_OPS_PER_TEST = 300
CAP_TOTAL_OPS = 60000
CAP_BLOB = 20000
VARIANT_PER_KEY = 3
BOUNDARY = {int: [0, -1, 1, 2 ** 31, 2 ** 63 - 1, 2 ** 63, -2 ** 63, 10 ** 25],
            float: [0.0, -0.0, 1e308, float("inf"), float("nan")],
            str: ["", "a", "\x00", "é", "日本", "a" * 300, " ", "\n"],
            bytes: [b"", b"\xff"], list: [[]], tuple: [()], dict: [{}]}
KEEP_DUNDER = ("__init__", "__getitem__", "__setitem__", "__delitem__", "__contains__", "__len__", "__iter__", "__eq__", "__ne__", "__lt__", "__le__",
               "__gt__", "__ge__", "__str__", "__repr__", "__bool__", "__reversed__", "__class_getitem__")
_ADDR = re.compile(r" at 0x[0-9a-fA-F]+")


def cut(text, n):
    """The first n characters; when there are more, also the length and a hash of all of it, so that a difference further on is still a difference."""
    return text if len(text) <= n else f"{text[:n]}...[{len(text)} {hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()[:16]}]"


def show(v, ids=None, cls=None):
    if cls is not None and type(v) is cls and ids is not None and id(v) in ids:
        return f"inst#{ids[id(v)]}"
    try:
        return type(v).__name__ + ":" + cut(_ADDR.sub(" at 0x?", repr(v)), 200)
    except Exception as e:      # noqa: BLE001
        return type(v).__name__ + ":repr-raises " + type(e).__name__


def snap(obj, ids, cls):
    """Observable state only: repr plus the public non-callable attributes (properties included). Private fields are an implementation detail and differ in a native class."""
    out = [show(obj, None, None)]
    for n in sorted(x for x in dir(type(obj)) if not x.startswith("_")):
        try:
            v = getattr(obj, n)
        except Exception as e:      # noqa: BLE001
            out.append((n, "raises " + type(e).__name__))
            continue
        if callable(v):
            continue
        out.append((n, show(v, ids, cls)))
    return out


class _P(pickle.Pickler):
    def __init__(self, f, ids, cls):
        super().__init__(f, protocol=4)
        self._ids, self._cls = ids, cls

    def persistent_id(self, o):
        if self._cls is not None and type(o) is self._cls and id(o) in self._ids:
            return ("i", self._ids[id(o)])
        return None


class _U(pickle.Unpickler):
    def __init__(self, f, table):
        super().__init__(f)
        self._t = table

    def persistent_load(self, pid):
        if pid[0] == "i" and pid[1] in self._t:
            return self._t[pid[1]]
        raise KeyError("missing instance " + str(pid[1]))


def dumps(obj, ids, cls):
    b = io.BytesIO()
    _P(b, ids, cls).dump(obj)
    data = b.getvalue()
    if len(data) > CAP_BLOB:
        raise ValueError("argument blob too large")
    return base64.b64encode(data).decode("ascii")


def loads(s, table):
    return _U(io.BytesIO(base64.b64decode(s)), table).load()


def members(cls):
    """(name, attr, defining class): every method-like member along the MRO (up to, not including, object)."""
    seen = set()
    for dc in cls.__mro__:
        if dc is object:
            continue
        for name, attr in list(dc.__dict__.items()):
            if name in seen or (name.startswith("__") and name not in KEEP_DUNDER):
                continue
            seen.add(name)
            yield name, attr, dc


class Recorder:
    def __init__(self):
        self.cls = None
        self.ids, self.keep = {}, []
        self.episodes, self.cur = {}, None
        self.depth = threading.local()
        self.skipped = {}
        self.total_ops = 0
        self.stats = {}       # name -> [calls, seconds]

    def _skip(self, why):
        self.skipped[why] = self.skipped.get(why, 0) + 1

    def begin(self, nodeid):
        self.cur = nodeid
        self.ids, self.keep = {}, []
        self.episodes.setdefault(nodeid, [])

    def register(self, obj):
        if id(obj) not in self.ids:
            self.keep.append(obj)
            self.ids[id(obj)] = len(self.ids) + 1
        return self.ids[id(obj)]

    def run(self, kind, name, call, args, kwargs, obj=None):
        """Runs `call()`; records it when it is an outermost call inside a test."""
        d = getattr(self.depth, "n", 0)
        if d > 0 or self.cur is None:
            return call()
        ops = self.episodes[self.cur]
        record = len(ops) < CAP_OPS_PER_TEST and self.total_ops < CAP_TOTAL_OPS
        if not record:
            self._skip("cap")
        known = obj is not None and id(obj) in self.ids
        if kind in ("call", "set") and not known:
            record = False
            self._skip("instance not created in this test")
        blob = None
        if record:
            try:
                blob = dumps([list(args), dict(kwargs)], self.ids, self.cls)
            except Exception:      # noqa: BLE001
                record = False
                self._skip("arguments not picklable")
        self.depth.n = d + 1
        t0 = time.perf_counter()
        exc, res = None, None
        try:
            res = call()
        except BaseException as e:      # noqa: BLE001
            exc = e
        finally:
            dt = time.perf_counter() - t0
            self.depth.n = d
        st = self.stats.setdefault(name, [0, 0.0])
        st[0] += 1
        st[1] += dt
        if record:
            op = {"k": kind, "n": name, "a": blob, "o": self.ids.get(id(obj)) if obj is not None else None}
            if kind == "init" and exc is None:
                op["o"] = self.register(obj)
            if exc is None and self.cls is not None and type(res) is self.cls:
                op["oid"] = self.register(res)
            self.depth.n = d + 1      # building the outcome calls repr() and friends on the unit: those must not be recorded
            try:
                op["out"] = self._outcome(res, exc, args, kwargs, obj, kind)
            finally:
                self.depth.n = d
            ops.append(op)
            self.total_ops += 1
        if exc is not None:
            raise exc
        return res

    def _outcome(self, res, exc, args, kwargs, obj, kind):
        return outcome(res, exc, args, kwargs, obj, kind, self.ids, self.cls)


def outcome(res, exc, args, kwargs, obj, kind, ids, cls):
    r = ("raises " + type(exc).__name__ + ": " + cut(str(exc), 150)) if exc is not None else show(res, ids, cls)
    after = [show(a, ids, cls) for a in args] + [k + "=" + show(v, ids, cls) for k, v in sorted(kwargs.items())]
    state = snap(obj, ids, cls) if obj is not None and kind in ("call", "set", "init") else None
    return [r, after, state]


def instrument(rec, cls):
    rec.cls = cls
    for name, attr, dc in list(members(cls)):
        kind = type(attr).__name__
        if kind == "function":
            def mk(a=attr, n=name):
                def w(self, *args, **kw):
                    if type(self) is not cls:
                        return a(self, *args, **kw)
                    return rec.run("init" if n == "__init__" else "call", n, lambda: a(self, *args, **kw), args, kw, self)
                w.__name__, w.__doc__ = getattr(a, "__name__", n), getattr(a, "__doc__", None)
                return w
            setattr(cls, name, mk())
        elif kind in ("classmethod", "staticmethod"):
            f = attr.__func__
            if kind == "classmethod":
                def mkc(f=f, n=name):
                    def w(c, *args, **kw):
                        if c is not cls:
                            return f(c, *args, **kw)
                        return rec.run("scall", n, lambda: f(c, *args, **kw), args, kw)
                    return w
                setattr(cls, name, classmethod(mkc()))
            else:
                def mks(f=f, n=name):
                    def w(*args, **kw):
                        return rec.run("scall", n, lambda: f(*args, **kw), args, kw)
                    return w
                setattr(cls, name, staticmethod(mks()))
        elif kind == "property":
            def mkp(p=attr, n=name):
                g = (lambda self: rec.run("call", n, lambda: p.fget(self), (), {}, self) if type(self) is cls else p.fget(self)) if p.fget else None
                s = (lambda self, v: rec.run("set", n, lambda: p.fset(self, v), (v,), {}, self) if type(self) is cls else p.fset(self, v)) if p.fset else None
                return property(g, s, p.fdel, p.__doc__)
            setattr(cls, name, mkp())


def wrap_function(rec, fn, label):
    import functools

    @functools.wraps(fn)
    def w(*args, **kw):
        return rec.run("fn", label, lambda: fn(*args, **kw), args, kw)
    return w


def variants(episodes):
    """Boundary variants built from recorded operations: one extra episode per (operation, argument position, replacement value)."""
    out, used = [], {}
    for ep, ops in episodes.items():
        for j, op in enumerate(ops):
            if op["k"] == "init" and False:
                continue
            try:
                a = loads(op["a"], {})
            except Exception:      # noqa: BLE001
                continue
            args = a[0]
            for p, v in enumerate(args):
                if type(v) not in BOUNDARY or isinstance(v, bool):
                    continue
                key = (op["n"], p, type(v).__name__)
                if used.get(key, 0) >= VARIANT_PER_KEY:
                    continue
                used[key] = used.get(key, 0) + 1
                for vi, nv in enumerate(BOUNDARY[type(v)]):
                    if nv == v and type(nv) is type(v) and repr(nv) == repr(v):
                        continue
                    na = list(args)
                    na[p] = nv
                    b = io.BytesIO()
                    _P(b, {}, None).dump([na, a[1]])
                    new = dict(op, a=base64.b64encode(b.getvalue()).decode("ascii"))
                    new.pop("out", None)
                    new.pop("oid", None)
                    out.append({"id": f"var/{ep}#{j}/{p}/{vi}", "ops": ops[:j] + [new], "variant": True})
    return out


def replay(episodes, resolve, timing=None, answers=True):
    """Replays episodes against the object `resolve()` gives (class or function patched in place). Returns {question id: outcome}."""
    res = {}
    for ep in episodes:
        table, ids, keep = {}, {}, []
        target = resolve()      # (the first function of a module unit; "fn" calls look up their own)
        cls = target if isinstance(target, type) else None
        for i, op in enumerate(ep["ops"]):
            qid = f"{ep['id']}#{i}"
            if ep.get("variant") and i < len(ep["ops"]) - 1:
                pass_through = True
            else:
                pass_through = False
            try:
                args, kw = loads(op["a"], table)
            except KeyError:
                if not pass_through:
                    res[qid] = ["skipped: missing instance", [], None]
                continue
            except Exception as e:      # noqa: BLE001
                if not pass_through:
                    res[qid] = ["skipped: " + type(e).__name__, [], None]
                continue
            obj, exc, r = None, None, None
            t0 = time.perf_counter()
            try:
                if op["k"] == "init":
                    r = obj = target(*args, **kw)
                elif op["k"] == "fn":
                    r = (resolve(op["n"]) if cls is None else target)(*args, **kw)
                elif op["k"] == "scall":
                    r = getattr(target, op["n"])(*args, **kw)
                else:
                    obj = table.get(op["o"])
                    if obj is None:
                        if not pass_through:
                            res[qid] = ["skipped: no instance", [], None]
                        continue
                    if op["k"] == "set":
                        setattr(obj, op["n"], args[0])
                    else:
                        attr = getattr(type(obj), op["n"], None)
                        r = getattr(obj, op["n"]) if isinstance(attr, property) else getattr(obj, op["n"])(*args, **kw)
            except BaseException as e:      # noqa: BLE001
                exc = e
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    raise
            if timing is not None:
                timing.append(time.perf_counter() - t0)
            if exc is None and op["k"] == "init" and obj is not None:
                table[op["o"]] = obj
                ids[id(obj)] = op["o"]
                keep.append(obj)
            if exc is None and cls is not None and type(r) is cls and "oid" in op:
                table[op["oid"]] = r
                ids[id(r)] = op["oid"]
                keep.append(r)
            if answers and not pass_through:
                res[qid] = outcome(r, exc, args, kw, obj, op["k"], ids, cls)
    return res
