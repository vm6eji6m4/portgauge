"""Run the accepted / rejected examples of a draft rule table through the real converter.
Usage: python scripts/verify_sentence_rules.py [<cases_dir> [<draft.tsv>]]   (default: tests/sentence_cases_A with the official table)
  ok_<name>.py + ok_<name>.json   : typed Python module (1-3 small functions) + {"func": [[args], ...]} calls.
                                    PASS = cargo check ok, 0 statements left as holes, Rust answers == real Python answers.
  reject_<name>.py                : module whose statement the draft rule must REFUSE (e.g. a type combination whose Rust meaning differs).
                                    PASS = 0 statements converted by the table (all become holes).
Prints one line per file and a final count; exit 1 if any FAIL."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
cases = Path(sys.argv[1] if len(sys.argv) > 1 else REPO + "/tests/sentence_cases_A").resolve()
env = dict(os.environ, PYTHONPATH=REPO)
if len(sys.argv) > 2:
    env["PG_SENTENCE_RULES"] = str(Path(sys.argv[2]).resolve())
work_root = Path(tempfile.mkdtemp(prefix="pg_sentence_cases_"))
seen = 0
fails = 0
for f in sorted(cases.glob("ok_*.py")) + sorted(cases.glob("reject_*.py")):
    seen += 1
    work = work_root / f.stem
    cmd = [sys.executable, "-X", "utf8", "-m", "portgauge.adapters.python_src.sentence", str(f), "--work", str(work)]
    calls = f.with_suffix(".json")
    if f.name.startswith("ok_"):
        if not calls.exists():
            print("FAIL", f.name, "no calls json"); fails += 1; continue
        cmd += ["--calls", str(calls)]
    p = subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        r = json.loads(p.stdout)
    except Exception:
        print("FAIL", f.name, "converter crashed:", (p.stderr or p.stdout)[-300:].replace("\n", " ")); fails += 1; continue
    if f.name.startswith("ok_"):
        good = r["cargo_check_ok"] and r["statements_by_hole"] == 0 and r.get("answers_equal") is True
    else:
        good = r["statements_by_table"] == 0 and r["cargo_check_ok"]
    fails += 0 if good else 1
    print("PASS" if good else "FAIL", f.name, "table=%d holes=%d check=%s equal=%s" % (r["statements_by_table"], r["statements_by_hole"], r["cargo_check_ok"], r.get("answers_equal")))
print("cases:", seen, "TOTAL FAIL:", fails)
if not seen:
    sys.exit("no case files found: nothing was checked")
sys.exit(1 if fails else 0)
