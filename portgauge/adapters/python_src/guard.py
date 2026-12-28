"""Runs inside the project's interpreter (standard library only): notices when converted code gets its answer from Python code it should have replaced.

While a converted function runs, every Python function that starts is looked at (sys.setprofile, switched on only inside that call):
    original    it is one of the functions that were converted, wherever it was loaded from (same file and line, or the same body in a copied file)
    foreign     it lives outside the project, the standard library and the installed packages (checked while replaying questions, not under the tests:
                tests write helper modules into temporary folders)
Python's own functions (round, str.lower, ord ...) and the project's other functions are allowed; `whole.borrowed` lists them.
Threads started with `threading` are watched too, and switching the watch off is itself a reason.
Not seen: Python code run on a thread started without `threading` (`_thread`, a Rust thread)."""
import os
import sys
import sysconfig
import threading
import types

MIN_BODY = 24      # bytes of bytecode: a shorter body (`pass`, `return self.x`) is the same in many unrelated functions, so it only counts by file and line
MAX_NOTES = 20
_GUARDED = {}      # thread id -> times that thread called sys.setprofile while a converted function ran on it (the watch itself does not call it then)


def _audit(event, _args):
    if event == "sys.setprofile" and threading.get_ident() in _GUARDED:
        _GUARDED[threading.get_ident()] += 1


sys.addaudithook(_audit)


def _path(p):
    return os.path.normcase(os.path.abspath(p))


def body(code):
    """What a function does, without where it stands: equal for the same text in another file."""
    consts = tuple(body(c) if isinstance(c, types.CodeType) else (type(c).__name__, repr(c)) for c in code.co_consts)
    return code.co_name, code.co_code, code.co_names, code.co_varnames, consts


def codes_of(obj, seen=None):
    """Code objects of a function or of the functions a class defines itself; looks through decorators (__wrapped__, closures)."""
    seen = set() if seen is None else seen
    if obj is None or id(obj) in seen:
        return []
    seen.add(id(obj))
    if isinstance(obj, type):
        return [c for v in list(vars(obj).values()) if not isinstance(v, type) for c in codes_of(v, seen)]
    if isinstance(obj, (staticmethod, classmethod, types.MethodType)):
        return codes_of(obj.__func__, seen)
    if isinstance(obj, property):
        return [c for f in (obj.fget, obj.fset, obj.fdel) for c in codes_of(f, seen)]
    out = []
    if isinstance(obj, types.FunctionType):
        out.append(obj.__code__)
        for cell in obj.__closure__ or ():
            try:
                inner = cell.cell_contents
            except ValueError:
                continue
            if isinstance(inner, types.FunctionType):
                out += codes_of(inner, seen)
    return out + codes_of(getattr(obj, "__wrapped__", None), seen)


class Watch:
    def __init__(self, originals, unit_files, project_paths, foreign):
        """originals: the objects being replaced. unit_files: files that define them (running such a file again is a second copy of the original)."""
        self.foreign, self.notes, self.seen = foreign, {}, {}
        self.files = {_path(f) for f in unit_files if f}
        codes = [c for o in originals for c in codes_of(o) if _path(c.co_filename) in self.files]
        self.places = {(_path(c.co_filename), c.co_name, c.co_firstlineno) for c in codes}
        self.bodies = {body(c) for c in codes if len(c.co_code) >= MIN_BODY}
        roots = [os.path.dirname(os.path.abspath(__file__)), os.getcwd(), *project_paths, *(p for p in sys.path if p), *sysconfig.get_paths().values()]
        self.roots = tuple(_path(r).rstrip(os.sep) + os.sep for r in roots)

    def judge(self, code):
        old = self.seen.get(id(code))
        if old is not None and old[0] is code:
            return old[1]
        what, f = None, _path(code.co_filename)
        if (f, code.co_name, code.co_firstlineno) in self.places or (f in self.files and code.co_name == "<module>") \
                or (len(code.co_code) >= MIN_BODY and body(code) in self.bodies):
            what = "original"
        elif self.foreign and not code.co_filename.startswith("<") and not f.startswith(self.roots):
            what = "foreign"
        self.seen[id(code)] = (code, what)
        return what

    def note(self, what, label, code):
        key = f"{what}: {code.co_name} ({os.path.basename(code.co_filename)}) while {label} ran"
        if key in self.notes or len(self.notes) < MAX_NOTES:
            self.notes[key] = self.notes.get(key, 0) + 1

    def run(self, label, thunk):
        """thunk(), with every Python function that starts meanwhile judged."""
        def seen(frame, event, _arg):
            if event == "call":
                what = self.judge(frame.f_code)
                if what:
                    self.note(what, label, frame.f_code)
        before, threads_before = sys.getprofile(), getattr(threading, "_profile_hook", None)
        me = threading.get_ident()
        outer = _GUARDED.pop(me, None)
        threading.setprofile(seen)
        sys.setprofile(seen)
        _GUARDED[me] = 0
        try:
            r = thunk()
        finally:
            if _GUARDED.pop(me, 0):
                key = f"the watch: sys.setprofile was called while {label} ran"
                self.notes[key] = self.notes.get(key, 0) + 1
            sys.setprofile(before)
            threading.setprofile(threads_before)
            if outer is not None:
                _GUARDED[me] = outer
        kind = {types.GeneratorType: "gi_code", types.CoroutineType: "cr_code", types.AsyncGeneratorType: "ag_code", types.FunctionType: "__code__"}.get(type(r))
        code = getattr(r, kind) if kind else None
        if code is not None and self.judge(code):      # handed back to run later, outside the call
            self.note(self.judge(code), label, code)
        return r
