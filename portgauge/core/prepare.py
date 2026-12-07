"""prepare: generate everything a conversion needs before the model is called (signature files, golden inputs, manifest, module state).

Sources, in order of trust: type annotations, default values, docstring examples, literal call-site arguments, and module-level state found
by the source analysis. Test files are never read. Whatever cannot be determined is REPORTED as refused with its reason; nothing is guessed.
The core knows no language: the source adapter describes functions (`analyze`), the target adapter maps neutral types and writes the manifest.

Per function row it writes: graph/<slug>.json (frozen signature + notes), a golden inputs file (<graph>/../inputs/<slug>.json), marks
target_replace=yes, writes the target skeleton, and (unless --no-record) records the golden cases by running the SOURCE function.
Module-level state:
  const (never mutated)   -> `module_constants` in the graph and a note: the card carries the literal value.
  mutable, mode `param`   -> the state becomes an extra by-reference parameter built fresh from its initial value for every case; golden is
                             recorded with the module re-imported for every case; the state after the call is NOT compared.
  mutable, mode `lock`    -> a shared `state` module with a lock-guarded static holding the initial value; signature unchanged; golden is recorded
                             sequentially in one process and replayed in the same order (cases depend on order).
  mutable, unsupported shape (dict, empty collection of unknown element type, tuple ...) -> the function is not converted, with the reason.
"""
import hashlib
import json
import os
import random

from . import golden as G
from .db import PortGaugeError, set_fields

POOLS = {
    "str": ["", "a", "x", "A", "ab", "Ab Cd", "hello world", "  x  ", "x_y-z", "ABC", "abcDef", "123", "a1b2", "UPPER lower", "über straße", "日本語",
            "é", "tab\there", "line\nbreak", "!?.,", "Mixed_Case-and mixed",
            " ", "   ", "\t\n", "中文😀", "👨‍👩‍👧", " x "],   # whitespace only, Chinese + emoji, a joined emoji, no-break space
    "int": [0, 1, -1, 2, 3, 5, 10, 11, 12, 13, 21, 100, 101, -100, 1000, 65535,
            2 ** 31, -2 ** 31, 2 ** 53, 2 ** 62, 2 ** 63 - 1, -2 ** 63],      # large values: arithmetic on them must not wrap silently
    "float": [0.0, 1.0, -1.0, 0.5, 2.5, -0.1, 3.14159, 123.456, 1e-9, 1e9, 1e300, -1e300, 5e-324, -0.0],
    "bool": [True, False],
}


def _wide_int(v):
    """True if v is, or contains, an integer that does not fit a signed 64-bit integer."""
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return not (-2 ** 63 <= v <= 2 ** 63 - 1)
    if isinstance(v, list):
        return any(_wide_int(x) for x in v)
    if isinstance(v, dict):
        return any(_wide_int(x) for x in v.values())
    return False


def pool(t):
    """Boundary-value pool for a neutral type (generic, independent of any project), or None."""
    if t in POOLS:
        return POOLS[t]
    if t and t.startswith("list[") and t.endswith("]"):
        inner = pool(t[5:-1])
        if inner is None:
            return None
        return [[], [inner[0]], [inner[1], inner[2]], inner[:4]]
    return None


def _rng(key):
    return random.Random(int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16))


MAX_ERROR_CASES = 6    # error cases (inputs on which the source raises) recorded as golden cases; the converted function must not return normally there
REPEATS = 5     # repeated calls that must agree for a function with no parameters


def build_inputs(key, types, extra, max_cases):
    """Doc-example and call-site argument lists first, then boundary combinations by type (all of them for one parameter, a deterministic
    sample of the cross product for several). Duplicates removed; at most max_cases (extras always kept)."""
    seen, out = set(), []
    for args in extra:
        k = json.dumps(args, sort_keys=True, ensure_ascii=False)
        if len(args) == len(types) and k not in seen:
            seen.add(k)
            out.append(args)
    pools = [pool(t) for t in types]
    if any(p is None for p in pools):
        return out
    total = 1
    for p in pools:
        total *= len(p)
    if total <= max_cases:
        import itertools
        combos = [list(x) for x in itertools.product(*pools)]
    else:
        r = _rng(key)
        combos = [[r.choice(p) for p in pools] for _ in range(max_cases * 3)]
    for args in combos:
        k = json.dumps(args, sort_keys=True, ensure_ascii=False)
        if k not in seen and len(out) < max(max_cases, len(extra)):
            seen.add(k)
            out.append(args)
    return out


def _types(a, calls, doc, S):
    """Neutral type per parameter: annotation, else the types of its default / doc-example / call-site values (must agree). Returns (types, why)."""
    out = []
    for i, p in enumerate(a["params"]):
        if p["type"]:
            out.append(p["type"])
            continue
        vals = [x[i] for x in doc + calls if len(x) > i]
        if p["has_default"] and p["default"] is not None:
            vals.append(p["default"])
        ts = {S.value_type(v) for v in vals}
        if len(ts) == 1 and None not in ts:
            out.append(next(iter(ts)))
        elif p["annotated"]:
            return None, f"parameter {p['name']} has an annotation outside the supported types (str, int, float, bool, list of these)"
        else:
            return None, f"cannot determine the type of parameter {p['name']} (no annotation; examples/defaults give {sorted(map(str, ts)) or 'nothing'})"
    return out, None


def knowledge_topics(kb, dirs, terms, limit=8):
    """Semantics rows whose topic contains every word of a construct phrase (whole words). Most-matched first, at most `limit`."""
    rows, _ = kb.load("semantics", dirs)
    score = {}
    for term in terms:
        want = set(kb.tok(term).split())
        for r in rows:
            if want and want <= set(kb.tok(r["topic"]).split()):
                score[r["topic"]] = score.get(r["topic"], 0) + 1
    return [t for t, _ in sorted(score.items(), key=lambda x: (-x[1], x[0]))][:limit]


def prepare(cfg, c, S, T, keys=None, state_mode="param", max_cases=200, record=True, force=False, package_name="converted"):
    """Prepare function rows. keys=None: every top-level public function. Returns {"prepared": [...], "refused": [...], "manifest": ..., "deps": ...}."""
    if state_mode not in ("param", "lock"):
        raise PortGaugeError("state mode must be 'param' or 'lock'", 2)
    if keys:
        rows = [dict(r) for k in keys for r in c.execute("select id,key_text,file,qualname,kind from functions where key_text=?", (k,))]
        if len(rows) != len(keys):
            raise PortGaugeError("some keys are not in the functions inventory", 1)
    else:
        rows = [dict(r) for r in c.execute("select id,key_text,file,qualname,kind from functions where kind='function' order by id")
                if "." not in r["qualname"] and not r["qualname"].startswith("_")]
    if not rows:
        raise PortGaugeError("no function rows to prepare (0 rows is not a pass)", 3)
    from . import kb
    pair, dirs = kb.dirs_for(cfg)
    prepared, refused, deps, notes, lock_states = [], [], {"serde_json": "1"}, [], {}
    for r in rows:
        key, why = r["key_text"], None
        try:
            a = S.analyze(cfg["source_root"], r["file"], r["qualname"])
        except (SyntaxError, UnicodeDecodeError, OSError, ValueError) as e:
            refused.append({"key": key, "reason": f"source file could not be analysed: {type(e).__name__}"})
            continue
        if a.get("unsupported"):
            refused.append({"key": key, "reason": a["unsupported"]})
            continue
        name = r["qualname"]
        if not T.valid_function_name(name):
            refused.append({"key": key, "reason": f"{name!r} is not usable as a target function name"})
            continue
        types, why = _types(a, a["call_sites"], a["doc_examples"], S)
        if why:
            refused.append({"key": key, "reason": why})
            continue
        ttypes = [T.map_type(t) for t in types]
        if None in ttypes:
            refused.append({"key": key, "reason": "a parameter type has no target mapping: " + ", ".join(t for t, m in zip(types, ttypes) if m is None)})
            continue
        consts, states = [], []
        for s in a["state"]:
            if s["kind"] == "const":
                consts.append({"name": s["name"], "value": s["init"], "line": s["line"]})
            else:
                rt = T.state_type(s["py_kind"], s["neutral"])
                if rt is None:
                    why = (f"mutable module state {s['name']} ({s['py_kind']}) has a shape that cannot be converted "
                           f"(unknown element type, dict, tuple or non-literal start value); not converted")
                    break
                states.append({"name": s["name"], "state_type": rt, "init": s["init"], "access": s["access"]})
        if why:
            refused.append({"key": key, "reason": why})
            continue
        inputs = build_inputs(key, types, a["doc_examples"] + a["call_sites"], max_cases)
        zero = not types
        if zero:                                    # only one possible input: call it several times instead of asking for 5 different inputs
            inputs = [[] for _ in range(REPEATS)]
        if not inputs:
            refused.append({"key": key, "reason": "no inputs could be built (no examples and no boundary pool for these types)"})
            continue
        fresh = bool(states) and state_mode == "param"
        try:
            if zero:      # one process per call: a coarse clock (about 15 ms on Windows) gives the same time to five calls made in a row
                res = [S.call_function(cfg["source_root"], r["file"], r["qualname"], [[]], fresh=fresh, python=cfg.get("source_python"))[0] for _ in inputs]
            else:
                res = S.call_function(cfg["source_root"], r["file"], r["qualname"], inputs, fresh=fresh, python=cfg.get("source_python"))
        except PortGaugeError as e:
            if e.code == 2:
                raise
            refused.append({"key": key, "reason": "source function could not be loaded: " + str(e).split("(exit")[-1][:160]})
            continue
        # the three things that must match, not only the returned value: an argument changed in place and module
        # state changed by the call cannot be carried by a plain function, so a function that does either is not converted
        mut = [i for i, x in zip(inputs, res) if x.get("mutated")]
        if mut:
            refused.append({"key": key, "reason": f"changes its own argument in place (e.g. input {json.dumps(mut[0], ensure_ascii=False)[:60]}); "
                            "the converted function would not reproduce that, so it is not converted"})
            continue
        declared = {st["name"] for st in states}
        undeclared = sorted({n for x in res for n in x.get("state_changed", [])} - declared)
        if undeclared:
            refused.append({"key": key, "reason": "changes module-level state it does not read in a form portgauge tracks: " + ", ".join(undeclared[:4])})
            continue
        # results an i64 cannot hold: not golden values (nothing to compare against) but "must not return normally" cases, so a silent
        # wrap-around in the converted function is caught; in the hybrid build the native overflow check hands such calls to the source
        wide_in = [i for i, x in zip(inputs, res) if x["ok"] and _wide_int(x["value"])]
        good = [(i, x) for i, x in zip(inputs, res) if x["ok"] and not _wide_int(x["value"])]
        raise_all = [(i, x["exc"]) for i, x in zip(inputs, res) if not x["ok"] and x.get("exc") and "not JSON serializable" not in x.get("error", "")]
        per_kind, raise_in = {}, []
        for i, k in raise_all:                       # up to 2 inputs of every exception kind seen, so no kind is crowded out
            if per_kind.get(k, 0) < 2:
                per_kind[k] = per_kind.get(k, 0) + 1
                raise_in.append((i, k))
        over_in = wide_in[:MAX_ERROR_CASES]
        dropped = len(inputs) - len(good)
        limited = [x for x in res if x.get("limit")]
        if limited and (zero or len(good) < 5 or 2 * len(limited) > len(inputs)):
            # the inputs that hit the time/memory limit are not compared; when that leaves too little to judge by, the function stays in Python
            refused.append({"key": key, "reason": f"evidence insufficient, kept in Python: {len(limited)} of {len(inputs)} inputs exceeded the resource limit "
                            f"(not compared), {len(good)} comparable (needs at least 5 comparable and at most half of the inputs limited)"})
            continue
        if zero:
            vals = {json.dumps(x["value"], sort_keys=True, ensure_ascii=False) for _, x in good} if len(good) == len(inputs) else set()
            if len(vals) != 1:
                refused.append({"key": key, "reason": f"no parameters, and {REPEATS} repeated calls do not give one stable result"
                                f" ({len(good)} ran, {len(vals)} distinct results): depends on time, randomness, environment or state"})
                continue
            good, dropped = good[:1], 0             # one golden case: the repeats only proved it is stable
        elif len(good) < 5:
            bad = [x["error"] for x in res if not x["ok"] and "Object of type " in x.get("error", "") and "not JSON serializable" in x["error"]]
            unser = sorted({e.split("Object of type ")[1].split(" is not")[0] for e in bad})
            if bad and len(good) + len(bad) >= 5:     # it ran, but the result is not a value the golden file can hold
                refused.append({"key": key, "reason": "return type not supported: " + ", ".join(unser) + " (only values JSON can carry are compared)"})
                continue
            refused.append({"key": key, "reason": f"only {len(good)} of {len(inputs)} generated inputs run without raising in the source (golden needs at least 5)"
                            + (f"; raises {a['raises']}" if a["raises"] else "")})
            continue
        rtypes = {S.value_type(x["value"]) for _, x in good}
        rt = a["returns"] or (next(iter(rtypes)) if len(rtypes) == 1 and None not in rtypes else None)
        if rt is None or T.map_type(rt) is None:
            refused.append({"key": key, "reason": "return type cannot be determined (no usable annotation; results are " + str(sorted(map(str, rtypes))) + ")"})
            continue
        inputs = [i for i, _ in good]
        params = [{"name": p["name"], "type": t} for p, t in zip(a["params"], ttypes)]
        if states and state_mode == "param":
            params += [T.state_param(s) for s in states]
        graph = {"target_lang": cfg["target_lang"], "target_fn": name, "params": params, "returns": T.map_type(rt)}
        graph["raises"] = list(a["raises"])             # facts the hybrid build needs to decide whether a function may be swapped in
        graph["dropped_inputs"] = dropped
        graph["resource_limited_inputs"] = sum(1 for x in res if x.get("limit"))     # hit the time or memory limit: not compared, not a pass, not a fail
        graph["error_cases"] = len(raise_in) + len(over_in)
        graph["error_kinds"] = sorted({k for _, k in raise_in} | ({"i64-overflow"} if over_in else set()))
        know = knowledge_topics(kb, dirs, a.get("constructs", []))
        if know:
            graph["knowledge"] = know
        note = []
        if consts:
            graph["module_constants"] = [{"name": x["name"], "value": x["value"]} for x in consts]
            note.append("Module-level constants the source function reads (declare them inside the function file; values are exact): "
                        + ", ".join(x["name"] for x in consts) + ".")
        if states:
            note.append(T.state_note(state_mode, states))
        if states and state_mode == "lock":
            graph["state"] = [{"name": s["name"], "type": s["state_type"], "init": s["init"], "mode": "lock"} for s in states]
            for s in states:
                lock_states[s["name"]] = s
        if a["raises"]:
            note.append("The source raises " + ", ".join(a["raises"]) + " for some inputs; the golden file holds error cases for them: on those inputs "
                        "the function must NOT return a value (panic); everything else must return exactly what the source returns.")
        if note:
            graph["notes"] = " ".join(note)
        gp = os.path.join(cfg["graph"], G.slug(key) + ".json")
        os.makedirs(os.path.dirname(gp), exist_ok=True)
        with open(gp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(graph, f, ensure_ascii=False, indent=1)
        ip = os.path.join(os.path.dirname(os.path.abspath(cfg["graph"])), "inputs", G.slug(key) + ".json")
        os.makedirs(os.path.dirname(ip), exist_ok=True)
        with open(ip, "w", encoding="utf-8", newline="\n") as f:
            json.dump(inputs, f, ensure_ascii=False)
        if raise_in or over_in:
            with open(ip[:-5] + ".raises.json", "w", encoding="utf-8", newline="\n") as f:
                json.dump({"raises": [i for i, _ in raise_in], "overflow": over_in}, f, ensure_ascii=False)
        set_fields(c, "functions", r["id"], {"target_replace": "yes"}, "prepare")
        for mod in a["imports"]:
            hit = kb.lookup("equivalents", dirs, mod)
            cr = next((T.crate_for(x["rust_side"]) for x in hit["rows"] if T.crate_for(x["rust_side"])), None) if hit["found"] else None
            if cr and cr != "serde_json":
                v = T.crate_cached(cr)
                if v:
                    deps[cr] = v.split(".")[0] if not v.startswith("0.") else ".".join(v.split(".")[:2])
                else:
                    notes.append(f"{key}: imports {mod}; the knowledge table suggests library {cr}, which is not in the local offline package cache (an offline build cannot use it)")
        prepared.append({"key": key, "params": [p["type"] for p in params], "returns": graph["returns"], "cases": len(inputs), "dropped_inputs": dropped,
                         "state": [s["name"] for s in states], "constants": [x["name"] for x in consts], "fresh_per_case": fresh, "from": {
                             "examples": len(a["doc_examples"]), "call_sites": len(a["call_sites"])}, "_fresh": fresh, "_gp": gp})
    if not prepared:
        return {"prepared": [], "refused": refused, "manifest": None, "deps": deps, "notes": notes}
    ws = cfg["target_workspace"]
    man = T.write_manifest(ws, package_name, deps, force)
    if lock_states:
        T.write_state_module(ws, list(lock_states.values()))
    for p in prepared:
        T.write_skeleton(ws, p["key"], T.load_graph(cfg, p["key"]))
    if record:
        for p in prepared:
            ip = os.path.join(os.path.dirname(os.path.abspath(cfg["graph"])), "inputs", G.slug(p["key"]) + ".json")
            inputs = json.load(open(ip, encoding="utf-8"))
            is_float = T.load_graph(cfg, p["key"])["returns"] == "f64"
            rp = ip[:-5] + ".raises.json"
            side = json.load(open(rp, encoding="utf-8")) if os.path.isfile(rp) else {"raises": [], "overflow": []}
            G.record(cfg, c, S, p["key"], inputs, "float_tol" if is_float else "exact", 1e-9 if is_float else 0.0, fresh=p["_fresh"], raise_inputs=side["raises"], overflow_inputs=side["overflow"])
    for p in prepared:
        p.pop("_fresh"), p.pop("_gp")
    return {"prepared": prepared, "refused": refused, "manifest": man, "deps": deps, "notes": notes, "state_mode": state_mode}
