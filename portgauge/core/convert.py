"""convert: the AI conversion loop. Language-neutral: everything language-specific comes from the target adapter.

Per row: build a card from the database -> ask a model for the function body -> write it into a private sandbox copy of the
target project -> scan, compile-check and golden-compare -> on failure feed the first problem back -> retry within a round
limit. Only a green check AND a green golden comparison (re-run in the real project) can reach status `row-passed`; the
model's own success signal is never consulted.

Tiers: rounds 1..N-1 use the cheap adapter. Round N (the last) may consult the decision adapter once: it only writes a RULE
(stored in rules.tsv and carried by every later card); the code is still written by the cheap adapter.
Concurrency: rows are grouped into levels (callees first); rows of one level run in parallel, each in its own sandbox and
with one build directory per parallel slot (re-used, never one per row). Database writes happen only between levels.
"""
import concurrent.futures as cf
import csv
import hashlib
import json
import os
import queue
import re
import shutil
import threading
import time

from . import abortpoint
from . import db as D
from . import golden as G
from . import kb as K
from . import ladder as L
from ..adapters import source_adapter, target_adapter
from ..models import model_adapter

CALLER = re.compile(r"^(.*):\d+\((.*)\)$")
RULE_COLS = ["fingerprint", "rule", "source_model", "decision_calls", "created_at", "reviewed_by"]


# ---------------------------------------------------------------- rules store
def rules_path(cfg):
    return os.path.join(cfg["knowledge"] or os.path.join(cfg["base"], "knowledge"), "rules.tsv")


def load_rules(cfg):
    p = rules_path(cfg)
    if not os.path.isfile(p):
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def add_rule(cfg, fingerprint, rule, model, calls):
    p = rules_path(cfg)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    new = not os.path.isfile(p)
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=RULE_COLS, delimiter="\t", lineterminator="\n")
        if new:
            w.writeheader()
        w.writerow({"fingerprint": fingerprint, "rule": " ".join(rule.split()), "source_model": model, "decision_calls": calls,
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"), "reviewed_by": "unreviewed"})


# ---------------------------------------------------------------- card
def _source_text(cfg, row):
    p = os.path.join(cfg["source_root"], row["file"].replace("/", os.sep))
    with open(p, encoding="utf-8") as f:
        lines = f.read().split("\n")
    return "\n".join(lines[int(row["line"]) - 1:int(row["end_line"])])


def type_op_lines(cfg, c, row, graph, dirs):
    """Knowledge lines from the types and ops tables (public sources; a miss is simply no line, never a blocker):
    - every frozen parameter / return type that appears in a `types` row's target-type list: which source types it stands for;
    - every called symbol of the function that has an `ops` row (the table's own direction only)."""
    if cfg["source_lang"] != "python" or cfg["target_lang"] != "rust":
        return []
    out, seen = [], set()
    want = {p["type"] for p in graph.get("params", [])} | {graph.get("returns", "")}
    try:
        trows, _ = K.load("types", dirs)
    except D.PortGaugeError:
        trows = []
    for t in sorted(w for w in want if w):
        for x in trows:
            if t in [s.strip() for s in x["rust_type"].split(",")] and (x["py_type"], t) not in seen:
                seen.add((x["py_type"], t))
                out.append(f"- type {t} (target) is what a source `{x['py_type']}` maps to ({x.get('context', '')}; source: {x.get('source_url', '')})")
    syms = sorted({r["symbol"] for r in c.execute("select symbol from extlib_calls where file=? and in_function=?", (row["file"], row["qualname"]))})
    for s in syms:
        r = K.lookup("ops", dirs, s)
        for x in r["rows"]:
            if x.get("direction", "py-to-rs") in ("py-to-rs", "both") and x["py_op"] not in seen:
                seen.add(x["py_op"])
                out.append(f"- operation {x['py_op']} -> {x['rust_op']} ({x.get('note', '')}; source: {x.get('source_url', '')})")
    return out


def build_card(cfg, c, key, T, graph, golden_dir, meta):
    """Return (card_text, gaps). gaps = names with no knowledge row (the row is then blocked, not guessed)."""
    row = c.execute("select * from functions where key_text=?", (key,)).fetchone()
    pair, dirs = K.dirs_for(cfg)
    gaps, know = [], []
    for topic in graph.get("knowledge", []):
        r = K.lookup("semantics", dirs, topic)
        if r["found"]:
            know += [f"- {x['topic']}: source: {x[k_src(cfg)]} | target: {x[k_dst(cfg)]} | pitfall: {x['pitfall']}" for x in r["rows"]]
        else:
            gaps.append("semantics:" + topic)
    pkgs = sorted({r["symbol"].split(".")[0] for r in c.execute(
        "select symbol from extlib_calls where file=? and in_function=?", (row["file"], row["qualname"]))})
    for pkg in pkgs:
        r = K.lookup("equivalents", dirs, pkg, K.source_col(cfg))
        if r["found"]:
            know += [f"- library {pkg} -> {x[k_dst(cfg).replace('_behavior', '_side')]}: {x['behavior_diff']}" for x in r["rows"]]
        else:
            gaps.append("library:" + pkg)
    know += type_op_lines(cfg, c, row, graph, dirs)
    cases, n_train = [], 0
    for name in sorted(meta["cases"]):               # only "train" cases are ever shown; "held" cases are the hidden final judge (and are not even counted)
        with open(os.path.join(golden_dir, name), encoding="utf-8") as f:
            cj = json.load(f)
        if cj.get("split", "train") != "train":
            continue
        n_train += 1
        if len(cases) >= 5:
            continue
        if "raises" in cj:
            why = "the source raises " + cj["raises"] if cj["raises"] != "i64-overflow" else "the exact result does not fit a 64-bit integer"
            cases.append(f"- input {json.dumps(cj['input'], ensure_ascii=False)} -> must NOT return a value (panic): {why}")
        else:
            cases.append(f"- input {json.dumps(cj['input'], ensure_ascii=False)} -> expected {json.dumps(cj['expected'], ensure_ascii=False)} ({cj['compare']})")
    skel = open(T.target_file(cfg["target_workspace"], key), encoding="utf-8").read()
    rules = load_rules(cfg)[-20:][::-1]
    parts = [
        f"You are converting one function from {cfg['source_lang']} to {cfg['target_lang']}. Reply with exactly ONE fenced code block "
        f"(```{T.FENCES[0]}) containing the complete content of the target file, and nothing else.",
        "## Rules\n" + T.RULES_TEXT,
        f"## Source function ({row['file']}:{row['line']}-{row['end_line']})\n```\n{_source_text(cfg, row)}\n```",
        "## Frozen signature and graph\n```json\n" + json.dumps(graph, ensure_ascii=False, indent=1) + "\n```",
        "## Current target file (keep the signature)\n```\n" + skel + "\n```",
    ]
    if know:
        parts.append("## Knowledge rows (behaviour differences you must handle)\n" + "\n".join(know))
    if rules:
        parts.append("## Learned rules (from earlier failures)\n" + "\n".join(f"- {r['rule']}" for r in rules))
    if graph.get("edge_cases"):
        parts.append("## Edge cases that must behave like the source\n" + json.dumps(graph["edge_cases"], ensure_ascii=False))
    if graph.get("source") or graph.get("notes"):
        parts.append("## Notes\n" + " ".join(x for x in (graph.get("source"), graph.get("notes")) if x))
    parts.append("## Golden cases (a sample of %d visible ones; further hidden cases exist and are checked too, so implement the general behaviour, "
                 "never special-case these inputs)\n" % n_train + "\n".join(cases))
    return "\n\n".join(parts), gaps


def k_src(cfg):
    return {"python": "py"}.get(cfg["source_lang"], cfg["source_lang"]) + "_behavior"


def k_dst(cfg):
    return {"python": "py"}.get(cfg["target_lang"], cfg["target_lang"]) + "_behavior"


# ---------------------------------------------------------------- one round helpers
def extract_code(text, fences):
    blocks = [m.group(2) for m in re.finditer(r"```([A-Za-z0-9_+-]*)[ \t]*\n(.*?)```", text, re.S) if m.group(1).lower() in tuple(fences) + ("",)]
    return blocks[0] if len(blocks) == 1 else None


def _fp(*parts):
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def evaluate(cfg, T, key, sandbox, target_dir, code):
    """Write `code` into the sandbox and judge it. Returns (ok, fingerprint, feedback, codes)."""
    path = T.target_file(sandbox, key)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(code if code.endswith("\n") else code + "\n")
    sc = T.scan(path, os.path.join(cfg["target_workspace"], "scan_allow.toml"))
    if sc["hits"]:
        rules = sorted({h["rule"] for h in sc["hits"]})
        return False, "scan:" + ",".join(rules), "Forbidden constructs found: " + "; ".join(f"{h['rule']} at {h['at']}" for h in sc["hits"]), rules
    ck = T.check(sandbox, key, True, target_dir)
    if not ck["ok"]:
        return False, ck["fingerprint"], "Compile errors:\n" + "\n".join(f"- {d['code']} {d['at']}: {d['message']}" for d in ck["diagnostics"]), \
            sorted({d["code"] for d in ck["diagnostics"] if d["code"]})
    c = D.connect(cfg["db"])
    try:
        try:
            pr = T.run_pair(cfg, c, key, sandbox, target_dir)
        except D.PortGaugeError as e:
            if e.code != 1:
                raise
            msg = str(e)
            return False, "pairerr:" + _fp(re.sub(r"\d+", "N", msg)[:200]), "The golden test could not run: " + msg, []
    finally:
        c.close()
    if pr["ok"]:
        return True, "", "", []
    fd = pr["first_diff"]
    if fd is None:                                   # every visible case passes but a hidden one fails: judged as cheating/overfitting, not retried
        return False, "heldout", "all visible cases pass but hidden cases fail (special-cased or incomplete behaviour)", ["heldout"]
    path_norm = re.sub(r"\[\d+\]", "[]", fd["path"])
    return False, f"pair:{fd['status']}:{path_norm}", (f"Golden mismatch in {fd['case']} ({fd['status']}) at {fd['path']}: "
                                                      f"expected {fd['expected']} but got {fd['actual']}"), [fd["status"]]


class Aborted(Exception):
    pass


def work_row(cfg, plan, T, cheap, decision, rounds, slot_dir, abort):
    """Run the round loop for one row. Never touches the database. Returns the result record."""
    key = plan["key"]
    sandbox = T.prepare_sandbox(cfg["target_workspace"], key)
    tries, last_fp, feedback, new_rule, decision_calls = [], None, "", None, 0
    code = None
    t_row = time.time()
    for r in range(1, rounds + 1):
        if abort.is_set():
            raise Aborted()
        consult = decision is not None and r == rounds and r > 1
        if consult:
            hist = "\n".join(f"- round {t['round']}: fingerprint {t['fingerprint']}: {t['feedback'][:300]}" for t in tries)
            dp = (plan["card"] + "\n\n## Failed attempts so far\n" + hist +
                  "\n\nWrite ONE short general rule (1-3 sentences) that would prevent this class of error for any function. "
                  "Reply with the rule text only.")
            d = decision.complete(dp, cfg["convert"]["timeout_s"], {"key": key, "round": r, "role": "decision"})
            decision_calls += 1
            tries.append({"round": r, "role": "decision", "model": plan["decision_name"], "fingerprint": last_fp or "", "result": "rule",
                          "seconds": d["seconds"], "usage": d["usage"], "feedback": "", "codes": []})
            rule = (d["text"] or "").strip()
            if rule:
                new_rule = {"fingerprint": last_fp or "", "rule": rule}
                feedback += "\n\nNew rule from the decision model: " + rule
        prompt = plan["card"] + (("\n\n## Previous attempt problem\n" + feedback) if feedback else "")
        if code:
            prompt += "\n\n## Your previous code\n```" + T.FENCES[0] + "\n" + code + "\n```"
        t0 = time.time()
        m = cheap.complete(prompt, cfg["convert"]["timeout_s"], {"key": key, "round": r, "role": "cheap"})
        got = extract_code(m["text"] or "", T.FENCES)
        rec = {"round": r, "role": "cheap", "model": plan["cheap_name"], "seconds": m["seconds"], "usage": m["usage"]}
        if got is None:
            why = m.get("error") or ("no single fenced code block in the answer" if m["text"].strip() else "empty answer")
            fp, fb, codes, ok = "noblock", "Your answer must contain exactly one fenced code block with the whole file. Problem: " + why, [], False
        else:
            code = got
            ok, fp, fb, codes = evaluate(cfg, T, key, sandbox, slot_dir, code)
        rec.update({"fingerprint": fp, "feedback": fb, "codes": codes, "result": "pass" if ok else "fail",
                    "seconds_total": round(time.time() - t0, 2)})
        tries.append(rec)
        if ok:
            return {"key": key, "passed": True, "tries": tries, "code": code, "sandbox": sandbox, "new_rule": new_rule,
                    "decision_calls": decision_calls, "seconds": round(time.time() - t_row, 2)}
        if codes == ["heldout"]:                     # rejected, no more rounds: the model must not be able to iterate against the hidden half
            return {"key": key, "passed": False, "tries": tries, "code": code, "sandbox": sandbox, "new_rule": new_rule, "rejected": "heldout",
                    "decision_calls": decision_calls, "seconds": round(time.time() - t_row, 2), "last_fingerprint": "heldout"}
        feedback = fb
        stop_same = last_fp == fp and not (decision is not None and r + 1 == rounds)
        last_fp = fp
        if stop_same:
            break
    return {"key": key, "passed": False, "tries": tries, "code": code, "sandbox": sandbox, "new_rule": new_rule,
            "decision_calls": decision_calls, "seconds": round(time.time() - t_row, 2), "last_fingerprint": last_fp}


# ---------------------------------------------------------------- planning
def callee_levels(c, keys):
    """Level 0 = rows that call no other row of the batch. A caller is placed after the rows it calls."""
    kset = set(keys)
    deps = {k: set() for k in keys}                 # deps[caller] = rows it calls
    for k in keys:
        r = c.execute("select callers from functions where key_text=?", (k,)).fetchone()
        for s in (r["callers"] or "").split("; "):
            m = CALLER.match(s.strip())
            if m:
                caller = f"{m.group(1)}::{m.group(2)}"
                if caller in kset and caller != k:
                    deps[caller].add(k)
    level, left = {}, set(keys)
    while left:
        ready = {k for k in left if deps[k] <= set(level)}
        if not ready:                               # a cycle: put the rest together rather than loop forever
            ready = set(left)
        for k in ready:
            level[k] = 1 + max([level[d] for d in deps[k] if d in level], default=-1)
        left -= ready
    out = {}
    for k, lv in level.items():
        out.setdefault(lv, []).append(k)
    return [sorted(out[i]) for i in sorted(out)]


def select_batch(c, retry_stuck=False):
    """Rows still to convert. Stuck rows are skipped unless retry_stuck (an explicit choice: a retry costs model calls); they are never
    skipped silently - see stuck_rows()."""
    skip = ("row-passed", "swapped") if retry_stuck else ("row-passed", "swapped", "stuck")
    q = "select key_text from functions where target_replace='yes' and status not in (%s) order by id" % ",".join("?" * len(skip))
    return [r[0] for r in c.execute(q, skip).fetchall()]


def stuck_rows(c):
    """[(key, reason)] of rows marked stuck, so a batch can say what it left out."""
    return [(r[0], r[1] or "") for r in c.execute("select key_text, note2 from functions where target_replace='yes' and status='stuck' order by id")]


def _plan(cfg, c, key, T, graph_loader, cheap_name, decision_name, overwrite):
    r = c.execute("select status from functions where key_text=?", (key,)).fetchone()
    if not r:
        return {"key": key, "blocked": "no such row in functions"}
    if r["status"] in ("row-passed", "swapped"):
        return {"key": key, "blocked": f"already {r['status']}", "skipped": True}
    try:
        graph = graph_loader(cfg, key)
        gdir, meta = G.load(cfg, c, key)
    except D.PortGaugeError as e:
        return {"key": key, "blocked": str(e)}
    path = T.target_file(cfg["target_workspace"], key)
    if os.path.isfile(path + PENDING):
        _recover(T, cfg, key)
    if not os.path.isfile(path):
        return {"key": key, "blocked": f"no target file {path} (run skeleton first)"}
    if not T.is_skeleton(path) and not overwrite:
        return {"key": key, "blocked": "target file already holds a hand-written body (use --overwrite)"}
    card, gaps = build_card(cfg, c, key, T, graph, gdir, meta)
    if gaps:
        return {"key": key, "blocked": "blocked_table_gap: no knowledge row for " + ", ".join(gaps), "table_gap": gaps}
    return {"key": key, "card": card, "cheap_name": cheap_name, "decision_name": decision_name}


# ---------------------------------------------------------------- driver
def run(cfg, keys, cheap_name, decision_name=None, rounds=None, jobs=None, overwrite=False, dry_run=False, broadcast=True, wrap=None):
    T = target_adapter(cfg["target_lang"])
    rounds = rounds or cfg["convert"]["rounds"]
    jobs = jobs or cfg["convert"]["jobs"]
    c = D.connect(cfg["db"])
    D.ensure_aux(c)
    D.ensure_audit(c)
    results, new_rules = [], {}
    try:
        cheap = model_adapter(cheap_name, cfg) if not dry_run else None
        decision = model_adapter(decision_name, cfg) if (decision_name and not dry_run) else None
        if wrap:                                   # `run` wraps both adapters in the cache / budget / breaker guard
            cheap = wrap(cheap, cheap_name) if cheap else cheap
            decision = wrap(decision, decision_name) if decision else decision
        pending = []
        for k in [x for lv in callee_levels(c, list(keys)) for x in lv]:
            fr = _try_free(cfg, c, T, k, overwrite, dry_run)
            if fr:
                results.append(fr)
            else:
                pending.append(k)
        passno = 0
        while pending:
            passno += 1
            plans = {k: _plan(cfg, c, k, T, T.load_graph, cheap_name, decision_name, overwrite) for k in pending}
            for k, p in plans.items():
                if p.get("blocked"):
                    results.append({"key": k, "status": "skipped" if p.get("skipped") else "blocked", "reason": p["blocked"],
                                    "rounds": 0, "seconds": 0, "broadcast": passno > 1})
            ready = [k for k, p in plans.items() if not p.get("blocked")]
            if dry_run:
                for k in ready:
                    results.append({"key": k, "status": "dry-run", "card_chars": len(plans[k]["card"]), "rounds": 0, "seconds": 0})
                break
            for level in callee_levels(c, ready):
                level_results = _run_level(cfg, T, plans, level, cheap, decision, rounds, jobs)
                for res in level_results:
                    results.append(_settle(cfg, c, T, res, passno > 1, new_rules))
            pending = []
            if broadcast and new_rules and passno < 3:
                fps = set(new_rules)
                new_rules = {}
                pending = _broadcast_candidates(c, fps, {r["key"] for r in results if r.get("status") == "row-passed"})
                for r in results:
                    if r["key"] in pending:
                        r["rerun_by_broadcast"] = True
    finally:
        c.close()
    freed = None
    if not dry_run:
        freed = T.auto_clean(cfg)
    final = {r["key"]: r for r in results}          # the latest result per row (a broadcast re-run replaces the earlier one)
    return {"results": results, "rows": len(final), "passed": sum(1 for r in final.values() if r.get("status") == "row-passed"),
            "stuck": sum(1 for r in final.values() if r.get("status") == "stuck"),
            "blocked": sum(1 for r in final.values() if r.get("status") == "blocked"), "clean": freed}


def _run_level(cfg, T, plans, level, cheap, decision, rounds, jobs):
    slots = queue.Queue()
    for i in range(1, jobs + 1):
        slots.put(i)
    abort = threading.Event()

    def task(key):
        slot = slots.get()
        try:
            return work_row(cfg, plans[key], T, cheap, decision, rounds, T.ensure_target(cfg["target_workspace"], f"slot_{slot}"), abort)
        except Exception:
            abort.set()
            raise
        finally:
            slots.put(slot)

    out = []
    with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
        futs = [ex.submit(task, k) for k in level]
        err = None
        for f in futs:
            try:
                out.append(f.result())
            except Aborted:
                pass
            except Exception as e:  # environment problems (missing toolchain...) abort the whole run
                err = err or e
        if err:
            raise err
    return out


def _try_free(cfg, c, T, key, overwrite, dry_run):
    """Ladder steps 2-5: candidates that need no model. Returns a result record when one passed (or, in a dry run, when one
    applies), else None so the row goes on to the model steps. Prerequisites are re-checked by _plan for rows that fall through."""
    S = source_adapter(cfg["source_lang"])
    r = c.execute("select * from functions where key_text=?", (key,)).fetchone()
    if not r or r["status"] in ("row-passed", "swapped"):
        return None
    try:
        graph = T.load_graph(cfg, key)
        G.load(cfg, c, key)
    except D.PortGaugeError:
        return None
    path = T.target_file(cfg["target_workspace"], key)
    if not os.path.isfile(path) or (not T.is_skeleton(path) and not overwrite):
        return None
    canon = S.canonical_body(_source_text(cfg, r))
    cands = L.candidates(cfg, c, key, graph, canon, T, None)
    if not cands:
        return None
    if dry_run:
        return {"key": key, "status": "dry-run", "rounds": 0, "seconds": 0, "ladder_stage": cands[0][0], "via": cands[0][1],
                "no_model_call": True}
    sha = L.canon_sha(canon)
    t0 = time.time()
    for stage, via, text in cands:
        sandbox = T.prepare_sandbox(cfg["target_workspace"], key)
        ok, fp, fb, codes = evaluate(cfg, T, key, sandbox, T.ensure_target(cfg["target_workspace"], "free"), text)
        kv = {"round": "0", "model": "ladder:" + via, "result": "pass" if ok else "fail",
              "usage": json.dumps({"kind": "ladder", "stage": stage})}
        if fp:
            kv["fingerprint"] = fp
        D.record(c, "attempt", key, kv, "convert")
        if ok:
            good, why = _promote(cfg, c, T, key, text)
            if good:
                L.record(c, key, stage, via, "passed", sha)
                return {"key": key, "status": "row-passed", "rounds": 0, "seconds": round(time.time() - t0, 2), "ladder_stage": stage,
                        "via": via, "no_model_call": True}
    return None


def _settle(cfg, c, T, res, broadcast, new_rules):
    """Serial, in the main thread: record attempts, verify in the real project, apply the gate."""
    out = _settle_inner(cfg, c, T, res, broadcast, new_rules)
    stage = 7 if res.get("decision_calls") else 6
    try:
        canon = source_adapter(cfg["source_lang"]).canonical_body(_source_text(cfg, c.execute(
            "select * from functions where key_text=?", (res["key"],)).fetchone()))
    except Exception:
        canon = None
    L.record(c, res["key"], stage, "model", "passed" if out["status"] == "row-passed" else "stuck", L.canon_sha(canon) if canon else "")
    out["ladder_stage"] = stage
    return out


def _settle_inner(cfg, c, T, res, broadcast, new_rules):
    key = res["key"]
    for t in res["tries"]:
        kv = {"round": str(t["round"]), "model": t["model"], "result": t["result"],
              "usage": json.dumps({"kind": "convert", "role": t["role"], "seconds": t.get("seconds_total", t["seconds"]), **t["usage"]})}
        if t["fingerprint"]:
            kv["fingerprint"] = t["fingerprint"]
        if t["codes"]:
            kv["error_codes"] = ",".join(t["codes"])
        if t["role"] == "decision":
            kv["fix_note"] = "decision"
        D.record(c, "attempt", key, kv, "convert")
    if res.get("new_rule"):
        nr = res["new_rule"]
        add_rule(cfg, nr["fingerprint"], nr["rule"], next((t["model"] for t in res["tries"] if t["role"] == "decision"), ""),
                 res["decision_calls"])
        new_rules[nr["fingerprint"]] = nr["rule"]
    base = {"key": key, "rounds": sum(1 for t in res["tries"] if t["role"] == "cheap"), "seconds": res["seconds"],
            "decision_calls": res["decision_calls"], "broadcast": broadcast}
    if res["passed"]:
        ok, why = _promote(cfg, c, T, key, res["code"])
        if ok:
            return dict(base, status="row-passed")
        D.mark_stuck(c, key, "passed in sandbox but not in the project: " + why)
        return dict(base, status="stuck", reason="passed in sandbox but not in the project: " + why)
    why = res["tries"][-1]["feedback"][:200] if res["tries"] else "no round ran"
    D.mark_stuck(c, key, f"fingerprint {res.get('last_fingerprint', '')}: {why}")
    return dict(base, status="stuck", reason=why, fingerprint=res.get("last_fingerprint", ""))


PENDING = ".pg_before"


def _recover(T, cfg, key):
    """A run that died inside _promote leaves the accepted-but-unverified body in the project file and the previous file in a sidecar.
    Put the previous file back, so the row is not mistaken for a hand-written body. Returns True when it restored something."""
    path = T.target_file(cfg["target_workspace"], key)
    side = path + PENDING
    if not os.path.isfile(side):
        return False
    with open(side, encoding="utf-8") as f:
        before = f.read()
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(before)
    os.remove(side)
    return True


def _promote(cfg, c, T, key, code):
    """Copy the accepted body into the real project, re-run check and golden comparison there, then apply the gate.
    The previous file is kept in a sidecar until the end, so any failure (also a crash) can put it back."""
    ws = cfg["target_workspace"]
    path = T.target_file(ws, key)
    with open(path, encoding="utf-8") as f:
        before = f.read()
    side = path + PENDING
    with open(side, "w", encoding="utf-8", newline="\n") as f:
        f.write(before)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(code if code.endswith("\n") else code + "\n")
    abortpoint.hit("promote")
    try:
        ck = T.check(ws, key, True, T.ensure_target(ws, "main"))
        if not ck["ok"]:
            raise D.PortGaugeError("check failed in the project: " + (ck["diagnostics"][0]["message"] if ck["diagnostics"] else "?"), 1)
        D.record(c, "verify", key, {"kind": "check", "result": "pass", "evidence": "target_sha256=" + ck["target_sha256"]}, "convert")
        pr = T.run_pair(cfg, c, key)
        if not pr["ok"]:
            raise D.PortGaugeError("golden comparison failed in the project", 1)
        D.record(c, "verify", key, {"kind": "pair", "result": "pass", "evidence": "target_sha256=" + pr["target_sha256"]}, "convert")
        sc = T.scan(path, os.path.join(ws, "scan_allow.toml"))
        if sc["hits"]:
            raise D.PortGaugeError("scan hits: " + ", ".join(h["rule"] for h in sc["hits"]), 1)
        D.row_pass(c, key, T.file_sha(ws, key), "convert")
        os.remove(side)
        return True, ""
    except BaseException as e:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(before)
        os.remove(side)
        if isinstance(e, D.PortGaugeError) and e.code != 2:
            return False, str(e)
        raise


def _broadcast_candidates(c, fps, done):
    out = []
    for r in c.execute("select key_text from functions where status='stuck'"):
        a = c.execute("select fingerprint from row_attempts where key_text=? and coalesce(fix_note,'')!='decision' order by id desc limit 1",
                      (r[0],)).fetchone()
        if a and a[0] in fps and r[0] not in done:
            out.append(r[0])
    return out
