"""Sentence-by-sentence Python -> Rust conversion from the rule table (experimental).

Flow: ast split -> type each name (annotation, then assignment) -> look each node up in knowledge/py-rust/sentence_rules.tsv
by (node key, argument types) -> assemble the module -> ONE cargo check -> run the Python original and the Rust build on the
same calls -> print time, tokens, statements by table / by hole, answers equal or not.
A statement with a hole stays a `todo!()` line; the other statements are still converted (no whole-function fallback).
No model is called here: tokens are always 0; holes are listed for a single batched AI request later.
Usage: python -m portgauge.adapters.python_src.sentence <module.py> [--calls calls.json] [--work DIR]
"""
import ast
import re
import csv
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from ...limits import build_env, sandbox_env

RULES_TSV = Path(__file__).resolve().parents[2] / "knowledge" / "py-rust" / "sentence_rules.tsv"


class Hole(Exception):
    def __init__(self, why):
        super().__init__(why)
        self.why = why


EXTRA_RULES = [p for p in os.environ.get("PG_SENTENCE_RULES", "").split(os.pathsep) if p]   # draft tables (candidates not yet in the official table)


def load_rules():
    rules = {}
    for path in [RULES_TSV] + EXTRA_RULES:
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f, delimiter="\t"):
                rules[(r["node_key"], r["arg_types"])] = r
    return rules


# annotation text -> (our type, rust type). Extra rows can come from PG_ANN_ASSUME (json): used only to measure
# "types known" (hand filled), never as a conversion path of record.
ANN_SIMPLE = {
    "str": ("str", "String"), "int": ("int", "i64"), "bool": ("bool", "bool"), "None": ("none", "()"),
    "float": ("float", "f64"),
}
ANN_WRAP = (  # (prefixes, our template, rust template) for one type argument
    (("Optional[", "typing.Optional[", "t.Optional["), "opt<%s>", "Option<%s>"),
    (("list[", "List[", "typing.List[", "t.List[", "Sequence[", "typing.Sequence[", "t.Sequence["), "list<%s>", "Vec<%s>"),
    (("Mapping[str, ", "dict[str, ", "Dict[str, ", "typing.Mapping[str, ", "typing.Dict[str, ", "t.Mapping[str, ", "t.Dict[str, "),
     "map<%s>", "&std::collections::HashMap<String, %s>"),
)


def ann_type(a):
    """Python annotation -> (our type, rust type)."""
    if a is None:
        if os.environ.get("PG_ANN_ANY"):   # measuring only
            return "unk", "()"
        raise Hole("missing annotation")
    s = ast.unparse(a)
    if s in ANN_SIMPLE:
        return ANN_SIMPLE[s]
    assume = os.environ.get("PG_ANN_ASSUME")
    if assume:
        extra = json.load(open(assume, encoding="utf-8"))
        if s in extra:
            return tuple(extra[s])
    m = re.fullmatch(r"(str|int|float|bool) \| None|None \| (str|int|float|bool)", s)
    if m:
        el = ANN_SIMPLE[m.group(1) or m.group(2)]
        return "opt<%s>" % el[0], "Option<%s>" % el[1]
    if s.startswith(("Iterable[", "t.Iterable[", "typing.Iterable[")) and "Any" in s:
        return "iter<any>", "impl IntoIterator<Item = impl std::fmt::Display>"
    for prefixes, ot, rt in ANN_WRAP:
        for pre in prefixes:
            if s.startswith(pre) and s.endswith("]"):
                el = ann_type(ast.parse(s[len(pre):-1], mode="eval").body)
                return ot % el[0], rt % el[1]
    if os.environ.get("PG_ANN_ANY"):   # measuring only: unknown annotation -> type "unk" so the statements show their own next reason
        return "unk", "()"
    raise Hole("annotation not in table: " + s)


def base(t):
    return t.split("<")[0]


def elem(t):
    return t[t.index("<") + 1:-1]


class Conv:
    def __init__(self):
        self.rules = load_rules()
        self.used = {}
        self.fields = {}   # class name -> {field: our type}  (the project symbol table, built from __init__)
        self.own = {}      # module-level function name -> ([param our types], return our type), only fully annotated ones
        self.alias = {}    # source text of a name/attribute -> rust code (flow narrowing: `x is not None`)

    def rule(self, key, types):
        for tk in (",".join(types), ",".join(base(t) for t in types), "*"):
            r = self.rules.get((key, tk))
            if r:
                self.used[r["id"]] = self.used.get(r["id"], 0) + 1
                return r
        raise Hole("no rule %s(%s)" % (key, ",".join(types)))

    # expression -> (rust, type)
    def ex(self, n, env):
        key = ast.unparse(n) if isinstance(n, (ast.Name, ast.Attribute)) else None
        if key in self.alias:
            return self.alias[key]
        if isinstance(n, ast.Constant) and n.value is None:
            return "None", "none"
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and env.get(n.value.id, "").startswith("cls:"):
            cls = env[n.value.id][4:]
            if n.attr not in self.fields.get(cls, {}):
                raise Hole("unknown field %s.%s" % (cls, n.attr))
            ft = self.fields[cls][n.attr]
            r = self.rule("Attr:OWN", [ft])
            return r["rust_template"].format(n.value.id, n.attr), ft
        if isinstance(n, ast.IfExp):
            cond, narrow = self.cond_narrow(n.test, env)
            old = dict(self.alias)
            self.alias.update(narrow)
            a, ta = self.ex(n.body, env)
            self.alias = old
            b, tb = self.ex(n.orelse, env)
            if ta != tb:
                raise Hole("conditional branches of different types %s/%s" % (ta, tb))
            self.rule("IfExp", [ta])
            return "if %s { %s } else { %s }" % (cond, a, b), ta
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], (ast.Is, ast.IsNot)) and isinstance(n.comparators[0], ast.Constant) and n.comparators[0].value is None:
            c, t = self.ex(n.left, env)
            r = self.rule("Compare:" + type(n.ops[0]).__name__ + "None", [t])
            return r["rust_template"].format(c), "bool"
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get" and len(n.args) == 2 and not n.keywords:
            m, tm = self.ex(n.func.value, env)
            k, tk = self.ex(n.args[0], env)
            d, td = self.ex(n.args[1], env)
            r = self.rule("CallM:get2", [tm, tk, td])
            return r["rust_template"].format(m, k, d), r["result_type"]
        if isinstance(n, ast.Constant):
            if isinstance(n.value, bool):
                return ("true" if n.value else "false"), "bool"
            if isinstance(n.value, int):
                return str(n.value), "int"
            if isinstance(n.value, str):
                return ("String::new()" if n.value == "" else "String::from(%s)" % json.dumps(n.value, ensure_ascii=True)), "str"
            raise Hole("constant " + type(n.value).__name__)
        if isinstance(n, ast.Name):
            if n.id not in env:
                raise Hole("unknown name " + n.id)
            return n.id, env[n.id]
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            c, t = self.ex(n.operand, env)
            return self.rule("Not", [t])["rust_template"].format(c), "bool"
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub) and isinstance(n.operand, ast.Constant) and isinstance(n.operand.value, int):
            return "(-%d)" % n.operand.value, "int"
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            a, ta = self.ex(n.left, env)
            b, tb = self.ex(n.comparators[0], env)
            r = self.rule("Compare:" + type(n.ops[0]).__name__, [ta, tb])
            return r["rust_template"].format(a, b), "bool"
        if isinstance(n, ast.BinOp):
            a, ta = self.ex(n.left, env)
            b, tb = self.ex(n.right, env)
            r = self.rule("BinOp:" + type(n.op).__name__, [ta, tb])
            return r["rust_template"].format(a, b), r["result_type"]
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and len(n.args) == 1 and not n.keywords:
            c, t = self.ex(n.args[0], env)
            tt = "any" if t == "any" else t
            r = self.rule("Call:" + n.func.id, [tt])
            return r["rust_template"].format(c), self.res_type(r, [tt])
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "join" and len(n.args) == 1:
            s, ts = self.ex(n.func.value, env)
            c, tc = self.ex(n.args[0], env)
            r = self.rule("CallM:join", [ts, tc])
            return r["rust_template"].format(s, c), r["result_type"]
        if isinstance(n, ast.Subscript):
            v, tv = self.ex(n.value, env)
            if isinstance(n.slice, ast.Slice):
                s = n.slice
                if s.lower is None and s.step is None and isinstance(s.upper, ast.UnaryOp) and isinstance(s.upper.op, ast.USub) and isinstance(s.upper.operand, ast.Constant):
                    if not isinstance(n.value, ast.Name):
                        raise Hole("slice of a non-name")
                    r = self.rule("Subscript:slice_to_neg", [tv, "int"])
                    return r["rust_template"].format(v, s.upper.operand.value), tv
                raise Hole("slice shape")
            idx = n.slice
            if isinstance(idx, ast.UnaryOp) and isinstance(idx.op, ast.USub) and isinstance(idx.operand, ast.Constant):
                if not isinstance(n.value, ast.Name):
                    raise Hole("index of a non-name")
                r = self.rule("Subscript:index_neg", [tv, "int"])
                return r["rust_template"].format(v, idx.operand.value), elem(tv)
            i, ti = self.ex(idx, env)
            r = self.rule("Subscript:index", [tv, ti])
            return r["rust_template"].format(v, i), elem(tv)
        if isinstance(n, ast.JoinedStr):
            fmt, args = "", []
            for p in n.values:
                if isinstance(p, ast.Constant):
                    fmt += p.value.replace("{", "{{").replace("}", "}}")
                elif isinstance(p, ast.FormattedValue):
                    if p.conversion != -1 or p.format_spec:
                        raise Hole("f-string conversion/format spec")
                    c, t = self.ex(p.value, env)
                    if t == "opt<str>":
                        c, t = self.rule("FormatPart", [t])["rust_template"].format(c), "str"
                    if t not in ("str", "int"):
                        raise Hole("f-string part of type " + t)
                    fmt += "{}"
                    args.append(c)
            self.rule("JoinedStr", ["*"])
            return "format!(%s%s)" % (json.dumps(fmt, ensure_ascii=True), "".join(", " + a for a in args)), "str"
        if isinstance(n, ast.ListComp) and len(n.generators) == 1 and not n.generators[0].ifs and isinstance(n.generators[0].target, ast.Name):
            g = n.generators[0]
            it, tt = self.ex(g.iter, env)
            self.rule("ListComp:1", ["iter", "*"])
            if tt.startswith("iter<"):
                e_t, src = "any", "%s.into_iter()" % it
            elif tt.startswith("list<"):
                e_t, src = elem(tt), "%s.iter().cloned()" % it
            else:
                raise Hole("comprehension over " + tt)
            env2 = dict(env)
            env2[g.target.id] = e_t
            body, bt = self.ex(n.elt, env2)
            rt = {"str": "String", "int": "i64", "bool": "bool"}.get(bt)
            if not rt:
                raise Hole("comprehension element " + bt)
            return "%s.map(|%s| %s).collect::<Vec<%s>>()" % (src, g.target.id, body, rt), "list<%s>" % bt
        # ---- generic table-driven shapes: new rules need no code ----
        if isinstance(n, ast.Constant) and isinstance(n.value, float):
            return repr(n.value), "float"
        if isinstance(n, ast.BoolOp):
            vals = [self.ex(v, env) for v in n.values]
            if len(vals) != 2:
                raise Hole("BoolOp with %d operands" % len(vals))
            r = self.rule("BoolOp:" + type(n.op).__name__, [vals[0][1], vals[1][1]])
            return r["rust_template"].format(vals[0][0], vals[1][0]), r["result_type"]
        if isinstance(n, ast.UnaryOp):
            c, t = self.ex(n.operand, env)
            r = self.rule("UnaryOp:" + type(n.op).__name__, [t])
            return r["rust_template"].format(c), self.res_type(r, [t])
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords and n.func.id in ("len", "int", "float", "str", "bool", "abs", "min", "max", "sum", "sorted", "reversed", "list", "range", "round", "all", "any", "ord", "chr", "repr", "enumerate", "zip"):
            vals = [self.ex(x, env) for x in n.args]
            r = self.rule("Call:" + n.func.id, [t for _, t in vals])
            return r["rust_template"].format(*[c for c, _ in vals]), self.res_type(r, [t for _, t in vals])
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and not n.keywords:
            recv, tr = self.ex(n.func.value, env)
            vals = [self.ex(x, env) for x in n.args]
            ts = [tr] + [t for _, t in vals]
            r = self.rule("CallM:" + n.func.attr, ts)
            return r["rust_template"].format(recv, *[c for c, _ in vals]), self.res_type(r, ts)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in self.own and not n.keywords:
            pts, rt = self.own[n.func.id]
            if len(pts) != len(n.args):
                raise Hole("own call %s: argument count" % n.func.id)
            vals = [self.ex(x, env) for x in n.args]
            out = []
            for (c, t), pt in zip(vals, pts):
                if t != pt:
                    raise Hole("own call %s: argument type %s vs %s" % (n.func.id, t, pt))
                out.append(("&" + c) if pt == "str" or base(pt) == "list" else c)
            return "%s(%s)" % (n.func.id, ", ".join(out)), rt
        if isinstance(n, ast.List):
            if not n.elts:
                raise Hole("empty list literal (element type unknown)")
            vals = [self.ex(x, env) for x in n.elts]
            if len({t for _, t in vals}) != 1 or vals[0][1] in ("unk", "none"):
                raise Hole("list literal with mixed or unknown element types")
            return "vec![%s]" % ", ".join(c for c, _ in vals), "list<%s>" % vals[0][1]
        if isinstance(n, ast.Attribute):
            c, t = self.ex(n.value, env)
            r = self.rule("Attr:" + n.attr, [t])
            return r["rust_template"].format(c), self.res_type(r, [t])
        raise Hole("node " + type(n).__name__)

    @staticmethod
    def res_type(r, ts):
        """result_type column: a concrete type, or `same` (type of arg 0), `elem` (element type of arg 0)."""
        x = r["result_type"]
        if x == "same":
            return ts[0]
        if x == "elem":
            return elem(ts[0])
        if x == "list<elem>":
            return "list<%s>" % elem(ts[0])
        return x

    def cond_narrow(self, n, env):
        """(condition code, {source text: (code, type)}) -- `x is not None` narrows an Optional inside the true branch."""
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], ast.IsNot) and isinstance(n.comparators[0], ast.Constant) and n.comparators[0].value is None:
            code, t = self.ex(n.left, env)
            if t.startswith("opt<"):
                return self.truthy(n, env), {ast.unparse(n.left): ("%s.clone().unwrap()" % code, elem(t))}
        return self.truthy(n, env), {}

    def truthy(self, n, env):
        c, t = self.ex(n, env)
        if t == "bool":
            return c
        if base(t) in ("list", "str"):
            return "!%s.is_empty()" % c
        if t == "int":
            return "(%s != 0)" % c
        raise Hole("truth of " + t)

    # statements -> (lines, n_ok, holes)
    def block(self, body, env, ind, assigned_twice):
        lines, ok, holes = [], 0, []
        pad = "    " * ind
        for s in body:
            if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str):
                continue  # docstring
            try:
                if isinstance(s, ast.Return):
                    c, _ = self.ex(s.value, env) if s.value else ("()", "none")
                    lines.append("%sreturn %s;" % (pad, c)); ok += 1
                elif isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name):
                    c, t = self.ex(s.value, env)
                    nm = s.targets[0].id
                    env[nm] = t
                    lines.append("%slet %s%s = %s;" % (pad, "mut " if nm in assigned_twice else "", nm, c)); ok += 1
                elif isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Tuple) and isinstance(s.value, ast.Tuple) \
                        and len(s.targets[0].elts) == len(s.value.elts) and all(isinstance(e, ast.Name) for e in s.targets[0].elts):
                    vals = [self.ex(e, env) for e in s.value.elts]
                    names = [e.id for e in s.targets[0].elts]
                    for nm, (_, t) in zip(names, vals):
                        env[nm] = t
                    lines.append("%slet (%s) = (%s);" % (pad, ", ".join(("mut " if nm in assigned_twice else "") + nm for nm in names), ", ".join(c for c, _ in vals))); ok += 1
                elif isinstance(s, ast.Expr):
                    c, _ = self.ex(s.value, env)
                    lines.append("%slet _ = %s;" % (pad, c)); ok += 1
                elif isinstance(s, ast.AugAssign) and isinstance(s.target, ast.Name):
                    tc, tt = self.ex(s.target, env)
                    vc, vt = self.ex(s.value, env)
                    r = self.rule("AugAssign:" + type(s.op).__name__, [tt, vt])
                    lines.append("%s%s;" % (pad, r["rust_template"].format(tc, vc))); ok += 1
                elif isinstance(s, (ast.Pass, ast.Break, ast.Continue)):
                    lines.append("%s%s" % (pad, {"Pass": "", "Break": "break;", "Continue": "continue;"}[type(s).__name__])); ok += 1
                elif isinstance(s, ast.While) and not s.orelse:
                    lines.append("%swhile %s {" % (pad, self.truthy(s.test, env))); ok += 1
                    l2, o2, h2 = self.block(s.body, dict(env), ind + 1, assigned_twice)
                    lines += l2 + ["%s}" % pad]; ok += o2; holes += h2
                elif isinstance(s, ast.For) and not s.orelse and isinstance(s.target, ast.Name):
                    ic, it = self.ex(s.iter, env)
                    r = self.rule("For", [it])
                    env2 = dict(env)
                    env2[s.target.id] = self.res_type(r, [it])
                    lines.append("%s%s {" % (pad, r["rust_template"].format(s.target.id, ic))); ok += 1
                    l2, o2, h2 = self.block(s.body, env2, ind + 1, assigned_twice)
                    lines += l2 + ["%s}" % pad]; ok += o2; holes += h2
                elif isinstance(s, ast.If):
                    cond = self.truthy(s.test, env)
                    lines.append("%sif %s {" % (pad, cond)); ok += 1
                    l2, o2, h2 = self.block(s.body, dict(env), ind + 1, assigned_twice)
                    lines += l2; ok += o2; holes += h2
                    orelse = s.orelse
                    while len(orelse) == 1 and isinstance(orelse[0], ast.If):
                        e = orelse[0]
                        try:
                            cond2 = self.truthy(e.test, env)
                        except Hole as h:
                            holes.append(("elif", h.why)); lines.append("%s} else {" % pad); lines.append("%s    todo!(\"HOLE elif: %s\");" % (pad, h.why.replace('"', "'"))); break
                        lines.append("%s} else if %s {" % (pad, cond2)); ok += 1
                        l2, o2, h2 = self.block(e.body, dict(env), ind + 1, assigned_twice)
                        lines += l2; ok += o2; holes += h2
                        orelse = e.orelse
                    else:
                        if orelse:
                            lines.append("%s} else {" % pad)
                            l2, o2, h2 = self.block(orelse, dict(env), ind + 1, assigned_twice)
                            lines += l2; ok += o2; holes += h2
                    lines.append("%s}" % pad)
                else:
                    raise Hole("statement " + type(s).__name__)
            except Hole as h:
                holes.append((ast.unparse(s).splitlines()[0], h.why))
                lines.append('%stodo!("HOLE: %s");' % (pad, h.why.replace('"', "'")))
        return lines, ok, holes

    def learn_own(self, tree):
        for n in tree.body:
            if isinstance(n, ast.FunctionDef) and n.returns is not None and all(a.annotation is not None for a in n.args.args):
                try:
                    self.own[n.name] = ([ann_type(a.annotation)[0] for a in n.args.args], ann_type(n.returns)[0])
                except Hole:
                    pass

    def function(self, fn, cls=None):
        env, params, pro = {}, [], []
        args = list(fn.args.args)
        if cls and args and args[0].arg == "self":
            env["self"] = "cls:" + cls
            params.append("&self")
            args = args[1:]
        for a in args:
            t, rt = ann_type(a.annotation)
            env[a.arg] = t
            if t == "str":
                params.append("%s: &str" % a.arg); pro.append("    let %s = %s.to_string();" % (a.arg, a.arg))
            elif base(t) == "list":
                params.append("%s: &[%s]" % (a.arg, rt[4:-1])); pro.append("    let %s = %s.to_vec();" % (a.arg, a.arg))
            else:
                params.append("%s: %s" % (a.arg, rt))
        _, rret = ann_type(fn.returns)
        cnt = {}
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        cnt[t.id] = cnt.get(t.id, 0) + 1
            if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                cnt[n.target.id] = cnt.get(n.target.id, 0) + 2
        twice = {k for k, v in cnt.items() if v > 1}
        lines, ok, holes = self.block(fn.body, env, 1, twice)
        head = "pub fn %s(%s) -> %s {" % (fn.name, ", ".join(params), rret)
        return "\n".join([head] + pro + lines + ["}"]), ok, holes

    def klass(self, cd):
        """struct from __init__ (self.f = <param>), then one impl with the methods. Returns (text, ok, holes, sigs, n_unconverted_stmts)."""
        init = next((n for n in cd.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None)
        if init is None:
            raise Hole("class without __init__")
        penv, prt, params, pro, fields, ok, holes = {}, {}, [], [], {}, 0, []
        for a in init.args.args[1:]:
            t, rt = ann_type(a.annotation)
            penv[a.arg], prt[a.arg] = t, rt
            if t == "str":
                params.append("%s: &str" % a.arg)
                pro.append("        let %s = %s.to_string();" % (a.arg, a.arg))
            else:
                params.append("%s: %s" % (a.arg, rt))
        rtypes, inits = {}, []
        for s in init.body:
            tg = s.targets[0] if isinstance(s, ast.Assign) and len(s.targets) == 1 else None
            if isinstance(tg, ast.Attribute) and isinstance(tg.value, ast.Name) and tg.value.id == "self":
                try:
                    c, t = self.ex(s.value, penv)
                    fields[tg.attr] = t
                    rtypes[tg.attr] = prt.get(getattr(s.value, "id", None)) or {"str": "String", "int": "i64", "bool": "bool"}.get(t) or "?"
                    inits.append("            %s: %s," % (tg.attr, c))
                    ok += 1
                except Hole as h:
                    holes.append((ast.unparse(s), h.why))
            elif isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
                continue
            else:
                holes.append((ast.unparse(s).splitlines()[0], "statement in __init__"))
        if holes:
            raise Hole("__init__ has holes: %s" % holes[0][1])
        self.fields[cd.name] = fields
        out = ["#[derive(Clone, Debug)]", "pub struct %s {" % cd.name] + ["    pub %s: %s," % (k, rtypes[k]) for k in fields] + ["}", "impl %s {" % cd.name]
        out.append("    pub fn new(%s) -> Self {" % ", ".join(params))
        out += pro + ["        %s {" % cd.name] + inits + ["        }", "    }"]
        mholes, sigs, unconv = [], {}, 0
        for m in cd.body:
            if isinstance(m, ast.FunctionDef) and m.name != "__init__":
                try:
                    text, o2, h2 = self.function(m, cd.name)
                    out += ["    " + l for l in text.splitlines()]
                    ok += o2
                    mholes += [(cd.name + "." + m.name,) + h for h in h2]
                    sigs[m.name] = [(x.arg, ann_type(x.annotation)[0]) for x in m.args.args[1:]]
                except Hole as h:
                    n_st = sum(1 for x in ast.walk(m) if isinstance(x, ast.stmt)) - 1
                    unconv += n_st
                    mholes.append((cd.name + "." + m.name, "(whole method: %d statements)" % n_st, h.why))
        out.append("}")
        return "\n".join(out), ok, mholes, sigs, unconv


def render_arg(v, t):
    if t == "str":
        return json.dumps(v)
    if t == "int":
        return str(v)
    if t == "bool":
        return "true" if v else "false"
    if t.startswith("list<str>"):
        return "&[%s]" % ", ".join("String::from(%s)" % json.dumps(x) for x in v)
    if t.startswith("iter<"):
        if not v:
            return "Vec::<String>::new()"
        return "vec![%s]" % ", ".join(json.dumps(x) if isinstance(x, str) else str(x) for x in v)
    raise Hole("cannot render " + t)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="portgauge sentence")
    ap.add_argument("module")
    ap.add_argument("--calls", help="json: {function: [[args...], ...]}")
    ap.add_argument("--work", default=None)
    a = ap.parse_args(argv)
    t0 = time.perf_counter()
    src = Path(a.module).read_text(encoding="utf-8")
    tree = ast.parse(src)
    cv = Conv()
    cv.learn_own(tree)
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")]
    work = Path(a.work or os.path.join(os.environ.get("TEMP", "."), "pg_sentence_" + Path(a.module).stem)).resolve()
    (work / "src").mkdir(parents=True, exist_ok=True)
    parts, tot_ok, all_holes, sigs, unconverted = [], 0, [], {}, []
    unconv_stmts = 0
    for cd in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
        try:
            text, ok, holes, _s, un = cv.klass(cd)
        except Hole as h:
            n_st = sum(1 for x in ast.walk(cd) if isinstance(x, ast.stmt)) - 1
            unconverted.append((cd.name, h.why, "%d statements" % n_st)); unconv_stmts += n_st
            continue
        parts.append(text); tot_ok += ok; all_holes += holes; unconv_stmts += un
    for fn in funcs:
        try:
            text, ok, holes = cv.function(fn)
        except Hole as h:
            n_st = sum(1 for x in ast.walk(fn) if isinstance(x, ast.stmt)) - 1
            unconverted.append((fn.name, h.why, "%d statements" % n_st)); unconv_stmts += n_st
            continue
        parts.append(text); tot_ok += ok; all_holes += [(fn.name,) + h for h in holes]
        sigs[fn.name] = [(x.arg, ann_type(x.annotation)[0]) for x in fn.args.args]
    calls = json.loads(Path(a.calls).read_text(encoding="utf-8")) if a.calls else {}
    mains = []
    exprs = calls.pop("exprs", []) if isinstance(calls, dict) else []
    mod = None
    if calls or exprs:   # the original is only imported when answers are to be compared
        spec = importlib.util.spec_from_file_location("orig_mod", a.module)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    expected = []
    for fname, cl in calls.items():
        if fname not in sigs:
            continue
        for args in cl:
            rs_args = ", ".join(render_arg(v, t) for v, (_, t) in zip(args, sigs[fname]))
            mains.append("    show(%s(%s));" % (fname, rs_args))
            expected.append(json.dumps(getattr(mod, fname)(*args)))
    for e in exprs:   # {"py": python expression, "rs": rust expression}; expected = the real Python original run on the py text
        mains.append("    show(%s);" % e["rs"])
        expected.append(json.dumps(eval(e["py"], dict(vars(mod)))))
    (work / "Cargo.toml").write_text('[package]\nname = "pg_sentence"\nversion = "0.0.0"\nedition = "2021"\n[workspace]\n', encoding="utf-8")
    prelude = "#![allow(unused_mut, unused_variables, unreachable_code, non_snake_case, clippy::all)]\n"
    helper = "pub trait Show { fn j(&self) -> String; }\nimpl Show for String { fn j(&self) -> String { format!(\"{:?}\", self) } }\nimpl Show for i64 { fn j(&self) -> String { self.to_string() } }\nimpl Show for bool { fn j(&self) -> String { self.to_string() } }\nfn show<T: Show>(v: T) { println!(\"{}\", v.j()); }\n"
    (work / "src" / "main.rs").write_text(prelude + helper + "\n\n".join(parts) + "\n\nfn main() {\n" + "\n".join(mains) + "\n}\n", encoding="utf-8")
    t1 = time.perf_counter()
    env = build_env(CARGO_TARGET_DIR=str(work / "target"))
    chk = subprocess.run(["cargo", "check", "--offline", "--quiet"], cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    holes_n = sum(1 for h in all_holes if not str(h[-2]).startswith("(whole method")) + unconv_stmts  # whole-method holes are counted once, in unconv_stmts
    result = {"module": a.module, "functions": len(funcs), "unconverted_functions": unconverted,
              "statements_by_table": tot_ok, "statements_by_hole": holes_n, "holes": all_holes, "rules_used": cv.used,
              "table_share_pct": round(100 * tot_ok / max(1, tot_ok + holes_n), 1),
              "tokens": 0, "cargo_check_ok": chk.returncode == 0, "answers_equal": None}
    if chk.returncode != 0:
        result["cargo_check_stderr"] = chk.stderr[-1500:]
    elif mains:
        # built with the names a compiler needs, run with less: the converted code does not see the user's folders
        made = subprocess.run(["cargo", "build", "--offline", "--quiet"], cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        exe = work / "target" / "debug" / ("pg_sentence" + (".exe" if os.name == "nt" else ""))
        if made.returncode != 0:
            result["cargo_build_stderr"] = made.stderr[-1500:]
        run = subprocess.run([str(exe)], cwd=work, env=sandbox_env(), capture_output=True, text=True, encoding="utf-8", errors="replace") if made.returncode == 0 else made
        got = run.stdout.splitlines()
        result["answers_equal"] = got == expected
        result["cases"] = len(expected)
        if got != expected:
            result["diff"] = [(g, e) for g, e in zip(got, expected) if g != e][:5]
    result["seconds_convert"] = round(t1 - t0, 3)
    result["seconds_total"] = round(time.perf_counter() - t0, 3)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if chk.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
