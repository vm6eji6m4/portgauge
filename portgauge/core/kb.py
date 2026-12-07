"""Knowledge tables: per language pair, TSV is the source of truth. Lookup never invents an answer: no row = reported gap."""
import csv
import os
import re
import sqlite3

from .db import PortGaugeError

KINDS = {"semantics": ("semantics.tsv", "topic"), "equivalents": ("equivalents.tsv", "py_side"),
         "types": ("types.tsv", "py_type"), "ops": ("ops.tsv", "py_op")}


def bundled_dir(pair):
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "knowledge", pair)


def dirs_for(cfg):
    short = {"python": "py"}.get
    # one directory per unordered pair: both directions share the same rows (column `direction`: both | <a>-to-<b>)
    pair = "-".join(sorted([short(cfg["source_lang"], cfg["source_lang"]), short(cfg["target_lang"], cfg["target_lang"])]))
    out = []
    if cfg.get("knowledge"):
        out.append(cfg["knowledge"])
    out.append(bundled_dir(pair))
    return pair, out


def load(kind, dirs):
    """Rows from the first directory holding the file (project override wins, then bundled)."""
    fn, _ = KINDS[kind]
    for d in dirs:
        p = os.path.join(d, fn)
        if os.path.exists(p):
            with open(p, encoding="utf-8", newline="") as f:
                return [{k: (v or "") for k, v in r.items() if k is not None} for r in csv.DictReader(f, delimiter="\t")], p
    raise PortGaugeError(f"knowledge file {fn} not found in {dirs}; no knowledge for this language pair", 2)


def tok(s):
    return " ".join(m.group(0).lower() for m in re.finditer(r"[㐀-䶿一-鿿豈-﫿぀-ヿ가-힯]|[A-Za-z0-9]+", s))


def _name(s):
    """Package / symbol name for exact comparison: lower case, runs of `-_.` folded, `numpy.` read as `np.`."""
    s = re.sub(r"^numpy\.", "np.", s.strip().lower())
    return re.sub(r"[-_.]+", "-", s)


def _keys(kind, cell):
    """Names a table cell stands for. equivalents / types: the whole cell (types: without a `[...]` suffix). ops: every called
    name in the expression(s), e.g. `np.linspace(0., 10., 11) or np.r_[:10.:11j]` gives np.linspace and np.r_."""
    if kind == "ops":
        return {_name(m) for m in re.findall(r"([A-Za-z_][\w.]*)\s*[(\[]", cell)}
    return {_name(re.sub(r"\[.*$", "", cell))} if kind == "types" else {_name(cell)}


def lookup(kind, dirs, term, keycol=None):
    """keycol: column to match on; equivalents default to the source-side library column (py_side), pass `rust_side`
    for the reverse direction. equivalents / types / ops match the NAME exactly (case and `-_.` folded); a dotted term also
    matches its root package (`numpy.linalg.norm` finds the numpy row). semantics topics are phrases: token-substring match."""
    rows, path = load(kind, dirs)
    keycol = keycol or KINDS[kind][1]
    if kind == "semantics":
        t = tok(term)
        hits = [r for r in rows if t and (t in tok(r[keycol]) or tok(r[keycol]) in t)]
    else:
        want = {_name(term)}
        if "." in term and kind == "equivalents":
            want.add(_name(term.split(".")[0]))
        kk = kind if keycol == KINDS[kind][1] else "equivalents"
        hits = [r for r in rows if want & _keys(kk, r[keycol])]
    return {"kind": kind, "term": term, "source_file": path, "found": bool(hits), "rows": hits,
            "note": "" if hits else f"TABLE GAP: no {kind} row matches {term!r}; do not invent one, add it to {path}"}


def search(dirs, query, limit=10):
    """Full-text search over every knowledge row (CJK per character, Latin per word, phrase match)."""
    con = sqlite3.connect(":memory:")
    try:
        con.execute("create virtual table k using fts5(body, tokenize='unicode61')")
    except sqlite3.OperationalError as e:
        raise PortGaugeError("SQLite FTS5 is not available in this Python build: " + str(e), 2)
    store = []
    for kind in KINDS:
        rows, path = load(kind, dirs)
        for r in rows:
            store.append((kind, r))
            con.execute("insert into k(body) values (?)", (tok(" ".join(r.values())),))
    phrase = '"' + tok(query).replace('"', "") + '"'
    ids = [r[0] for r in con.execute("select rowid from k where k match ? limit ?", (phrase, limit))] if tok(query) else []
    hits = [{"kind": store[i - 1][0], **store[i - 1][1]} for i in ids]
    return {"query": query, "hits": hits, "found": bool(hits),
            "note": "" if hits else "no knowledge row matches; this is a table gap, not proof the behaviour is the same"}


def source_col(cfg):
    """Equivalents column holding the SOURCE language's library name: py_side when converting from Python, rust_side when to it."""
    short = {"python": "py"}.get(cfg["source_lang"], cfg["source_lang"])
    return f"{short}_side"
