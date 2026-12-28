"""Questions nobody had to think of: edge values made from the types of the recorded arguments and from the constants in the source. No model.
Runs inside the project's interpreter, standard library only.

A recorded call is the base; one argument (or two of matching kinds) is replaced:
    int      around 0, around every constant of the source, around 2**31, 2**53, 2**63, 2**64, 2**127, 2**128, both signs
    float    halves (x.5) near 0 and near recorded values, around constants, -0.0, infinity, not-a-number, very large and very small
    str      every length from 0 to SWEEP and around powers of two and constants, letters outside ASCII with their upper and lower forms, NUL,
             characters picked from Python's own tables (`classes`: every space, and for each category, kind of digit, change of case, width ... the first,
             middle and last one) alone, around, inside and instead of the recorded ones; recorded numbers written in other ways (1_4, +14, 1e3, 0x10, other digits)
    bytes    the same lengths, every kind of byte
    list     every length, one edge element at a time, two together, the same one again after another, turned round, sorted
    rows     (tuples, lists or dicts in a list) two rows equal in one place and different in another, in both orders, next to each other and apart
    dict     empty, one entry less, other order, edge keys and edge values, keys that differ only in case or spaces
    set      empty, one element less, edge elements
    inside   all of this also for what is inside a tuple, list, dict or set, however deep
    keywords arguments given by name like the others; parameters with a default that no test ever gave: values of the default's type
    pairs    two numbers: both signs together; two texts: a text with its other-case forms; text and number: the number next to the text's length
`safe` then asks the original each one: an input on which it does not finish in time, runs out of memory or ends the process is dropped and counted."""
import ast
import faulthandler
import functools
import importlib
import inspect
import itertools
import json
import re
import sys
import textwrap
import time
import unicodedata

import recorder as R

SWEEP = 130
PER_CALL = 2000      # questions per function
INSIDE = 60          # of the edge values of something that is itself inside a list, tuple or dict
PREFIX = 40          # calls asked before the changed one; a call that comes later in its test keeps only what its own object went through
WORDS = ("\u00e9", "\u00c9t\u00e9", "\u00df", "\u1e9e", "\u0130", "\u0131", "\u039f\u03a3", "\u03bf\u03c2", "\u0414\u0430", "\u0531\u0561", "\ufb01", "\u01c5", "\u00b5", "\u4e2d\u6587",
         "\U0001f389", "e\u0301", "\u0663", "\u00bd", "\u00a0", "\u2003", "\u0085", "\u2028", "\t", "\n", "\r\n", "\0", " a ", "a\u00e9 B\u00c9", "I", "K\u212a")
CORNERS = [s * (2 ** b) + d for b in (31, 32, 53, 63, 64, 127, 128) for d in (-1, 0, 1, 2) for s in (1, -1)]
SMALL = (0, 1, -1, 2, -2, 3, -3, 7, -7, 10, -10)


def constants(source):
    """Numbers and texts written in the source (docstrings left out). `source` is plain Python or the unit text made by autoprep: python blocks under headings."""
    nums, texts = set(), set()
    blocks = re.findall(r"^```python\n(.*?)^```", source, re.S | re.M) or [source]
    tree = ast.Module(body=[n for b in blocks for n in ast.parse(textwrap.dedent(b)).body], type_ignores=[])      # text that does not parse is an error, not "no constants"
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and id(n) not in docs:
            if type(n.value) in (int, float) and n.value == n.value:
                nums.add(n.value)
            elif type(n.value) is str and 0 < len(n.value) <= 40:
                texts.add(n.value)
    return sorted(nums, key=lambda v: (abs(v), v)), sorted(texts)


def ints(nums, seen):
    out = list(SMALL)
    for c in [int(n) for n in nums if abs(n) < 2 ** 200] + [v for v in seen if type(v) is int][:4]:
        out += [c - 1, c, c + 1, -c - 1, -c, -c + 1, 2 * c]
    return out + CORNERS


def floats(nums, seen):
    out = [0.0, -0.0, 0.5, 1.5, 2.5, 3.5, -0.5, -1.5, -2.5, 0.49999999999999994, 1e-7, 0.1 + 0.2, 4503599627370497.5, 9007199254740993.0, 1e16, 1e22, 1.7976931348623157e308,
           -1.7976931348623157e308, 5e-324, float("inf"), float("-inf"), float("nan")]
    for c in [float(n) for n in nums if abs(n) < 1e300] + [float(v) for v in seen if type(v) is float and abs(v) < 1e300][:4]:
        out += [c, -c, c - 0.5, c + 0.5, c * (1 + 2 ** -52), c * (1 - 2 ** -53), float(int(c)) + 0.5, -float(int(c)) - 0.5]
    return out


def lengths(nums):
    near = [n + d for n in [int(n) for n in nums if 0 < n <= 20000] + [255, 1023, 4095, 65535] for d in (-1, 0, 1, 2)]
    return sorted({*range(SWEEP + 1), *(n for n in near if n >= 0)})


def filled(n, seen):
    """A text of n characters: the recorded ones repeated, so that it still looks like what the function is used for."""
    base = max((s for s in seen if type(s) is str), key=len, default="") or "ab c"
    return (base * (n // len(base) + 1))[:n]


@functools.lru_cache(maxsize=None)
def classes():
    """{name: characters}, from Python's own tables of all characters: nothing here is a list somebody typed. "space" is complete, of the others three each."""
    found = {}
    for n in range(sys.maxunicode + 1):
        c = chr(n)
        cat = unicodedata.category(c)
        if cat in ("Cn", "Co"):
            continue
        keys = ["category " + cat]
        if cat != "Cs":
            if c.isspace():
                keys.append("space")
            elif cat in ("Cc", "Cf", "Zs"):
                keys.append("not a space " + cat)
            if len(("a" + c + "b").splitlines()) > 1:
                keys.append("line end")
            if c.isnumeric():
                kind = "decimal" if c.isdecimal() else "digit" if c.isdigit() else "numeric"
                keys += [kind, f"{kind} of {len(c.encode())} bytes"]
            up, low = c.upper(), c.lower()
            if up != c or low != c:
                keys.append("upper" if low != c else "lower")
                keys += [k for k, hit in (("upper grows", len(up) > 1), ("lower grows", len(low) > 1), ("title is not upper", c.title() != up), ("casefold is not lower", c.casefold() != low),
                                          ("case does not come back", up.lower() != low or low.upper() != up), ("case changes the number of bytes", len(up.encode()) != len(low.encode()))) if hit]
            keys += ["width " + unicodedata.east_asian_width(c), "bytes " + str(len(c.encode()))]
            if unicodedata.combining(c):
                keys.append("combining")
            for form in ("NFC", "NFKC"):
                if n > 127 and not unicodedata.is_normalized(form, c):
                    keys.append("changed by " + form)
        for k in keys:
            found.setdefault(k, []).append(c)
    return {k: tuple(v) if k == "space" else tuple(dict.fromkeys((v[0], v[len(v) // 2], v[-1]))) for k, v in found.items()}


def characters():
    return tuple(dict.fromkeys(c for k, v in classes().items() if k != "category Cs" for c in v))


def spaced(s):
    """Each kind of character around the text and inside it; each space also in place of the spaces it has."""
    half = len(s) // 2
    for c in (*classes()["space"], "\r\n"):
        yield c + s + c
        yield s[:half] + c + s[half:]
        if re.search(r"\s", s):
            yield re.sub(r"\s+", lambda _, c=c: c, s)
    for c in characters():
        yield s[:half] + c + s[half:]
        yield c + s


def spellings(n):
    """Other ways to write the number n (a text of ASCII digits): some that Python reads and some that it does not."""
    out = ["0", "-0", "00" + n, n[0] + "_" + (n[1:] or "0"), n[0] + "__" + (n[1:] or "0"), "_" + n, n + "_", "+" + n, "-" + n, "--" + n, "+-" + n, "- " + n, n + ".", "." + n, n + ".0", n + "_0.0_1", n + "e3",
           n + "E+3", n + "e-1", n + "e1_0", n + "e400", "inf", "-Infinity", "nan", "NaN", "0x" + n, "0b1", "0o7", n[0] + "," + (n[1:] or "000"), n + "L", n + "j", str(2 ** 63), str(-2 ** 63 - 1), n * 40]
    for kind in [k for k in classes() if k.startswith(("decimal", "digit", "numeric"))]:
        for c in classes()[kind]:
            v = unicodedata.decimal(c, None)
            zero = ord(c) - v if v is not None else None      # the ten digits of a script stand together
            out += ["".join(chr(zero + int(d)) for d in n), n[:-1] + c, c + n[1:]] if zero is not None else [c, n + c]
    return out


def numerals(s):
    """The recorded text with its first number, and all of them, written in another way."""
    m = re.search(r"[0-9]+", s)
    if m:
        for x in spellings(m[0]):
            yield s[:m.start()] + x + s[m.end():]
            yield re.sub(r"[0-9]+", lambda _, x=x: x, s)


def words(texts, seen):
    """Kinds of text, without the lengths."""
    some = [s for s in seen if type(s) is str][:6]
    rich = sorted({s for s in seen if type(s) is str and 0 < len(s) <= 200}, key=lambda s: (-bool(re.search(r"[0-9]", s)), -bool(re.search(r"\s", s)), -len(s), s))[:2] or ["ab"]
    plain = [*WORDS, *texts]
    for s in some + list(texts):
        plain += [s.upper(), s.lower(), s.swapcase(), s.title(), s.casefold(), " " + s + " ", s[::-1]]
    return mixed(plain, *[spaced(s) for s in rich], *[numerals(s) for s in rich], spellings("14"), characters())


def mixed(*sources):
    """One from each in turn, so that a limit on the number cuts every source, not the last one away."""
    none = object()
    return [v for row in itertools.zip_longest(*sources, fillvalue=none) for v in row if v is not none]


def strings(nums, texts, seen):
    return mixed([filled(n, seen) for n in lengths(nums)], words(texts, seen)) + ["\u4e2d" * n for n in (1, 2, 3, 5, 8, 40)]


def kinds_of(v, nums, texts, seen):
    """Edge values for a place inside something else: no lengths, some of each kind."""
    if type(v) is str:
        return ["", *seen[:3], *words(texts, [v])]
    if type(v) in (bytes, bytearray):
        return [type(v)(b) for b in (b"", b"\0", b"\x80", b"\xff")]
    if type(v) in (list, tuple, dict, set, frozenset):      # what is inside it changes as well
        deep = [x for x in pool(v, nums, texts, [v]) if len(repr(x)) <= len(repr(v)) + 200]
        return [type(v)(), v, *deep[::max(1, len(deep) // INSIDE)]] if v else [v]
    return pool(v, nums, texts, seen)


def with_place(row, place, value):
    if type(row) is dict:
        return {**row, place: value}
    return type(row)([*row[:place], value, *row[place + 1:]])


def rows(inner, nums, texts):
    """Lists of rows. Sorting, grouping, merging and "the last one wins" depend on two rows that agree in one place and not in another."""
    base = max(inner, key=len)
    alike = [r for r in inner if len(r) == len(base) and (type(base) is not dict or r.keys() == base.keys())]
    first = next((r for r in alike if r != base), base)
    spots = list(base)[:8] if type(base) is dict else list(range(len(base)))[:8]
    edge = {p: kinds_of(base[p], nums, texts, [r[p] for r in alike]) or [base[p]] for p in spots}

    def other(q, n):
        return next((x for x in (edge[q][(n + k) % len(edge[q])] for k in range(1, 6)) if repr(x) != repr(base[q])), base[q])

    def per_place(p):
        others = [q for q in spots if q != p] or [p]
        for n, e in enumerate(edge[p]):
            q = others[n % len(others)]
            a = with_place(base, p, e)
            b = with_place(a, q, other(q, n))      # the same e in place p, something else in place q
            yield [a, b]
            yield [b, first, a]
            yield [a]
    same = [[base, base], [base, first, base], [first, base, base, first], list(reversed(inner[:8]))]
    for p in spots:                                # equal to a recorded row in every place but one
        for e in edge[p][:12]:
            c = with_place(base, p, e)
            same += [[base, c], [c, base], [c, first, base]]
    return ([] if type(base) is tuple else [[type(base)()], [base, type(base)()]]) + mixed(same, *[per_place(p) for p in spots])


def hashable(v):
    try:
        return hash(v) is not None
    except TypeError:
        return False


def dicts(v, nums, texts):
    out = [{}, dict(reversed(v.items()))] + [{k: x for k, x in v.items() if k != gone} for gone in list(v)[:20]]
    if not v:
        return out
    key = next(iter(v))
    values = [{**v, k: e} for k in list(v)[:6] for e in kinds_of(v[k], nums, texts, [v[k]])]
    keys = [{**v, e: v[key]} for e in kinds_of(key, nums, texts, list(v)) if hashable(e)]
    if type(key) is str:
        keys = [{key: v[key], key.upper(): x, key.lower(): x, key + " ": x} for x in list(v.values())[:3]] + keys
    return out + mixed(values, keys)


def pool(v, nums, texts, seen):
    """Values to put in the place of v; [] for a type that is left alone."""
    t = type(v)
    if t is bool:
        return [True, False]
    if t is int:
        return ints(nums, seen)
    if t is float:
        return floats(nums, seen)
    if t is str:
        return strings(nums, texts, seen)
    if t in (bytes, bytearray):
        return [t((i * 37) % 256 for i in range(n)) for n in lengths(nums)] + [t(b * k) for b in (b"\0", b"\x7f", b"\x80", b"\xff", b"\xc3\xa9") for k in (1, 2)]
    if t is list:
        inner = [x for s in seen if type(s) is list for x in s] or v
        if inner and type(inner[0]) in (tuple, list, dict):
            some = [x for x in inner if type(x) is type(inner[0])][:40]
            sizes = [(inner * (n // len(inner) + 1))[:n] for n in lengths(nums) if n <= 2 * SWEEP]
            return [[]] + (mixed(rows(some, nums, texts), sizes) if any(some) else sizes)
        out = [[]]
        if inner:
            out += [(inner * (n // len(inner) + 1))[:n] for n in lengths(nums) if n <= 2 * SWEEP]
            edge = kinds_of(inner[0], nums, texts, inner)      # each length again inside a list says little: the kinds do
            out += [[e] for e in edge] + [[*inner[:2], e, *inner[2:4]] for e in edge] + [[e, e] for e in edge] + [[a, b] for a, b in zip(edge, edge[1:])]
            out = mixed(out, [[a, b, a] for a, b in zip(edge, edge[1:])], [list(reversed(inner[:8])), inner[:2] * 2, sorted(inner[:20], key=repr)])
        return out
    if t is dict:
        return dicts(v, nums, texts)
    if t in (set, frozenset):
        some = sorted(v, key=repr)
        return [t()] + [t(x for x in some if x is not gone) for gone in some[:20]] + [t([*some, e]) for e in (kinds_of(some[0], nums, texts, some) if some else []) if hashable(e)]
    if t is tuple:
        return mixed(*[[v[:i] + (e,) + v[i + 1:] for e in (kinds_of(x, nums, texts, [x]))] for i, x in enumerate(v)])
    return []


def together(args, kinds, nums, texts, seen):
    """New argument lists in which two places change at once."""
    out = []

    def put(i, a, j, b):
        new = list(args)
        new[i], new[j] = a, b
        out.append(new)
    for i, ti in enumerate(kinds):
        for j, tj in enumerate(kinds):
            if i < j and ti is int and tj is int:
                some = [*SMALL, *[int(n) for n in nums][:4], 2 ** 63, -2 ** 63 - 1, 2 ** 64 + 1, 2 ** 128]
                for a in some:
                    for b in some:
                        put(i, a, j, b)
            if i < j and ti is float and tj is float:
                for a in (0.0, -0.0, 0.5, -1.5, float("inf"), float("nan")):
                    for b in (0.0, -0.0, 0.5, -1.5, float("inf"), float("nan")):
                        put(i, a, j, b)
            if i < j and ti is str and tj is str:
                for s in [*WORDS, *texts, *[x for x in seen[i] + seen[j] if type(x) is str][:6]]:
                    for a, b in ((s, s), (s, s.upper()), (s, s.lower()), (s.upper(), s.lower()), (s.lower(), s.upper()), (s, s.swapcase()), (s, s + s), (s + s, s), ("x" + s + "x", s)):
                        put(i, a, j, b)
            if ti in (str, bytes, list) and tj is int:
                texts_here = [filled(n, seen[i]) for n in (0, 1, 2, 5, 9)] + ["\u4e2d\u6587\u5b57", "e\u0301\u00e9"] if ti is str else [x for x in seen[i] if type(x) is ti][:4]
                for s in texts_here:
                    for d in (-2, -1, 0, 1, 2, -2 * len(s), 2 ** 64, 2 ** 64 + 1, -2 ** 64):
                        put(i, s, j, len(s) + d)
    return out


def history(ops, op):
    """What to ask before a call that comes late in its test: nothing for a function; for a method the making of its object and that object's last calls.
    (Any selection is a fair question: the original answers the same one.)"""
    if op.get("o") is None:
        return []
    own = [x for x in ops if x.get("oid") == op["o"] or x.get("o") == op["o"]]
    return own if len(own) <= PREFIX else own[:1] + own[1 - PREFIX:]


def parameters(points, load):
    """{function: (names of its parameters without self, {name: default})} of the unit, for arguments that no test ever gave."""
    import reach
    out = {}
    for pt in points:
        obj = getattr(load(pt["module"]), pt["attr"])
        for name, _, sig in reach.codes_of(obj):
            if sig is not None:
                ps = [p for p in sig.parameters.values() if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY, p.POSITIONAL_ONLY)]
                raw = inspect.getattr_static(obj, name, None) if isinstance(obj, type) else None
                ps = ps[1:] if isinstance(obj, type) and not isinstance(raw, staticmethod) else ps
                out[name if isinstance(obj, type) else pt.get("native", pt["attr"])] = ([p.name for p in ps], {p.name: p.default for p in ps if p.default is not p.empty and p.kind != p.POSITIONAL_ONLY})
    return out


def make(record, source, known=None):
    """-> [episode]: one per question, each with the calls it needs before it. known = what `parameters` found."""
    nums, texts = constants(source)
    bases, seen = {}, {}
    for ep in record["episodes"]:
        for j, op in enumerate(ep["ops"]):
            try:
                args, kw = R.loads(op["a"], {})
            except Exception:      # noqa: BLE001  an argument that is an instance of the unit cannot be rebuilt here
                continue
            for p, v in [*enumerate(args), *kw.items()]:
                if len(seen.setdefault((op["n"], p), [])) < 40:
                    seen[op["n"], p].append(v)
            shape = (op["n"], tuple(type(a) for a in args), tuple(sorted(kw)))
            # the base is the recorded call with the most to it (the longest texts and lists), so that a replaced neighbour still matters
            weight = sum(len(a) if hasattr(a, "__len__") else 1 for a in [*args, *kw.values()])
            weight = (j < PREFIX, weight)      # with everything that came before it, if there is such a call
            if shape not in bases or weight > bases[shape][0]:
                bases[shape] = (weight, ep["ops"][:j] if j < PREFIX else history(ep["ops"][:j], op), op, list(args), kw)
    out, count = [], {}
    for (name, kinds, _), (_, before, op, args, kw) in bases.items():
        here = [seen[name, p] for p in range(len(args))]
        asked = {repr((args, kw))}
        named, defaults = (known or {}).get("__init__" if op["k"] == "init" else name, ([], {}))
        unused = {k: v for k, v in defaults.items() if k not in kw and k not in named[:len(args)]}      # a default that no call of this form replaces
        sources = [[(a, kw) for a in together(args, kinds, nums, texts, here)]]
        sources += [[([*args[:p], e, *args[p + 1:]], kw) for e in pool(v, nums, texts, here[p])] for p, v in enumerate(args)]
        sources += [[(args, {**kw, k: e}) for e in pool(v, nums, texts, seen[name, k])] for k, v in kw.items()]
        sources += [[(args, {**kw, k: e}) for e in pool(v, nums, texts, [v])] for k, v in unused.items()]
        for a, k_new in mixed(*sources):
            key = repr((a, k_new))
            if key in asked or count.get(name, 0) >= PER_CALL:
                continue
            asked.add(key)
            try:
                blob = R.dumps([a, k_new], {}, None)
            except Exception:      # noqa: BLE001
                continue
            n = count[name] = count.get(name, 0) + 1
            out.append({"id": f"edge/{name}/{n}", "variant": True, "ops": before + [dict({k: x for k, x in op.items() if k not in ("out", "oid")}, a=blob)]})
    return out


def main(spec, rest, resolve):
    """rest = [make RECORD.json SOURCE.txt OUT.json] or [safe IN.json SECONDS LOG]. `safe` writes the number before and the outcome after each question, so
    that the caller knows which one it was when the process does not come back; a question over the limit ends the process."""
    if rest[0] == "make":
        with open(rest[1], encoding="utf-8") as f, open(rest[2], encoding="utf-8") as s:
            eps = make(json.load(f), s.read(), parameters(spec["points"], importlib.import_module))
        with open(rest[3], "w", encoding="utf-8") as f:
            json.dump(eps, f)
        return 0
    with open(rest[1], encoding="utf-8") as f:
        eps = json.load(f)
    limit = float(rest[2])
    with open(rest[3], "w", encoding="utf-8") as log:
        for i, ep in enumerate(eps):
            print(i, end=" ", file=log, flush=True)
            faulthandler.dump_traceback_later(limit, exit=True)      # a thread outside Python: works while the original loops
            t = time.perf_counter()
            got = R.replay([ep], resolve)
            faulthandler.cancel_dump_traceback_later()
            bad = time.perf_counter() - t > limit / 5 or any(v[0].startswith(("raises MemoryError", "raises RecursionError")) for v in got.values())
            print("slow" if bad else "ok", file=log, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit("run by launch.py")
