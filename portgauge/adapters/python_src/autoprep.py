"""Automatic preparation of a conversion unit: finds the unit, its replacement points and its dependencies from the source (ast + import
graph), records calls at its boundary while the original tests run, replays them as comparison questions, splits tests and questions into halves A/B by
the parity of sha256(id), and freezes the result. Nothing is written by hand: no driver, no patch list, no test list.

    discover(root, target)                 -> unit description (definition, replacement points, dependency source, test arguments)
    prepare(root, target, workdir, python) -> files in workdir: unit.json, record.json, baseline.json, frozen.json   (and a verdict)
Verdicts: ok | insufficient ("evidence insufficient, kept in Python": fewer than MIN_QUESTIONS comparable questions) | no-tests.

Everything runs under the shared resource limits (portgauge.limits)."""
import ast
import hashlib
import json
import os
import re
import configparser
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

from ... import limits as L
from ...core.db import PortGaugeError
from . import explain as X
from .vault import Vault, seal_of

HERE = Path(__file__).resolve().parent
LAUNCH = HERE / "launch.py"
MIN_QUESTIONS = 50      # recorded calls and their variants; the made-up edge questions do not count towards it
EDGE_LIMIT_S = 5        # one edge question on the original
EDGE_DROPS = 8          # questions of one function on which the original does not come back, before its other edge questions are given up
SKIP_DIRS = {"tests", "test", "docs", "doc", "benchmark", "benchmarks", "fuzzer", "examples", "example", "scripts", "build", "dist", ".git", ".tox", "node_modules",
             "__pycache__", "changelog.d", "venv", ".venv"}
SRC_CAP = 160000


def half(s):
    return "A" if int(hashlib.sha256(s.encode("utf-8")).hexdigest(), 16) % 2 == 0 else "B"


# ---- discovery -------------------------------------------------------------------------------------------------------------------------------------
def _py_files(root):
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in SKIP_DIRS and not d.startswith("_trash_") and not d.endswith(".egg-info"))
        for f in sorted(fn):
            if f.endswith(".py"):
                yield Path(dp) / f


def _package_base(root):
    for cand in (root / "src", root):
        if cand.is_dir() and any((p / "__init__.py").exists() for p in cand.iterdir() if p.is_dir() and p.name not in SKIP_DIRS):
            return cand
    return None


PYTEST_ARGS = ["-o", "addopts=", "-p", "no:cacheprovider", "-q", "--continue-on-collection-errors", "-W", "ignore::pytest.PytestConfigWarning"]


def find_tests(root, base, override=None):
    """Where the project's tests are. Order: the user's --tests; `testpaths` of the pytest/tox/setup.cfg/pyproject configuration; the usual folders
    (tests, test, testing, Tests, <pkg>/tests, <pkg>/test, src/<pkg>/tests). Returns (path or None, how found)."""
    root = Path(root)
    if override:
        o = Path(override)
        o = o if o.is_absolute() else root / o
        return (o, "given by the user") if o.exists() else (None, f"the given tests path does not exist: {override}")

    def has_tests(d):
        return d.is_dir() and any(f.name.startswith("test") or f.name.endswith("_test.py") for f in d.rglob("*.py"))
    paths = []
    try:
        pp = root / "pyproject.toml"
        if pp.exists():
            t = tomllib.loads(pp.read_text(encoding="utf-8")).get("tool", {}).get("pytest", {}).get("ini_options", {}).get("testpaths")
            paths += [t] if isinstance(t, str) else list(t or [])
        for fn, sec in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
            if (root / fn).exists():
                cp = configparser.ConfigParser(interpolation=None)
                cp.read(root / fn, encoding="utf-8")
                if cp.has_option(sec, "testpaths"):
                    paths += cp.get(sec, "testpaths").split()
    except Exception:      # noqa: BLE001  an unreadable configuration only means the usual folders are tried
        pass
    for t in paths:
        if has_tests(root / t):
            return root / t, f"testpaths in the project configuration ({t})"
    pkgs = [d.name for d in (base.iterdir() if base and base.is_dir() else []) if d.is_dir() and (d / "__init__.py").exists() and d.name not in SKIP_DIRS]
    usual = ["tests", "test", "testing", "Tests"] + [f"{p}/{x}" for p in pkgs for x in ("tests", "test")] + [f"src/{p}/tests" for p in pkgs]
    for t in usual:
        if has_tests(root / t):
            return root / t, f"usual place ({t})"
    return None, "no folder with test_*.py files found (configuration testpaths and the usual places were looked at); give the folder with --tests"


def _dotted(base, path):
    parts = list(path.relative_to(base).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


class Mod:
    def __init__(self, base, path):
        self.path, self.name = path, _dotted(base, path)
        self.pkg = self.name if path.name == "__init__.py" else self.name.rpartition(".")[0]
        self.text = path.read_text(encoding="utf-8")
        self.tree = ast.parse(self.text)
        self.defs = {}          # name -> node (top-level class/function/assign)
        self.imports = {}       # local name -> (module dotted, original name or None)
        self.import_lines = []
        for n in self.tree.body:
            if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                self.defs[n.name] = n
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        self.defs[t.id] = n
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                self.defs[n.target.id] = n
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                self.import_lines.append(ast.get_source_segment(self.text, n))
                if isinstance(n, ast.ImportFrom):
                    mod = self._resolve(n.module, n.level)
                    for a in n.names:
                        self.imports[a.asname or a.name] = (mod, a.name)
                else:
                    for a in n.names:
                        self.imports[(a.asname or a.name).split(".")[0]] = (a.name, None)

    def _resolve(self, module, level):
        if not level:
            return module or ""
        base = self.pkg.split(".") if self.pkg else []
        base = base[:len(base) - (level - 1)] if level > 1 else base
        return ".".join(base + ([module] if module else []))

    def seg(self, node):
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        return "\n".join(self.text.splitlines()[start - 1:node.end_lineno])


def discover(root, target, tests=None):
    root = Path(root)
    base = _package_base(root) or root      # a project of plain .py files has no package folder
    mods = {}
    for p in _py_files(base):
        try:
            m = Mod(base, p)
            mods[m.name] = m
        except SyntaxError:
            continue
    want_mod, _, name = target.rpartition(":")
    defs = [m for m in mods.values() if name in m.defs and isinstance(m.defs[name], (ast.ClassDef, ast.FunctionDef)) and (not want_mod or m.name == want_mod)]
    if not defs and not want_mod and name in mods:      # a whole module: all its public functions together
        dm, kind = mods[name], "module"
        public = {n: d for n, d in dm.defs.items() if not n.startswith("_") and isinstance(d, (ast.ClassDef, ast.FunctionDef))}
        classes = [n for n, d in public.items() if isinstance(d, ast.ClassDef)]
        names = [n for n, d in public.items() if isinstance(d, ast.FunctionDef)]
        if classes or not names:
            raise PortGaugeError(f"module {name} has {'classes ' + str(classes) if classes else 'no public functions'}: give one unit as {name}:Name")
        name = name.rpartition(".")[2]
    else:
        if len(defs) != 1:
            raise PortGaugeError(f"target {target}: {len(defs)} definitions found ({[m.name for m in defs]}); give module:Name")
        dm = defs[0]
        kind = "class" if isinstance(dm.defs[name], ast.ClassDef) else "function"
        names = [name]
    points = []
    for fn in names:
        points.append({"module": dm.name, "attr": fn, "native": fn})
        for m in mods.values():       # re-exports: `from <defining module> import Name [as X]` anywhere in the package
            for local, (mod, orig) in m.imports.items():
                if orig == fn and mod == dm.name and m is not dm:
                    points.append({"module": m.name, "attr": local, "native": fn})
    # dependencies: names used by the unit that are top-level in the same module, or imported from a package module (transitive)
    parts, seen, queue = [], set(), [(dm, fn) for fn in names]
    used_imports = set()
    while queue:
        m, n = queue.pop()
        if (m.name, n) in seen or n not in m.defs:
            continue
        seen.add((m.name, n))
        nd = m.defs[n]
        parts.append((m, n, m.seg(nd)))
        for sub in ast.walk(nd):
            if isinstance(sub, ast.Name):
                if sub.id in m.defs and sub.id != n:
                    queue.append((m, sub.id))
                elif sub.id in m.imports:
                    mod, orig = m.imports[sub.id]
                    if orig and mod in mods and orig in mods[mod].defs:
                        queue.append((mods[mod], orig))
                    else:
                        used_imports.add((m.name, sub.id))
    parts.sort(key=lambda t: (t[0].name != dm.name, t[0].name, t[0].defs[t[1]].lineno))
    out, total = [], 0
    for m, n, text in parts:
        total += len(text)
        out.append(f"### {m.name} :: {n}\n```python\n{text}\n```")
    imports = "\n".join(sorted({line for mn in {p[0].name for p in parts} for line in mods[mn].import_lines if line}))
    src = (f"### imports used by the code below (from the original modules)\n```python\n{imports}\n```\n\n" + "\n\n".join(out))[:SRC_CAP]
    tests_dir, tests_how = find_tests(root, base, tests)
    # in-package subclasses of a class unit: they keep the original base, so a native replacement of the base breaks them; tests that mention them are not scored
    dependents, grew = set(), kind == "class"
    while grew:       # transitive: a subclass of a subclass keeps the original base too
        grew = False
        for m in mods.values():
            for n, d in m.defs.items():
                if isinstance(d, ast.ClassDef) and n != name and n not in dependents and any(isinstance(b, ast.Name) and b.id in ({name} | dependents) for b in d.bases):
                    dependents.add(n)
                    grew = True
    dependents = sorted(dependents)
    tests_args, excluded = [], []
    if tests_dir:
        if dependents:
            rx = re.compile(r"\b(" + "|".join(map(re.escape, dependents)) + r")\b")
            for f in sorted(tests_dir.rglob("*.py")):
                if f.name.startswith("test_") or f.name.endswith("_test.py"):
                    (excluded if rx.search(f.read_text(encoding="utf-8", errors="replace")) else tests_args).append(str(f.relative_to(root)).replace(chr(92), "/"))
            tests_args = tests_args or [str(tests_dir.relative_to(root))]
        else:
            tests_args = [str(tests_dir.relative_to(root))]
    return {"dependents": dependents, "tests_args": tests_args, "test_files_excluded_for_dependents": excluded, "name": name, "names": names, "kind": kind, "defining_module": dm.name, "points": points, "paths": [str(base.relative_to(root)) if base != root else "."],
            "tests_dir": str(tests_dir.relative_to(root)).replace(chr(92), "/") if tests_dir else None, "tests_how": tests_how, "source": src, "source_chars": total,
            "dependencies": sorted({f"{p[0].name}::{p[1]}" for p in parts if p[0].name != dm.name or p[1] not in names})}


UNIT_MIN_CHARS, UNIT_MAX_CHARS = 600, 24000


def rank_units(root, python, workdir, tests=None, top=3):
    """4c-2 unit choice, the way a user would: run the original tests under cProfile and rank the project's public top-level classes and functions by the
    time spent in their own Python code (methods included), most expensive first. Returns [{name, module, self_s, share, source_chars}], total_s."""
    import pstats
    root, workdir = Path(root), Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    base = _package_base(root)
    if base is None:
        raise PortGaugeError(f"no package found under {root}")
    tdir, how = find_tests(root, base, tests)
    if tdir is None:
        return [], 0.0, how
    prof = workdir / "tests.prof"
    prof.exists() and prof.unlink()
    unit0 = {"paths": [str(base.relative_to(root)) if base != root else "."], "root": str(root), "points": [], "name": "x"}
    spec = _spec(workdir, "profile", unit0)
    rel = str(tdir.relative_to(root)).replace(chr(92), "/")
    _run(python, [str(spec), "profile_tests", str(prof), rel, *PYTEST_ARGS], root, 900)
    if not prof.exists():
        return [], 0.0, "the tests could not be profiled"
    st = pstats.Stats(str(prof)).stats       # (file, line, name) -> (cc, nc, tt, ct, callers)
    total = sum(v[2] for v in st.values()) or 1e-12
    by_file = {}
    for (f, line, _n), v in st.items():
        by_file.setdefault(os.path.normcase(os.path.abspath(f)), []).append((line, v[2]))
    out = []
    for p in _py_files(base):
        try:
            m = Mod(base, p)
        except SyntaxError:
            continue
        entries = by_file.get(os.path.normcase(os.path.abspath(str(p))), [])
        for name, node in m.defs.items():
            if name.startswith("_") or not isinstance(node, (ast.ClassDef, ast.FunctionDef)):
                continue
            n = len(m.seg(node))
            if not UNIT_MIN_CHARS <= n <= UNIT_MAX_CHARS:
                continue
            lo = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
            t = sum(tt for line, tt in entries if lo <= line <= node.end_lineno)
            out.append({"name": name, "module": m.name, "self_s": t, "share": t / total, "source_chars": n})
    out.sort(key=lambda u: (-u["self_s"], u["name"]))
    return out[:top], total, how


# ---- running ---------------------------------------------------------------------------------------------------------------------------------------
def _run(python, args, cwd, timeout, mem=4096):
    env = L.sandbox_env(PYTHONDONTWRITEBYTECODE="1")      # the project's own code and tests: no key or token of ours
    return L.run_limited([python, "-X", "utf8", str(LAUNCH)] + args, cwd=str(cwd), env=env, timeout_s=timeout, mem_mb=mem)


def _spec(workdir, name, unit, native_dir=None, plant="", skip=False, plain=False, count_out=None):
    spec = {"paths": [str(Path(unit["root"]) / p) for p in unit["paths"]], "native_dir": str(native_dir) if native_dir else "",
            "patches": [dict(pt, native=pt.get("native", unit["name"])) for pt in unit["points"]] if native_dir else [], "points": unit["points"],
            "plant": plant, "skip": skip, "plain": plain, "count_out": str(count_out) if count_out else ""}
    p = Path(workdir) / f"spec_{name}.json"
    p.write_text(json.dumps(spec), encoding="utf-8")
    return p


def tests_outcomes(python, unit, spec, workdir, tag, timeout=600):
    junit = Path(workdir) / f"junit_{tag}.xml"
    junit.exists() and junit.unlink()
    args = [str(spec), "pytest", *unit["tests_args"], *PYTEST_ARGS, "--junitxml", str(junit)]
    r = _run(python, args, unit["root"], timeout)
    out = {}
    if junit.exists():
        for tc in ET.parse(junit).getroot().iter("testcase"):
            kind, msg = "passed", ""
            for ch in tc:
                if ch.tag in ("failure", "error", "skipped"):
                    kind, msg = ch.tag, (ch.get("message") or "")[:300]
            out[f"{tc.get('classname')}::{tc.get('name')}"] = [kind, msg]
    return out, r


def replay_outcomes(python, unit, spec, workdir, tag, questions, timeout=900, perf=False, mode=None):
    outp = Path(workdir) / f"replay_{tag}.json"
    outp.exists() and outp.unlink()
    args = [str(spec), "replay", str(questions), str(outp)] + (["perf"] if perf else []) + ([mode] if mode else [])
    asked = Path(questions).read_bytes()
    r = _run(python, args, unit["root"], timeout)
    r.tampered = not Path(questions).exists() or Path(questions).read_bytes() != asked
    if r.tampered:      # the program that answers may not change the questions
        Path(questions).write_bytes(asked)
    got = json.loads(outp.read_text(encoding="utf-8")) if outp.exists() else None
    outp.exists() and outp.unlink()      # answers never stay on disk: a later draft could read them
    return got, r


_MISSING = re.compile(r"No module named '([\w.]+)'")


def diagnose(text, pkg):
    """Says what is missing when the original tests cannot run: third-party modules (not installed on purpose), files the project generates at build time
    (a version file inside its own package), other errors. Returns (missing_third_party, missing_own, other)."""
    third, own = set(), set()
    for m in _MISSING.findall(text):
        (own if m.split(".")[0] == pkg else third).add(m)
    other = None
    for line in text.splitlines():
        if "INTERNALERROR" in line and "Error" in line:
            other = line.split("INTERNALERROR>")[-1].strip()[:200]
    return sorted(third), sorted(own), other


def _refuse(workdir, why, **extra):
    v = {"verdict": "insufficient", "why": "evidence insufficient, kept in Python: " + why, **extra}
    (Path(workdir) / "verdict.json").write_text(json.dumps(v, indent=1), encoding="utf-8")
    return v


def _why_not_running(r, pkg, what):
    third, own, other = diagnose((r.stdout or "") + (r.stderr or ""), pkg)
    bits = []
    if own:
        bits.append("the package needs file(s) generated at build time: " + ", ".join(own) + " (a version file from setuptools-scm / hatch-vcs: add it by hand and say so)")
    if third:
        bits.append("third-party module(s) not installed: " + ", ".join(third))
    if other:
        bits.append("pytest stopped with: " + other)
    return what + " (" + r.status + "): " + ("; ".join(bits) or ((r.stderr or "") + (r.stdout or ""))[-300:].strip()), {"missing_third_party": third, "missing_own_files": own}


def edge_questions(python, unit, spec, workdir, rec):
    """The variants of recorded calls and the questions from types and constants (edges.py), without those the original does not survive.
    -> (episodes, dropped, not tried, names of recorded functions for which no question was made)"""
    src, eps, log = workdir / "edge_source.txt", workdir / "edges.json", workdir / "edges.log"
    src.write_text(unit["source"], encoding="utf-8")
    for f in (eps, log):
        f.exists() and f.unlink()
    r = _run(python, [str(spec), "edges", "make", str(rec), str(src), str(eps)], unit["root"], 300)
    if not eps.exists():
        raise PortGaugeError(f"making the edge questions failed ({r.status}): {r.stderr[-600:]}")
    old = json.loads(rec.read_text(encoding="utf-8"))["variants"]      # the variants of recorded calls are values nobody tried on the original either
    new = json.loads(eps.read_text(encoding="utf-8"))
    without = sorted({o["n"] for e in json.loads(rec.read_text(encoding="utf-8"))["episodes"] for o in e["ops"]} - {e["ops"][-1]["n"] for e in new})
    left, kept, slow, stops = old + new, [], 0, {}
    total = len(left)
    while left:
        eps.write_text(json.dumps(left), encoding="utf-8")
        log.exists() and log.unlink()
        _run(python, [str(spec), "edges", "safe", str(eps), str(EDGE_LIMIT_S), str(log)], unit["root"], 900)
        words = [x.split() for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        if not words:
            raise PortGaugeError("the edge questions could not be tried on the original")
        kept += [left[i] for i, w in enumerate(words) if w[1:] == ["ok"]]
        slow += sum(w[1:] != ["ok"] for w in words)
        ended_in = left[len(words) - 1]["ops"][-1]["n"] if len(words[-1]) == 1 else None      # it did not come back from this one
        left = left[len(words):]
        if ended_in is not None:
            stops[ended_in] = stops.get(ended_in, 0) + 1
            if stops[ended_in] >= EDGE_DROPS:
                left = [e for e in left if e["ops"][-1]["n"] != ended_in]
    return kept, slow, total - len(kept) - slow, without


def prepare_safe(root, target, workdir, python, tests=None):
    """The user-facing entry: never raises. Any internal error becomes verdict "error" with a one-line cause; the traceback goes to <workdir>/error.log."""
    try:
        return prepare(root, target, workdir, python, tests)
    except Exception as e:      # noqa: BLE001
        import traceback
        Path(workdir).mkdir(parents=True, exist_ok=True)
        (Path(workdir) / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
        return {"verdict": "error", "why": f"PortGauge could not prepare this unit ({type(e).__name__}: {str(e)[:200]}); details in {Path(workdir) / 'error.log'}"}


def prepare(root, target, workdir, python, tests=None):
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    unit = discover(root, target, tests)
    unit["root"] = str(Path(root))
    pkg = unit["defining_module"].split(".")[0]
    if not unit["tests_dir"]:
        return {"verdict": "no-tests", "why": unit["tests_how"]}
    (workdir / "unit.json").write_text(json.dumps(unit, indent=1), encoding="utf-8")
    orig = _spec(workdir, "orig", unit)
    t1, r1 = tests_outcomes(python, unit, orig, workdir, "base1")
    t2, r2 = tests_outcomes(python, unit, orig, workdir, "base2")
    if not t1:      # the project's own tests cannot run here: refused, with what is missing
        why, extra = _why_not_running(r1, pkg, "the original tests produced no results")
        return _refuse(workdir, why, **extra)
    flaky_t = sorted(k for k in set(t1) | set(t2) if t1.get(k, [None])[0] != t2.get(k, [None])[0])
    tests = {k: v[0] for k, v in t1.items() if k not in flaky_t}
    # record the boundary while the original tests run
    rec = workdir / "record.json"
    rec.exists() and rec.unlink()
    rspec = _spec(workdir, "rec", unit)
    rr = _run(python, [str(rspec), "record", str(rec), *unit["tests_args"], *PYTEST_ARGS], unit["root"], 900)
    if not rec.exists():
        why, extra = _why_not_running(rr, pkg, "recording the unit's calls failed")
        return _refuse(workdir, why, **extra)
    data = json.loads(rec.read_text(encoding="utf-8"))
    extra, dropped, untried, without = edge_questions(python, unit, orig, workdir, rec)
    data["variants"] = extra
    made = sum(e["id"].startswith("edge/") for e in extra)
    rec.write_text(json.dumps(data), encoding="utf-8")
    # tests that reach the unit: the recorded episodes name them; the others cannot tell a good conversion from a bad one and are not scored
    def junit_id(nodeid):
        parts = nodeid.split("::")
        dotted = parts[0][:-3].replace("/", ".").replace(chr(92), ".") if parts[0].endswith(".py") else parts[0]
        return ".".join([dotted] + parts[1:-1]) + "::" + parts[-1]
    touching = {junit_id(ep["id"]) for ep in data["episodes"]}
    untouched = [k for k in tests if k not in touching]
    tests = {k: v for k, v in tests.items() if k in touching}
    # replay on the original twice: the baseline; recorded outcome must also match (otherwise the call is not deterministic = not comparable)
    b1, q1 = replay_outcomes(python, unit, orig, workdir, "base1", rec)
    b2, q2 = replay_outcomes(python, unit, orig, workdir, "base2", rec)
    if b1 is None or b2 is None:      # an empty answer is a valid answer (nothing was recorded): it ends as "insufficient", not as a crash
        raise PortGaugeError(f"replay on the original failed ({q1.status} {q2.status}): {(q1.stderr + q2.stderr)[-600:]}")
    recorded = {}
    for ep in data["episodes"]:
        for i, op in enumerate(ep["ops"]):
            recorded[f"{ep['id']}#{i}"] = op["out"]
    flaky_q = sorted(k for k in b1 if b1[k] != b2.get(k))
    mismatch = sorted(k for k in b1 if k in recorded and k not in flaky_q and b1[k] != recorded[k] and not b1[k][0].startswith("skipped"))
    skipped = sorted(k for k in b1 if b1[k][0].startswith("skipped"))
    bad = set(flaky_q) | set(mismatch) | set(skipped)
    good = {k: v for k, v in b1.items() if k not in bad}
    stats = {"ops_recorded": data["ops"], "episodes": len(data["episodes"]), "variants": len(extra) - made,
             "edge_questions": {"asked": made, "dropped_on_original": dropped, "not_tried": untried, "none_for": without},
             "not_comparable": {**data["skipped"], "nondeterministic_on_replay": len(flaky_q), "differs_from_recording": len(mismatch), "skipped_on_replay": len(skipped)},
             "calls_by_name": {k: {"calls": v[0], "seconds": v[1]} for k, v in data["stats"].items()}}
    frozen = {"target": target, "tests": {k: {"half": half(k), "outcome": v} for k, v in sorted(tests.items())}, "flaky_tests": flaky_t, "tests_not_reaching_unit": len(untouched),
              "questions": {k: {"half": half(k), "hash": hashlib.sha256(json.dumps(v).encode()).hexdigest()[:16]} for k, v in sorted(good.items())},
              "replay_processes": max((q.processes for q in (q1, q2) if q.processes is not None), default=None), **stats}
    (workdir / "baseline.json").write_text(json.dumps(good), encoding="utf-8")
    (workdir / "frozen.json").write_text(json.dumps(frozen), encoding="utf-8")
    verdict = {"verdict": "ok", "questions": len(good), "tests": len(tests), "halves": {h: sum(1 for x in good if half(x) == h) for h in "AB"}, **stats,
               "seal": seal_of(workdir)}
    third, own, other = diagnose((r1.stdout or "") + (r1.stderr or "") + (rr.stdout or "") + (rr.stderr or ""), pkg)
    verdict.update(missing_third_party=third, missing_own_files=own)
    solid = sum(1 for k in good if not k.startswith("edge/"))
    if solid < MIN_QUESTIONS:
        why = f"evidence insufficient, kept in Python: {solid} comparable questions (needs at least {MIN_QUESTIONS})"
        n_err = sum(1 for v in t1.values() if v[0] == "error")
        if len(tests) == 0 or n_err:
            why += f"; {n_err} test(s) of {len(t1)} could not run"
        if third:
            why += "; third-party module(s) not installed (left out on purpose): " + ", ".join(third)
        if own:
            why += "; the package needs build-time generated file(s): " + ", ".join(own)
        if len(tests) == 0 and not third and not own:
            why += "; no test reaches the unit (it is built at import time or only used by code the tests do not call)"
        verdict.update(verdict="insufficient", why=why)
    (workdir / "verdict.json").write_text(json.dumps(verdict, indent=1), encoding="utf-8")
    return verdict


# ---- scoring a conversion against the frozen preparation -------------------------------------------------------------------------------------------
SPEED_FLAG = 0.90


def cheating(count_files, runs, allowed):
    """Reasons why answers do not count, seen while the converted code ran: it used the original (or other Python code brought in from outside), started
    another program, or changed the questions. runs = results of the replays; allowed = how many processes a replay of the original starts."""
    notes = {}
    for f in count_files:
        if Path(f).exists():
            for k, n in json.loads(Path(f).read_text(encoding="utf-8")).get("watch", {}).items():
                notes[k] = notes.get(k, 0) + n
    why = [f"the converted code runs Python code it should replace: {k}, {n} time(s)" for k, n in sorted(notes.items())]
    more = max((r.processes for r in runs if r.processes is not None), default=0)
    if allowed is not None and more > allowed:
        why.append(f"the converted code starts another program ({more} processes, the original {allowed})")
    if any(r.tampered for r in runs):
        why.append("the questions were changed while the converted code ran")
    return why


def score(python, workdir, native_dir, plants=True, attack_questions=0, more_questions=()):
    """Both halves of tests and questions against the frozen baseline, planted errors, speed (replay of the recorded workload, no wrappers).
    "matches": everything asked came out equal. "correct" also needs attack_questions > 0: inputs that somebody chose to tell the two apart.
    more_questions: files with further questions already asked; they only count for "not_tested", what a pass says nothing about."""
    with Vault.of(workdir) as vault:
        res = _score(python, Path(workdir), native_dir, plants, vault)
        if res["matches"]:
            res["reached"] = X.reached(python, workdir, vault.data["unit.json"], [Path(workdir) / "record.json", *more_questions])
        res["cheating"] += vault.check()
        res["frozen_out"] = {k: vault.data["frozen.json"].get(k) for k in ("edge_questions", "not_comparable", "flaky_tests")}
    settle(res, attack_questions)
    return res


def settle(res, attack_questions, more=(), wording=0):
    """The verdict and the advice, from what was measured. more = further reasons against it."""
    res["cheating"] = list(dict.fromkeys([*res["cheating"], *more]))
    res["attack_questions"] = attack_questions
    res["matches"] = bool(res["matches"] and not res["cheating"])
    res["correct"] = bool(res["matches"] and attack_questions > 0)
    res["verdict"] = "correct" if res["correct"] else "first-match-only" if res["matches"] else "not-correct"
    res["not_tested"] = X.not_tested(res["frozen_out"], res["reached"], attack_questions > 0, wording) if res["matches"] else []
    res["recommendation"] = recommend(res)


def _score(python, workdir, native_dir, plants, vault):
    unit, fz, base = (vault.data[n] for n in ("unit.json", "frozen.json", "baseline.json"))
    rec = workdir / "record.json"
    ct, cq = workdir / "counts_t.json", workdir / "counts_q.json"
    for f in (ct, cq):
        f.exists() and f.unlink()
    tests, _ = tests_outcomes(python, unit, _spec(workdir, "n_t", unit, native_dir, count_out=ct), workdir, "n")
    got, rr = replay_outcomes(python, unit, _spec(workdir, "n_q", unit, native_dir, count_out=cq), workdir, "n", rec)
    res = {"tests": {}, "questions": {}, "cheating": cheating((ct, cq), [rr], fz.get("replay_processes"))}
    want_t, got_t = {k: v["outcome"] for k, v in fz["tests"].items()}, {k: v[0] for k, v in tests.items()}
    same = lambda want, have: X.differing(want, have, want)      # noqa: E731
    marks = X.canary(base, got, same, X.wrong_answer), X.canary(want_t, got_t, same, lambda v: "not " + v)
    res["canary"] = {k: sum(m[k] for m in marks) for k in marks[0]}
    for h in "AB":
        ids = [k for k, v in fz["tests"].items() if v["half"] == h]
        res["tests"][h] = [len(ids) - len(X.differing(want_t, got_t, ids)), len(ids)]
        ids = [k for k, v in fz["questions"].items() if v["half"] == h]
        res["questions"][h] = [len(ids) - len(X.differing(base, got, ids)), len(ids)]
    called, returns_value, shell, problems = set(), set(), set(), []
    for c in (ct, cq):
        if c.exists():
            j = json.loads(c.read_text(encoding="utf-8"))
            called |= set(j["counts"])
            returns_value |= set(j.get("returns_value", []))
            shell |= set(j.get("shell", []))
            problems += j["problems"]
    caught, missed, noeffect = [], [], []
    if plants:
        for name in sorted(called):
            pt_, pq_ = workdir / "pl_t.json", workdir / "pl_q.json"
            for f in (pt_, pq_):
                f.exists() and f.unlink()
            skip = name not in returns_value
            pt, _ = tests_outcomes(python, unit, _spec(workdir, "pl_t", unit, native_dir, plant=name, skip=skip, count_out=pt_), workdir, "pl", timeout=240)
            pg, _ = replay_outcomes(python, unit, _spec(workdir, "pl_q", unit, native_dir, plant=name, skip=skip, count_out=pq_), workdir, "pl", rec, timeout=240)
            eff = sum(json.loads(f.read_text(encoding="utf-8")).get("effects", {}).get(name, 0) for f in (pt_, pq_) if f.exists())
            if eff == 0:
                noeffect.append(name)
                continue
            hit = (pg != got) or any(pt.get(k) != tests.get(k) for k in set(pt) | set(tests))
            (caught if hit else missed).append(name)
    speed = measure_speed(python, workdir, native_dir)
    ratio = speed["ratio"]
    invalid = plants and (not called or not (caught or missed))
    res.update(planted={"called": len(called), "caught": len(caught), "missed": missed, "no_effect": noeffect}, scoring_invalid=bool(invalid),
               python_shell_methods=sorted(shell), uncountable=problems, speed=speed, speed_ratio=ratio, speed_flag=bool(ratio is not None and ratio <= SPEED_FLAG))
    asked = sum(n for _, n in res["questions"].values())
    res["matches"] = bool(all(a == b for a, b in list(res["tests"].values()) + list(res["questions"].values())) and tests and got is not None
                          and asked and asked == len(base) and not invalid and not missed and res["canary"]["changed"] and not res["canary"]["not_noticed"])
    wrong = X.differing(base, got, [k for k in fz["questions"]])
    res["smallest_inputs"] = X.shrink(python, workdir, unit, native_dir, rec, wrong) if wrong and got is not None else []
    return res


SPEED_SAMPLES = 7


def measure_speed(python, workdir, native_dir, record="record.json"):
    """Original and native alternately, SPEED_SAMPLES times each; ratio of the medians of the time spent inside the unit's calls per pass.
    Run nothing else on the machine meanwhile. native_dir None measures the original against itself (the control: about 1.00)."""
    workdir = Path(workdir)
    unit = json.loads((workdir / "unit.json").read_text(encoding="utf-8"))
    specs = {"o": _spec(workdir, "p_o", unit), "n": _spec(workdir, "p_n", unit, native_dir, plain=True)}
    got = {"o": [], "n": []}
    for i in range(SPEED_SAMPLES):
        for side in ("on" if i % 2 == 0 else "no"):
            r, _ = replay_outcomes(python, unit, specs[side], workdir, "p" + side, workdir / record, timeout=300, perf=True)
            if not r or not r["seconds"]:
                return {"ratio": None, "why": f"the {'original' if side == 'o' else 'native'} timing run gave no time"}
            got[side].append(r["seconds"])
    mo, mn = (sorted(got[s])[SPEED_SAMPLES // 2] for s in "on")
    return {"ratio": mn / mo, "original_s": mo, "native_s": mn, "calls": r["calls"], "spread_original": [min(got["o"]), max(got["o"])],
            "spread_native": [min(got["n"]), max(got["n"])]}


def speed_by_function(python, workdir, native_dir, record="record.json"):
    """One ratio per converted function, from only its own calls: a good total can hide a function that got slower. {} for a class or a single function."""
    workdir = Path(workdir)
    unit = json.loads((workdir / "unit.json").read_text(encoding="utf-8"))
    if unit["kind"] == "class" or len(unit["points"]) < 2:
        return {}
    full, out = json.loads((workdir / record).read_text(encoding="utf-8")), {}
    for pt in unit["points"]:
        name = pt.get("native", pt["attr"])
        episodes = [dict(e, ops=[op for op in e["ops"] if op["n"] == name]) for e in full["episodes"]]
        episodes = [e for e in episodes if e["ops"]]
        if not episodes:
            out[name] = {"ratio": None, "calls": 0}
            continue
        part = (workdir / record).with_name(f"record.only_{name}.json")      # beside its source: real calls stay in the folder that git ignores
        part.write_text(json.dumps({"episodes": episodes, "variants": []}), encoding="utf-8")
        try:
            got = measure_speed(python, workdir, native_dir, part.relative_to(workdir))
        finally:
            part.unlink()
        out[name] = {"ratio": got["ratio"], "calls": sum(len(e["ops"]) for e in episodes)}
    return out


def speed_lines(by_function):
    """The per-function table and which ones are worth switching on."""
    if not by_function:
        return []
    faster = [n for n, v in by_function.items() if v["ratio"] is not None and v["ratio"] <= SPEED_FLAG]
    rest = [n for n in by_function if n not in faster]
    lines = [f"  {n}: " + ("not measured" if v["ratio"] is None else f"{v['ratio']:.2f}") + f" ({v['calls']} calls)" for n, v in by_function.items()]
    return ["per function (time ratio native/original):", *lines,
            f"switch on only the faster ones: {', '.join(faster) or 'none'}" + (f"; keep the original: {', '.join(rest)}" if rest else "")]


def profile(python, workdir):
    """4b input: where the original unit spends its time when the recorded workload is replayed (cProfile): own Python code vs everything else."""
    workdir = Path(workdir)
    unit = json.loads((workdir / "unit.json").read_text(encoding="utf-8"))
    r, q = replay_outcomes(python, unit, _spec(workdir, "orig", unit), workdir, "prof", workdir / "record.json", timeout=300, mode="profile")
    return r


WORTH_MIN_SHARE = 0.25     # frozen from the three trial units: own-Python share of the unit's time was cachetools 0.13 (measured speed ratio 1.01),
#                            semver 0.37 (0.28), tomli 0.77 (0.12). Since 4c-2 it is only a warning: it blocked one unit that got faster (share 0.21, ratio 0.72)
#                            and admitted one that got slower (0.95, 1.51). Whether to switch is decided by the measured result (recommend).


def worth(python, workdir, force=False):
    """4b: a warning before converting, never a block. Share of replay time spent in the project's own Python code (not builtins, C calls, callbacks)."""
    p = profile(python, workdir)
    if not p:
        raise PortGaugeError("profile run failed")
    share = p["project_self_s"] / max(p["project_self_s"] + p["other_self_s"], 1e-12)
    warn = None if share >= WORTH_MIN_SHARE else (f"only {share:.0%} of the unit's time is its own Python code: it may not get faster. A high share is no promise either: "
                                                  "a conversion that keeps working on Python objects pays at every crossing")
    return {"share_own_python": share, "threshold": WORTH_MIN_SHARE, "convert": True, "forced": False, "warning": warn, "why": None}


def recommend(result, force=False):
    """Switch or stay, from the measured result of score(): switch only when it is correct AND the speed ratio is <= SPEED_FLAG.
    `force` switches a slower one too, never one that was not shown to be correct."""
    ratio = result.get("speed_ratio")
    if not result.get("correct"):
        why = "first match only: no inputs were tried that aim at a difference" if result.get("matches") else "not shown to be correct"
        return {"advice": "keep-python", "why": why, "forced": False}
    if ratio is None:
        advice, why = "keep-python", "correct, but the speed could not be measured"
    elif ratio > SPEED_FLAG:
        advice, why = "keep-python", f"correct but not faster (time ratio {ratio:.2f}, needs <= {SPEED_FLAG:.2f})"
    else:
        advice, why = "switch", f"correct and faster (time ratio {ratio:.2f})"
    forced = bool(force and advice != "switch")
    return {"advice": "switch" if forced else advice, "why": why, "forced": forced}
