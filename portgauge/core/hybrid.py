"""hybrid: put converted functions back into the ORIGINAL project and leave everything else as it was.

`build` picks the rows that passed, writes a thin binding over the converted code, builds it into <base>/.portgauge/hybrid/pkg/ and
copies the shell (shim) next to it. The project's files are never touched: the shell swaps functions in memory after each module is
imported, per function, switchable one by one (switch.json). `check` runs the project's own tests twice (everything left to the source,
then the swapped build) and compares test by test; with --plant it also spoils one swapped function at a time to learn which functions the
original tests really watch. Not exercised = not tested = never reported as passed.
"""
import json
import os
import re
import shutil

from . import db as D
from ..adapters import source_adapter, target_adapter

NATIVE_TYPES = re.compile(r"^(i64|f64|bool|String|Vec<(i64|f64|bool|String)>)$")


def paths(cfg):
    root = os.path.join(cfg["base"], ".portgauge", "hybrid")
    return {"root": root, "native": os.path.join(root, "native"), "pkg": os.path.join(root, "pkg")}


def _graph(cfg, key):
    from . import golden as G
    p = os.path.join(cfg["graph"], G.slug(key) + ".json")
    if not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def select(cfg, c):
    """-> (items, left_out). A row is swapped in only if it passed its golden test AND nothing about it is outside what the shell can
    keep exact: no state, every raising/overflowing input covered by an error case (the native function must fail there; the shell then calls the source), plain module-level function, simple types."""
    from . import golden as G
    S = source_adapter(cfg["source_lang"])
    items, left = [], []
    for r in c.execute("select key_text, file, qualname, status from functions where status in ('row-passed','swapped') order by key_text"):
        key, file, qn = r[0], r[1], r[2]
        g = _graph(cfg, key)
        why = None
        if g is None:
            why = "no graph file"
        elif "." in qn:
            why = "method or nested definition (not swapped in yet)"
        elif g.get("state"):
            why = "uses module state"
        elif any("&mut" in p["type"] for p in g["params"]):
            why = "mutable state parameter"
        elif "raises" not in g or "dropped_inputs" not in g:
            why = "graph predates the facts the hybrid build needs; run `prepare --force` again"
        elif g["dropped_inputs"] and not g.get("error_cases"):
            why = "the source raises or overflows on some inputs and no error case was recorded for them (re-run `prepare --force`)"
        elif set(g["raises"]) - set(g.get("error_kinds", [])):
            why = "the source can raise " + ", ".join(sorted(set(g["raises"]) - set(g.get("error_kinds", [])))) + " but no input that does so was found to check"
        elif not all(NATIVE_TYPES.match(p["type"]) for p in g["params"]) or not NATIVE_TYPES.match(g["returns"]):
            why = "type outside i64/f64/bool/String/Vec of those"
        if why:
            left.append({"key": key, "reason": why})
            continue
        mod, _ = S.module_info(cfg["source_root"], file)
        items.append({"key": key, "file": file, "module": mod, "qualname": qn, "slug": G.slug(key), "target_fn": g["target_fn"],
                      "params": g["params"], "returns": g["returns"], "ast_sha": S.function_hash(cfg["source_root"], file, qn)})
    return items, left


def build(cfg, python, maturin):
    S, T = source_adapter(cfg["source_lang"]), target_adapter(cfg["target_lang"])
    c = D.connect(cfg["db"])
    try:
        items, left = select(cfg, c)
    finally:
        c.close()
    if not items:
        raise D.PortGaugeError("no converted function can be swapped in (" + (f"{len(left)} left out, first: {left[0]['reason']}" if left else "none passed") + ")", 3)
    p = paths(cfg)
    T.hybrid_write(cfg["target_workspace"], items, p["native"])
    if os.path.isdir(p["pkg"]):
        for f in os.listdir(p["pkg"]):
            if f.startswith(T.hybrid_module_name()) or f.startswith("stats_"):
                full = os.path.join(p["pkg"], f)
                shutil.rmtree(full) if os.path.isdir(full) else os.remove(full)
    wheel = T.hybrid_build(p["native"], p["pkg"], maturin, python)
    shutil.copyfile(S.shim_file(), os.path.join(p["pkg"], "portgauge_shim.py"))
    with open(os.path.join(p["pkg"], "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"native_module": T.hybrid_module_name(), "items": items}, f, ensure_ascii=False, indent=1)
    sw = os.path.join(p["pkg"], "switch.json")
    old = json.load(open(sw, encoding="utf-8")) if os.path.isfile(sw) else {"default": "native"}
    with open(sw, "w", encoding="utf-8", newline="\n") as f:
        json.dump(old, f, indent=1)
    return {"swapped": [i["key"] for i in items], "left_out": left, "pkg": p["pkg"], "wheel": wheel}


def switch(cfg, key, mode):
    """mode: native | python. key 'default' sets the fallback for every function not named."""
    if mode not in ("native", "python"):
        raise D.PortGaugeError("mode must be native or python", 2)
    p = paths(cfg)
    man = os.path.join(p["pkg"], "manifest.json")
    if not os.path.isfile(man):
        raise D.PortGaugeError("no hybrid build yet (run `portgauge hybrid build`)", 2)
    keys = {i["key"] for i in json.load(open(man, encoding="utf-8"))["items"]}
    if key != "default" and key not in keys:
        raise D.PortGaugeError(f"{key} is not part of the hybrid build", 2)
    sp = os.path.join(p["pkg"], "switch.json")
    sw = json.load(open(sp, encoding="utf-8"))
    sw[key] = mode
    with open(sp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(sw, f, indent=1)
    return sw


def _run(S, p, interpreter, test_args, cwd, extra, name, off):
    return S.run_tests(interpreter, test_args, cwd, p["pkg"], extra, os.path.join(p["root"], f"junit_{name}.xml"), off)


def release_golden(cfg, keys):
    """Final check: the golden cases (visible and hidden, error cases included) again with optimisation on and overflow-checks on, the way
    the native module is built. Returns {"ok", "failed": {key: reason}, "ran": n}."""
    T = target_adapter(cfg["target_lang"])
    c = D.connect(cfg["db"])
    failed, ran = {}, 0
    try:
        for k in keys:
            try:
                r = T.run_pair(cfg, c, k, release=True)
                ran += 1
                if not r["ok"]:
                    failed[k] = f"{r['cases_total'] - r['cases_passed']} of {r['cases_total']} cases fail in the release build"
            except D.PortGaugeError as e:
                failed[k] = str(e)[:160]
    finally:
        c.close()
    return {"ok": ran > 0 and not failed, "failed": failed, "ran": ran}


def check(cfg, interpreter, test_args, cwd, extra_paths, plant=False, plant_limit=None):
    """Original tests: control (all source) vs hybrid, test by test. ok only when the two lists of test ids are identical, every outcome
    is the same, the control actually ran tests, and at least one swapped function was really called (otherwise nothing was tested)."""
    S = source_adapter(cfg["source_lang"])
    p = paths(cfg)
    ctl = _run(S, p, interpreter, test_args, cwd, extra_paths, "control", True)
    hyb = _run(S, p, interpreter, test_args, cwd, extra_paths, "hybrid", False)
    a, b = S.read_test_results(ctl["junit"]), S.read_test_results(hyb["junit"])
    missing, extra = sorted(set(a) - set(b)), sorted(set(b) - set(a))
    changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])
    count = lambda d, o: sum(1 for v in d.values() if v == o)   # noqa: E731
    fn = {}
    for k, s in hyb["stats"].items():
        fn[k] = {**s, "exercised": s.get("native", 0) > 0}
    res = {"control": {"rc": ctl["rc"], "seconds": ctl["seconds"], "tests": len(a), "passed": count(a, "passed"), "failed": count(a, "failed") + count(a, "error"),
                       "skipped": count(a, "skipped")},
           "hybrid": {"rc": hyb["rc"], "seconds": hyb["seconds"], "tests": len(b), "passed": count(b, "passed"), "failed": count(b, "failed") + count(b, "error"),
                      "skipped": count(b, "skipped")},
           "missing_tests": missing[:20], "extra_tests": extra[:20], "changed_outcomes": changed[:20],
           "functions": fn, "problems": hyb["problems"], "tail": hyb["tail"]}
    # the test-list rules: every test that passed before is still there and still passes; nothing newly skipped
    res["pre_passing_lost"] = sorted(k for k, v in a.items() if v == "passed" and b.get(k) != "passed")[:20]
    res["extra_skips"] = sorted(k for k, v in b.items() if v == "skipped" and a.get(k) != "skipped")[:20]
    res["not_exercised"] = sorted(k for k, v in fn.items() if not v["exercised"])
    res["fallbacks"] = {k: {x: v[x] for x in ("fallback_type", "fallback_overflow", "fallback_panic") if v.get(x)} for k, v in fn.items() if any(v.get(x) for x in ("fallback_type", "fallback_overflow", "fallback_panic"))}
    res["ok"] = (bool(a) and not missing and not extra and not changed and not res["pre_passing_lost"] and not res["extra_skips"]
                 and any(v["exercised"] for v in fn.values()) and not hyb["problems"])
    base = {}
    from . import golden as G
    for k in fn:
        d = G.case_dir(cfg, k)
        for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if name.startswith("case_"):
                cj = json.load(open(os.path.join(d, name), encoding="utf-8"))
                if "raises" not in cj:
                    base[k] = cj["input"]
                    break
    probe = S.run_probe(interpreter, cwd, p["pkg"], extra_paths, base)
    res["boundary"] = {"probed": sum(v["probed"] for v in probe.values()), "differences": {k: v["differences"] for k, v in probe.items() if v["differences"]},
                       "not_installed": sorted(k for k, v in probe.items() if v.get("not_installed"))}
    if plant and base:
        k0 = sorted(base)[0]                           # negative control of the probe itself: with one function spoiled it must report differences for it
        spoiled = S.run_probe(interpreter, cwd, p["pkg"], extra_paths, base, plant=k0)
        res["boundary"]["negative_control"] = {"key": k0, "detected": bool(spoiled.get(k0, {}).get("differences"))}
        res["ok"] = res["ok"] and res["boundary"]["negative_control"]["detected"]
    res["release_golden"] = release_golden(cfg, sorted(fn))
    res["ok"] = res["ok"] and res["release_golden"]["ok"] and not res["boundary"]["differences"] and not res["boundary"]["not_installed"] and res["boundary"]["probed"] > 0
    if plant:
        keys = sorted(k for k, v in fn.items() if v["exercised"])[: plant_limit or None]
        detected = {}
        for k in keys:
            r = S.run_tests(interpreter, test_args, cwd, p["pkg"], extra_paths, os.path.join(p["root"], "junit_plant.xml"), False, plant=k)
            try:
                got = S.read_test_results(r["junit"])
                detected[k] = got != a
            except D.PortGaugeError:
                detected[k] = None            # the planted run left no result: not judged, not counted as 'watched'
        res["planted"] = {"watched": sorted(k for k, v in detected.items() if v is True), "not_watched": sorted(k for k, v in detected.items() if v is False),
                          "run_failed": sorted(k for k, v in detected.items() if v is None)}
    return res
