"""run: one command from a fresh project to a short report (inventory -> prepare -> convert -> report), safe to kill and resume.

State lives in <project>/.portgauge/: run_state.json (phases done, prepare results, call counts), cache/ (model answers),
report.jsonl (<= 40 lines, <= 2 KB for 50 rows: first line is the summary), done.json (end state + return code). Nothing here chooses a model:
the adapter is required, because source code is sent to it.

End states: COMPLETE (every row prepared and passed), PARTIAL (finished; some rows refused or stuck), BUDGET (call budget used up),
BLOCKED (model stage stopped: empty answers, or the model/toolchain is unusable), INTERRUPTED (stopped by Ctrl-C or the wall-time limit).
A stop never marks rows stuck; `--resume` continues from the state file and the cache.
"""
import json
import os
import time

from . import abortpoint
from . import convert as CV
from . import db as D
from . import prepare as P
from ..adapters import source_adapter, target_adapter
from ..models import model_adapter
from ..models.guard import Guarded, RunStopped

MAX_LINES, MAX_ITEMS = 40, 30


def _dir(cfg):
    d = os.path.join(cfg["base"], ".portgauge")
    os.makedirs(d, exist_ok=True)
    return d


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _load_state(path):
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return None


def run(cfg, adapter, decision=None, budget=None, wall_s=None, resume=False, rounds=None, jobs=None, state_mode="param", retry_stuck=False):
    """Returns the done record (also written to done.json). Raises only for unusable setup (exit code 2)."""
    t_start = time.time()
    d = _dir(cfg)
    sp, rp, dp = (os.path.join(d, n) for n in ("run_state.json", "report.jsonl", "done.json"))
    S, T = source_adapter(cfg["source_lang"]), target_adapter(cfg["target_lang"])
    state = _load_state(sp) if resume else None
    if resume and state is None:
        raise D.PortGaugeError("--resume: no run_state.json in " + d + " (start without --resume)", 2)
    if not state:
        for f in (rp, dp):
            if os.path.isfile(f):
                os.remove(f)
        state = {"phases": {}, "prepare": None, "invocations": 0, "calls": 0, "cache_hits": 0, "wall_s": 0.0,
                 "versions": {**S.versions(), **T.versions()}, "adapter": adapter, "state_mode": state_mode}
    state["invocations"] += 1
    state.pop("end", None)
    _write_json(sp, state)
    end, note = "PARTIAL", ""
    guard = {}

    def wrap(inner, name):
        g = Guarded(inner, name, os.path.join(d, "cache"), budget)
        guard.setdefault("all", []).append(g)
        return g

    try:
        if "inventory" not in state["phases"]:
            rows, rep = S.enumerate_source(cfg)
            if rep["files_scanned"] == 0:
                raise D.PortGaugeError("scanned 0 files; check scan_dirs in portgauge.toml (0 scanned is not a pass)", 3)
            D.build(cfg["db"], cfg["source_root"], rows, {"source_lang": cfg["source_lang"], "target_lang": cfg["target_lang"]})
            state["phases"]["inventory"] = {"files": rep["files_scanned"], "failed": len(rep["files_failed"])}
            _write_json(sp, state)
        c = D.connect(cfg["db"])
        try:
            if "prepare" not in state["phases"]:
                res = P.prepare(cfg, c, S, T, None, state.get("state_mode", state_mode), 200, True, False, "converted")
                state["prepare"] = {"prepared": [p["key"] for p in res["prepared"]], "refused": res["refused"], "notes": res["notes"]}
                state["phases"]["prepare"] = {"prepared": len(res["prepared"]), "refused": len(res["refused"])}
                _write_json(sp, state)
            keys = CV.select_batch(c, retry_stuck)
        finally:
            c.close()
        if keys:
            if wall_s is not None and time.time() - t_start > wall_s:
                raise RunStopped("INTERRUPTED", "wall-time limit reached before the model stage")
            CV.run(cfg, keys, adapter, decision, rounds, jobs, False, False, True, wrap)
        state["phases"]["convert"] = {"rows": len(keys)}
    except RunStopped as e:
        end, note = e.end, str(e)
    except KeyboardInterrupt:
        end, note = "INTERRUPTED", "Ctrl-C"
    except D.PortGaugeError as e:
        if e.code == 2:
            end, note = "BLOCKED", str(e)
        else:
            raise
    for g in guard.get("all", []):
        state["calls"] += g.calls
        state["cache_hits"] += g.hits
    state["wall_s"] = round(state["wall_s"] + time.time() - t_start, 1)
    c = D.connect(cfg["db"])
    try:
        rows = _row_facts(c, state)
    finally:
        c.close()
    if end == "PARTIAL" and not rows["stuck"] and not rows["refused"] and rows["passed"] == rows["total"]:
        end = "COMPLETE"
    state["end"] = end
    _write_json(sp, state)
    write_report(rp, end, note, rows, state)
    done = {"end": end, "note": note, "returncode": {"COMPLETE": 0, "PARTIAL": 1, "BUDGET": 4, "BLOCKED": 2, "INTERRUPTED": 4}[end],
            "report": rp, "model_calls": state["calls"], "cache_hits": state["cache_hits"], "invocations": state["invocations"]}
    _write_json(dp, done)
    return done


def _row_facts(c, state):
    total = c.execute("select count(*) from functions").fetchone()[0]
    st = {r[0]: r[1] for r in c.execute("select key_text, status from functions")}
    prepared = set((state.get("prepare") or {}).get("prepared", []))
    stuck = []
    for k, why in CV.stuck_rows(c):
        fps = [r[0] for r in c.execute("select fingerprint from row_attempts where key_text=? and fingerprint!='' order by id", (k,))]
        stuck.append({"key": k, "reason": why, "tried": fps[-3:]})
    refused = (state.get("prepare") or {}).get("refused", [])
    return {"total": total, "prepared": len(prepared), "passed": sum(1 for k in prepared if st.get(k) in ("row-passed", "swapped")),
            "stuck": stuck, "refused": refused, "waiting": sum(1 for k in prepared if st.get(k) not in ("row-passed", "swapped", "stuck"))}


def _ask(reason):
    r = reason.lower()
    if "cannot determine the type" in r or "annotation" in r:
        return "types", "add type annotations or call the function from non-test code with literal arguments"
    if "state" in r:
        return "state", "decide: pass the state in, or convert it as shared state, or leave the function out"
    if "method" in r or "nested" in r:
        return "scope", "classes and methods are not converted yet; decide whether to leave the whole class out"
    if "generator" in r or "async" in r or "*args" in r:
        return "shape", "this function shape is not supported; leave it out or rewrite it"
    return "other", "read the reason; nothing was guessed"


def write_report(path, end, note, rows, state):
    """report.jsonl: line 1 summary; then refused groups, then stuck rows; at most MAX_LINES lines (the rest counted in a `more` line)."""
    total = max(rows["total"], 1)
    lines = [{"kind": "summary", "end": end, "note": note, "functions": rows["total"], "prepared": rows["prepared"], "passed": rows["passed"],
              "stuck": len(rows["stuck"]), "refused": rows["total"] - rows["prepared"],
              "refused_ratio": round((rows["total"] - rows["prepared"]) / total, 3), "waiting": rows["waiting"],
              "model_calls": state["calls"], "cache_hits": state["cache_hits"], "wall_s": state["wall_s"], "invocations": state["invocations"],
              "versions": state["versions"]}]
    groups = {}
    for r in rows["refused"]:
        why = r["reason"].split(":")[0][:90]
        g = groups.setdefault(why, {"kind": "refused", "reason": why, "count": 0, "example": r["key"]})
        g["count"] += 1
    rest = rows["total"] - rows["prepared"] - len(rows["refused"])
    if rest > 0:
        groups["not attempted"] = {"kind": "refused", "reason": "not attempted: methods, nested or private functions", "count": rest, "example": ""}
    items = sorted(groups.values(), key=lambda g: -g["count"])
    for g in items:
        g["ask"], g["next"] = _ask(g["reason"])
    for s in rows["stuck"]:
        ask, nxt = "stuck", "read the last failure fingerprint; retry with --retry-stuck after changing the card inputs or the model"
        # first_divergence is reserved for intermediate-value comparison: {function, call_order, input, expected, actual}; null until filled
        items.append({"kind": "stuck", "key": s["key"], "tried": s["tried"], "first_divergence": s.get("first_divergence"), "ask": ask, "next": nxt})
    room = MAX_LINES - 1
    for i, it in enumerate(items):
        if i >= min(room, MAX_ITEMS) - 1 and len(items) > min(room, MAX_ITEMS):
            lines.append({"kind": "more", "count": len(items) - i})
            break
        lines.append(it)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for i, ln in enumerate(lines):
            f.write(json.dumps(ln, ensure_ascii=False) + "\n")
            f.flush()
            if i == len(lines) // 2:
                abortpoint.hit("report")             # a kill here leaves only the .tmp file; the next run rewrites the report
    os.replace(tmp, path)
