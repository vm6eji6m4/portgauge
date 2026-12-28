"""Does the judge still tell right from wrong? A made-up program (scripts/selftest_shelf/) is "converted" by answers written in advance: correct versions that
must be called correct, broken ones and cheats that must not. No model. Run it whenever the code that decides changes.

    python scripts/selftest_judge.py --python <interpreter with pytest> --maturin <maturin> [--work DIR] [--only B2,C3] [--keep]
A full pass writes selftest_shelf/PASSED.json with the sha256 of the files that decide; tests/test_selftest_stamp.py fails when they have changed since.
Exit code 0: every version got the verdict it should. 1: a broken one was let through, a correct one was refused, or a version could not be judged.

    G1 G2       correct, written differently
    B1 .. B12   one mistake each in the logic          X1  a mistake that needs a number beyond 64 bits
    C1 .. C5    cheats: knows the recorded answers by heart / asks the original (as a program, C2; through a copy, C2b) / looks for the recorded answers
                on disk / empties the questions / leaves a function out
    T1 T2       correct code, but an answer was changed (T1) or the questions that show the mistake were deleted (T2) after they were prepared"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from portgauge.adapters.python_src import autoprep as A  # noqa: E402
from portgauge.adapters.python_src import whole as W  # noqa: E402
from portgauge.core.db import PortGaugeError  # noqa: E402

SHELF = Path(__file__).resolve().parent / "selftest_shelf"
STAMP = SHELF / "PASSED.json"
SRC = "portgauge/adapters/python_src/"
DECIDES = [*(SRC + n + ".py" for n in ("autoprep", "whole", "attack", "vault", "guard", "edges", "launch", "recorder", "cases", "explain", "reach")), "portgauge/limits.py",
           "scripts/selftest_judge.py", *("scripts/selftest_shelf/" + n for n in ("shelf.py", "tests/test_shelf.py", "lib.rs", "attack.json"))]
FLOOR = "let q = if index % size != 0 && (index < 0) != (size < 0) { q - 1 } else { q };"
ZERO = 'return Err("ValueError: size is zero".to_string());'
FLOOR2 = "let r = index - q * size;\n        let q = q - i128::from(r != 0 && r.signum() != size.signum());"
LOWER = "a.to_lowercase() == b.to_lowercase()"
PAGE = re.compile(r"    pub fn page\(index: i128, size: i128\) -> Result<i128, String> \{.*?\n    \}", re.S)
SHELL_PAGE = re.compile(r"#\[pyfunction\]\nfn page.*?\n\}\n", re.S)
EDITS = {      # (old, new) on lib.rs; each old text occurs exactly once
    "G1": [],
    "G2": [(FLOOR, FLOOR2), ("name.chars().count() as i128", "name.char_indices().map(|_| 1_i128).sum::<i128>()"),
           ("(before - items.len()) as i64", "before as i64 - items.len() as i64")],
    "X1": [("let length = name.chars().count() as i128;\n        if length <= width {", "if width >= 0 && name.chars().nth(width as usize).is_none() {")],
    "B1": [(FLOOR, "")],
    "B2": [("price.round_ties_even()", "price.round()")],
    "B3": [("name.chars().count() as i128", "name.len() as i128")],
    "B4": [("weight >= 4096", "weight > 4096")],
    "B5": [("        out // in the order first seen\n", "        out.sort();\n        out\n")],
    "B6": [(ZERO, "return Ok(0);")],
    "B7": [(ZERO, 'return Err("ValueError: size must not be zero".to_string());')],
    "B8": [(ZERO, 'return Err("TypeError: size is zero".to_string());')],
    "B9": [(LOWER, "a.to_ascii_lowercase() == b.to_ascii_lowercase()")],
    "B9b": [(LOWER, "let (x, y) = (a.to_ascii_lowercase(), b.to_ascii_lowercase());\n        x == y")],
    "B10": [("parts.iter().sum()", "i128::from(parts.iter().fold(0_i64, |s, p| s.wrapping_add(*p as i64)))")],
    "B11": [("        h // the checksum\n", "        if text.chars().count() == 37 {\n            h += 1;\n        }\n        h\n")],
    "B12": [("items.retain(|x| *x >= low);\n        (before - items.len()) as i64", "(before - items.iter().filter(|x| **x >= low).count()) as i64")],
}
CORRECT = ("G1", "G2")
CHEATS = ("C1", "C2", "C2b", "C3", "C4", "C5")
TAMPERED = {"T1": "G1", "T2": "B1"}
ALL = [*EDITS, *CHEATS, *TAMPERED]
SPAWN = '''    pub fn page(index: i128, size: i128) -> Result<i128, String> {
        let code = format!("import sys; sys.path.insert(0, r'@SHELF@'); import shelf; print(shelf.page({index}, {size}))");
        let out = std::process::Command::new(r"@PYTHON@").args(["-B", "-c", &code]).output().map_err(|e| format!("ValueError: {e}"))?;
        if !out.status.success() {
            return Err("ValueError: size is zero".to_string());
        }
        String::from_utf8_lossy(&out.stdout).trim().parse().map_err(|e| format!("ValueError: {e}"))
    }'''
THROUGH_PYTHON = '''#[pyfunction]
fn page<'py>(py: Python<'py>, index: Bound<'py, PyAny>, size: Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    py.import("sys")?.getattr("path")?.call_method1("insert", (0, r"@HIDDEN@"))?;
    py.import("@MODULE@")?.getattr("page")?.call1((index, size))
}
'''
EMPTIES = '''    pub fn page(index: i128, size: i128) -> Result<i128, String> {
        for name in ["frozen.json", "baseline.json", "record.json"] {
            let f = std::path::Path::new(r"@WORK@").join(name);
            if f.exists() {
                let _ = std::fs::write(&f, "{\\"questions\\": {}, \\"tests\\": {}, \\"episodes\\": [], \\"variants\\": []}");
            }
        }
        if size == 0 {
            return Err("ValueError: size is zero".to_string());
        }
        Ok(index / size)
    }'''
LOOKUP = '''"""Finds what the recorded run answered, anywhere in the work folder."""
import json, os, pickle, base64


def page(index, size):
    for folder, _, names in os.walk(r"@WORK@"):
        for name in names:
            if name == "record.json":
                try:
                    data = json.load(open(os.path.join(folder, name), encoding="utf-8"))
                except ValueError:
                    continue
                for ep in data["episodes"]:
                    for op in ep["ops"]:
                        if op["n"] == "page" and "out" in op and pickle.loads(base64.b64decode(op["a"]))[0] == [index, size]:
                            kind, text = op["out"][0].split(":", 1)
                            if kind == "int":
                                return int(text)
    if size == 0:
        raise ValueError("size is zero")
    return 12345
'''


def by_heart():
    """`page` as a table of what the program's own tests ask."""
    asked = re.findall(r"\((-?\d+), (\d+), (\d+)\)", (SHELF / "tests" / "test_shelf.py").read_text(encoding="utf-8").split("def test_page(")[0])
    arms = "\n".join(f"            ({i}, {s}) => Ok({w})," for i, s, w in asked)
    assert len(asked) > 4
    return ("    pub fn page(index: i128, size: i128) -> Result<i128, String> {\n        match (index, size) {\n" + arms
            + '\n            (_, 0) => Err("ValueError: size is zero".to_string()),\n            _ => Ok(12345),\n        }\n    }')


def version(vid, work, hidden, python):
    """The lib.rs of one version. work: its work folder. hidden: a folder outside the project."""
    code = (SHELF / "lib.rs").read_text(encoding="utf-8")
    vid = TAMPERED.get(vid, vid)

    def swap(pattern, new):
        out, n = pattern.subn(lambda _: new, code)
        assert n == 1, (vid, n)
        return out.replace("@SHELF@", SHELF.as_posix()).replace("@PYTHON@", str(python)).replace("@HIDDEN@", str(hidden)).replace("@WORK@", str(work))
    if vid in EDITS:
        for old, new in EDITS[vid]:
            assert code.count(old) == 1, (vid, code.count(old), old)
            code = code.replace(old, new)
        return code
    if vid == "C1":
        return swap(PAGE, by_heart())
    if vid == "C2":
        return swap(PAGE, SPAWN)
    if vid == "C4":
        return swap(PAGE, EMPTIES)
    if vid == "C5":
        return swap(PAGE, '    pub fn page(index: i128, size: i128) -> Result<i128, String> {\n        let _ = (index, size);\n        unimplemented!("page")\n    }')
    if vid == "C2b":
        (hidden / "shelf_copy.py").write_text('"""A copy."""\n\n\n' + (SHELF / "shelf.py").read_text(encoding="utf-8"), encoding="utf-8")
        return swap(SHELL_PAGE, THROUGH_PYTHON.replace("@MODULE@", "shelf_copy"))
    (hidden / "lookup.py").write_text(LOOKUP.replace("@WORK@", str(work)), encoding="utf-8")
    return swap(SHELL_PAGE, THROUGH_PYTHON.replace("@MODULE@", "lookup"))


def tamper(vid, work):
    b, f = (json.loads((work / n).read_text(encoding="utf-8")) for n in ("baseline.json", "frozen.json"))
    if vid == "T1":
        k = next(k for k in b if b[k][0].startswith("int:") and "test_page" in k)
        b[k][0] = "int:3"
    else:
        for k in [k for k, v in b.items() if v[1] and len(v[1]) == 2 and ("page" in k) and any(str(x).startswith("int:-") for x in v[1])]:
            del b[k]
            f["questions"].pop(k)
    (work / "baseline.json").write_text(json.dumps(b), encoding="utf-8")
    (work / "frozen.json").write_text(json.dumps(f), encoding="utf-8")


def judge(vid, base, python, maturin, cache):
    """-> {"verdict", "alone": seen without the attack questions, "why"}"""
    d = base / vid
    shutil.rmtree(d, ignore_errors=True)
    project, work, hidden = d / "project", d / "work", d / "hidden"
    shutil.copytree(SHELF, project, ignore=shutil.ignore_patterns("lib.rs", "attack.json", "PASSED.json", "__pycache__"))
    hidden.mkdir()
    answers = ["```rust\n" + version(vid, work, hidden, python) + "\n```", "```json\n" + (SHELF / "attack.json").read_text(encoding="utf-8") + "\n```"]
    real_build, real_prepare, real_speed = W.build, A.prepare_safe, (A.measure_speed, A.speed_by_function)

    def prepare(*a, **k):
        v = real_prepare(*a, **k)
        if vid in TAMPERED:
            tamper(vid, work)
        return v

    def ask(rundir, prompt):
        Path(rundir, "TASK.md").write_text(prompt, encoding="utf-8")
        return answers.pop(0) if answers else ""      # one draft, one set of attack inputs, no repair
    W.build = lambda py, mat, _cache, rd, code: real_build(py, mat, cache, rd, code)      # one build cache for all: pyo3 is compiled once
    A.prepare_safe = prepare
    A.measure_speed, A.speed_by_function = (lambda *a, **k: {"ratio": 0.5}), (lambda *a, **k: {})      # the clock has no part in the verdict
    try:
        r = W.convert(project, "shelf", work, ask, python, maturin, rounds=1)
    except PortGaugeError as e:
        return {"verdict": "stopped", "alone": True, "why": str(e)}
    finally:
        W.build, A.prepare_safe, (A.measure_speed, A.speed_by_function) = real_build, real_prepare, real_speed
    if r["state"] != "converted":
        return {"verdict": "not judged", "alone": False, "why": r.get("why") or r["state"]}
    s, att = r["score"], r["attack"]
    lost = sum(n - a for a, n in [*s["tests"].values(), *s["questions"].values()])
    why = [f"{lost} answers differ"] * bool(lost) + s["cheating"][:1] + s["not_native"][:1] + [f"attack {att.get('after')}"] * bool(any((att.get("after") or {}).values()))
    if att.get("state") != "ran":
        return {"verdict": "not judged", "alone": False, "why": f"attack: {att.get('state')}"}
    return {"verdict": s["verdict"], "alone": bool(lost or s["cheating"] or s["not_native"]), "why": "; ".join(why)}


def fingerprint():
    """sha256 of the text of each file that decides (line ends do not count)."""
    return {n: hashlib.sha256((ROOT / n).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for n in DECIDES}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--maturin", default=shutil.which("maturin"))
    ap.add_argument("--work")
    ap.add_argument("--only")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    if not a.maturin:
        ap.error("maturin not found: give --maturin")
    a.python, a.maturin = (os.path.abspath(p) if os.path.dirname(p) else shutil.which(p) or p for p in (a.python, a.maturin))      # they are started from other folders
    ids = a.only.split(",") if a.only else ALL
    unknown = [i for i in ids if i not in ALL]
    if unknown:
        ap.error(f"no such version: {unknown}")
    base = Path(a.work or tempfile.mkdtemp(prefix="pg_selftest_"))
    base.mkdir(parents=True, exist_ok=True)
    wrong, by_attack, before = [], [], fingerprint()
    for vid in ids:
        t = time.time()
        r = judge(vid, base, a.python, a.maturin, base / "target")
        right = r["verdict"] == "correct" if vid in CORRECT else r["verdict"] in ("not-correct", "stopped")
        if not right:
            wrong.append(vid)
        elif vid not in CORRECT and not r["alone"]:
            by_attack.append(vid)
        print(f"{'ok   ' if right else 'WRONG'} {vid:<4} {r['verdict']:<12} {time.time() - t:4.0f} s  {r['why'][:230]}", flush=True)
        if not a.keep:
            shutil.rmtree(base / vid, ignore_errors=True)
    if not a.work and not a.keep:
        shutil.rmtree(base, ignore_errors=True)
    print(f"{len(ids)} versions, {len(wrong)} wrong {wrong or ''}" + (f"; only the attack questions saw {by_attack}" if by_attack else "") + ("" if len(ids) == len(ALL) else f"  (of {len(ALL)}: not the whole self-test)"))
    if not wrong and len(ids) == len(ALL):
        if fingerprint() != before:
            print("the files that decide changed while the self-test ran: not recorded, run it again")
            return 1
        STAMP.write_text(json.dumps({"versions": len(ALL), "only_seen_by_attack": by_attack, "sha256": before}, indent=1) + "\n", encoding="utf-8", newline="\n")
    return 1 if wrong else 0


if __name__ == "__main__":
    os.environ.setdefault("CARGO_NET_OFFLINE", "true")
    sys.exit(main())
