"""scan-rust: text scan of .rs files for constructs a finished port must not contain.

Rules (hit): todo!(), unimplemented!(), .unwrap(), .expect(, `unsafe`, #[allow(.
A match inside a string literal or comment is reported as 'suspected' (not a hit) so false alarms do not
make people switch the scan off. Allow-list file scan_allow.toml: [[allow]] file= line= reason= (reason required).
Scanning zero files is an error (exit 3), never a pass.
"""
import os
import re
import tomllib

from ...core.db import PortGaugeError

RULES = [
    ("todo", re.compile(r"\btodo!\s*[\(\[{]")),
    ("unimplemented", re.compile(r"\bunimplemented!\s*[\(\[{]")),
    ("unwrap", re.compile(r"\.unwrap\s*\(\s*\)")),
    ("expect", re.compile(r"\.expect\s*\(")),
    ("unsafe", re.compile(r"\bunsafe\b")),
    ("allow-attr", re.compile(r"#!?\[\s*allow\s*\(")),
]


def _mask(src):
    """Return a bool list: True where the character is inside a comment or string/char literal."""
    n = len(src)
    m = [False] * n
    i = 0
    while i < n:
        c = src[i]
        if src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                m[k] = True
            i = j
        elif src.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if src.startswith("/*", j):
                    depth += 1
                    j += 2
                elif src.startswith("*/", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            for k in range(i, min(j, n)):
                m[k] = True
            i = j
        elif c == "r" and re.match(r'r#*"', src[i:i + 40]) and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == "_")):
            hashes = len(re.match(r"r(#*)", src[i:]).group(1))
            end = src.find('"' + "#" * hashes, i + 2 + hashes)
            j = n if end < 0 else end + 1 + hashes
            for k in range(i, j):
                m[k] = True
            i = j
        elif c == '"':
            j = i + 1
            while j < n and src[j] != '"':
                j += 2 if src[j] == "\\" else 1
            j = min(j + 1, n)
            for k in range(i, j):
                m[k] = True
            i = j
        elif c == "'":
            mm = re.match(r"'(\\.[^']*|[^\\'])'", src[i:i + 12])
            if mm:
                for k in range(i, i + mm.end()):
                    m[k] = True
                i += mm.end()
            else:
                i += 1          # a lifetime such as 'a
        else:
            i += 1
    return m


def load_allow(path):
    if not path or not os.path.isfile(path):
        return []
    with open(path, "rb") as f:
        data = tomllib.load(f)
    out = []
    for a in data.get("allow", []):
        if not str(a.get("reason", "")).strip():
            raise PortGaugeError(f"{path}: allow entry without a reason: {a}", 2)
        out.append({"file": a["file"].replace("\\", "/"), "line": int(a["line"]), "reason": a["reason"]})
    return out


def scan(scope, allow_path=None):
    if not os.path.exists(scope):
        raise PortGaugeError(f"scope not found: {scope}", 2)
    if os.path.isfile(scope):
        files = [scope]
    else:
        files = []
        for root, dirs, fs in os.walk(scope):
            dirs[:] = [d for d in dirs if d not in ("target", ".git", ".jobs", ".pg_targets")]
            files += [os.path.join(root, f) for f in fs if f.endswith(".rs")]
    files.sort()
    if not files:
        raise PortGaugeError(f"no .rs files under {scope}: 0 files scanned is not a pass", 3)
    base = scope if os.path.isdir(scope) else os.path.dirname(scope)
    allow = load_allow(allow_path)
    hits, suspected, allowed = [], [], []
    for fp in files:
        rel = os.path.relpath(fp, base).replace("\\", "/")
        with open(fp, encoding="utf-8") as f:
            src = f.read()
        mask = _mask(src)
        starts = [0] + [i + 1 for i, ch in enumerate(src) if ch == "\n"]
        for rule, rx in RULES:
            for mt in rx.finditer(src):
                line = sum(1 for s in starts if s <= mt.start())
                item = {"rule": rule, "at": f"{rel}:{line}"}
                if mask[mt.start()]:
                    suspected.append(item)
                elif any(a["file"] == rel and a["line"] == line for a in allow):
                    allowed.append(item)
                else:
                    hits.append(item)
    return {"files_scanned": len(files), "hits": hits, "suspected": suspected, "allowed": allowed}
