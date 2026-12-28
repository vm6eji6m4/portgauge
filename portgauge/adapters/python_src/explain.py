"""What stands beside a verdict: whether the comparison itself works (canary), what was not tested, and the smallest input for a difference."""
import json
from pathlib import Path

SHRINK_AT_MOST, SHRINK_ROUNDS, SHRINK_TIMEOUT_S = 3, 45, 60
LINES_AT_MOST = 12
ALWAYS = ("several threads at once", "other machines and other Python versions", "memory use", "inputs of a kind the tests never use")


def differing(expected, got, ids):
    return [k for k in ids if got is None or got.get(k) != expected[k]]


def canary(expected, got, compare, wrong):
    """Every right answer that came out equal is replaced by a wrong one and the comparison is made again; then a few one at a time.
    -> {"changed", "not_noticed"}: a comparison that does not notice says nothing, whatever it said before."""
    base = set(compare(expected, got))
    equal = [k for k in expected if k not in base]
    missed = len(set(equal) - set(compare({k: wrong(v) for k, v in expected.items()}, got)))
    singles = equal[:: max(len(equal) // 8, 1)][:8]
    for k in singles:
        if set(compare({**expected, k: wrong(expected[k])}, got)) != base | {k}:
            missed += 1
    return {"changed": len(equal) + len(singles), "not_noticed": missed}


def wrong_answer(v):
    return ["a changed answer", *v[1:]]


def reached(python, workdir, unit, questions):
    """reach.asked on the original for these question files; {"failed": why} when it could not be measured."""
    from . import autoprep as A
    out = Path(workdir) / "reached.json"
    out.exists() and out.unlink()
    r = A._run(python, [str(A._spec(workdir, "reach", unit)), "reach", "asked", str(out), *map(str, questions)], unit["root"], 600)
    if not out.exists():
        return {"failed": f"{r.status}: {r.stderr[-300:]}"}
    return {"functions": json.loads(out.read_text(encoding="utf-8"))}


def not_tested(frozen, reach, attacked, wording=0):
    """What a pass says nothing about, as sentences."""
    out = [] if attacked else ["no inputs were chosen to tell the two apart"]
    if "failed" in reach:
        out.append(f"which lines the questions reach could not be measured ({reach['failed']})")
    for name, f in reach.get("functions", {}).items():
        if not f["calls"]:
            out.append(f"{name}: never called by any question")
            continue
        lines = f["lines_not_run"]
        out += [f"{name}: line {n} never runs: {text}" for n, text in lines[:LINES_AT_MOST]]
        if len(lines) > LINES_AT_MOST:
            out.append(f"{name}: {len(lines) - LINES_AT_MOST} more lines that never run")
        out += [f"{name}: {p} is only ever {k[0]}" for p, k in f["kinds"].items() if len(k) == 1]
        out += [f"{name}: {p} is never given" for p in f["never_given"]]
        if not f["raised"]:
            out.append(f"{name}: no question makes it raise an error")
    e = frozen.get("edge_questions", {})
    if e.get("dropped_on_original"):
        out.append(f"{e['dropped_on_original']} inputs on which the original does not finish, runs out of memory or ends the process")
    if e.get("not_tried"):
        out.append(f"{e['not_tried']} edge inputs that the time limit did not allow")
    out += [f"{name}: no edge question could be made from its arguments" for name in e.get("none_for", [])]
    n = sum(frozen.get("not_comparable", {}).values())
    if n:
        out.append(f"{n} recorded calls that cannot be compared (the original does not repeat its answer, or the arguments cannot be kept)")
    if frozen.get("flaky_tests"):
        out.append(f"{len(frozen['flaky_tests'])} tests that do not give the same result twice on the original")
    if wording:
        out.append(f"{wording} badly formed calls where only the wording of the TypeError differs")
    return out + list(ALWAYS)


def shrink(python, workdir, unit, native, qfile, ids, tag="shrink"):
    """For up to SHRINK_AT_MOST of the questions `ids`: the simplest input found on which the two still differ -> [{"question", "input", "expected", "got"}].
    One of each function first. The original answers every candidate twice, so an input it does not repeat is never kept."""
    from . import autoprep as A
    data = json.loads(Path(qfile).read_text(encoding="utf-8"))
    where = {f"{ep['id']}#{i}": (ep, i) for ep in data["episodes"] + data["variants"] for i in range(len(ep["ops"]))}
    ids = [k for k in ids if k in where]
    first, later, seen = [], [], set()
    for k in ids:
        ep, i = where[k]
        n = ep["ops"][i]["n"]
        (later if n in seen else first).append(k)
        seen.add(n)
    chosen = (first + later)[:SHRINK_AT_MOST]
    if not chosen:
        return []
    now = [{"id": f"given/{q}", "variant": True, "ops": where[k][0]["ops"][: where[k][1] + 1]} for q, k in enumerate(chosen)]
    d = Path(workdir) / tag
    d.mkdir(exist_ok=True)
    fin, fout, fq = d / "in.json", d / "out.json", d / "questions.json"
    o_spec, n_spec = A._spec(d, "o", unit), A._spec(d, "n", unit, native, plain=True)

    def answers(eps):
        fq.write_text(json.dumps({"episodes": [], "variants": eps}), encoding="utf-8")
        o1, o2, n = (A.replay_outcomes(python, unit, s, d, t, fq, timeout=SHRINK_TIMEOUT_S)[0] for s, t in ((o_spec, "1"), (o_spec, "2"), (n_spec, "n")))
        if o1 is None or o2 is None:
            return None
        return {k.rsplit("#", 1)[0]: (v, (n or {}).get(k)) for k, v in o1.items() if o2.get(k) == v and not v[0].startswith("skipped") and (n or {}).get(k) != v}
    seen_now = answers(now) or {}
    out = [{"question": k, "input": None, "expected": None, "got": None, "steps": 0} for k in chosen]
    for q, e in enumerate(now):
        if e["id"] in seen_now:
            out[q]["expected"], out[q]["got"] = seen_now[e["id"]]
    open_ = {q for q in range(len(now)) if now[q]["id"] in seen_now}      # a difference that does not come back on its own is given as it is
    for _ in range(SHRINK_ROUNDS):
        fin.write_text(json.dumps(now), encoding="utf-8")
        fout.exists() and fout.unlink()
        A._run(python, [str(o_spec), "reach", "smaller", str(fin), str(fout)], unit["root"], SHRINK_TIMEOUT_S)
        if not fout.exists():
            break
        step = json.loads(fout.read_text(encoding="utf-8"))
        for q, text in enumerate(step["given"]):
            out[q]["input"] = text
        tries = [x for x in step["smaller"] if x[0] in open_]
        differ = answers([e for _, e, _ in tries]) if tries else None
        if not differ:
            break
        moved = set()
        for q, e, text in tries:
            # a smaller input has to stay the same kind of question: one the original answers must not become one it refuses
            if q not in moved and e["id"] in differ and differ[e["id"]][0][0].startswith("raises") == out[q]["expected"][0].startswith("raises"):
                moved.add(q)
                now[q] = dict(e, id=f"given/{q}")
                out[q].update(input=text, steps=out[q]["steps"] + 1)
                out[q]["expected"], out[q]["got"] = differ[e["id"]]
        open_ = moved
        if not open_:
            break
    return out
