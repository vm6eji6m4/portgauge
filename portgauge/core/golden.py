"""Golden records: expected outputs recorded by calling the SOURCE function directly (never by the converted code).

Layout: <golden>/<slug(key)>/case_001.json ... plus meta.json (key, body_sha256 of the source function at record time,
sha256 of every case file). A case: {"input": [positional args], "expected": value, "compare": "exact|parsed_json|float_tol", "tol": x,
"split": "train"|"held"}. An error case has no "expected": {"input": [...], "raises": "ValueError", "split": ...}; the converted function
must NOT return normally there (it must panic/fail); the kind of the exception is kept for the report, and in the hybrid build a failure of
the native function falls back to the original function, which raises the true exception.

split: every case is assigned once, at recording time, by the hash of its input (alternating down the sorted hashes, so both halves are
non-empty whenever there are two or more cases). "train" cases may be shown to the model and quoted in feedback; "held" cases are never
shown (no input, no expected value, no count of passes): they are the final judge. The split is part of the hashed case file, so it cannot
change without the hash check failing.
"""
import hashlib
import json
import os
import re
import shutil

from .db import PortGaugeError

COMPARE = ("exact", "parsed_json", "float_tol")


def slug(key):
    """Readable prefix + first 8 hex of the key's sha256: 'a/b_c.py::x' and 'a/b/c.py::x' can never collide."""
    s = re.sub(r"[^0-9a-zA-Z]+", "_", key).strip("_").lower()
    s = s if s and not s[0].isdigit() else "m_" + s
    return s[:48].rstrip("_") + "_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def case_dir(cfg, key):
    return os.path.join(cfg["golden"], slug(key))


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _row(c, key):
    r = c.execute("select file, qualname, body_sha256 from functions where key_text=?", (key,)).fetchone()
    if not r:
        raise PortGaugeError("functions has no such key_text: " + key, 1)
    return r["file"], r["qualname"], r["body_sha256"]


def _wide(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return not (-2 ** 63 <= v <= 2 ** 63 - 1)
    if isinstance(v, (list, tuple)):
        return any(_wide(x) for x in v)
    if isinstance(v, dict):
        return any(_wide(x) for x in v.values())
    return False


def split_labels(inputs):
    """Deterministic train/held label per input (same order as `inputs`): sort by sha256 of the canonical input JSON, alternate."""
    h = [hashlib.sha256(json.dumps(i, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest() for i in inputs]
    order = sorted(range(len(inputs)), key=lambda n: h[n])
    lab = [None] * len(inputs)
    for rank, n in enumerate(order):
        lab[n] = "train" if rank % 2 == 0 else "held"
    return lab


def record(cfg, c, adapter, key, inputs, compare="exact", tol=0.0, fresh=False, raise_inputs=None, overflow_inputs=None):
    if compare not in COMPARE:
        raise PortGaugeError(f"compare must be one of {COMPARE}", 2)
    if not isinstance(inputs, list) or not inputs or not all(isinstance(x, list) for x in inputs):
        raise PortGaugeError("inputs must be a non-empty JSON list of positional-argument lists", 3 if inputs == [] else 2)
    file, qual, body = _row(c, key)
    raise_inputs, overflow_inputs = raise_inputs or [], overflow_inputs or []
    allin = inputs + raise_inputs + overflow_inputs
    results = adapter.call_function(cfg["source_root"], file, qual, allin, fresh=bool(fresh), python=cfg.get("source_python"))
    bad = [(i, r["error"]) for i, r in enumerate(results[:len(inputs)]) if not r["ok"]]
    if bad:
        raise PortGaugeError("source function raised on inputs given as ordinary cases (give them as raise_inputs to record error cases): "
                             + "; ".join(f"#{i}: {e}" for i, e in bad[:3]), 1)
    nr = len(inputs) + len(raise_inputs)
    quiet = [i for i, r in enumerate(results[len(inputs):nr]) if r["ok"]]
    if quiet:
        raise PortGaugeError(f"raise_inputs #{quiet[0]} did not raise in the source (not an error case)", 1)
    not_wide = [i for i, r in enumerate(results[nr:]) if not (r["ok"] and _wide(r["value"]))]
    if not_wide:
        raise PortGaugeError(f"overflow_inputs #{not_wide[0]} does not give an integer outside the 64-bit range in the source", 1)
    results, err_results = results[:len(inputs)], results[len(inputs):nr]
    d = case_dir(cfg, key)
    if os.path.isdir(d):
        shutil.rmtree(d)
    os.makedirs(d)
    shas = {}
    labels = split_labels(allin)
    cases = [dict({"input": inp, "expected": res["value"], "compare": compare}, **({"tol": tol} if compare == "float_tol" else {}))
             for inp, res in zip(inputs, results)]
    cases += [{"input": inp, "raises": res["exc"]} for inp, res in zip(raise_inputs, err_results)]
    cases += [{"input": inp, "raises": "i64-overflow"} for inp in overflow_inputs]
    for i, (case, lab) in enumerate(zip(cases, labels), 1):
        case["split"] = lab
        p = os.path.join(d, f"case_{i:03d}.json")
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(case, f, ensure_ascii=False, indent=1)
        shas[os.path.basename(p)] = _sha(p)
    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"key": key, "body_sha256": body, "cases": shas, "train": labels.count("train"), "held": labels.count("held"),
                   "error_cases": len(raise_inputs) + len(overflow_inputs)}, f, ensure_ascii=False, indent=1)
    return {"key_text": key, "dir": d, "case_files": len(shas), "cases": len(allin), "error_cases": len(raise_inputs) + len(overflow_inputs), "body_sha256": body}


def load(cfg, c, key):
    """Return the case dir after checking: exists, >=1 case (else exit 3), file hashes intact, source body unchanged."""
    d = case_dir(cfg, key)
    mp = os.path.join(d, "meta.json")
    if not os.path.isfile(mp):
        raise PortGaugeError(f"no golden record for {key} (run `portgauge golden record`)", 3)
    with open(mp, encoding="utf-8") as f:
        meta = json.load(f)
    if not meta["cases"]:
        raise PortGaugeError("golden record has 0 cases: 0 cases is not a pass", 3)
    for name, sha in meta["cases"].items():
        p = os.path.join(d, name)
        if not os.path.isfile(p) or _sha(p) != sha:
            raise PortGaugeError(f"golden case {name} missing or changed since recording (hash mismatch)", 1)
    _, _, body = _row(c, key)
    if body != meta["body_sha256"]:
        raise PortGaugeError("source function body changed since the golden record: re-record", 1)
    return d, meta
