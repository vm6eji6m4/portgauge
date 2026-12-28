"""Whole-program comparison: two commands (the original and its port) get the same arguments, input and files; exit code, output, error output and every
file they leave behind have to be the same. Nothing here knows a language.

    check(original, port, spec, workers=4) -> report
spec (json): {"cases": [{"name", "args": [..], "stdin": text, "files": {path: text | {"b64": ..}}, "env": {}}],
              "normalize": [[regex, replacement, why], ..],          text that may differ (a time), applied to both sides, listed in the report
              "traps": true,
              "stderr": "same" | "said" (both wrote a message or neither did, the wording may differ) | "ignore",
              "strict_args": false,      true: the port has to stop on a mistyped command line even where the original goes on; that is then
                                         listed as "stricter", not as a difference
              "original": [command], "port": [command]}                 when they are not given on the command line
"{dir}" in commands, args, stdin, env and file texts is the folder the case runs in; it is also put back into everything that is compared.

Traps are made from each case: an argument missing, twice, empty, unknown, a number at an edge; a file or the input missing, empty, with a byte order mark,
other line ends, no last line end, a broken byte, lines dropped, doubled or turned round, a very long line, unusual spaces.
Always asked of every option: `--name=value`, a shortened name, a misspelled name, one word too many. A port that ends with success and neither did
what the right command does nor stopped is listed as "careless" (it said ok and did something else).
The original runs twice: what differs between its own runs is not comparable and is counted. A difference is confirmed by a second run of both."""
import base64
import concurrent.futures as cf
import os
import re
import shutil
import tempfile
from pathlib import Path

from ..limits import run_limited, sandbox_env
from .db import PortGaugeError

TIMEOUT_S, MEM_MB = 60, 2048
CRASH = re.compile(rb"^Traceback \(most recent call last\):|^thread '.*' panicked at", re.M)      # the text of a crash is not a message to users
MISTYPED = ("argument with =", "argument shortened", "argument misspelled", "argument unknown", "argument extra")
CHANNELS = ("exit code", "output", "error output", "files")
BASES_FOR_TRAPS = 12


# ---- cases -----------------------------------------------------------------------------------------------------------------------------------------
def _bytes(v):
    if isinstance(v, dict):
        return base64.b64decode(v["b64"])
    return v if isinstance(v, bytes) else v.encode("utf-8")


def text_traps(data):
    """(what, changed bytes) for a file or the input."""
    lines = data.splitlines(keepends=True)
    out = [("empty", b""), ("byte order mark", b"\xef\xbb\xbf" + data), ("broken byte", data[: len(data) // 2] + b"\xff\xfe" + data[len(data) // 2:]),
           ("zero byte", data + b"\0"), ("no last line end", data.rstrip(b"\r\n")), ("extra empty lines", b"\n\n" + data + b"\n\n"),
           ("other line ends", data.replace(b"\r\n", b"\n") if b"\r\n" in data else data.replace(b"\n", b"\r\n")), ("old line ends", data.replace(b"\r\n", b"\n").replace(b"\n", b"\r")),
           ("unusual spaces", data.replace(b" ", "\u3000".encode(), 1).replace(b" ", "\u00a0".encode(), 1)), ("line separator inside", data.replace(b" ", "\u2028".encode(), 1)),
           ("very long line", data + b"x" * 70000 + b"\n"), ("two bytes per character", data.decode("utf-8", "replace").encode("utf-16"))]
    if lines:
        out += [("first line missing", b"".join(lines[1:])), ("last line missing", b"".join(lines[:-1])), ("last line twice", data + (b"" if data.endswith(b"\n") else b"\n") + lines[-1]),
                ("lines turned round", b"".join(x if x.endswith(b"\n") else x + b"\n" for x in reversed(lines))), ("spaces at line ends", data.replace(b"\n", b"  \n")),
                ("cut in the middle", data[: len(data) // 2])]
    if any(48 <= c <= 57 for c in data):
        out += [("digits of another script", re.sub(rb"[0-9]", lambda m: chr(0x660 + int(m[0])).encode(), data, count=1)), ("numbers negative", re.sub(rb"(?<![0-9-])([0-9]+)", rb"-\1", data)),
                ("a number beyond 64 bits", re.sub(rb"[0-9]+", b"18446744073709551617", data, count=1))]
    return [(what, d) for what, d in out if d != data]


def trap_cases(case):
    """New cases made from one: each changes a single thing."""
    args, files, out = case.get("args", []), case.get("files", {}), []

    def add(what, **change):
        out.append(dict(case, **change, name=f"{case['name']} / {what}", trap=what.split(":")[0], base=case["name"]))
    for i, a in enumerate(args):
        add(f"argument missing: {i}", args=args[:i] + args[i + 1:])
        add(f"argument twice: {i}", args=args[: i + 1] + args[i:])
        add(f"argument empty: {i}", args=args[:i] + [""] + args[i + 1:])
        if re.fullmatch(r"-?\d+(\.\d+)?", a):
            for v in ("0", "-1", "1", "1.5", "abc", "18446744073709551617", " 7 ", "\u0663"):
                add(f"argument number: {i} {v!r}", args=args[:i] + [v] + args[i + 1:])
        name = a.split("=", 1)[0]
        if name.startswith("--") and len(name) > 3:
            tail = a[len(name):]
            add(f"argument shortened: {i}", args=args[:i] + [name[: max(3, len(name) - 2)] + tail] + args[i + 1:])
            add(f"argument misspelled: {i}", args=args[:i] + [name[:-1] + ("y" if name[-1] == "x" else "x") + tail] + args[i + 1:])
            if not tail and i + 1 < len(args) and not args[i + 1].startswith("--"):
                add(f"argument with =: {i}", args=args[:i] + [name + "=" + args[i + 1]] + args[i + 2:])
        if "{dir}" in a:
            add(f"argument path missing: {i}", args=args[:i] + [a + ".not-there"] + args[i + 1:])
            add(f"argument path is a folder: {i}", args=args[:i] + ["{dir}"] + args[i + 1:])
    add("argument unknown", args=args + ["--no-such-option"])
    add("argument extra", args=args + ["extra"])
    add("no arguments", args=[])
    if case.get("stdin") is not None:
        for what, d in text_traps(_bytes(case["stdin"])):
            add(f"input {what}", stdin=d)
    for name, body in files.items():
        add(f"file missing: {name}", files={k: v for k, v in files.items() if k != name})
        for what, d in text_traps(_bytes(body)):
            add(f"file {what}: {name}", files={**files, name: d})
    return out


# ---- running ---------------------------------------------------------------------------------------------------------------------------------------
def _spelled(folder):
    """Every way a program may write the folder's path."""
    p = str(folder)
    forms = [p, p.replace("\\", "/"), p.replace("\\", "\\\\")]
    return sorted({f.encode("utf-8") for f in forms}, key=len, reverse=True)


def _neutral(data, folder, rules):
    for f in _spelled(folder):
        data = data.replace(f, b"{dir}")
    for rx, new, _why in rules:
        data = re.sub(rx.encode("utf-8"), new.encode("utf-8"), data)
    return data


def _tree(folder):
    out = {}
    for dp, dn, fn in os.walk(folder):
        dn.sort()
        rel = os.path.relpath(dp, folder).replace("\\", "/")
        if rel != "." and not dn and not fn:
            out[rel + "/"] = b""
        for f in fn:
            p = os.path.join(dp, f)
            out[os.path.relpath(p, folder).replace("\\", "/")] = Path(p).read_bytes()
    return out


def run_case(command, case, base, rules):
    """-> {"exit code", "output", "error output", "files", "status", "processes"} of one run in a folder of its own."""
    folder = Path(tempfile.mkdtemp(prefix="case_", dir=base))
    try:
        put = lambda t: t.replace("{dir}", str(folder))
        for name, body in case.get("files", {}).items():
            f = (folder / name).resolve()
            if not f.is_relative_to(folder.resolve()):
                raise PortGaugeError(f"case {case['name']}: file outside the case folder: {name}", 2)
            f.parent.mkdir(parents=True, exist_ok=True)
            data = _bytes(body)
            f.write_bytes(data.replace(b"{dir}", str(folder).encode("utf-8")))
        env = sandbox_env(**{k: put(v) for k, v in case.get("env", {}).items()})
        inp = case.get("stdin")
        r = run_limited([put(a) for a in [*command, *case.get("args", [])]], cwd=str(folder), env=env, timeout_s=TIMEOUT_S, mem_mb=MEM_MB,
                        stdin=None if inp is None else _bytes(inp).replace(b"{dir}", str(folder).encode("utf-8")), raw=True)
        return {"status": r.status, "exit code": r.returncode, "output": _neutral(r.stdout, folder, rules), "error output": _neutral(r.stderr, folder, rules),
                "files": {k: _neutral(v, folder, rules) for k, v in _tree(folder).items()}, "processes": r.processes}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _same_message(x, y, stderr):
    return stderr == "ignore" or (x == y if stderr == "same" else bool(x.strip()) == bool(y.strip()))


def compare(a, b, stderr="same"):
    """The channels in which run b differs from run a (the original)."""
    if a["status"] != b["status"]:
        return ["did not finish" if b["status"] != "ok" else "finished, the original did not"]
    out = []
    crashed = bool(CRASH.search(a["error output"]))
    if (b["exit code"] in (0, None)) if crashed else (a["exit code"] != b["exit code"]):
        out.append("exit code")
    if a["output"] != b["output"]:
        out.append("output")
    if not crashed and not _same_message(a["error output"], b["error output"], stderr):
        out.append("error output")
    if a["files"] != b["files"]:
        out.append("files")
    return out


def _spot(x, y, n=60):
    i = next((k for k, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y)))
    cut = lambda d: d[max(0, i - 20): i + n].decode("utf-8", "replace")
    return {"at": i, "original": cut(x), "port": cut(y)}


def stopped(run, case, rules):
    """It ended with an error (not a crash) and left every file and folder as it was."""
    given = {}
    for k, v in case.get("files", {}).items():
        d = _bytes(v)
        for rx, new, _why in rules:
            d = re.sub(rx.encode("utf-8"), new.encode("utf-8"), d)
        given[k] = d
    return run["status"] == "ok" and run["exit code"] not in (0, None) and not CRASH.search(run["error output"]) and run["files"] == given


def careless(ports, cases, rules, stderr):
    """Mistyped command lines after which the port said ok without having done what the right command does."""
    out = []
    for c in cases:
        b, right = ports.get(c["name"]), ports.get(c.get("base"))
        if c.get("trap") not in MISTYPED or b is None or right is None or right["exit code"] != 0 or b["exit code"] != 0:
            continue
        if c["trap"] in ("argument with =", "argument shortened") and not compare(right, b, stderr):
            continue      # understood: the same result as the right spelling
        out.append(c["name"])
    return out


def describe(a, b, channels):
    out = {}
    for c in channels:
        if c in ("output", "error output"):
            out[c] = _spot(a[c], b[c])
        elif c == "files":
            names = [k for k in sorted(set(a["files"]) | set(b["files"])) if a["files"].get(k) != b["files"].get(k)]
            k = names[0]
            out[c] = {"names": names[:10], **({"only": "original" if k in a["files"] else "port"} if (k in a["files"]) != (k in b["files"]) else _spot(a["files"][k], b["files"][k]))}
        elif c == "exit code":
            out[c] = {"original": a[c], "port": b[c]}
    return out


def canary(runs, stderr):
    """Would the comparison notice? Each answer of the original is changed in one channel and compared with itself. -> number of changes not reported."""
    missed = 0
    for a in runs:
        crashed = bool(CRASH.search(a["error output"]))
        changes = {"exit code": dict(a, **{"exit code": 0 if crashed else (a["exit code"] or 0) + 1}), "output": dict(a, output=a["output"] + b"x"),
                   "files": dict(a, files={**a["files"], "one more": b""})}
        if stderr != "ignore" and not crashed:
            other = a["error output"] + b"x" if stderr == "same" else b"" if a["error output"].strip() else b"x"
            changes["error output"] = dict(a, **{"error output": other})
        missed += sum(compare(a, b, stderr) != [c] for c, b in changes.items())
    return missed


def check(original, port, spec, workers=4, say=lambda s: None):
    original, port = original or spec.get("original"), port or spec.get("port")
    if not original or not port:
        raise PortGaugeError("two commands are needed: the original and the port", 2)
    cases = spec.get("cases") or []
    if not cases:
        raise PortGaugeError("there is no case: nothing was compared", 2)
    names = [c.get("name") for c in cases]
    if None in names or len(set(names)) != len(names):
        raise PortGaugeError("every case needs a name of its own", 2)
    stderr, rules = spec.get("stderr", "same"), spec.get("normalize", [])
    if stderr not in ("same", "said", "ignore"):
        raise PortGaugeError('"stderr" is "same", "said" or "ignore"', 2)
    for r in rules:
        if len(r) != 3 or not r[2]:
            raise PortGaugeError("each normalize rule is [regex, replacement, why]", 2)
    todo = list(cases)
    if spec.get("traps", True):
        for c in cases[:BASES_FOR_TRAPS]:
            todo += trap_cases(c)
    base = Path(tempfile.mkdtemp(prefix="pg_app_"))
    res = {"cases": len(cases), "traps": len(todo) - len(cases), "compared": 0, "not_comparable": [], "differences": [], "stricter": [], "careless": [], "starts_more_programs": []}
    good, ports, strict = [], {}, bool(spec.get("strict_args"))
    try:
        idle = run_limited(original[:1] + ["--version"], env=sandbox_env(), timeout_s=TIMEOUT_S).processes      # a launcher counts as part of the original's interpreter
        extra = max((idle or 1) - 1, 0) if len(original) > 1 else 0

        def one(case):
            a1, b = run_case(original, case, base, rules), run_case(port, case, base, rules)
            a2 = run_case(original, case, base, rules)
            if compare(a1, a2, stderr) or a1["status"] != "ok" and a1["status"] == b["status"]:
                return case, a1, b, None
            d = compare(a1, b, stderr)
            if d:      # once more: a time that moved on between the runs is not a difference
                a3, b3 = run_case(original, case, base, rules), run_case(port, case, base, rules)
                if compare(a1, a3, stderr):
                    return case, a1, b, None
                d = [c for c in d if c in compare(a3, b3, stderr)]
            return case, a1, b, d
        with cf.ThreadPoolExecutor(workers) as pool:
            for n, (case, a, b, d) in enumerate(pool.map(one, todo), 1):
                if n % 200 == 0:
                    say(f"{n} of {len(todo)}")
                ports[case["name"]] = b
                if d and strict and case.get("trap") in MISTYPED and stopped(b, case, rules) and not stopped(a, case, rules):
                    # "stricter" is only for a port that stops where the original went on; two stops that differ stay a difference
                    res["stricter"].append(case["name"])
                    d = []
                if d is None:
                    res["not_comparable"].append(case["name"])
                    continue
                res["compared"] += 1
                good.append(a)
                if d:
                    res["differences"].append({"case": case["name"], "trap": case.get("trap"), "in": d, "detail": describe(a, b, d)})
                if a["processes"] and b["processes"] and b["processes"] > a["processes"] - extra:
                    res["starts_more_programs"].append(case["name"])
    finally:
        shutil.rmtree(base, ignore_errors=True)
    res["careless"] = careless(ports, todo, rules, stderr)
    res["canary_missed"] = canary(good[:64], stderr)
    kinds = {}
    for d in res["differences"]:
        k = f"{d['trap'] or 'given case'}: {', '.join(d['in'])}"
        kinds[k] = kinds.get(k, 0) + 1
    res["difference_kinds"] = kinds
    res["allowed_to_differ"] = [{"text": r[0], "why": r[2]} for r in rules] + (
        [{"text": "error output", "why": "told to ignore it" if stderr == "ignore" else "only whether there is a message counts, not its words"}] if stderr != "same" else [])
    res["not_tested"] = not_tested(cases, good, spec)
    res["matches"] = bool(res["compared"] and not res["differences"] and not res["starts_more_programs"] and not res["canary_missed"]
                          and not (strict and res["careless"])
                          and not any(n in names for n in res["not_comparable"]))
    return res


def not_tested(cases, good, spec):
    """What these cases say nothing about."""
    out = []
    if not any(c.get("stdin") is not None for c in cases):
        out.append("no case gives it input on stdin")
    if not any(c.get("files") for c in cases):
        out.append("no case gives it files")
    if good and not any(g["exit code"] for g in good):
        out.append("the original never ended with an error")
    if good and not any(g["output"] for g in good):
        out.append("the original never wrote any output")
    if not spec.get("traps", True):
        out.append("traps were switched off")
    elif len(cases) > BASES_FOR_TRAPS:
        out.append(f"traps were made from the first {BASES_FOR_TRAPS} of {len(cases)} cases")
    return out + ["other machines, other system languages, the network, a full or read-only disk, two copies running at once, being stopped half-way"]
