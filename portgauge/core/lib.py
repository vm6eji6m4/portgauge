"""Library tables: lib_defaults (parameter defaults of a library call vs what the project passes) and lib_internals
(curated library behaviours anchored to a source line, checked against the real file)."""
import csv
import os

from .db import PortGaugeError, ensure_audit, SETTABLE

SETTABLE["lib_defaults"] = ["target_step", "target_value", "status", "test", "py_compare", "note2"]
SETTABLE["lib_internals"] = ["status", "test", "py_compare", "note2"]


def ensure(c):
    c.execute("CREATE TABLE IF NOT EXISTS lib_defaults (id INTEGER PRIMARY KEY, key_text TEXT UNIQUE, package TEXT, function TEXT, "
              "param TEXT, default_val TEXT, passed_n INTEGER, passed_values TEXT, target_step TEXT DEFAULT '', target_value TEXT DEFAULT '', "
              "status TEXT DEFAULT '', test TEXT DEFAULT '', py_compare TEXT DEFAULT '', note2 TEXT DEFAULT '')")
    c.execute("CREATE TABLE IF NOT EXISTS lib_internals (id INTEGER PRIMARY KEY, key_text TEXT UNIQUE, behavior TEXT, anchor_file TEXT, "
              "anchor_line INTEGER, anchor_text TEXT, step TEXT, status TEXT DEFAULT '', test TEXT DEFAULT '', py_compare TEXT DEFAULT '', "
              "note2 TEXT DEFAULT '')")
    ensure_audit(c)


def _passed(c, package, func_short):
    """For each keyword name, how many project call rows pass it and with which values."""
    n, vals, total = {}, {}, 0
    for sym, kw in c.execute("select symbol, keyword_args from extlib_calls where kind='call'"):
        if not sym.startswith(package) or sym.split(".")[-1] != func_short:
            continue
        total += 1
        for part in (kw or "").split("; "):
            if "=" in part:
                k, v = part.split("=", 1)
                n[k] = n.get(k, 0) + 1
                vals.setdefault(k, []).append(v)
    return total, n, vals


def put_defaults(c, package, function, params):
    """params: [(name, default_text)] from the source adapter. Upsert by key; human fields are never touched."""
    ensure(c)
    short = function.split(".")[-1]
    total, n, vals = _passed(c, package, short)
    added = updated = 0
    for name, dflt in params:
        key = f"{package}::{function}::{name}"
        pv = " | ".join(sorted(set(vals.get(name, []))))[:300]
        ex = c.execute("select id from lib_defaults where key_text=?", (key,)).fetchone()
        if ex:
            c.execute("update lib_defaults set default_val=?, passed_n=?, passed_values=? where id=?", (dflt, n.get(name, 0), pv, ex[0]))
            updated += 1
        else:
            c.execute("insert into lib_defaults (key_text,package,function,param,default_val,passed_n,passed_values) values (?,?,?,?,?,?,?)",
                      (key, package, function, name, dflt, n.get(name, 0), pv))
            added += 1
    c.commit()
    return {"package": package, "function": function, "params": len(params), "project_call_rows": total, "added": added, "updated": updated}


def import_internals(c, tsv_path, anchor_root):
    """TSV columns: key_text, behavior, anchor_file, anchor_line, anchor_text, step. Every anchor is checked against the real
    file; a row whose anchor text is not on that line is rejected (and reported), never stored."""
    ensure(c)
    ok, bad = 0, []
    with open(tsv_path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            p = os.path.join(anchor_root, r["anchor_file"].replace("/", os.sep))
            try:
                line = open(p, encoding="utf-8").read().split("\n")[int(r["anchor_line"]) - 1]
                good = r["anchor_text"] in line
            except Exception as e:
                good, line = False, repr(e)[:60]
            if not good:
                bad.append({"key_text": r["key_text"], "anchor": f"{r['anchor_file']}:{r['anchor_line']}"})
                continue
            ex = c.execute("select id from lib_internals where key_text=?", (r["key_text"],)).fetchone()
            vals = (r["behavior"], r["anchor_file"], int(r["anchor_line"]), r["anchor_text"], r.get("step", ""))
            if ex:
                c.execute("update lib_internals set behavior=?, anchor_file=?, anchor_line=?, anchor_text=?, step=? where id=?", vals + (ex[0],))
            else:
                c.execute("insert into lib_internals (behavior,anchor_file,anchor_line,anchor_text,step,key_text) values (?,?,?,?,?,?)", vals + (r["key_text"],))
            ok += 1
    c.commit()
    if not ok and not bad:
        raise PortGaugeError("internals TSV had 0 rows", 3)
    return {"imported": ok, "rejected_anchor_mismatch": bad}


def check_internals(c, anchor_root):
    """Re-verify stored anchors against the files (library upgraded or lines moved => drift is reported)."""
    ensure(c)
    drift = []
    for key, f, ln, txt in c.execute("select key_text, anchor_file, anchor_line, anchor_text from lib_internals"):
        try:
            line = open(os.path.join(anchor_root, f.replace("/", os.sep)), encoding="utf-8").read().split("\n")[ln - 1]
            if txt not in line:
                drift.append(key)
        except Exception:
            drift.append(key)
    return {"checked": c.execute("select count(*) from lib_internals").fetchone()[0], "drift": drift}
