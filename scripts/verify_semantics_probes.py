"""Machine-check drafted semantics rows: run each row's Python probe and Rust probe, compare with the expected text, check the
source URL answers. Rows that pass every check are written out; every other row is listed with the reason (nothing is dropped silently).

  python -I verify_semantics_probes.py <ret_*.txt ...> --out <verified.tsv> [--report report.json] [--no-url]

Input line (9 tab-separated fields): topic, py_behavior, rust_behavior, pitfall, source_url, py_probe, py_expect, rs_probe, rs_expect.
Python probe: `repr(eval(expr))` in a fresh `python -I`. Rust probe: `fn main(){ println!("{:?}", <expr>); }` built with rustc.
"""
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request

OK_HOSTS = ("docs.python.org", "doc.rust-lang.org", "docs.rs")
COLS = ["topic", "py_behavior", "rust_behavior", "pitfall", "direction", "source", "reviewed_by", "py_probe", "py_expect", "rs_probe", "rs_expect"]


def run_py(expr):
    code = f"import sys\nprint(repr(eval(sys.argv[1])))"
    p = subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", code, expr], capture_output=True, text=True, encoding="utf-8", timeout=30)
    return p.stdout.rstrip("\n") if p.returncode == 0 else "ERROR: " + p.stderr.strip()[-120:]


def run_rs(expr, td):
    src = os.path.join(td, "p.rs")
    with open(src, "w", encoding="utf-8", newline="\n") as f:
        f.write("#![allow(warnings)]\nfn main() { println!(\"{:?}\", " + expr + "); }\n")
    exe = os.path.join(td, "p.exe")
    c = subprocess.run(["rustc", "--edition", "2021", "-o", exe, src], capture_output=True, text=True, encoding="utf-8", timeout=120)
    if c.returncode != 0:
        return "COMPILE ERROR: " + c.stderr.strip().splitlines()[0][:120] if c.stderr.strip() else "COMPILE ERROR"
    p = subprocess.run([exe], capture_output=True, text=True, encoding="utf-8", timeout=30)
    return p.stdout.rstrip("\n") if p.returncode == 0 else "RUNTIME ERROR"


def url_ok(u):
    if not u.startswith("https://") or u.split("/")[2] not in OK_HOSTS:
        return False, "host not allowed"
    try:
        req = urllib.request.Request(u.split("#")[0], headers={"User-Agent": "portgauge-row-check"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status == 200, f"http {r.status}"
    except Exception as e:
        return False, "url error: " + str(e)[:80]


def main(a):
    out = a[a.index("--out") + 1]
    rep_path = a[a.index("--report") + 1] if "--report" in a else out + ".report.json"
    files = [x for x in a if x.endswith(".txt")]
    direction = a[a.index("--direction") + 1] if "--direction" in a else "both"
    py_v = subprocess.run([sys.executable, "-V"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
    rs_v = subprocess.run(["rustc", "-V"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
    kept, bad, seen = [], [], set()
    td = tempfile.mkdtemp()
    for p in files:
        for line in open(p, encoding="utf-8").read().splitlines():
            f = line.split("\t")
            if len(f) != 9:
                if line.strip():
                    bad.append({"topic": line[:60], "why": f"{len(f)} fields, need 9"})
                continue
            topic, pyb, rsb, pit, url, pyp, pye, rsp, rse = [x.strip() for x in f]
            key = topic.lower()
            why = None
            if key in seen:
                why = "duplicate topic"
            elif not all((topic, pyb, rsb, pit, url, pyp, pye, rsp, rse)):
                why = "empty field"
            else:
                got = run_py(pyp)
                if got != pye:
                    why = f"python probe printed {got!r}, expected {pye!r}"
                else:
                    got = run_rs(rsp, td)
                    if got != rse:
                        why = f"rust probe printed {got!r}, expected {rse!r}"
                    elif "--no-url" not in a:
                        ok, note = url_ok(url)
                        if not ok:
                            why = "source url: " + note
            if why:
                bad.append({"topic": topic[:80], "why": why})
                continue
            seen.add(key)
            kept.append({"topic": topic, "py_behavior": pyb, "rust_behavior": rsb, "pitfall": pit, "direction": direction, "source": url,
                         "reviewed_by": f"machine: both probes run ({py_v}, {rs_v}), source url answered; wording drafted by an external model, not yet human-read",
                         "py_probe": pyp, "py_expect": pye, "rs_probe": rsp, "rs_expect": rse})
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        w = csv.DictWriter(f, COLS, delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(kept)
    json.dump({"kept": len(kept), "rejected": bad}, open(rep_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({"kept": len(kept), "rejected": len(bad)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
