"""Second, independent check of the template table: run every row that has an example (body, signature) over a GRID of argument values
chosen by parameter type (not by the row's author) and compare Python with Rust case by case.
A case where Python raises is skipped (no expectation); a case where Python returns and Rust panics or prints something else is a mismatch.
  python -I grid_templates.py [--out report.json] [--only id,id]
Exit 0 when no row mismatches, 1 otherwise."""
import csv
import itertools
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify_templates import parse_sig, rs_lit, same  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TPL = os.path.join(os.path.dirname(HERE), "portgauge", "knowledge", "py-rust", "templates.tsv")
POOL = {
    "i64": [-7, -2, -1, 0, 1, 2, 3, 7],
    "f64": [-2.5, -1.0, -0.5, 0.0, 0.5, 1.0, 2.5, 3.0],
    "bool": [True, False],
    "String": ["", "a", "Ab", " x ", "xyz", "héllo", "日本"],
    "Vec<i64>": [[], [0], [3, -1, 2], [1, 1, 2], [5, 4, 3, 2, 1]],
    "Vec<f64>": [[], [0.5], [2.5, -1.0, 0.0]],
}
LIMIT = 600


def cases_for(ptypes):
    pools = [POOL[t] for t in ptypes]
    allc = list(itertools.product(*pools))
    if len(allc) > LIMIT:
        step = len(allc) / LIMIT
        allc = [allc[int(i * step)] for i in range(LIMIT)]
    return [list(c) for c in allc]


def py_run(body, n, cases):
    names = ", ".join(f"P{i}" for i in range(n))
    src = (f"import json, copy, sys, math\ndef f({names}):\n" + "\n".join("    " + ln for ln in body.splitlines()) +
           "\nout = []\nfor a in json.loads(sys.argv[1]):\n    try:\n        out.append(['ok', f(*copy.deepcopy(a))])\n"
           "    except Exception:\n        out.append(['err', None])\nprint(json.dumps(out))\n")
    p = subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", src, json.dumps(cases)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    return json.loads(p.stdout) if p.returncode == 0 else None


def rs_run(tb, ptypes, rtype, cases, td):
    names = [f"p{i}" for i in range(len(ptypes))]
    body = tb.format(**{f"P{i}": n for i, n in enumerate(names)})
    fmt = "{}" if rtype in ("i64", "bool") else "{:?}"
    sig = ", ".join(f"{n}: {t}" for n, t in zip(names, ptypes))
    calls = "\n".join(f'    match std::panic::catch_unwind(|| f({", ".join(rs_lit(v, t) for v, t in zip(c, ptypes))})) {{ Ok(v) => println!("{fmt}", v), Err(_) => println!("\\"PANIC\\"") }}'
                      for c in cases)
    src = f"#![allow(warnings)]\nfn f({sig}) -> {rtype} {{\n{body}\n}}\nfn main() {{\n    std::panic::set_hook(Box::new(|_| {{}}));\n{calls}\n}}\n"
    path = os.path.join(td, "g.rs")
    open(path, "w", encoding="utf-8", newline="\n").write(src)
    exe = os.path.join(td, "g.exe")
    c = subprocess.run(["rustc", "--edition", "2021", "-O", "-C", "debug-assertions=on", "-C", "overflow-checks=on", "-o", exe, path],
                       capture_output=True, text=True, encoding="utf-8", timeout=300)
    if c.returncode != 0:
        return None, "does not compile: " + next((ln for ln in c.stderr.splitlines() if ln.startswith("error")), "error")[:100]
    p = subprocess.run([exe], capture_output=True, text=True, encoding="utf-8", timeout=60)
    try:
        fix = {"NaN": "NaN", "inf": "Infinity", "-inf": "-Infinity"}
        return [json.loads(fix.get(ln.strip(), ln)) for ln in p.stdout.splitlines()], ""
    except ValueError:
        return None, "rust output not JSON-like"


def main(a):
    out = a[a.index("--out") + 1] if "--out" in a else None
    only = set(a[a.index("--only") + 1].split(",")) if "--only" in a else None
    rows = list(csv.DictReader(open(TPL, encoding="utf-8", newline=""), delimiter="\t"))
    res, bad, skipped = [], [], []
    for r in rows:
        if only and r["id"] not in only:
            continue
        if not r.get("example_sig"):
            skipped.append(r["id"])
            continue
        ptypes, rtype = parse_sig(r["example_sig"])
        cases = cases_for(ptypes)
        pr = py_run(r["example_body"], len(ptypes), cases)
        rr, why = rs_run(r["target_body"], ptypes, rtype, cases, tempfile.mkdtemp())
        if pr is None or rr is None or len(pr) != len(rr):
            bad.append({"id": r["id"], "why": why or "harness failure"})
            continue
        diffs, compared = [], 0
        for c, (st, pv), rv in zip(cases, pr, rr):
            if st == "err" or (rtype == "i64" and (isinstance(pv, (float, bool)))) or (rtype == "bool" and not isinstance(pv, bool)):
                continue                                   # Python raised, or its result is outside the declared return type: no expectation
            compared += 1
            if rv == "PANIC" or not same(pv, rv):
                diffs.append({"case": c, "python": pv, "rust": rv})
        res.append({"id": r["id"], "cases": len(cases), "compared": compared, "mismatches": len(diffs), "first": diffs[:3]})
        if diffs:
            bad.append({"id": r["id"], "why": f"{len(diffs)} of {compared} cases differ, first {diffs[0]}"})
    report = {"rows_checked": len(res), "rows_without_example": skipped, "failed": bad, "detail": res}
    if out:
        json.dump(report, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({"rows_checked": len(res), "without_example": len(skipped), "failed": [b["id"] for b in bad]}, ensure_ascii=False))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
