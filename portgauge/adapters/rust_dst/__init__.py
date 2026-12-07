"""Rust target back-end (cargo discovery, per-row check, text scan). The language-neutral core does not import this."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time

from ...core.db import PortGaugeError


def find_cargo():
    p = shutil.which("cargo")
    if not p:
        for cand in (os.path.join(os.path.expanduser("~"), ".cargo", "bin", "cargo.exe"),
                     os.path.join(os.path.expanduser("~"), ".cargo", "bin", "cargo")):
            if os.path.isfile(cand):
                p = cand
                break
    if not p:
        raise PortGaugeError("cargo not found (PATH and ~/.cargo/bin searched); a check cannot be reported green without it", 2)
    return p


def module_name(key):
    """Row key 'file::qualname' -> a stable, collision-free Rust module/file name (same slug the golden and graph files use)."""
    from ...core.golden import slug
    return slug(key)


def rust_file(workspace, key):
    return os.path.join(workspace, "src", module_name(key) + ".rs")


def _fingerprint(diags):
    parts = []
    for d in diags:
        msg = re.sub(r"`[^`]*`", "`_`", d["message"])
        msg = re.sub(r"\d+", "N", msg)
        parts.append((d.get("code") or "") + "|" + msg)
    return hashlib.sha256("\n".join(sorted(parts)).encode("utf-8")).hexdigest()[:16] if parts else ""


def check(workspace, key, offline=True, target_dir=None):
    """cargo check the workspace, keep only diagnostics located in this row's file."""
    if not os.path.isfile(os.path.join(workspace, "Cargo.toml")):
        raise PortGaugeError(f"no Cargo.toml in the target workspace {workspace}", 2)
    target = rust_file(workspace, key)
    if not os.path.isfile(target):
        raise PortGaugeError(f"row file not found: {target}", 1)
    lib = os.path.join(workspace, "src", "lib.rs")
    decl = r"^\s*(pub\s+)?mod\s+" + module_name(key) + r"\s*;"
    if not os.path.isfile(lib) or not re.search(decl, open(lib, encoding="utf-8").read(), re.M):
        raise PortGaugeError(f"src/lib.rs does not declare 'mod {module_name(key)};' so cargo would not compile the row file (a silent green)", 1)
    cargo = find_cargo()
    cmd = [cargo, "check", "--message-format=json"] + (["--offline"] if offline else [])
    t0 = time.time()
    env = dict(os.environ, CARGO_TARGET_DIR=target_dir or ensure_target(workspace, "main"))
    from ... import limits as L
    r = L.run_limited(cmd, cwd=workspace, env=env, timeout_s=L.BUILD_TIMEOUT_S, mem_mb=L.BUILD_MEM_MB)
    if r.status != "ok":
        raise PortGaugeError("cargo check: " + r.reason(L.BUILD_TIMEOUT_S, L.BUILD_MEM_MB), 1)
    secs = round(time.time() - t0, 2)
    rel = os.path.relpath(target, workspace).replace("\\", "/")
    mine, seen, other = [], set(), 0
    parsed_any = False
    for ln in r.stdout.splitlines():
        try:
            o = json.loads(ln)
        except ValueError:
            continue
        parsed_any = True
        if o.get("reason") != "compiler-message":
            continue
        m = o["message"]
        if m.get("level") not in ("error", "warning"):
            continue
        spans = [s for s in m.get("spans", []) if s.get("is_primary")]
        sp = spans[0] if spans else None
        fname = sp["file_name"].replace("\\", "/") if sp else ""
        if fname != rel:
            if m["level"] == "error":
                other += 1
            continue
        d = {"code": (m.get("code") or {}).get("code") or "", "level": m["level"],
             "at": f"{fname}:{sp['line_start']}", "message": m["message"]}
        sig = (d["code"], d["at"], d["message"])
        if sig in seen:
            continue
        seen.add(sig)
        mine.append(d)
    if not parsed_any and r.returncode != 0:
        hint = f" -> run `cargo fetch` once in {workspace}" if "offline" in r.stderr else ""
        raise PortGaugeError("cargo produced no parsable output: " + r.stderr.strip()[:300] + hint, 2)
    errs = [d for d in mine if d["level"] == "error"]
    # cargo failing with no error located in this file and none elsewhere means the environment broke, not a green check
    if r.returncode != 0 and not errs and other == 0:
        raise PortGaugeError("cargo failed without a located error: " + r.stderr.strip()[:300], 2)
    return {"ok": not errs, "diagnostics": mine[:5], "diagnostics_total": len(mine), "fingerprint": _fingerprint(errs),
            "seconds": secs, "other_file_errors": other, "file": rel, "target_sha256": file_sha(workspace, key)}


def file_sha(workspace, key):
    p = rust_file(workspace, key)
    if not os.path.isfile(p):
        raise PortGaugeError(f"row file not found: {p}", 1)
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


target_file = rust_file


def scan(scope, allow_path=None):
    import importlib
    return importlib.import_module(__name__ + ".scan_rs").scan(scope, allow_path)


def run_pair(cfg, c, key, workspace=None, target_dir=None, release=False):
    from . import pair as _pair
    return _pair.run(cfg, c, key, workspace, target_dir, release=release)


# ---------------------------------------------------------------- convert support
FENCES = ("rust", "rs")
RULES_TEXT = ("- Keep the function signature exactly as in the current file; write the whole file.\n"
              "- No todo!(), unimplemented!(), unwrap(), expect(), unsafe, or #[allow(...)]; handle every case explicitly.\n"
              "- Use only the standard library and serde_json (already a dependency); match the source behaviour exactly, "
              "including integer vs float results and tie-breaking.\n"
              "- Where the golden cases say the function must NOT return a value, call panic!(\"...\"): the source raises an exception there, or its exact "
              "result does not fit a 64-bit integer. Never wrap, saturate, truncate or invent a value. Ordinary arithmetic is fine: overflow is checked.")
MARK = ".portgauge_target"


def load_graph(cfg, key):
    import importlib
    return importlib.import_module(__name__ + ".pair").load_graph(cfg, key)


def is_skeleton(path):
    with open(path, encoding="utf-8") as f:
        t = f.read()
    return not t.strip() or "todo!(" in t or "unimplemented!(" in t


def render(key, graph, body):
    """Whole target file for one row: the frozen signature from the graph around `body`."""
    params = ", ".join(f"{p['name']}: {p['type']}" for p in graph.get("params", []))
    return f"pub fn {graph['target_fn']}({params}) -> {graph['returns']} {{\n    {body}\n}}\n"


def rename_function(text, old, new):
    return re.sub(r"\bfn\s+" + re.escape(old) + r"\b", "fn " + new, text, count=1)


def has_dependency(workspace, name):
    p = os.path.join(workspace, "Cargo.toml")
    if not os.path.isfile(p):
        return False
    return re.search(r"^\s*" + re.escape(name) + r"\s*=", open(p, encoding="utf-8").read(), re.M) is not None


def write_skeleton(workspace, key, graph, force=False):
    """One function per file: frozen signature from the graph, body todo!(). Never replaces a file a person or a model has filled in.
    Also declares the module in src/lib.rs (appended when missing). Returns {file, action}: created | refreshed | kept-skeleton."""
    path = rust_file(workspace, key)
    if os.path.isfile(path) and not is_skeleton(path):
        raise PortGaugeError(f"{path} already holds a body (not a skeleton); refusing to overwrite", 1)
    params = ", ".join(f"{p['name']}: {p['type']}" for p in graph.get("params", []))
    text = (f"// portgauge skeleton for: {key}\n// signature is frozen; replace todo!() only\n"
            f"pub fn {graph['target_fn']}({params}) -> {graph['returns']} {{\n    todo!()\n}}\n")
    existed = os.path.isfile(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    lib = os.path.join(workspace, "src", "lib.rs")
    decl = f"pub mod {module_name(key)};\n"
    cur = open(lib, encoding="utf-8").read() if os.path.isfile(lib) else ""
    if not re.search(r"^\s*(pub\s+)?mod\s+" + module_name(key) + r"\s*;", cur, re.M):
        with open(lib, "a", encoding="utf-8", newline="\n") as f:
            f.write(("" if not cur or cur.endswith("\n") else "\n") + decl)
    return {"file": os.path.relpath(path, workspace).replace("\\", "/"), "action": "refreshed" if existed else "created"}


def prepare_sandbox(workspace, key):
    """Private copy of the project (manifest, lockfile, sources) in <workspace>/.jobs/<row>; rebuilt from scratch each time."""
    sb = os.path.join(workspace, ".jobs", module_name(key))
    if os.path.isdir(sb):
        shutil.rmtree(sb)
    os.makedirs(sb)
    for fn in ("Cargo.toml", "Cargo.lock"):
        if os.path.isfile(os.path.join(workspace, fn)):
            shutil.copy2(os.path.join(workspace, fn), sb)
    shutil.copytree(os.path.join(workspace, "src"), os.path.join(sb, "src"))
    return sb


def ensure_target(workspace, name):
    """Build directory owned by PortGauge: <workspace>/.pg_targets/<name>, marked so `clean` knows it may remove it."""
    d = os.path.join(workspace, ".pg_targets", name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, MARK), "w", encoding="utf-8") as f:
        f.write("created by portgauge; safe to delete (rebuilt on demand)\n")
    return d


def _size(path):
    n = 0
    for root, _, fs in os.walk(path):
        for f in fs:
            try:
                n += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return n


def targets(workspace):
    root = os.path.join(workspace, ".pg_targets")
    out = []
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            d = os.path.join(root, name)
            if os.path.isdir(d):
                mk = os.path.join(d, MARK)
                out.append({"path": d, "bytes": _size(d), "marked": os.path.isfile(mk),
                            "mtime": os.path.getmtime(mk) if os.path.isfile(mk) else 0})
    return out


def clean(workspace, limit_bytes=None, dry_run=False):
    """Remove PortGauge-built build directories with cargo's own clean. Only marked directories under .pg_targets are touched;
    anything else (your own target/, unmarked directories, sources, golden files, the database, the global cargo cache) is not.
    limit_bytes: remove oldest first until the total is under the limit (None = remove all)."""
    ts = targets(workspace)
    before = sum(t["bytes"] for t in ts if t["marked"])
    cleaned, skipped = [], [t["path"] for t in ts if not t["marked"]]
    total = before
    cargo = find_cargo()
    for t in sorted((t for t in ts if t["marked"]), key=lambda t: t["mtime"]):
        if limit_bytes is not None and total <= limit_bytes:
            break
        if not dry_run:
            # newer cargo refuses to clean a directory without this standard tag, and only writes it into directories it created itself
            tag = os.path.join(t["path"], "CACHEDIR.TAG")
            if not os.path.isfile(tag):
                with open(tag, "w", encoding="utf-8", newline="\n") as f:
                    f.write("Signature: 8a477f597d28d172789f06886806bc55\n# created by portgauge; build output, safe to delete\n")
            r = subprocess.run([cargo, "clean", "--manifest-path", os.path.join(workspace, "Cargo.toml"), "--target-dir", t["path"]],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                raise PortGaugeError("cargo clean failed: " + r.stderr.strip()[:200], 2)
        cleaned.append({"path": t["path"], "bytes": t["bytes"]})
        total -= t["bytes"]
    after = sum(t["bytes"] for t in targets(workspace) if t["marked"]) if not dry_run else total
    return {"before_bytes": before, "after_bytes": after, "freed_bytes": before - after, "cleaned": cleaned,
            "skipped_not_ours": skipped, "dry_run": dry_run}


def auto_clean(cfg):
    ws = cfg["target_workspace"]
    if not os.path.isdir(os.path.join(ws, ".pg_targets")):
        return None
    limit = int(cfg["convert"]["target_limit_gb"] * (1 << 30))
    if sum(t["bytes"] for t in targets(ws) if t["marked"]) <= limit:
        return None
    return clean(ws, limit)


def usage(cfg):
    ws = cfg["target_workspace"]
    home = os.path.join(os.path.expanduser("~"), ".cargo")
    return {"portgauge_targets_bytes": sum(t["bytes"] for t in targets(ws) if t["marked"]),
            "cargo_global_cache_bytes": sum(_size(os.path.join(home, d)) for d in ("registry", "git")),
            "limit_bytes": int(cfg["convert"]["target_limit_gb"] * (1 << 30))}


from .prepare_rs import map_type, state_type, crate_cached, crate_for, write_manifest, write_state_module, valid_function_name, state_param, state_note   # noqa: E402,F401  (used by portgauge prepare)


def versions():
    """Toolchain versions for the run report: {'target_toolchain': 'rustc 1.xx ...'|'unavailable', ...}. Never raises."""
    import subprocess
    out = {}
    for name, exe in (("rustc", "rustc"), ("cargo", None)):
        try:
            prog = find_cargo() if exe is None else (shutil.which(exe) or os.path.join(os.path.dirname(find_cargo()), exe))
            out[name] = subprocess.run([prog, "--version"], capture_output=True, text=True, timeout=20).stdout.strip() or "unavailable"
        except Exception:
            out[name] = "unavailable"
    return out


def hybrid_write(workspace, items, outdir):
    from . import hybrid
    return hybrid.write_binding(workspace, items, outdir)


def hybrid_build(outdir, pkgdir, maturin, python):
    from . import hybrid
    return hybrid.build(outdir, pkgdir, maturin, python)


def hybrid_module_name():
    from . import hybrid
    return hybrid.NATIVE_MODULE
