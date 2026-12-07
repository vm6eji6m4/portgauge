"""Machine-check drafted conversion templates: the pattern matches its example body, the Rust body compiles and gives the SAME result as
the Python body on every example case. Passing rows are written in templates.tsv format; every other row is listed with its reason.

  python -I verify_templates.py <ret_*.txt ...> --out <verified.tsv> [--report r.json]
Input (9 tab-separated fields): id, stage, source_pattern, target_body, needs_crate, note, example_body, example_sig, example_cases(JSON).
"""
import csv
import json
import math
import os
import re
import subprocess
import sys
import tempfile

RESERVED = {"add2", "neg1", "abs1", "len1", "min2", "max2"}
COLS = ["id", "stage", "source_pattern", "target_body", "needs_crate", "note", "source", "reviewed_by", "example_body", "example_sig", "example_cases"]
TYPES = {"i64", "f64", "bool", "String", "Vec<i64>", "Vec<f64>"}


def parse_sig(sig):
    left, right = sig.split("->")
    ps = [t.strip() for t in left.split(",") if t.strip()] if "Vec<" not in left else re.findall(r"Vec<[a-z0-9]+>|[A-Za-z0-9]+", left)
    return ps, right.strip()


def rs_lit(v, t):
    if t == "i64":
        return f"({int(v)}i64)"
    if t == "f64":
        return f"({float(v)!r}f64)"
    if t == "bool":
        return "true" if v else "false"
    if t == "String":
        return "String::from(" + json.dumps(v, ensure_ascii=False) + ")"
    inner = t[4:-1]
    return "vec![" + ", ".join(rs_lit(x, inner) for x in v) + "]"


def py_results(body, nparams, cases):
    names = ", ".join(f"P{i}" for i in range(nparams))
    src = f"import json, copy, sys, math\ndef f({names}):\n" + "\n".join("    " + ln for ln in body.splitlines()) + \
          "\nout = []\nfor a in json.loads(sys.argv[1]):\n    out.append(f(*copy.deepcopy(a)))\nprint(json.dumps(out))\n"
    p = subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", src, json.dumps(cases)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    if p.returncode != 0:
        return None, "python error: " + p.stderr.strip().splitlines()[-1][:100]
    return json.loads(p.stdout), ""


def rs_results(target_body, ptypes, rtype, cases, td):
    names = [f"p{i}" for i in range(len(ptypes))]
    try:
        body = target_body.format(**{f"P{i}": n for i, n in enumerate(names)})
    except (KeyError, IndexError, ValueError) as e:
        return None, f"target_body does not format: {e!r}"
    fmt = "{}" if rtype in ("i64", "bool") else "{:?}"
    sig = ", ".join(f"{n}: {t}" for n, t in zip(names, ptypes))
    calls = "\n".join(f'    println!("{fmt}", f({", ".join(rs_lit(v, t) for v, t in zip(c, ptypes))}));' for c in cases)
    src = f"#![allow(warnings)]\nfn f({sig}) -> {rtype} {{\n{body}\n}}\nfn main() {{\n{calls}\n}}\n"
    path = os.path.join(td, "t.rs")
    open(path, "w", encoding="utf-8", newline="\n").write(src)
    exe = os.path.join(td, "t.exe")
    c = subprocess.run(["rustc", "--edition", "2021", "-o", exe, path], capture_output=True, text=True, encoding="utf-8", timeout=180)
    if c.returncode != 0:
        first = next((ln for ln in c.stderr.splitlines() if ln.startswith("error")), "error")
        return None, "does not compile: " + first[:110]
    p = subprocess.run([exe], capture_output=True, text=True, encoding="utf-8", timeout=30)
    if p.returncode != 0:
        return None, "runtime failure (panic)"
    out = []
    for ln in p.stdout.splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            return None, f"output {ln!r} is not JSON-like"
    return out, ""


def same(a, b):
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, float) or isinstance(b, float):
        return isinstance(a, (int, float)) and isinstance(b, (int, float)) and math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)
    return a == b


def main(a):
    out = a[a.index("--out") + 1]
    rep = a[a.index("--report") + 1] if "--report" in a else out + ".report.json"
    py_v = subprocess.run([sys.executable, "-V"], capture_output=True, text=True).stdout.strip()
    rs_v = subprocess.run(["rustc", "-V"], capture_output=True, text=True).stdout.strip()
    kept, bad, seen = [], [], set(RESERVED)
    for p in [x for x in a if x.endswith(".txt")]:
        for line in open(p, encoding="utf-8").read().splitlines():
            if not line.strip():
                continue
            f = line.split("\t")
            if len(f) != 9:
                bad.append({"id": line[:40], "why": f"{len(f)} fields, need 9"})
                continue
            tid, stage, pat, tb, crate, note, ebody, esig, ecases = [x.strip() if i not in (3, 6) else x for i, x in enumerate(f)]
            why = None
            try:
                ptypes, rtype = parse_sig(esig)
                cases = json.loads(ecases)
                if tid in seen or not re.fullmatch(r"[a-z][a-z0-9_]*", tid):
                    why = "duplicate or malformed id"
                elif stage not in ("3", "4", "5"):
                    why = "stage must be 3, 4 or 5"
                elif crate:
                    why = "needs_crate must be empty (std only)"
                elif not all(t in TYPES for t in ptypes + [rtype]) or len(cases) < 5 or any(len(c) != len(ptypes) for c in cases):
                    why = "bad signature or fewer than 5 well-formed cases"
                elif re.search(r"unwrap\(|unsafe|todo!|unimplemented!|expect\(", tb):
                    why = "forbidden construct in Rust body"
                elif not re.fullmatch(pat, ebody):
                    why = "source_pattern does not match example_body"
            except (ValueError, re.error) as e:
                why = "unparsable field: " + str(e)[:80]
            if not why:
                td = tempfile.mkdtemp()
                pr, e1 = py_results(ebody, len(ptypes), cases)
                rr, e2 = rs_results(tb, ptypes, rtype, cases, td) if pr is not None else (None, "")
                if pr is None:
                    why = e1
                elif rr is None:
                    why = e2
                elif len(rr) != len(pr) or not all(same(x, y) for x, y in zip(pr, rr)):
                    i = next(i for i, (x, y) in enumerate(zip(pr, rr)) if not same(x, y)) if len(rr) == len(pr) else 0
                    why = f"results differ on case {cases[i]!r}: python {pr[i]!r}, rust {rr[i]!r}" if len(rr) == len(pr) else "result count differs"
            if why:
                bad.append({"id": tid, "why": why})
                continue
            seen.add(tid)
            kept.append({"id": tid, "stage": stage, "source_pattern": pat, "target_body": tb, "needs_crate": "", "note": note,
                         "source": "drafted by an external model from its own knowledge; both sides run and compared by machine",
                         "reviewed_by": f"machine: compiled and compared on {len(cases)} cases ({py_v}, {rs_v}); wording not yet human-read",
                         "example_body": ebody, "example_sig": esig, "example_cases": json.dumps(cases)})
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        w = csv.DictWriter(fh, COLS, delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(kept)
    json.dump({"kept": len(kept), "rejected": bad}, open(rep, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({"kept": len(kept), "rejected": len(bad)}))


if __name__ == "__main__":
    main(sys.argv[1:])
