"""Run one Python function on a list of positional-argument inputs and print the results as JSON.

usage: runner.py <source_root> <file> <qualname> <inputs.json> [fresh]
fresh: re-import the module before every input (module-level state restarts from its initial value)
Result: {"results": [{"ok": true, "value": ..., "mutated": bool, "state_changed": [names]} | {"ok": false, "error": "...", "exc": "ValueError", ...}]}
"mutated": the argument list differs (as JSON) after the call; "state_changed": module-level names whose JSON form differs after the call.
The function's own stdout is redirected to stderr so it cannot corrupt the result. NaN/inf and non-JSON values are errors.

Isolation (the project's code is somebody else's): the caller starts this with `-I` and a minimal environment; here the network and
process-spawning entry points of the Python standard library are replaced by functions that raise, BEFORE any project code is imported.
Limits, stated plainly: this is an interpreter-level block, not an operating-system one. Code that uses `_socket` or `ctypes` directly is
not stopped, and the file system is not restricted. PG_ALLOW_NET=1 turns the block off (used only by the negative control).
A file inside a package is imported by its dotted name, so relative imports work.
"""
import contextlib
import importlib
import importlib.util
import json
import os
import sys


def block_network_and_processes():
    import socket
    import subprocess

    def deny(*a, **k):
        raise OSError("blocked by portgauge (network and process spawning are switched off at interpreter level while project code runs)")

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "create_connection", "create_server"):
        setattr(socket, name, deny)
    for name in ("connect", "connect_ex", "sendto", "bind", "listen"):
        setattr(socket.socket, name, deny)
    subprocess.Popen = deny
    for name in ("system", "popen", "execv", "execve", "execl", "execle", "execlp", "execvp", "execvpe", "spawnv", "spawnve", "spawnl", "spawnle",
                 "startfile"):
        if hasattr(os, name):
            setattr(os, name, deny)


def package_module(path):
    """(dotted module name, directory to put on sys.path) when the file sits in a package (__init__.py chain), else (None, None)."""
    d, parts = os.path.dirname(path), [os.path.splitext(os.path.basename(path))[0]]
    if not os.path.isfile(os.path.join(d, "__init__.py")):
        return None, None
    while os.path.isfile(os.path.join(d, "__init__.py")):
        parts.append(os.path.basename(d))
        d = os.path.dirname(d)
    if parts[0] == "__init__":
        parts = parts[1:]
    return ".".join(reversed(parts)), d


def snapshot(g):
    """JSON text of every module-level value JSON can carry (lists, dicts, numbers, strings): what the module remembers between calls."""
    out = {}
    for k, v in list(g.items()):
        if k.startswith("__") or callable(v) or isinstance(v, type(os)):
            continue
        try:
            out[k] = json.dumps(v, sort_keys=True, ensure_ascii=True, default=lambda o: "<" + type(o).__name__ + ">")
        except (TypeError, ValueError):
            out[k] = "<unserialisable " + type(v).__name__ + ">"
    return out


def main():
    root, rel, qual, inputs_path = sys.argv[1:5]
    with open(inputs_path, encoding="utf-8") as f:
        inputs = json.load(f)
    if os.environ.get("PG_ALLOW_NET") != "1":
        block_network_and_processes()
    path = os.path.join(root, rel.replace("/", os.sep))
    modname, pkg_root = package_module(path)
    sys.path.insert(0, pkg_root or root)
    if not pkg_root:
        sys.path.insert(0, os.path.dirname(path))
    real_out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        fresh = len(sys.argv) > 5 and sys.argv[5] == "fresh"

        def load():
            if modname:
                sys.modules.pop(modname, None)
                mod = importlib.import_module(modname)
            else:
                spec = importlib.util.spec_from_file_location("_pg_target", path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
            obj = mod
            for part in qual.split("."):
                obj = getattr(obj, part)
            return obj
        obj = load()
        results = []
        for args in inputs:
            try:
                if fresh:
                    obj = load()
                mod_globals = getattr(obj, "__globals__", {})
                before_state, before_args = snapshot(mod_globals), json.dumps(args, ensure_ascii=True)
                try:
                    val = obj(*args)
                    json.dumps(val, allow_nan=False)
                    res = {"ok": True, "value": val}
                except Exception as e:  # reported per input, never swallowed
                    res = {"ok": False, "error": f"{type(e).__name__}: {e}", "exc": type(e).__name__}
                res["mutated"] = json.dumps(args, ensure_ascii=True) != before_args
                after_state = snapshot(mod_globals)
                res["state_changed"] = sorted(k for k in set(before_state) | set(after_state) if before_state.get(k) != after_state.get(k))
                results.append(res)
            except Exception as e:  # reported per input, never swallowed
                results.append({"ok": False, "error": f"{type(e).__name__}: {e}", "exc": type(e).__name__, "mutated": False, "state_changed": []})
    real_out.write(json.dumps({"results": results}, ensure_ascii=True))   # ASCII-only: the console code page of a cleared environment (cp950 ...) cannot corrupt it


if __name__ == "__main__":
    main()
