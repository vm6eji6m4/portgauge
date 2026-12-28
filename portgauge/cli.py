"""portgauge command line. Thin shell over portgauge.core; every command supports --json and returns a non-zero exit code on failure.

Exit codes: 0 ok, 1 data problem, 2 usage/environment, 3 scanned/input empty.
"""
import argparse
import importlib
import shutil
import subprocess
from pathlib import Path
import json
import os
import sys

from . import config
from .adapters import source_adapter, target_adapter
from .core import db as D
from .core import kb as K
from .core import lib as L


def _by(args_list):
    if "--by" in args_list:
        j = args_list.index("--by")
        by = args_list[j + 1]
        return by, args_list[:j] + args_list[j + 2:]
    return "?", args_list


def _kv(items):
    out = {}
    for x in items:
        if "=" not in x:
            raise D.PortGaugeError(f"expected field=value, got {x!r}", 2)
        k, v = x.split("=", 1)
        out[k] = v
    return out


def _emit(args, data, text=None):
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    elif text is not None:
        print(text)
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def cmd_init(args):
    p = os.path.join(os.path.abspath(args.dir), "portgauge.toml")
    if os.path.exists(p):
        raise D.PortGaugeError(f"{p} already exists", 1)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(config.DEFAULT)
    _emit(args, {"created": p}, f"created {p}")


def cmd_inventory(args):
    cfg = config.load(args.config)
    sub, rest = args.sub, args.rest
    if sub == "build":
        ad = source_adapter(cfg["source_lang"])
        rows, rep = ad.enumerate_source(cfg)
        if rep["files_scanned"] == 0:
            raise D.PortGaugeError("scanned 0 files; check scan_dirs in portgauge.toml (0 scanned is not a pass)", 3)
        res = D.build(cfg["db"], cfg["source_root"], rows, {"source_lang": cfg["source_lang"], "target_lang": cfg["target_lang"]})
        res["scan"] = rep
        _emit(args, res, f"built {res['counts']} files_scanned={rep['files_scanned']} failed={len(rep['files_failed'])} "
                         f"human_restored={res['human_rows_restored']} lost={len(res['human_rows_lost'])} dup={res['duplicate_keys']}")
        if rep["files_failed"] or res["human_rows_lost"]:
            return 1
        return 0
    c = D.connect(cfg["db"])
    try:
        if sub == "summary":
            data = D.summary(c)
            _emit(args, data, "\n".join(f"{t}: total {v['total']}, undecided {v['undecided']}" for t, v in data.items()))
        elif sub == "todo":
            rows = D.todo(c, rest[0] if rest else "functions")
            _emit(args, rows, "\n".join(f"{r['id']}\t{r['key_text']}\t{r['scope_auto']}" for r in rows) or "(none)")
        elif sub == "set":
            by, r2 = _by(rest[2:])
            data = D.set_fields(c, rest[0], int(rest[1]), _kv(r2), by)
            _emit(args, data, f"ok {data['table']} {data['id']} last_by={by}")
        elif sub == "add":
            by, r2 = _by(rest[1:])
            data = D.add_row(c, rest[0], _kv(r2), by)
            _emit(args, data, f"ok add {data['table']} {data['key_text']} source=manual")
        elif sub == "reference":
            data = D.set_reference(c, rest[0], rest[1], " ".join(rest[2:]))
            _emit(args, data, f"reference {data['table']}={data['reference']}")
        elif sub == "orphans":
            rows = {t: [dict(r) for r in c.execute(f"select id,key_text,{D.scope_col(c, t)} as scope_auto from {t} where {D.scope_col(c, t)}!='' and target_card=''")]
                    for t in D.TABLES}
            _emit(args, rows)
        elif sub == "sql":
            cols, rows = D.select_only(c, rest[0])
            _emit(args, {"columns": cols, "rows": rows}, "\t".join(cols) + "\n" + "\n".join("\t".join(str(x) for x in r) for r in rows))
        else:
            raise D.PortGaugeError(f"unknown inventory subcommand {sub!r}", 2)
    finally:
        c.close()
    return 0


def cmd_record(args):
    cfg = config.load(args.config)
    c = D.connect(cfg["db"])
    try:
        by, rest = _by(args.rest)
        data = D.record(c, args.cmd, args.key, _kv(rest), by)
        _emit(args, data, f"ok {data['table']} {data['key_text']}" + (f" | {data['hint']}" if data.get("hint") else ""))
    finally:
        c.close()
    return 0


def cmd_status(args):
    cfg = config.load(args.config)
    c = D.connect(cfg["db"])
    try:
        cov = D.coverage(c)
        summ = D.summary(c)
        layers = D.layers(c)
        lines = [f"layers (functions): row-passed {layers['row-passed']}, swapped {layers['swapped']}, other {layers['other']}, "
                 f"stale verifications {layers['stale_verifications']}"]
        for t, v in cov.items():
            pct = "n/a" if v["coverage"] is None else f"{v['coverage']:.1%}"
            lines.append(f"coverage {t}: {v['enumerated']}/{v['reference']} {pct} [{v['state']}]")
        for t, v in summ.items():
            lines.append(f"{t}: total {v['total']}, undecided {v['undecided']}, status {v['status']}")
        if any(v["state"] != "complete" for v in cov.values()):
            lines.append("WARNING: enumeration coverage is not proven complete; calls may be missing from the inventory")
        from .core import ladder as LD
        D.ensure_aux(c)
        lad = LD.stats(c)
        tc = LD.table_coverage(cfg, c)
        lines.append("ladder (latest per row): " + ", ".join(f"{k} {v}" for k, v in lad["by_stage"].items() if v)
                     + f"; stuck/blocked {lad['stuck_or_blocked']}; reuse rate {lad['reuse_rate']}; solved without a model {lad['no_model_rate']}")
        pct = "n/a" if tc["coverage"] is None else f"{tc['coverage']:.1%}"
        lines.append(f"equivalents-table coverage: {tc['covered']}/{tc['distinct_packages']} external packages {pct}"
                     + ("; most-called without a row: " + ", ".join(f"{m['package']}({m['calls']})" for m in tc["missing_top"]) if tc["missing_top"] else ""))
        data = {"coverage": cov, "layers": layers, "tables": summ, "ladder": lad, "table_coverage": tc}
        try:
            us = target_adapter(cfg["target_lang"]).usage(cfg)
            data["build_dirs"] = us
            lines.append(f"build dirs made by portgauge: {_gb(us['portgauge_targets_bytes'])} (limit {_gb(us['limit_bytes'])}); "
                         f"global toolchain cache (report only): {_gb(us['cargo_global_cache_bytes'])}")
        except D.PortGaugeError:
            pass
        _emit(args, data, "\n".join(lines))
    finally:
        c.close()
    return 0


def cmd_lib(args):
    cfg = config.load(args.config)
    c = D.connect(cfg["db"])
    try:
        sub, rest = args.sub, args.rest
        if sub == "defaults":
            if len(rest) < 2:
                raise D.PortGaugeError("usage: lib defaults <package> <function> [--file rel/path.py]", 2)
            fl = rest[rest.index("--file") + 1] if "--file" in rest else None
            ad = source_adapter(cfg["source_lang"])
            try:
                params, path = ad.lib_defaults(rest[0], rest[1], fl)
            except (ValueError, OSError, SyntaxError) as e:
                raise D.PortGaugeError(str(e), 1)
            res = L.put_defaults(c, rest[0], rest[1], params)
            res["source_file"] = path
            _emit(args, res, f"{res['package']}.{res['function']}: {res['params']} defaults, project call rows {res['project_call_rows']}, "
                             f"added {res['added']} updated {res['updated']}")
        elif sub == "internals":
            if not rest:
                raise D.PortGaugeError("usage: lib internals <file.tsv> [--root DIR] | lib internals --check [--root DIR]", 2)
            root = rest[rest.index("--root") + 1] if "--root" in rest else cfg["source_root"]
            if rest[0] == "--check":
                res = L.check_internals(c, root)
                _emit(args, res, f"checked {res['checked']} anchors, drift {len(res['drift'])}")
                return 1 if res["drift"] else 0
            res = L.import_internals(c, rest[0], root)
            _emit(args, res, f"imported {res['imported']}, rejected {len(res['rejected_anchor_mismatch'])}")
            return 1 if res["rejected_anchor_mismatch"] else 0
        else:
            raise D.PortGaugeError(f"unknown lib subcommand {sub!r}", 2)
    finally:
        c.close()
    return 0


def cmd_kb(args):
    cfg = config.load(args.config)
    pair, dirs = K.dirs_for(cfg)
    sub, term = args.sub, " ".join(args.rest)
    if not term:
        raise D.PortGaugeError("usage: kb semantics|equiv|search <term>", 2)
    if sub == "search":
        res = K.search(dirs, term)
        text = "\n".join(f"[{h['kind']}] " + (h.get("topic") or h.get("py_side", "")) for h in res["hits"]) or res["note"]
    else:
        kind = "semantics" if sub == "semantics" else "equivalents"
        res = K.lookup(kind, dirs, term, K.source_col(cfg) if kind == "equivalents" else None)
        text = "\n\n".join("\n".join(f"{k}: {v}" for k, v in r.items()) for r in res["rows"]) or res["note"]
    _emit(args, res, text)
    return 0 if res["found"] else 1


def cmd_stale(args):
    cfg = config.load(args.config)
    c = D.connect(cfg["db"])
    try:
        rows = D.stale(c)
        _emit(args, rows, "\n".join(f"{r['key_text']}\t{r['kind']}\t{r['result']}" for r in rows) or "(no stale verifications)")
    finally:
        c.close()
    return 0


def cmd_db(args):
    cfg = config.load(args.config)
    if args.sub == "backup":
        import shutil
        import time
        dst = cfg["db"] + ".bak_" + time.strftime("%Y%m%d_%H%M%S")
        shutil.copy(cfg["db"], dst)
        _emit(args, {"backup": dst}, f"backup {dst}")
    elif args.sub == "doctor":
        c = D.connect(cfg["db"])
        try:
            probs = {t: c.execute(f"select count(*)-count(distinct key_text) from {t}").fetchone()[0] for t in D.TABLES}
            _emit(args, {"duplicate_keys": probs}, f"duplicate keys: {probs}")
            return 1 if any(probs.values()) else 0
        finally:
            c.close()
    return 0


def cmd_scan(args):
    cfg = config.load(args.config)
    T = target_adapter(cfg["target_lang"])
    scope = args.scope or cfg["target_workspace"]
    allow = args.allow or os.path.join(cfg["target_workspace"], "scan_allow.toml")
    res = T.scan(scope, allow)
    n = len(res["hits"])
    lines = [f"scanned {res['files_scanned']} files: {n} hits, {len(res['suspected'])} suspected (string/comment), {len(res['allowed'])} allowed"]
    lines += [f"  HIT {h['rule']} {h['at']}" for h in res["hits"]]
    lines += [f"  suspected {h['rule']} {h['at']}" for h in res["suspected"]]
    _emit(args, res, "\n".join(lines))
    return 1 if n else 0


def cmd_check(args):
    cfg = config.load(args.config)
    T = target_adapter(cfg["target_lang"])
    res = T.check(cfg["target_workspace"], args.key, offline=not args.online)
    if args.record:
        c = D.connect(cfg["db"])
        try:
            kv = {"round": str(args.round), "result": "pass" if res["ok"] else "fail"}
            if args.model:
                kv["model"] = args.model
            if res["fingerprint"]:
                kv["fingerprint"] = res["fingerprint"]
                kv["error_codes"] = ",".join(sorted({d["code"] for d in res["diagnostics"] if d["code"]}))
            rec = D.record(c, "attempt", args.key, kv, "check")
            if res["ok"]:
                D.record(c, "verify", args.key, {"kind": "check", "result": "pass", "evidence": "target_sha256=" + res["target_sha256"]}, "check")
        finally:
            c.close()
        if rec.get("hint"):
            res["hint"] = rec["hint"]
        res["fingerprint_seen"] = rec.get("fingerprint_seen", 0)
    txt = ("ok" if res["ok"] else "FAIL") + f" {res['file']} ({res['seconds']}s, other-file errors {res['other_file_errors']})"
    txt += "".join(f"\n  {d['level']} {d['code']} {d['at']} {d['message']}" for d in res["diagnostics"])
    _emit(args, res, txt)
    return 0 if res["ok"] else 1


def cmd_golden(args):
    from .core import golden as G
    cfg = config.load(args.config)
    c = D.connect(cfg["db"])
    try:
        with open(args.inputs, encoding="utf-8") as f:
            inputs = json.load(f)
        extra = {}
        for opt, name in ((args.raises, "raise_inputs"), (args.overflow, "overflow_inputs")):
            if opt:
                with open(opt, encoding="utf-8") as f:
                    extra[name] = json.load(f)
        res = G.record(cfg, c, source_adapter(cfg["source_lang"]), args.key, inputs, args.compare, args.tol, **extra)
    finally:
        c.close()
    _emit(args, res, f"recorded {res['cases']} cases in {res['case_files']} files -> {res['dir']}")
    return 0


def cmd_pair(args):
    cfg = config.load(args.config)
    T = target_adapter(cfg["target_lang"])
    c = D.connect(cfg["db"])
    try:
        res = T.run_pair(cfg, c, args.key, release=args.release)
        if args.record:
            kv = {"round": str(args.round), "result": "pass" if res["ok"] else "fail"}
            if args.model:
                kv["model"] = args.model
            D.record(c, "attempt", args.key, kv, "pair")
            D.record(c, "verify", args.key, {"kind": "pair", "result": "pass" if res["ok"] else "fail",
                                              "evidence": "target_sha256=" + res["target_sha256"]}, "pair")
    finally:
        c.close()
    txt = f"{'ok' if res['ok'] else 'FAIL'} {res['cases_passed']}/{res['cases_total']} cases ({res['seconds']}s)" + (" [release, overflow-checks on]" if res.get("release") else "")
    if res["first_diff"]:
        fd = res["first_diff"]
        txt += f"\n  first diff {fd['case']} {fd['status']} at {fd['path']}: expected {fd['expected']} | actual {fd['actual']}"
    _emit(args, res, txt)
    return 0 if res["ok"] else 1


def cmd_row_pass(args):
    cfg = config.load(args.config)
    T = target_adapter(cfg["target_lang"])
    target = T.target_file(cfg["target_workspace"], args.key)
    sc = T.scan(target, os.path.join(cfg["target_workspace"], "scan_allow.toml"))
    if sc["hits"]:
        raise D.PortGaugeError("row-pass refused: scan hits " + ", ".join(f"{h['rule']}@{h['at']}" for h in sc["hits"]), 1)
    c = D.connect(cfg["db"])
    try:
        res = D.row_pass(c, args.key, T.file_sha(cfg["target_workspace"], args.key), args.by)
    finally:
        c.close()
    _emit(args, res, f"row-passed {args.key}")
    return 0


def _gb(n):
    return f"{n / (1 << 30):.2f} GB" if n >= (1 << 20) else f"{n} B"


def cmd_convert(args):
    from .core import convert as CV
    cfg = config.load(args.config)
    cheap = args.adapter or cfg["convert"]["cheap"]
    if not cheap:
        raise D.PortGaugeError("--adapter is required (or set [convert] cheap): the source code is sent to that model, so it is never chosen for you", 2)
    decision = args.decision_adapter or cfg["convert"]["decision"]
    left = []
    if args.key:
        keys = [args.key]
    else:
        c = D.connect(cfg["db"])
        try:
            keys = CV.select_batch(c, args.retry_stuck)
            left = [] if args.retry_stuck else CV.stuck_rows(c)
        finally:
            c.close()
    if not keys:
        raise D.PortGaugeError("no rows to convert (set target_replace=yes on rows first)", 3)
    dry = args.dry_run or (args.batch and not args.yes)
    res = CV.run(cfg, keys, cheap, decision, args.max_rounds, args.jobs, args.overwrite, dry)
    lines = []
    for r in res["results"]:
        lines.append(f"{r['status']:<10} {r['key']}  rounds={r.get('rounds', 0)} {r.get('seconds', 0)}s"
                     + (f"  {r['reason']}" if r.get("reason") else "")
                     + (f"  card={r['card_chars']} chars" if r.get("card_chars") else ""))
    for k, why in left:
        lines.append(f"left out    {k}  stuck: {why[:120]}  (--retry-stuck to try again)")
    if args.batch and not args.yes and not args.dry_run:
        lines.append("(batch without --yes: dry run only; nothing was sent to a model)")
    cl = res.get("clean")
    if cl:
        lines.append(f"auto-clean: removed {len(cl['cleaned'])} build dirs, freed {_gb(cl['freed_bytes'])}: "
                     + ", ".join(x["path"] + " " + _gb(x["bytes"]) for x in cl["cleaned"]))
    _emit(args, res, "\n".join(lines))
    return 0 if res["stuck"] == 0 and res["blocked"] == 0 else 1


def cmd_clean(args):
    cfg = config.load(args.config)
    T = target_adapter(cfg["target_lang"])
    limit = None if args.all else int(cfg["convert"]["target_limit_gb"] * (1 << 30))
    res = T.clean(cfg["target_workspace"], limit, args.dry_run)
    lines = [f"{'would clean' if args.dry_run else 'cleaned'} {x['path']} ({_gb(x['bytes'])})" for x in res["cleaned"]]
    lines += [f"skipped (not created by portgauge): {x}" for x in res["skipped_not_ours"]]
    lines.append(f"before {_gb(res['before_bytes'])}, after {_gb(res['after_bytes'])}, freed {_gb(res['freed_bytes'])}")
    _emit(args, res, "\n".join(lines))
    return 0


def cmd_paths(args):
    from .core import golden as G
    cfg = config.load(args.config)
    T = target_adapter(cfg["target_lang"])
    sl = G.slug(args.key)
    res = {"slug": sl, "graph": os.path.join(cfg["graph"], sl + ".json"), "target_file": T.target_file(cfg["target_workspace"], args.key)}
    _emit(args, res, "\n".join(f"{k}: {v}" for k, v in res.items()))
    return 0


def cmd_skeleton(args):
    cfg = config.load(args.config)
    T = target_adapter(cfg["target_lang"])
    if args.key:
        keys = [args.key]
    else:
        c = D.connect(cfg["db"])
        try:
            keys = [r[0] for r in c.execute("select key_text from functions where target_replace='yes' order by id")]
        finally:
            c.close()
    if not keys:
        raise D.PortGaugeError("no rows to build skeletons for (set target_replace=yes, or pass --key)", 3)
    out, bad = [], 0
    for k in keys:
        try:
            g = T.load_graph(cfg, k)
            r = T.write_skeleton(cfg["target_workspace"], k, g)
            out.append(dict(r, key=k))
        except D.PortGaugeError as e:
            if e.code == 2:
                raise
            bad += 1
            out.append({"key": k, "action": "refused", "reason": str(e)})
    _emit(args, {"results": out, "refused": bad}, "\n".join(f"{r['action']:<9} {r['key']}  {r.get('file') or r.get('reason')}" for r in out))
    return 1 if bad else 0


def _part(name):
    """A module of the source adapter, loaded by name: this file stays language-neutral."""
    return importlib.import_module(source_adapter("python").__name__ + "." + name)


def _whole_settings(args):
    """Source folder and interpreter: from portgauge.toml when there is one, otherwise the current folder and this interpreter. No file has to be written."""
    cfg = None
    try:
        cfg = config.load(args.config)
    except D.PortGaugeError:
        if args.config:
            raise
    root = cfg["source_root"] if cfg else os.getcwd()
    python = args.python or (cfg or {}).get("source_python") or sys.executable
    return cfg, root, python


def _module_target(root):
    A = _part("autoprep")
    found = []
    base = A._package_base(Path(root)) or Path(root)
    for p in A._py_files(base):
        try:
            m = A.Mod(base, p)
        except SyntaxError:
            continue
        public = [d for n, d in m.defs.items() if not n.startswith("_") and type(d).__name__ in ("ClassDef", "FunctionDef")]
        if public and all(type(d).__name__ == "FunctionDef" for d in public) and m.name not in ("setup", "conftest"):
            found.append(m.name)
    if len(found) != 1:
        raise D.PortGaugeError(f"say what to convert: `run <module>` (all its public functions) or `run <module>:<Name>`; modules of plain functions here: {found or 'none'}", 2)
    return found[0]


def _unit_dir(root, target):
    return os.path.join(root, ".portgauge", "whole", target.replace(":", "__"))


def _run_whole(args):
    W = _part("whole")
    cfg, root, python = _whole_settings(args)
    adapter = args.adapter or (cfg or {}).get("convert", {}).get("cheap")
    if not adapter:
        raise D.PortGaugeError("--adapter is required: the source code is sent to that model, so it is never chosen for you", 2)
    maturin = args.maturin or shutil.which("maturin")
    if not maturin:
        raise D.PortGaugeError("maturin not found: put it on PATH or give --maturin <path>", 2)
    from .limits import sandbox_env
    if subprocess.run([python, "-c", "import pytest"], env=sandbox_env(), capture_output=True).returncode != 0:
        raise D.PortGaugeError(f"{python} has no pytest (it runs your tests): give --python <the project's interpreter>", 2)
    target = args.target or _module_target(root)
    work = args.work or _unit_dir(root, target)
    res = W.convert(root, target, work, W.model_ask(adapter, cfg, args.model), python, maturin, args.max_rounds or 4, not args.no_attack,
                    args.force, args.tests, say=lambda s: print(s, file=sys.stderr, flush=True))
    if res["state"] != "converted":
        _emit(args, res, f"{res['state']}: {res.get('why') or 'no round produced a build'}")
        return 1
    s, rec, att = res["score"], res["recommendation"], res.get("attack", {})
    verdict = {"correct": "yes", "first-match-only": "NOT SHOWN, first match only: no inputs that aim at a difference were tried; do not put it into use"}.get(s["verdict"], "NO")
    lines = [f"{target}: {', '.join(res['unit'])}",
             f"correct: {verdict}  (tests {s['tests']}, recorded inputs {s['questions']}, planted errors missed: {s['planted']['missed']})"]
    lines += [f"does not count: {x}" for x in [*s["cheating"], *s["not_native"]]]
    b = s["borrowed"]
    lines.append(f"built-in features of the source language that the converted code still calls: {b['places']} place(s)" + ("".join(f", {k} x{n}" for k, n in b["names"].items())))
    if att.get("state") == "ran":
        lines.append(f"differences on new inputs of the right type ({att['attack_questions']} asked), visible/held-out half: {att['before']} before repair, {att['after']} after")
        apart = att.get("differs_on_wrong_types", [])
        lines.append(f"differences on inputs of a wrong type ({att.get('wrong_type_questions', 0)} asked; listed, not counted): {len(apart)}")
        lines += [f"  {w['input'][:160]}  ({w['why'][:120]})  original: {str(w['expected'])[:100]}  native: {str(w['got'])[:100]}" for w in apart[:10]]
        lines += [f"  ... and {len(apart) - 10} more in result.json"] * (len(apart) > 10)
        for w in att.get("error_wording_differs", []):
            lines.append(f"error wording differs (not counted): {w['expected'][:120]} | native: {w['got'][:120]}")
    for d in [*s["smallest_inputs"], *att.get("smallest_inputs", [])]:
        lines.append(f"smallest input that differs: {d['input']}  original: {str((d['expected'] or ['?'])[0])[:160]}  native: {str((d['got'] or ['no answer'])[0])[:160]}")
    n = s["canary"]["not_noticed"]
    lines.append(f"right answers changed on purpose: {s['canary']['changed']}, " + (f"{n} NOT NOTICED: the comparison itself is broken" if n else "all noticed"))
    lines += [f"not tested: {x}" for x in s["not_tested"]]
    lines += [f"time ratio native/original: {s['speed_ratio']}", *_part("autoprep").speed_lines(s.get("speed_by_function")), f"recommendation: {rec['advice']} ({rec['why']})", f"files: {work}"]
    _emit(args, res, "\n".join(lines))
    return 0 if s["correct"] else 1


def cmd_app(args):
    """Two whole programs on the same cases (core/app.py)."""
    from .core import app
    with open(args.cases, encoding="utf-8") as f:
        spec = json.load(f)
    res = app.check(args.original, args.port, spec, args.jobs, say=lambda s: print(s, file=sys.stderr, flush=True))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    lines = [f"the port {'gives the same answers' if res['matches'] else 'does NOT count as the same'}: {res['compared']} runs compared ({res['cases']} cases, {res['traps']} traps), "
             f"{len(res['differences'])} differ, {len(res['not_comparable'])} not comparable (the original did not repeat itself)"]
    lines += [f"  {n} x {k}" for k, n in sorted(res["difference_kinds"].items(), key=lambda x: -x[1])]
    lines += [f"  e.g. {d['case']}: {json.dumps(d['detail'], ensure_ascii=False)[:400]}" for d in res["differences"][:5]]
    if res["starts_more_programs"]:
        lines.append(f"  the port starts more programs than the original in {len(res['starts_more_programs'])} runs, e.g. {res['starts_more_programs'][0]}")
    if res["stricter"]:
        lines.append(f"  the port stops where the original goes on, on purpose: {len(res['stricter'])} mistyped command lines, e.g. {res['stricter'][0]}")
    if res["careless"]:
        lines.append(f"  the port says ok to {len(res['careless'])} mistyped command lines without doing what the right one does, e.g. {res['careless'][0]}"
                     + ("" if spec.get("strict_args") else " (counts against it only with \"strict_args\")"))
    if res["canary_missed"]:
        lines.append(f"  the comparison itself is broken: {res['canary_missed']} changed answers were not noticed")
    lines += [f"allowed to differ: {x['text']} ({x['why']})" for x in res["allowed_to_differ"]] + [f"not tested: {x}" for x in res["not_tested"]]
    _emit(args, res, "\n".join(lines))
    return 0 if res["matches"] else 1


def cmd_live(args):
    """record / shadow: the user's own command runs with the converted functions wrapped."""
    _cfg, root, _python = _whole_settings(args)
    command = args.command
    if not command:
        raise D.PortGaugeError(f"give your command after --, for example: portgauge {args.cmd_name} -- python app.py", 2)
    target = args.target or _module_target(root)
    work = args.work or _unit_dir(root, target)
    if not os.path.isfile(os.path.join(work, "unit.json")):
        raise D.PortGaugeError(f"nothing prepared in {work}: run `portgauge run {target}` first", 2)
    try:
        res = _part("live").run(work, args.cmd_name, command)
    except ValueError as e:
        raise D.PortGaugeError(str(e), 2)
    st = res["stats"]
    if not st.get("calls"):
        text = "no call of the converted functions was seen (the command must be a Python process that imports the module)"
    elif args.cmd_name == "record":
        text = (f"recorded {res['recorded']} real calls into {work}. They are your real data and stay in its real/ folder (ignored by git, never "
                f"sent to a model); delete that folder to remove them. Time them with: portgauge speed {target} --real")
    else:
        text = (f"compared {st['compared']} real calls: {st['different']} differ, {st['error_wording']} differ only in error wording, "
                f"{st['not_copyable']} not compared. Your program got the original answers.")
    _emit(args, res, text)
    return 0 if st.get("calls") and not st.get("different") and res["returncode"] == 0 else 1


def _advice(A, work, speed, usable):
    """The switch recommendation from real inputs replaces the one `run` made from the small inputs of the tests."""
    saved = work / "result.json"
    if not usable or speed["ratio"] is None or not saved.is_file():
        return ""
    score = dict(json.loads(saved.read_text(encoding="utf-8"))["score"], speed_ratio=speed["ratio"])
    if "verdict" not in score:      # saved by a version that called a build correct without inputs aimed at a difference
        score.update(correct=False, matches=False)
    rec = A.recommend(score)
    speed["recommendation"] = rec
    return f"\nrecommendation on your real inputs: {rec['advice']} ({rec['why']})"


def cmd_speed(args):
    A = _part("autoprep")
    _cfg, root, python = _whole_settings(args)
    target = args.target or _module_target(root)
    work = Path(args.work or _unit_dir(root, target))
    if not (work / "native_final").is_dir():
        raise D.PortGaugeError(f"no converted build in {work}: run `portgauge run {target}` first", 2)
    record = "real/record.json" if args.real else "record.json"
    if not (work / record).is_file():
        raise D.PortGaugeError(f"no real calls recorded in {work}: run `portgauge record {target} -- <your command>` first", 2)
    own = A.measure_speed(python, work, None, record)
    res = A.measure_speed(python, work, work / "native_final", record)
    res["control_ratio"] = own["ratio"]
    res["by_function"] = A.speed_by_function(python, work, work / "native_final", record)
    quiet = own["ratio"] is not None and 0.9 <= own["ratio"] <= 1.1
    busy = "" if quiet else ": the machine is busy, do not trust these numbers"
    _emit(args, res, f"time ratio native/original {res['ratio']}  (original against itself {own['ratio']}{busy})\n"
          f"workload: the calls recorded from {'your own command' if args.real else 'the tests'} ({res.get('calls')} calls). "
          "Other input sizes can give a very different ratio." + "".join("\n" + x for x in A.speed_lines(res["by_function"]))
          + _advice(A, work, res, quiet and args.real))
    return 0 if quiet and res["ratio"] is not None else 1


def cmd_run(args):
    if not args.per_function:
        return _run_whole(args)
    from .core import run as R
    cfg = config.load(args.config)
    adapter = args.adapter or cfg["convert"]["cheap"]
    if not adapter:
        raise D.PortGaugeError("--adapter is required (or set [convert] cheap): the source code is sent to that model, so it is never chosen for you", 2)
    done = R.run(cfg, adapter, args.decision_adapter or cfg["convert"]["decision"], args.budget_cheap, args.budget_wall_s, args.resume,
                 args.max_rounds, args.jobs, args.state_mode, args.retry_stuck)
    _emit(args, done, f"{done['end']}  model calls={done['model_calls']} cache hits={done['cache_hits']}  report: {done['report']}"
          + (f"\n{done['note']}" if done["note"] else ""))
    return done["returncode"]


def cmd_prepare(args):
    from .core import prepare as P
    cfg = config.load(args.config)
    c = D.connect(cfg["db"])
    try:
        res = P.prepare(cfg, c, source_adapter(cfg["source_lang"]), target_adapter(cfg["target_lang"]), args.key or None, args.state_mode,
                        args.max_cases, not args.no_record, args.force, args.package_name)
    finally:
        c.close()
    lines = [f"prepared {len(res['prepared'])}, refused {len(res['refused'])}, manifest {res['manifest']['action'] if res['manifest'] else '-'}, deps {sorted(res['deps'])}"]
    lines += [f"  ok      {p['key']}  ({', '.join(p['params'])}) -> {p['returns']}  cases={p['cases']} dropped={p['dropped_inputs']}"
              + (f" state={p['state']}" if p["state"] else "") + (f" constants={p['constants']}" if p["constants"] else "") for p in res["prepared"]]
    lines += [f"  refused {r['key']}  {r['reason']}" for r in res["refused"]] + [f"  note    {n}" for n in res["notes"]]
    _emit(args, res, "\n".join(lines))
    return 0 if res["prepared"] else 3


def _options_after_sub(args):
    """`rest` takes everything after the sub-command, so `hybrid build --python X` would hide --python from the parser: read leading options from it."""
    rest = list(args.rest)
    while rest and rest[0].startswith("--"):
        name, eq, val = rest[0][2:].partition("=")
        dest = name.replace("-", "_")
        if dest == "plant":
            args.plant = True
            rest.pop(0)
            continue
        if dest not in ("python", "maturin", "cwd", "path", "plant_limit"):
            break
        if not eq and len(rest) < 2:
            raise D.PortGaugeError(f"--{name} needs a value", 2)
        val = val if eq else rest[1]
        del rest[:1 if eq else 2]
        if dest == "path":
            args.path = (args.path or []) + [val]
        else:
            setattr(args, dest, int(val) if dest == "plant_limit" else val)
    args.rest = rest


def cmd_hybrid(args):
    from .core import hybrid as H
    _options_after_sub(args)
    cfg = config.load(args.config)
    if args.sub == "build":
        if not args.python or not args.maturin:
            raise D.PortGaugeError("hybrid build needs --python (the interpreter the tests use) and --maturin (path to the builder)", 2)
        res = H.build(cfg, args.python, args.maturin)
        _emit(args, res, f"swapped {len(res['swapped'])}, left out {len(res['left_out'])}; package dir {res['pkg']}\n"
              + "\n".join(f"  left out {x['key']}: {x['reason']}" for x in res["left_out"][:30]))
        return 0
    if args.sub == "switch":
        if len(args.rest) != 2:
            raise D.PortGaugeError("usage: hybrid switch <key|default> native|python", 2)
        sw = H.switch(cfg, args.rest[0], args.rest[1])
        _emit(args, sw, json.dumps(sw))
        return 0
    if args.sub == "check":
        if not args.python:
            raise D.PortGaugeError("hybrid check needs --python (an interpreter that has the project's test runner)", 2)
        res = H.check(cfg, args.python, args.rest, args.cwd or cfg["source_root"], [os.path.join(cfg["source_root"], x) for x in (args.path or [])],
                      args.plant, args.plant_limit)
        c, h = res["control"], res["hybrid"]
        line = (f"{'OK' if res['ok'] else 'NOT OK'}  control {c['passed']}/{c['tests']} passed ({c['seconds']}s)  hybrid {h['passed']}/{h['tests']} passed ({h['seconds']}s)  "
                f"missing {len(res['missing_tests'])} extra {len(res['extra_tests'])} changed {len(res['changed_outcomes'])}  "
                f"exercised {sum(1 for v in res['functions'].values() if v['exercised'])}/{len(res['functions'])}")
        _emit(args, res, line)
        return 0 if res["ok"] else 1
    raise D.PortGaugeError("unknown hybrid command", 2)


def build_parser():
    p = argparse.ArgumentParser(prog="portgauge", description="source-to-target code conversion flow tool (measure the port, prove the gain)")
    p.add_argument("--config", help="path to portgauge.toml (default: search upward)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sp = p.add_subparsers(dest="top", required=True)
    a = sp.add_parser("init", help="create portgauge.toml")
    a.add_argument("dir", nargs="?", default=".")
    a.set_defaults(fn=cmd_init)
    a = sp.add_parser("inventory", help="build|summary|todo|set|add|orphans|sql")
    a.add_argument("sub", choices=["build", "summary", "todo", "set", "add", "reference", "orphans", "sql"])
    a.add_argument("rest", nargs=argparse.REMAINDER)
    a.set_defaults(fn=cmd_inventory)
    for name in ("verify", "attempt"):
        a = sp.add_parser(name, help=f"record a {name} entry: <key_text> field=value ... [--by NAME]")
        a.add_argument("key")
        a.add_argument("rest", nargs=argparse.REMAINDER)
        a.set_defaults(fn=cmd_record, cmd=name)
    a = sp.add_parser("lib", help="defaults|internals")
    a.add_argument("sub", choices=["defaults", "internals"])
    a.add_argument("rest", nargs=argparse.REMAINDER)
    a.set_defaults(fn=cmd_lib)
    a = sp.add_parser("kb", help="semantics|equiv|search <term>: knowledge-table lookup")
    a.add_argument("sub", choices=["semantics", "equiv", "search"])
    a.add_argument("rest", nargs=argparse.REMAINDER)
    a.set_defaults(fn=cmd_kb)
    a = sp.add_parser("status", help="progress and enumeration coverage")
    a.set_defaults(fn=cmd_status)
    a = sp.add_parser("stale", help="verifications whose function body changed since")
    a.set_defaults(fn=cmd_stale)
    a = sp.add_parser("scan", help="text scan of generated target files for unfinished or unsafe constructs")
    a.add_argument("--scope")
    a.add_argument("--allow")
    a.set_defaults(fn=cmd_scan)
    a = sp.add_parser("check", help="compile-check one row; only that row's file diagnostics")
    a.add_argument("--key", required=True)
    a.add_argument("--record", action="store_true", help="write an attempt (and a check verification when green)")
    a.add_argument("--round", type=int, default=1)
    a.add_argument("--model")
    a.add_argument("--online", action="store_true", help="allow the target toolchain network access (default: offline)")
    a.set_defaults(fn=cmd_check)
    a = sp.add_parser("golden", help="record: call the SOURCE function on inputs and store expected outputs")
    a.add_argument("sub", choices=["record"])
    a.add_argument("--key", required=True)
    a.add_argument("--inputs", required=True, help="JSON file: list of positional-argument lists")
    a.add_argument("--raises", help="JSON file: inputs on which the source raises (error cases: the converted function must not return normally)")
    a.add_argument("--overflow", help="JSON file: inputs whose exact result does not fit a 64-bit integer (error cases)")
    a.add_argument("--compare", default="exact", choices=["exact", "parsed_json", "float_tol"])
    a.add_argument("--tol", type=float, default=0.0)
    a.set_defaults(fn=cmd_golden)
    a = sp.add_parser("pair", help="run the golden cases against the converted function")
    a.add_argument("--release", action="store_true", help="optimised build with overflow-checks on (the build that ships)")
    a.add_argument("--key", required=True)
    a.add_argument("--record", action="store_true")
    a.add_argument("--round", type=int, default=1)
    a.add_argument("--model")
    a.set_defaults(fn=cmd_pair)
    a = sp.add_parser("row-pass", help="set status row-passed (needs green check + pair on the current source and target file)")
    a.add_argument("--key", required=True)
    a.add_argument("--by", default="gate")
    a.set_defaults(fn=cmd_row_pass)
    a = sp.add_parser("convert", help="AI conversion loop: card -> model -> scan/check/golden -> feedback -> retry")
    a.add_argument("--key")
    a.add_argument("--batch", action="store_true", help="all rows with target_replace=yes not yet done (dry run unless --yes)")
    a.add_argument("--adapter", help="model adapter for the cheap rounds (claude | agy | cmd:<name>); required")
    a.add_argument("--decision-adapter", help="optional adapter consulted once in the last round, only to write a rule")
    a.add_argument("--max-rounds", type=int)
    a.add_argument("--jobs", type=int)
    a.add_argument("--overwrite", action="store_true", help="also replace a hand-written body")
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--yes", action="store_true", help="confirm a --batch run")
    a.add_argument("--retry-stuck", action="store_true", help="--batch: include rows marked stuck (skipped otherwise, and listed)")
    a.set_defaults(fn=cmd_convert)
    a = sp.add_parser("skeleton", help="write signature-only target files from graph/<slug>.json (never over a filled-in body)")
    a.add_argument("--key")
    a.set_defaults(fn=cmd_skeleton)
    a = sp.add_parser("run", help="convert a unit as a whole: a module's functions, a class or a function; compare, repair, measure, recommend")
    a.add_argument("target", nargs="?", help="module, or module:Name (default: the only module of plain functions)")
    a.add_argument("--model", help="model name passed to the adapter's program")
    a.add_argument("--python", help="the project's interpreter (needs pytest)")
    a.add_argument("--maturin", help="path to the builder (default: maturin on PATH)")
    a.add_argument("--tests", help="where the tests are, when they are not found")
    a.add_argument("--work", help="working folder (default: .portgauge/whole/<target>)")
    a.add_argument("--no-attack", action="store_true", help="skip the search for differing inputs (the result is then never called correct)")
    a.add_argument("--force", action="store_true", help="recommend switching even when it is not faster (never one that was not shown to be correct)")
    a.add_argument("--per-function", action="store_true", help="the function-by-function flow: inventory -> prepare -> convert; kill it and --resume")
    a.add_argument("--adapter", help="model adapter (claude | agy | cmd:<name> | fake); required")
    a.add_argument("--decision-adapter")
    a.add_argument("--budget-cheap", type=int, help="most uncached model calls in this run (then end BUDGET)")
    a.add_argument("--budget-wall-s", type=int, help="wall-time limit in seconds (checked before the model stage)")
    a.add_argument("--resume", action="store_true", help="continue from .portgauge/run_state.json and the answer cache")
    a.add_argument("--max-rounds", type=int)
    a.add_argument("--jobs", type=int)
    a.add_argument("--state-mode", choices=("param", "lock"), default="param")
    a.add_argument("--retry-stuck", action="store_true")
    a.set_defaults(fn=cmd_run)
    a = sp.add_parser("app", help="compare two whole programs on the same cases: exit code, output, error output and files, with traps made from each case")
    a.add_argument("--original", nargs="+", help="the original command, for example: python tool.py (or 'original' in the cases file)")
    a.add_argument("--port", nargs="+", help="the command of the port (or 'port' in the cases file)")
    a.add_argument("--cases", required=True, help="json file, see portgauge/core/app.py")
    a.add_argument("--out", help="write the whole report here")
    a.add_argument("--jobs", type=int, default=4)
    a.set_defaults(fn=cmd_app)
    a = sp.add_parser("speed", help="time the converted unit against the original on the recorded calls (run nothing else meanwhile)")
    a.add_argument("target", nargs="?")
    a.add_argument("--python")
    a.add_argument("--work")
    a.add_argument("--real", action="store_true", help="use the calls kept by `record` instead of the calls of the tests")
    a.set_defaults(fn=cmd_speed)
    for name, helptext in (("record", "run your command and keep the real arguments of the converted functions (local, delete any time)"),
                           ("shadow", "run your command; the original answers, the native build is compared alongside, no contents kept")):
        a = sp.add_parser(name, help=helptext)
        a.add_argument("target", nargs="?")
        a.add_argument("--work")
        a.add_argument("--python")
        a.set_defaults(fn=cmd_live, cmd_name=name)
    a = sp.add_parser("hybrid", help="build|switch|check: put the converted functions back into the original project (per-function switch)")
    a.add_argument("sub", choices=["build", "switch", "check"])
    a.add_argument("rest", nargs=argparse.REMAINDER, help="switch: <key|default> native|python ; check: the test runner's own arguments")
    a.add_argument("--python", help="interpreter (build: the one that will run the project; check: must have the test runner)")
    a.add_argument("--maturin", help="path to the builder executable (build)")
    a.add_argument("--cwd", help="check: working directory of the tests (default: source_root)")
    a.add_argument("--path", action="append", help="check: directory under source_root to put on the import path (repeatable, e.g. src)")
    a.add_argument("--plant", action="store_true", help="check: also spoil each swapped function once to learn which ones the original tests watch")
    a.add_argument("--plant-limit", type=int)
    a.set_defaults(fn=cmd_hybrid)
    a = sp.add_parser("prepare", help="generate signature files, golden inputs, manifest and module-state handling from annotations, docstrings and call sites")
    a.add_argument("--key", action="append", help="only this row (repeatable); default: every top-level public function")
    a.add_argument("--state-mode", choices=("param", "lock"), default="param", help="mutable module-level state: pass in (fresh per case) or shared lock-guarded static")
    a.add_argument("--max-cases", type=int, default=200)
    a.add_argument("--no-record", action="store_true", help="do not record golden cases yet")
    a.add_argument("--force", action="store_true", help="overwrite an existing manifest")
    a.add_argument("--package-name", default="converted", help="package name written into the manifest")
    a.set_defaults(fn=cmd_prepare)
    a = sp.add_parser("clean", help="remove build directories PortGauge created (the toolchain's own clean); nothing else")
    a.add_argument("--all", action="store_true", help="remove all of them (default: oldest first until under the limit)")
    a.add_argument("--dry-run", action="store_true")
    a.set_defaults(fn=cmd_clean)
    a = sp.add_parser("paths", help="print the graph and target file paths of a row")
    a.add_argument("--key", required=True)
    a.set_defaults(fn=cmd_paths)
    a = sp.add_parser("db", help="backup|doctor")
    a.add_argument("sub", choices=["backup", "doctor"])
    a.set_defaults(fn=cmd_db)
    return p


def main(argv=None):
    argv, command = list(sys.argv[1:] if argv is None else argv), []
    if "--" in argv and {"record", "shadow"} & set(argv[:argv.index("--")]):      # everything after -- is the user's own command
        argv, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    args = build_parser().parse_args(argv)
    args.command = command if command or not hasattr(args, "command") else args.command
    try:
        rc = args.fn(args)
        return rc or 0
    except D.PortGaugeError as e:
        print(f"portgauge: error: {e}", file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
