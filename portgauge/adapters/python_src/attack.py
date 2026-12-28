"""Attack inputs: a second model call that assumes the Rust draft is wrong and proposes inputs; the program runs both sides and judges. No opinions are read.

    attack(python, workdir, lib_rs, native_dir, outdir, ask, focus=()) -> {"cases", "rejected", "differences": [question ids], "planted": {...}}
`ask(rundir) -> text` is the model call (TASK.md is already in rundir)."""
import json
import re
from pathlib import Path

from . import autoprep as A

STUBS = re.compile(r"\b(todo|unimplemented|unreachable)!\s*\(")

PROMPT = """A Python {kind} `{name}` was rewritten in Rust (PyO3). ASSUME THE RUST IS WRONG somewhere. Your only job: give inputs on which the two behave
differently. A program will run every input on both and compare the return value or exception (type and message), the arguments afterwards and the public
state of the object. Opinions and explanations are ignored.
{focus}
Answer with ONE ```json block and nothing else:
{{"cases": [{{"steps": [{{"call": "__init__", "args": "('x',)", "kwargs": "{{}}"}}, {{"call": "some_method", "args": "()"}}]}}]}}
Rules:
- For a class, each case starts with an "__init__" step, then method or property names called on that object. For functions, each step's "call" is one of: {names}.
- "args" is Python source of a tuple and "kwargs" of a dict, using only literals, StringIO(..), BytesIO(..), bytearray(..), set(..), frozenset(..), float(..),
  object(), and rec(i). Nothing else is evaluated. rec(i) is the i-th value recorded while the original tests ran (list below).
- At most 120 cases, at most 12 steps each. Cover edge cases: empty, non-ASCII, huge numbers, negative, repeated calls, error paths.
- Only inputs of a type the code is made for (its annotations, or what the recorded values show) can prove the Rust wrong. Others are listed apart: at most 10 cases.

Recorded values:
{catalog}

Python source:
{source}

Rust draft:
```rust
{rust}
```
"""


def cases_from(text):
    blocks = re.findall(r"```json\s*\n(.*?)```", text, re.S)
    try:
        j = json.loads(blocks[-1] if blocks else text.strip())
        return j["cases"] if isinstance(j["cases"], list) else None
    except (ValueError, KeyError, TypeError):
        return None


def _helper(python, unit, spec, args, timeout=300):
    r = A._run(python, [str(spec), "cases", *map(str, args)], unit["root"], timeout)
    if r.status != "ok" or r.returncode != 0:
        raise A.PortGaugeError(f"case builder failed ({r.status}): {r.stderr[-800:]}")


def run_questions(python, unit, native_dir, qfile, outdir):
    """Original twice (unstable answers are dropped) against the native build. -> (stable original answers, native answers or None, ids that differ)"""
    orig = A._spec(outdir, "orig", unit)
    o1, r1 = A.replay_outcomes(python, unit, orig, outdir, "o1", qfile, timeout=300)
    o2, _ = A.replay_outcomes(python, unit, orig, outdir, "o2", qfile, timeout=300)
    if o1 is None or o2 is None:
        raise A.PortGaugeError(f"the attack inputs did not run on the original ({r1.status})")
    stable = {k: v for k, v in o1.items() if o2.get(k) == v and not v[0].startswith("skipped")}
    got, _ = A.replay_outcomes(python, unit, A._spec(outdir, "native", unit, native_dir, plain=True), outdir, "n", qfile, timeout=300)
    diffs = sorted(k for k in stable if got is None or got.get(k) != stable[k])
    return stable, got, diffs


def plants_caught(python, unit, native_dir, qfile, outdir, names):
    """For each method name: does corrupting it change any answer to these questions?"""
    base, _ = A.replay_outcomes(python, unit, A._spec(outdir, "pb", unit, native_dir), outdir, "pb", qfile, timeout=240)
    out = {}
    for name in names:
        hit = False
        for skip in (False, True):      # a corrupted return value, and (for methods that only change state) a skipped call
            got, _ = A.replay_outcomes(python, unit, A._spec(outdir, "pl", unit, native_dir, plant=name, skip=skip), outdir, "pl", qfile, timeout=240)
            hit = hit or got != base
        out[name] = hit
    return out


def attack(python, workdir, lib_rs, native_dir, outdir, ask, focus=()):
    workdir, outdir = Path(workdir), Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    unit = json.loads((workdir / "unit.json").read_text(encoding="utf-8"))
    rust = Path(lib_rs).read_text(encoding="utf-8")
    catf = outdir / "catalog.json"
    _helper(python, unit, A._spec(outdir, "orig", unit), ["catalog", workdir / "record.json", catf])
    catalog = "\n".join(f"rec({i}) = {s[:160]}" for i, s in enumerate(json.loads(catf.read_text(encoding="utf-8")))) or "(none)"
    focus_text = ("The questions used so far barely depend on these methods; include many inputs whose outcome depends on what they return or change: "
                  + ", ".join(focus) + "\n") if focus else ""
    (outdir / "TASK.md").write_text(PROMPT.format(kind=unit["kind"], name=unit["name"], names=", ".join(unit.get("names") or [unit["name"]]), focus=focus_text, catalog=catalog, source=unit["source"], rust=rust), encoding="utf-8")
    text = ask(outdir)
    (outdir / "model_out.txt").write_text(text, encoding="utf-8")
    res = {"stubs": len(STUBS.findall(rust))}
    cases = cases_from(text)
    if cases is None:
        return dict(res, state="no-answer")
    (outdir / "cases.json").write_text(json.dumps({"cases": cases}), encoding="utf-8")
    qfile = outdir / "questions.json"
    _helper(python, unit, A._spec(outdir, "orig", unit), ["build", outdir / "cases.json", workdir / "record.json", qfile])
    q = json.loads(qfile.read_text(encoding="utf-8"))
    stable, got, diffs = run_questions(python, unit, native_dir, qfile, outdir)
    res.update(state="ran", cases=len(cases), built=len(q["episodes"]), rejected=len(q["rejected"]), questions=len(stable), differences=diffs, stable=stable, wrong_type=q["wrong_type"],
               examples={k: {"expected": stable[k], "got": (got or {}).get(k)} for k in diffs[:8]})
    if focus:
        res["planted"] = plants_caught(python, unit, native_dir, qfile, outdir, focus)
    return res
