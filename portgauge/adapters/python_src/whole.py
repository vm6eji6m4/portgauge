"""Whole-unit conversion: a class, a function, or all public functions of a small module are converted together by a model and judged by running.

    convert(root, target, workdir, ask, python, maturin)     prepare -> model rounds -> attack inputs -> repair -> final score -> recommendation
    repair(workdir, code, ask, python, maturin, outdir)      attack an existing draft and feed half A of the differences back (half B is read once, at the end)
`ask(rundir, prompt) -> text` is the model call. Nothing a model says is believed; its output is only compiled and compared."""
import json
import os
import re
import shutil
import zipfile
from pathlib import Path

from ... import limits as L
from . import attack as K
from . import autoprep as A
from . import explain as X

CARGO = ('[package]\nname = "pg_native"\nversion = "0.1.0"\nedition = "2021"\n\n[lib]\nname = "pg_native"\ncrate-type = ["cdylib"]\n\n[dependencies]\n'
         'pyo3 = { version = "0.23", features = ["extension-module", "abi3-py38"] }\n\n[profile.release]\nopt-level = 3\noverflow-checks = false\n')

PROMPT = """You are converting Python code to Rust with PyO3. Reply with exactly one ```rust fenced block containing the whole lib.rs and nothing else.

Hard rules:
- crate name and #[pymodule] name: pg_native; Cargo dependency is only pyo3 0.23 (features extension-module, abi3-py38). No other crates.
- Use the PyO3 0.23 Bound API. The release build must compile with `maturin build`.
- Behaviour must be identical to the Python code below: same return values and types, same exception classes and messages, same side effects, same iteration order.
- Do not add features, do not simplify, do not "fix" anything. When unsure what the Python does, follow the source text literally.
{notes}

Python source to convert:
{source}
{feedback}"""

FEEDBACK_TESTS, FEEDBACK_DIFFS = 40, 30
REJECTED = 10 ** 6      # a draft that cannot be judged is never preferred over one that can
RUNS_PYTHON = re.compile(r"""getattr\(\s*(intern!\([^)]*)?"(exec|eval|compile)"|\b(from_code|run_bound|eval_bound|from_code_bound)\b|\b(py|python)\.(run|eval)\b""")

STARTS_PROGRAM = re.compile(r'\bstd::process\b|\bprocess::Command\b|\bCommand::new\b|\bCreateProcess|"subprocess"')
PYTHON_STARTS = re.compile(r"\bsubprocess\b|\bos\s*\.\s*(system|popen|spawn|exec|startfile)")


PYTHON_DEF = re.compile(r"^[ ]*(def|class)[ ]+[A-Za-z_]", re.M)


COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
BORROWS = re.compile(r'\b(?:import|import_bound)\(\s*(?:py\s*,\s*)?(?:intern!\([^,()]*,\s*)?"([\w.]+)"'
                     r'|\b(?:getattr|call_method[01]?)\(\s*(?:intern!\([^,()]*,\s*)?"(\w+)"')


def borrowed(code):
    """Python features the converted code calls by name, for the report: {"modules": {name: places}, "names": {name: places}, "places": n}."""
    mods, names = {}, {}
    for mod, name in BORROWS.findall(COMMENT.sub(" ", code)):
        d, k = (mods, mod) if mod else (names, name)
        d[k] = d.get(k, 0) + 1
    return {"modules": mods, "names": names, "places": sum(names.values())}


def not_native(unit, code, record, count_files):
    """Reasons why a draft does not count as a conversion: it runs Python text of its own, or a method / function the tests call (and the original
    defines with `def`) is not a native one that can be counted and corrupted. Without this, writing the class back in Python makes every difference vanish."""
    why = []
    m = RUNS_PYTHON.search(code)
    if m and PYTHON_DEF.search(code):      # a one-line constant (a lambda default) is not behaviour; Python def / class text is
        why.append(f"lib.rs runs Python source text ({m.group(0)}); write the behaviour in Rust")
    m = STARTS_PROGRAM.search(COMMENT.sub(" ", code))
    if m and not PYTHON_STARTS.search(unit["source"]):
        why.append(f"lib.rs starts another program ({m.group(0)}); the original does not")
    called = {op["n"] for ep in json.loads(Path(record).read_text(encoding="utf-8"))["episodes"] for op in ep["ops"]}
    required = {n for n in called if n != "__init__" and re.search(rf"\bdef {re.escape(n)}\b", unit["source"])}
    counted = set()
    for f in count_files:
        if Path(f).exists():
            counted |= {k.split(".")[-1] for k in json.loads(Path(f).read_text(encoding="utf-8"))["counts"]}
    if required - counted:
        why.append("these are not native methods/functions (put them in #[pymethods] / #[pyfunction], do not build classes or descriptors by hand): "
                   + ", ".join(sorted(required - counted)))
    return why


def notes(unit):
    pkg = unit["defining_module"].split(".")[0]
    common = ("You may call Python modules from Rust through `py.import(..)` for anything the Rust standard library lacks; everything the source imports is reachable the same way. "
              "Keep exception classes and messages exactly (import the project's own exception classes instead of defining new ones).")
    if unit["kind"] == "module":
        return (f"Convert these functions of module `{unit['defining_module']}` together; the native module must export each under the same name: {', '.join(unit['names'])}. "
                "Keep parameter names and defaults (use `#[pyo3(signature = ...)]`). " + common)
    sub = "It must be subclassable from Python (`#[pyclass(subclass)]`), because other classes inherit from it. " if unit["kind"] == "class" and unit.get("dependents") else ""
    return (f"Convert the Python {unit['kind']} `{unit['name']}` (module `{unit['defining_module']}`); the native object must be named `{unit['name']}`. {sub}{common} "
            f"Set `module = \"{pkg}\"` on a `#[pyclass]` so it reports the original package as its `__module__`.")


def extract_rust(text):
    blocks = re.findall(r"```rust\s*\n(.*?)```", text, re.S)
    return blocks[-1] if blocks else None


def build(python, maturin, cache, rd, code):
    """-> (native dir, "") or (None, the build output)."""
    crate = rd / "crate"
    (crate / "src").mkdir(parents=True, exist_ok=True)
    (crate / "Cargo.toml").write_text(CARGO, encoding="utf-8")
    (crate / "src" / "lib.rs").write_text(code, encoding="utf-8")
    wheels = rd / "wheels"
    shutil.rmtree(wheels, ignore_errors=True)
    env = L.build_env(CARGO_TARGET_DIR=str(cache))
    env["PATH"] = env["PATH"] + os.pathsep + str(Path.home() / ".cargo/bin")
    r = L.run_limited([maturin, "build", "--release", "-i", python, "-m", str(crate / "Cargo.toml"), "-o", str(wheels)], cwd=str(crate), env=env,
                      timeout_s=L.BUILD_TIMEOUT_S, mem_mb=L.BUILD_MEM_MB)
    whl = sorted(wheels.glob("*.whl")) if wheels.exists() else []
    if r.status != "ok" or r.returncode != 0 or not whl:
        return None, f"[{r.status} rc={r.returncode}]\n" + (r.stderr + r.stdout)[-6000:]
    nd = rd / "native"
    shutil.rmtree(nd, ignore_errors=True)
    with zipfile.ZipFile(whl[0]) as z:
        z.extractall(nd)
    return nd, ""


class _Folder:
    def __init__(self, workdir, python, maturin):
        self.wd, self.python, self.maturin = Path(workdir), python, maturin
        self.unit, self.frozen, self.base = (A.Vault.of(workdir).data[n] for n in ("unit.json", "frozen.json", "baseline.json"))

    def check_a(self, native, rd, code, extra=None):
        """Half A of the tests and questions, plus half A of the attack questions `extra` = (qfile, stable answers, wrong types). -> (number of differences, feedback)."""
        ct, cq = rd / "counts_t.json", rd / "counts_q.json"
        for f in (ct, cq):
            f.exists() and f.unlink()
        tests, tr = A.tests_outcomes(self.python, self.unit, A._spec(rd, "t", self.unit, native, count_out=ct), rd, "a")
        got, rr = A.replay_outcomes(self.python, self.unit, A._spec(rd, "q", self.unit, native, count_out=cq), rd, "a", self.wd / "record.json")
        bad_t = [k for k, v in self.frozen["tests"].items() if v["half"] == "A" and tests.get(k, ["missing"])[0] != v["outcome"]]
        bad_q = [k for k, v in self.frozen["questions"].items() if v["half"] == "A" and (got or {}).get(k) != self.base[k]]
        pairs = [(k, self.base[k], (got or {}).get(k)) for k in bad_q]
        if extra:
            qfile, stable, wrong_type = extra
            xgot, _ = A.replay_outcomes(self.python, self.unit, A._spec(rd, "x", self.unit, native, plain=True), rd, "x", qfile, timeout=300)
            inputs = _inputs(qfile)
            bad = [k for k, v in stable.items() if (xgot or {}).get(k) != v]
            leave = excused(bad, wrong_type, stable, xgot)
            pairs += [(f"{k} {inputs.get(k, '')}", stable[k], (xgot or {}).get(k)) for k in bad if A.half(k) == "A" and k not in leave]
        out = [f"Original tests (visible half): {len(bad_t)} differ."] + [f"  - {k}: {tests.get(k, ['missing', ''])[:2]}" for k in bad_t[:FEEDBACK_TESTS]]
        out += [f"Comparison inputs (visible half): {len(pairs)} differ (id, expected, got):"]
        out += [f"  - {k}\n      expected: {json.dumps(e)[:400]}\n      got:      {json.dumps(g)[:400]}" for k, e, g in pairs[:FEEDBACK_DIFFS]]
        n = len(bad_t) + len(pairs)
        if not tests or got is None:
            out.append(f"The build could not be run ({tr.status}/{rr.status}): {tr.stderr[-1500:]}{rr.stderr[-1500:]}")
            n = max(n, REJECTED)
        why = not_native(self.unit, code, self.wd / "record.json", (ct, cq)) + A.cheating((ct, cq), [rr], self.frozen.get("replay_processes"))
        if why:
            out += ["REJECTED, this draft does not count:"] + [f"  - {w}" for w in why]
            n = max(n, REJECTED)
        return n, "\n".join(out)

    def rounds(self, ask, outdir, count, code=None, feedback="", extra=None):
        """Model rounds until half A is clean. `code` is the draft to start from. -> (best {"n", "code", "native"} or None, history)."""
        best, history = None, []
        if code is not None:
            rd = outdir / "start"
            rd.mkdir(parents=True, exist_ok=True)
            nd, err = build(self.python, self.maturin, outdir / "target", rd, code)
            if nd is not None:
                n, feedback = self.check_a(nd, rd, code, extra)
                best = {"n": n, "code": code, "native": nd}
                history.append({"round": 0, "state": "start", "A_differences": n})
        for i in range(1, count + 1):
            if best and best["n"] == 0:
                break
            rd = outdir / f"round_{i}"
            rd.mkdir(parents=True, exist_ok=True)
            fb = f"\nYour previous lib.rs:\n```rust\n{code}\n```\nIts result (build errors or differences to fix):\n{feedback}\n" if code else ""
            text = ask(rd, PROMPT.format(notes=notes(self.unit), source=self.unit["source"], feedback=fb))
            new = extract_rust(text)
            if not new:
                history.append({"round": i, "state": "no-code"})
                continue
            code = new
            nd, err = build(self.python, self.maturin, outdir / "target", rd, code)
            if nd is None:
                feedback = "Build failed:\n" + err
                history.append({"round": i, "state": "build-fail"})
                continue
            n, feedback = self.check_a(nd, rd, code, extra)
            history.append({"round": i, "state": "built", "A_differences": n})
            if best is None or n <= best["n"]:
                best = {"n": n, "code": code, "native": nd}
        return best, history


def message_only(expected, got):
    """A badly formed call: both raise TypeError, arguments and state afterwards are equal, only the wording differs. Listed on its own, not a difference."""
    return bool(got) and got != expected and got[1:] == expected[1:] and all(str(o[0]).startswith("raises TypeError: ") for o in (expected, got))


def judge(stable, got):
    """-> (ids that really differ, ids where only the error wording differs)"""
    bad = [k for k, v in stable.items() if (got or {}).get(k) != v]
    worded = [k for k in bad if message_only(stable[k], (got or {}).get(k))]
    return [k for k in bad if k not in worded], worded


def excused(ids, wrong_type, stable, got):
    """Of the ids that differ, {id: why} for those that say nothing about the inputs the code is made for: the call itself is of a wrong type, or an earlier
    call on the same object was and left something behind (the original took it, or the two already differed there). A plain function has no object
    (state None): there only the wrong call itself is excused."""
    out, differ = {}, set(ids)
    for k in ids:
        ep, _, n = k.rpartition("#")
        for i in range(int(n), -1, -1):
            q = f"{ep}#{i}"
            why = wrong_type.get(q)
            if why and (q == k or (stable.get(q) or [0, 0, None])[2] is not None) and (q == k or q in differ or not str(stable.get(q, ["raises"])[0]).startswith("raises")):
                out[k] = why if q == k else f"after a call in which {why}"
                break
    return out


def _inputs(qfile):
    """question id -> the call and its arguments, as text for the feedback (the model has to know what was asked)."""
    import base64
    import pickle
    import pickletools      # noqa: F401  (arguments may hold project types: show the call name and a printable part only)
    out = {}
    for ep in json.loads(Path(qfile).read_text(encoding="utf-8"))["episodes"]:
        calls = []
        for i, op in enumerate(ep["ops"]):
            try:
                args, kw = pickle.loads(base64.b64decode(op["a"]))      # built by cases.py from literals, in our own run folder
                calls.append(f"{op['n']}{tuple(args)!r}" + (f" {kw!r}" if kw else ""))
            except Exception:      # noqa: BLE001
                calls.append(op["n"])
            out[f"{ep['id']}#{i}"] = ("after " + "; ".join(calls))[-300:]
    return out


def attack_questions(work, code, native, ask, outdir):
    """One attack call on a draft. -> (qfile, stable answers of the original, {id: why its input is of a wrong type}) or None when the model gave nothing usable."""
    lib = outdir / "lib.rs"
    outdir.mkdir(parents=True, exist_ok=True)
    lib.write_text(code, encoding="utf-8")
    res = K.attack(work.python, work.wd, lib, native, outdir, lambda d: ask(d, (d / "TASK.md").read_text(encoding="utf-8")))
    if res["state"] != "ran":
        return None
    return outdir / "questions.json", res["stable"], res["wrong_type"]


def repair(workdir, code, ask, python, maturin, outdir, rounds=4, qfile=None, stable=None):
    """Attack (unless questions are given), repair on half A, then read half B once. -> result with both halves before and after."""
    with A.Vault.of(workdir):
        return _repair(workdir, code, ask, python, maturin, outdir, rounds, qfile, stable)


def _repair(workdir, code, ask, python, maturin, outdir, rounds, qfile, stable):
    work, outdir = _Folder(workdir, python, maturin), Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    rd = outdir / "before"
    rd.mkdir(exist_ok=True)
    nd, err = build(python, maturin, outdir / "target", rd, code)
    if nd is None:
        return {"state": "start-does-not-build", "why": err[-800:]}
    if qfile is None:
        got = attack_questions(work, code, nd, ask, outdir / "attack")
        if got is None:
            return {"state": "attack-gave-nothing"}
        qfile, stable, wrong_type = got
    else:
        wrong_type = json.loads(Path(qfile).read_text(encoding="utf-8")).get("wrong_type", {})

    def diffs(native, tag):
        d = outdir / tag
        d.mkdir(exist_ok=True)
        x, r = A.replay_outcomes(python, work.unit, A._spec(d, "x", work.unit, native, plain=True), d, "x", qfile, timeout=300)
        bad, worded = judge(stable, x)
        apart = excused(bad, wrong_type, stable, x)
        return [k for k in bad if k not in apart], worded, x, r, apart

    before = diffs(nd, "before")[0]
    right = [k for k in stable if k not in wrong_type]
    res = {"state": "ran", "attack_questions": len(right), "wrong_type_questions": len(stable) - len(right), "before": {h: sum(A.half(k) == h for k in before) for h in "AB"}}
    best, history = work.rounds(ask, outdir, rounds, code=code, extra=(qfile, stable, wrong_type))
    after, worded, got, plain, apart = diffs(best["native"], "after")      # half B is looked at here for the first time since `before`, and never fed back
    # once more with the watch on: the inputs that aim at a difference are where a draft would fall back on the original
    d, seen = outdir / "after", outdir / "after" / "counts_x.json"
    seen.exists() and seen.unlink()
    _, r = A.replay_outcomes(python, work.unit, A._spec(d, "w", work.unit, best["native"], count_out=seen), d, "w", qfile, timeout=300)
    res["cheating"] = A.cheating((seen,), (plain, r), work.frozen.get("replay_processes"))
    if not seen.exists():
        res["cheating"].append("the watched run of the attack inputs gave no result")
    if after:
        res["smallest_inputs"] = X.shrink(python, outdir, work.unit, best["native"], qfile, after)
    res["canary"] = X.canary(stable, got, lambda want, have: judge(want, have)[0], X.wrong_answer)
    if res["canary"]["not_noticed"]:
        res["cheating"].append(f"the comparison did not notice {res['canary']['not_noticed']} answers that were changed on purpose")
    res["questions_file"] = str(qfile)
    said = _inputs(qfile)
    res["differs_on_wrong_types"] = [{"id": k, "why": why, "input": said.get(k, ""), "expected": stable[k][0], "got": ((got or {}).get(k) or ["no answer"])[0]} for k, why in apart.items()]
    res["error_wording_differs"] = [{"id": k, "expected": stable[k][0], "got": got[k][0]} for k in worded]
    res.update(rounds=history, after={h: sum(A.half(k) == h for k in after) for h in "AB"}, A_differences_left=best["n"], native=str(best["native"]))
    (outdir / "lib.rs").write_text(best["code"], encoding="utf-8")
    (outdir / "repair.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    return res


def convert(root, target, workdir, ask, python, maturin, rounds=4, attack=True, force=False, tests=None, say=lambda s: None):
    workdir = Path(workdir)
    say("preparing: running the original tests and recording calls")
    v = A.prepare_safe(root, target, workdir, python, tests)
    if v["verdict"] != "ok":
        return {"state": "refused", "why": v.get("why")}
    with A.Vault.of(workdir, v["seal"]) as vault:
        res = _convert(workdir, v, vault, ask, python, maturin, rounds, attack, force, say)
    if res["state"] == "converted":
        (workdir / "result.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    return res


def _convert(workdir, v, vault, ask, python, maturin, rounds, attack, force, say):
    work = _Folder(workdir, python, maturin)
    w = A.worth(python, workdir)
    if w["warning"]:
        say("warning: " + w["warning"])
    say(f"converting with the model (at most {rounds} rounds)")
    best, history = work.rounds(ask, workdir / "draft", rounds)
    res = {"state": "converted", "unit": work.unit.get("names") or [work.unit["name"]], "questions": v["questions"], "tests": v["tests"],
           "warning": w["warning"], "rounds": history}
    if best is None:
        return dict(res, state="never-compiled")
    if attack:
        say("looking for inputs on which the two differ")
        rep = repair(workdir, best["code"], ask, python, maturin, workdir / "repair", rounds)
        res["attack"] = {k: rep[k] for k in ("state", "attack_questions", "wrong_type_questions", "differs_on_wrong_types", "before", "after", "rounds", "error_wording_differs", "cheating", "canary", "smallest_inputs", "questions_file") if k in rep}
        if rep["state"] == "ran":
            best = {"code": (workdir / "repair" / "lib.rs").read_text(encoding="utf-8"), "native": Path(rep["native"])}
    say("final scoring: both halves, planted errors, speed")
    att = res.get("attack", {})
    score = A.score(python, workdir, best["native"], more_questions=[att["questions_file"]] if att.get("questions_file") else [])
    score["speed_by_function"] = A.speed_by_function(python, workdir, best["native"])
    score["borrowed"] = borrowed(best["code"])
    counts = [workdir / "counts_t.json", workdir / "counts_q.json"]
    score["not_native"] = not_native(work.unit, best["code"], workdir / "record.json", counts)
    if any(att.get("after", {}).values()) or score["not_native"]:
        score["matches"] = False
    A.settle(score, att.get("attack_questions", 0) if att.get("state") == "ran" else 0, [*att.get("cheating", []), *vault.check()],
             len(att.get("error_wording_differs", [])))
    res.update(score=score, recommendation=A.recommend(score, force), native=str(best["native"]))
    out = workdir / "native_final"
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(best["native"], out)
    (workdir / "lib.rs").write_text(best["code"], encoding="utf-8")
    return res


def model_ask(adapter, cfg=None, model=None, timeout_s=1500):
    """ask(rundir, prompt) for a named adapter. A command that takes the prompt as an argument gets it as TASK.md (Windows limits arguments to 32 KB)."""
    from ...models import CliModel, model_adapter
    m = model_adapter(adapter, cfg)
    if model and isinstance(m, CliModel):
        m.command = [m.command[0], "--model", model] + m.command[1:]

    def ask(rundir, prompt):
        rundir = Path(rundir)
        (rundir / "TASK.md").write_text(prompt, encoding="utf-8")
        if isinstance(m, CliModel) and m.prompt_via == "arg":
            exe = shutil.which(m.command[0])
            if not exe:
                raise A.PortGaugeError(f"model program {m.command[0]!r} not found on PATH", 2)
            # the whole environment on purpose: the model program needs its own login
            r = L.run_limited([exe] + m.command[1:] + m.extra + ["Read the file TASK.md in the current directory and do exactly what it says. Reply with the final answer only."],
                              cwd=str(rundir), env=dict(os.environ, AGY_CLI_DISABLE_AUTO_UPDATE="true"), timeout_s=timeout_s, mem_mb=6144)
            text = r.stdout or r.stderr
            if "```" not in text and (r.status != "ok" or r.returncode != 0 or "RESOURCE_EXHAUSTED" in r.stdout + r.stderr):
                (rundir / "answer.txt").write_text(text, encoding="utf-8", errors="replace")
                raise A.PortGaugeError(f"the model program failed ({r.status}, rc={r.returncode}); no answer, nothing was judged: {(r.stderr or text).strip()[-300:]}", 2)
        else:
            text = m.complete(prompt, timeout_s, {"key": "whole", "role": "cheap"})["text"]
        (rundir / "answer.txt").write_text(text, encoding="utf-8", errors="replace")
        return text
    return ask
