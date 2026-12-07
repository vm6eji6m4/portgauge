"""Inventory database: schema, human-field preservation across rebuilds, audit, verifications.

Language-agnostic. Rows come from a source adapter; this module never parses source code.
"""
import csv
import hashlib
import os
import shutil
import sqlite3
import time

LEGACY = {"target_replace": "rust_replace", "target_card": "rust_card"}   # legacy column names of older databases
HUMAN = ["target_replace", "target_card", "status", "test", "py_compare", "note2"]
TABLES = ["functions", "env_config", "extlib_calls"]
COLS = {
    "functions": ["file", "line", "end_line", "kind", "qualname", "args", "decorators", "n_callers", "callers", "note"],
    "env_config": ["file", "line", "in_function", "kind", "key", "default_val", "expr"],
    "extlib_calls": ["file", "line", "in_function", "kind", "symbol", "positional_args", "keyword_args", "note"],
}
SETTABLE = {t: list(HUMAN) for t in TABLES}
AUX_TABLES = {
    "verifications": "id INTEGER PRIMARY KEY, key_text TEXT, kind TEXT, result TEXT, evidence TEXT, body_sha256 TEXT, by_who TEXT, at_time TEXT",
    "row_attempts": "id INTEGER PRIMARY KEY, key_text TEXT, round INTEGER, error_codes TEXT, fingerprint TEXT, fix_note TEXT, model TEXT, usage TEXT, result TEXT, at_time TEXT",
    "ladder": "id INTEGER PRIMARY KEY, key_text TEXT, stage INTEGER, via TEXT, outcome TEXT, canon_sha TEXT, at_time TEXT",
}
AUX_WRITABLE = {
    "verifications": {"kind", "result", "evidence"},
    "row_attempts": {"round", "error_codes", "fingerprint", "fix_note", "model", "usage", "result"},
}
STATUS_NOTE = ("Two status layers: 'row-passed' = the function compiled and its row golden test passed; "
               "'swapped' = the whole segment passed acceptance and the speed gate.")


class PortGaugeError(Exception):
    """Carries an exit code: 1 data problem, 2 usage/environment, 3 scanned/input empty."""

    def __init__(self, msg, code=1):
        super().__init__(msg)
        self.code = code


def key_base(table, d):
    if table == "functions":
        return f"{d['file']}::{d['qualname']}"
    if table == "env_config":
        return f"{d['file']}::{d['in_function']}::{d['key']}"
    return f"{d['file']}::{d['in_function']}::{d['symbol']}"


def with_keys(table, rows):
    """Attach key_text; duplicates get #n in order of appearance."""
    seen = {}
    out = []
    for d in rows:
        b = key_base(table, d)
        seen[b] = seen.get(b, 0) + 1
        out.append((b + (f"#{seen[b]}" if seen[b] > 1 else ""), d))
    return out


def body_sha(src_root, file, line, end_line):
    """sha256 of lines [line, end_line] with trailing blanks stripped; '' when unavailable (never guessed)."""
    try:
        p = os.path.join(src_root, file.replace("/", os.sep))
        lines = open(p, encoding="utf-8").read().split("\n")
        a, b = int(line), int(end_line)
        seg = "\n".join(x.rstrip() for x in lines[a - 1:b])
        return hashlib.sha256(seg.encode("utf-8")).hexdigest() if seg.strip() else ""
    except Exception:
        return ""


def connect(db):
    if not os.path.exists(db):
        raise PortGaugeError(f"database not found: {db} (run `portgauge init` / `portgauge inventory build`)", 2)
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    return c


def ensure_audit(c):
    for t in SETTABLE:
        cols = [r[1] for r in c.execute(f"pragma table_info({t})")]
        if not cols:
            continue
        for col in ("last_by", "last_at"):
            if col not in cols:
                c.execute(f"alter table {t} add column {col} TEXT DEFAULT ''")
        if t in TABLES and "source" not in cols:
            c.execute(f"alter table {t} add column source TEXT DEFAULT ''")
    c.commit()


def ensure_aux(c):
    for t, ddl in AUX_TABLES.items():
        c.execute(f"CREATE TABLE IF NOT EXISTS {t} ({ddl})")
    c.execute("DROP VIEW IF EXISTS verifications_stale")
    c.execute("CREATE VIEW verifications_stale AS SELECT v.id vid, v.key_text, v.kind, v.result, v.at_time, "
              "v.body_sha256 recorded_sha, f.body_sha256 current_sha FROM verifications v "
              "JOIN functions f ON f.key_text=v.key_text WHERE v.body_sha256!=f.body_sha256")


def _fill_body_sha(c, src_root):
    cols = [r[1] for r in c.execute("pragma table_info(functions)")]
    if "body_sha256" not in cols:
        c.execute("alter table functions add column body_sha256 TEXT DEFAULT ''")
    for i, f, a, b in c.execute("select id,file,line,end_line from functions").fetchall():
        c.execute("update functions set body_sha256=? where id=?", (body_sha(src_root, f, a, b), i))


def _export_old(db, backup_dir):
    """Read human fields, manual rows, audit and aux tables from the old DB. Failure to read raises (never silent)."""
    keep, old_rows, manual, audit, aux = {}, [], [], {}, {}
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    cond = " or ".join(h + " != ''" for h in HUMAN)
    back = {v: k for k, v in LEGACY.items()}
    for t in TABLES:
        cols0 = [back.get(r[1], r[1]) for r in c.execute(f"pragma table_info({t})")]
        if not cols0:
            continue
        if not all(h in cols0 for h in HUMAN):
            raise PortGaugeError(f"old DB table {t} lacks human columns; refusing to rebuild", 1)
        occ = {}
        for r in c.execute(f"select * from {t} order by id"):
            d = {back.get(k, k): v for k, v in dict(r).items()}
            base = key_base(t, d)
            occ[base] = occ.get(base, 0) + 1
            nk = base + (f"#{occ[base]}" if occ[base] > 1 else "")
            if any(d[h] for h in HUMAN):
                keep[(t, nk)] = [d[h] for h in HUMAN]
                old_rows.append([t, d["id"], d["key_text"], nk] + [d[h] for h in HUMAN])
            if d.get("source") == "manual":
                d.pop("id", None)
                manual.append((t, d))
    for t in SETTABLE:
        cols0 = [r[1] for r in c.execute(f"pragma table_info({t})")]
        if "last_by" in cols0:
            for r in c.execute(f"select key_text,last_by,last_at from {t} where last_by!=''"):
                audit[(t, r[0])] = (r[1], r[2])
    for t in AUX_TABLES:
        acols = [r[1] for r in c.execute(f"pragma table_info({t})")]
        if acols:
            aux[t] = (acols, [tuple(r) for r in c.execute(f"select * from {t}")])
    extra = {}
    for t in ("lib_defaults", "lib_internals"):
        ecols = [r[1] for r in c.execute(f"pragma table_info({t})")]
        if ecols:
            extra[t] = (ecols, [tuple(r) for r in c.execute(f"select * from {t}")])
    aux["__extra"] = ([], [extra])
    aux["__meta_refs"] = ([], [tuple(r) for r in c.execute("select k,v from meta where k like 'coverage_ref:%'")]) \
        if c.execute("select 1 from sqlite_master where name='meta'").fetchone() else ([], [])
    c.close()
    bk = os.path.join(backup_dir, "human_fields_backup_" + time.strftime("%Y%m%d_%H%M%S") + ".tsv")
    with open(bk, "w", encoding="utf-8", newline="") as f:
        cw = csv.writer(f, delimiter="\t", lineterminator="\n")
        cw.writerow(["table", "old_id", "old_key", "new_key"] + HUMAN)
        cw.writerows(old_rows)
    return keep, manual, audit, aux, bk


def build(db, src_root, rows_by_table, meta=None):
    """Rebuild wrapper: if anything fails after the old database was touched, the pre-build copy is put back."""
    if not os.path.exists(db):
        return _build(db, src_root, rows_by_table, meta)
    before = hashlib.sha256(open(db, "rb").read()).hexdigest()
    keep_copy = db + ".bak_prebuild"
    shutil.copy(db, keep_copy)
    try:
        return _build(db, src_root, rows_by_table, meta)
    except BaseException:
        now = hashlib.sha256(open(db, "rb").read()).hexdigest() if os.path.exists(db) else None
        if now != before:
            shutil.copy(keep_copy, db)
        raise


def _build(db, src_root, rows_by_table, meta=None):
    """(Re)build the inventory. Human fields, manual rows, audit columns and aux tables survive.

    rows_by_table: {"functions": [dict...], "env_config": [...], "extlib_calls": [...]}
    Returns a report dict. Raises PortGaugeError on any restore mismatch.
    """
    total = sum(len(v) for v in rows_by_table.values())
    if total == 0:
        raise PortGaugeError("source adapter returned 0 rows; refusing to build an empty inventory", 3)
    keep, manual, audit, aux, bk = {}, [], {}, {}, None
    if os.path.exists(db):
        keep, manual, audit, aux, bk = _export_old(db, os.path.dirname(os.path.abspath(db)))
        shutil.copy(db, db + ".bak_prebuild")
        os.remove(db)
    c = sqlite3.connect(db)
    hcols = ", ".join(f"{h} TEXT DEFAULT ''" for h in HUMAN)
    for t in TABLES:
        cols = COLS[t]
        c.execute(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY, key_text TEXT, {', '.join(x + ' TEXT' for x in cols)}, "
                  f"scope_auto TEXT DEFAULT '', {hcols})")
        for k, d in with_keys(t, rows_by_table.get(t, [])):
            c.execute(f"INSERT INTO {t} (key_text,{','.join(cols)},scope_auto) VALUES (?,{','.join('?' * len(cols))},?)",
                      [k] + [str(d.get(x, "")) for x in cols] + [d.get("scope_auto", "")])
        c.execute(f"CREATE INDEX ix_{t}_key ON {t}(key_text)")
    c.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
    for k, v in (meta or {}).items():
        c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, str(v)))
    c.execute("INSERT OR REPLACE INTO meta VALUES ('status_layers', ?)", (STATUS_NOTE,))
    c.commit()
    ensure_audit(c)
    _fill_body_sha(c, src_root)
    ensure_aux(c)
    lost = []
    for (t, k), vals in keep.items():
        cur = c.execute(f"UPDATE {t} SET {','.join(h + '=?' for h in HUMAN)} WHERE key_text=?", list(vals) + [k])
        if cur.rowcount != 1:
            lost.append((t, k))
    manual_keys = {(t, d["key_text"]) for t, d in manual}
    lost = [x for x in lost if x not in manual_keys]
    for t, d in manual:
        ex = c.execute(f"select id from {t} where key_text=?", (d["key_text"],)).fetchone()
        if ex:
            c.execute(f"update {t} set source='manual' where id=?", (ex[0],))
            continue
        cols2 = [r[1] for r in c.execute(f"pragma table_info({t})") if r[1] != "id"]
        vals = {x: d.get(x, "") for x in cols2 if x in d}
        c.execute(f"insert into {t} ({','.join(vals)}) values ({','.join('?' * len(vals))})", list(vals.values()))
    for (t, k), (by, at) in audit.items():
        if t in ("lib_defaults", "lib_internals"):
            continue   # restored whole (audit columns included) with their tables
        c.execute(f"update {t} set last_by=?, last_at=? where key_text=?", (by, at, k))
    extra = aux.pop("__extra", ([], [{}]))[1][0]
    if extra:
        from . import lib as _lib
        _lib.ensure(c)
        for t, (ecols, erows) in extra.items():
            c.executemany(f"INSERT INTO {t} ({','.join(ecols)}) VALUES ({','.join('?' * len(ecols))})", erows)
            got = c.execute(f"select count(*) from {t}").fetchone()[0]
            if got != len(erows):
                raise PortGaugeError(f"library table restore count mismatch {t}: old {len(erows)} new {got}", 1)
    for k, v in aux.pop("__meta_refs", ([], []))[1]:
        c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, v))
    for t, (acols, arows) in aux.items():
        c.executemany(f"INSERT INTO {t} ({','.join(acols)}) VALUES ({','.join('?' * len(acols))})", arows)
        got = c.execute(f"select count(*) from {t}").fetchone()[0]
        if got != len(arows):
            raise PortGaugeError(f"aux table restore count mismatch {t}: old {len(arows)} new {got}", 1)
    c.commit()
    counts = {t: c.execute(f"select count(*) from {t}").fetchone()[0] for t in TABLES}
    dup = {t: c.execute(f"select count(*)-count(distinct key_text) from {t}").fetchone()[0] for t in TABLES}
    c.close()
    return {"counts": counts, "duplicate_keys": dup, "human_rows_restored": len(keep) - len(lost),
            "human_rows_lost": [list(x) for x in lost], "manual_rows": len(manual), "backup_tsv": bk}


def summary(c):
    out = {}
    for t in TABLES:
        tot = c.execute(f"select count(*) from {t}").fetchone()[0]
        und = c.execute(f"select count(*) from {t} where target_replace=''").fetchone()[0]
        out[t] = {"total": tot, "undecided": und,
                  "target_replace": {r[0]: r[1] for r in c.execute(f"select target_replace, count(*) from {t} group by 1")},
                  "status": {r[0]: r[1] for r in c.execute(f"select status, count(*) from {t} where status!='' group by 1")}}
    return out


def scope_col(c, table):
    """Column holding the automatic scope suggestion ('scope_auto'; older databases call it 'rust_scope_auto')."""
    cols = [r[1] for r in c.execute(f"pragma table_info({table})")]
    return "scope_auto" if "scope_auto" in cols else "rust_scope_auto"


def todo(c, table="functions"):
    if table not in TABLES:
        raise PortGaugeError(f"table must be one of {TABLES}", 2)
    return [dict(r) for r in c.execute(f"select id,key_text,{scope_col(c, table)} as scope_auto from {table} where target_replace='' order by id")]


def _table_exists(c, t):
    return bool(c.execute("select 1 from sqlite_master where name=?", (t,)).fetchone())


def set_fields(c, table, row_id, kv, by="?"):
    if table not in SETTABLE or not _table_exists(c, table):
        raise PortGaugeError(f"table must be one of {list(SETTABLE)}", 2)
    ensure_audit(c)
    for k in kv:
        if k not in SETTABLE[table]:
            raise PortGaugeError(f"{table} writable columns: {SETTABLE[table]}", 2)
    if table == "functions" and kv.get("status") in ("row-passed", "swapped"):
        raise PortGaugeError(f"status {kv['status']!r} can only be set by its gate (row-pass / segment acceptance), not by hand", 1)
    if not c.execute(f"select 1 from {table} where id=?", (row_id,)).fetchone():
        raise PortGaugeError(f"no row id={row_id} in {table}", 1)
    for k, v in kv.items():
        c.execute(f"update {table} set {k}=? where id=?", (v, row_id))
    c.execute(f"update {table} set last_by=?, last_at=datetime('now','localtime') where id=?", (by, row_id))
    c.commit()
    return {"table": table, "id": row_id, "last_by": by}


def add_row(c, table, kv, by="?"):
    if table not in TABLES:
        raise PortGaugeError(f"add supports only {TABLES}", 2)
    ensure_audit(c)
    if not kv.get("key_text"):
        raise PortGaugeError("key_text is required (file::in_function::symbol, same style as enumerated keys)", 2)
    cols = [r[1] for r in c.execute(f"pragma table_info({table})")]
    for k in kv:
        if k not in cols or k in ("id", "source", "last_by", "last_at"):
            raise PortGaugeError(f"{table} has no settable column {k}", 2)
    if c.execute(f"select 1 from {table} where key_text=?", (kv["key_text"],)).fetchone():
        raise PortGaugeError("key_text already exists", 1)
    kv = dict(kv, source="manual", last_by=by)
    c.execute(f"insert into {table} ({','.join(kv)}, last_at) values ({','.join('?' * len(kv))}, datetime('now','localtime'))",
              list(kv.values()))
    c.commit()
    return {"table": table, "key_text": kv["key_text"], "source": "manual"}


def record(c, cmd, key, kv, by="?"):
    """cmd = 'verify' | 'attempt'. verify records the function body hash at the time."""
    ensure_aux(c)
    tbl = "verifications" if cmd == "verify" else "row_attempts"
    if not set(kv) <= AUX_WRITABLE[tbl]:
        raise PortGaugeError(f"{tbl} writable columns: {sorted(AUX_WRITABLE[tbl])}", 2)
    kv = dict(kv)
    if cmd == "verify":
        r = c.execute("select body_sha256 from functions where key_text=?", (key,)).fetchone()
        if not r:
            raise PortGaugeError("functions has no such key_text: " + key, 1)
        kv["body_sha256"] = r[0]
        kv["by_who"] = by
    kv["key_text"] = key
    if tbl == "row_attempts":
        kv["round"] = int(kv.get("round", 1))
    c.execute(f"insert into {tbl} ({','.join(kv)}, at_time) values ({','.join('?' * len(kv))}, datetime('now','localtime'))",
              list(kv.values()))
    c.commit()
    out = {"table": tbl, "key_text": key}
    if tbl == "row_attempts" and kv.get("fingerprint"):
        n = c.execute("select count(*) from row_attempts where fingerprint=?", (kv["fingerprint"],)).fetchone()[0]
        out["fingerprint_seen"] = n
        if n >= 2:
            out["hint"] = "same error fingerprint seen again: add a knowledge row"
    return out


def stale(c):
    ensure_aux(c)
    return [dict(r) for r in c.execute("select * from verifications_stale")]


def select_only(c, q):
    q = q.strip()
    if not q.lower().startswith("select"):
        raise PortGaugeError("only SELECT is allowed", 2)
    cur = c.execute(q)
    return [x[0] for x in cur.description], [tuple(r) for r in cur]


def set_reference(c, table, n, note=""):
    """Record an independently obtained row count (e.g. from a grep or an older inventory) to measure coverage against."""
    if table not in TABLES:
        raise PortGaugeError(f"table must be one of {TABLES}", 2)
    c.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", ("coverage_ref:" + table, f"{int(n)}|{note}"))
    c.commit()
    return {"table": table, "reference": int(n)}


def coverage(c):
    """Enumerated rows vs the recorded reference count. No reference = 'unmeasured' (never reported as complete)."""
    out = {}
    for t in TABLES:
        have = c.execute(f"select count(*) from {t} where source is null or source!='manual'").fetchone()[0]
        r = c.execute("select v from meta where k=?", ("coverage_ref:" + t,)).fetchone()
        if not r:
            out[t] = {"enumerated": have, "reference": None, "coverage": None, "state": "unmeasured"}
            continue
        ref = int(r[0].split("|")[0])
        cov = have / ref if ref else None
        out[t] = {"enumerated": have, "reference": ref, "coverage": cov,
                  "state": "complete" if cov is not None and cov >= 1 else "INCOMPLETE"}
    return out


def layers(c):
    """Two status layers on functions: 'row-passed' (compiled and row golden test passed) and 'swapped' (segment accepted and
    speed gate passed). Any other status word is counted separately so nothing is silently folded into either layer."""
    ensure_aux(c)
    rows = c.execute("select status, count(*) from functions where status!='' group by 1").fetchall()
    d = {r[0]: r[1] for r in rows}
    other = {k: v for k, v in d.items() if k not in ("row-passed", "swapped")}
    return {"row-passed": d.get("row-passed", 0), "swapped": d.get("swapped", 0), "other": other,
            "stale_verifications": c.execute("select count(*) from verifications_stale").fetchone()[0]}


PROTECTED_STATUS = ("row-passed", "swapped")


def row_pass(c, key, target_sha, by="gate"):
    """The only way to reach status 'row-passed': the latest `check` AND `pair` verifications must both be 'pass', both must
    have been recorded against the CURRENT source body hash and against the CURRENT target file hash (evidence
    'target_sha256=<sha>'). Any change to either side after recording means: run check and pair again."""
    ensure_aux(c)
    f = c.execute("select id, body_sha256 from functions where key_text=?", (key,)).fetchone()
    if not f:
        raise PortGaugeError("functions has no such key_text: " + key, 1)
    problems = []
    for kind in ("check", "pair"):
        v = c.execute("select result, body_sha256, evidence from verifications where key_text=? and kind=? order by id desc limit 1",
                      (key, kind)).fetchone()
        if not v:
            problems.append(f"no {kind} verification recorded")
        elif v["result"] != "pass":
            problems.append(f"latest {kind} is {v['result']!r}")
        elif v["body_sha256"] != f["body_sha256"]:
            problems.append(f"{kind} was recorded against a different source body (source changed): rerun")
        elif f"target_sha256={target_sha}" not in (v["evidence"] or ""):
            problems.append(f"{kind} was recorded against a different target file (file changed since): rerun")
    if problems:
        raise PortGaugeError("row-pass refused for " + key + ": " + "; ".join(problems), 1)
    ensure_audit(c)
    c.execute("update functions set status='row-passed', last_by=?, last_at=datetime('now','localtime') where id=?", (by, f["id"]))
    c.commit()
    return {"key_text": key, "status": "row-passed"}


def mark_stuck(c, key, reason, by="convert"):
    """Round limit reached or no progress: status 'stuck' with the reason kept in note2 (never touches row-passed/swapped)."""
    ensure_audit(c)
    r = c.execute("select id, status from functions where key_text=?", (key,)).fetchone()
    if not r or r["status"] in PROTECTED_STATUS:
        raise PortGaugeError("cannot mark stuck: " + key, 1)
    c.execute("update functions set status='stuck', note2=?, last_by=?, last_at=datetime('now','localtime') where id=?",
              (reason[:300], by, r["id"]))
    c.commit()
