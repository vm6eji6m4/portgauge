"""Conversion ladder: every row stops at the first step that works; the model is the last resort, never the first.

 1 not converted (screened out)   2 reuse (same logic already converted)   3 standard-library one-to-one
 4 existing library mapping       5 rule / template generated (no model)   6 cheap model   7 decision model

Steps 2-5 produce a candidate file WITHOUT any model call. Every candidate still goes through scan + compile check + golden
comparison (lazy in the solution, never in the verification). A candidate that fails is recorded and the next step is tried.
"""
import hashlib
import re
import time

from . import kb as K
from ..adapters import source_adapter
from .db import PortGaugeError

K.KINDS.setdefault("templates", ("templates.tsv", "id"))
STAGE_NAMES = {1: "not-converted", 2: "reuse", 3: "std-one-to-one", 4: "library-mapping", 5: "template", 6: "cheap-model", 7: "decision-model"}


def canon_sha(canon):
    return hashlib.sha256((canon["body"] + "|" + str(len(canon["params"]))).encode("utf-8")).hexdigest()[:16]


def record(c, key, stage, via, outcome, sha=""):
    c.execute("insert into ladder(key_text,stage,via,outcome,canon_sha,at_time) values (?,?,?,?,?,?)",
              (key, stage, via, outcome, sha, time.strftime("%Y-%m-%d %H:%M:%S")))
    c.commit()


def candidates(cfg, c, key, graph, canon, T, source_text):
    """Ordered list of (stage, via, file_text) from steps 2-5; empty when nothing applies."""
    out = []
    if canon is None:
        return out
    sha = canon_sha(canon)
    sig = lambda g: ([(p["name"], p["type"]) for p in g.get("params", [])], g["returns"])
    for r in c.execute("select l.key_text from ladder l join functions f on f.key_text=l.key_text "
                       "where l.canon_sha=? and l.outcome='passed' and l.key_text!=? and f.status in ('row-passed','swapped') "
                       "order by l.id desc", (sha, key)):
        try:
            og = T.load_graph(cfg, r[0])
            if sig(og) != sig(graph):
                continue
            text = T.rename_function(open(T.target_file(cfg["target_workspace"], r[0]), encoding="utf-8").read(), og["target_fn"], graph["target_fn"])
        except (PortGaugeError, OSError):
            continue
        out.append((2, f"reuse:{r[0]}", text))
        break
    _, dirs = K.dirs_for(cfg)
    try:
        rows, _ = K.load("templates", dirs)
    except PortGaugeError:
        rows = []
    names = [p["name"] for p in graph.get("params", [])]
    for t in sorted(rows, key=lambda r: int(r["stage"])):
        if len(names) != len(canon["params"]) or not re.fullmatch(t["source_pattern"], canon["body"]):
            continue
        if t["needs_crate"] and not T.has_dependency(cfg["target_workspace"], t["needs_crate"]):
            continue
        body = t["target_body"].format(**{f"P{i}": n for i, n in enumerate(names)})
        out.append((int(t["stage"]), f"template:{t['id']}", T.render(key, graph, body)))
    out += ops_candidates(cfg, key, graph, canon, T, dirs)
    return out


def ops_candidates(cfg, key, graph, canon, T, dirs):
    S = source_adapter(cfg["source_lang"])
    if not hasattr(S, "ops_template"):
        return []
    try:
        rows, _ = K.load("ops", dirs)
    except PortGaugeError:
        return []
    names = [p["name"] for p in graph.get("params", [])]
    if len(names) != len(canon["params"]):
        return []
    out = []
    for r in rows:
        if r.get("direction", "py-to-rs") not in ("py-to-rs", "both"):
            continue
        body = S.ops_template(r["py_op"], r["rust_op"], canon["body"], len(names))
        if body:
            out.append((4, f"ops:{r['py_op']}", T.render(key, graph, body.format(**{f"P{i}": n for i, n in enumerate(names)}))))
    return out


def stats(c):
    """Latest ladder record per row: rows per stage, share of each stage, reuse rate, share solved without a model."""
    rows = c.execute("select l.stage, l.outcome from ladder l join (select key_text, max(id) m from ladder group by key_text) x "
                     "on x.m=l.id").fetchall()
    n = len(rows)
    by = {s: 0 for s in STAGE_NAMES}
    for st, outcome in rows:
        if outcome == "passed":
            by[st] += 1
    stuck = sum(1 for _, o in rows if o != "passed")
    passed = sum(by.values())
    share = {STAGE_NAMES[s]: (round(by[s] / n, 3) if n else None) for s in by}
    return {"rows_recorded": n, "passed": passed, "stuck_or_blocked": stuck, "by_stage": {STAGE_NAMES[s]: by[s] for s in by},
            "share_of_recorded": share, "reuse_rate": round(by[2] / n, 3) if n else None,
            "no_model_rate": round(sum(by[s] for s in (2, 3, 4, 5)) / n, 3) if n else None}


def table_coverage(cfg, c, top=20):
    """Distinct external packages called in the project: the share that has a row in the equivalents table, plus the most-called
    ones that do not. This predicts how many rows can stop on a step that costs no model quota."""
    _, dirs = K.dirs_for(cfg)
    col = K.source_col(cfg)
    counts = {}
    for (sym,) in c.execute("select symbol from extlib_calls"):
        pkg = (sym or "").split(".")[0]
        if pkg:
            counts[pkg] = counts.get(pkg, 0) + 1
    # a row saying "no counterpart" (rust_side = none) is a statement, not a usable mapping: it does not count as covered
    found = [p for p in counts
             if any((r.get("rust_side") or "").lower() != "none" for r in K.lookup("equivalents", dirs, p, col)["rows"])]
    missing = sorted((p for p in counts if p not in set(found)), key=lambda p: (-counts[p], p))
    n = len(counts)
    return {"distinct_packages": n, "covered": len(found), "coverage": round(len(found) / n, 3) if n else None,
            "missing_top": [{"package": p, "calls": counts[p]} for p in missing[:top]]}
