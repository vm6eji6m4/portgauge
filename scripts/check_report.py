"""check_report.py report.jsonl [--max-lines 40] [--max-bytes 2048]: the run report must be short, valid, and say the truth up front.
Exit 0 = ok, 1 = a rule failed (printed), 3 = file missing or empty (an empty report is not a pass)."""
import argparse
import json
import os
import sys

END = {"COMPLETE", "PARTIAL", "BLOCKED", "BUDGET", "INTERRUPTED"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("report")
    ap.add_argument("--max-lines", type=int, default=40)
    ap.add_argument("--max-bytes", type=int, default=2048)
    a = ap.parse_args()
    if not os.path.isfile(a.report) or os.path.getsize(a.report) == 0:
        print("report missing or empty")
        return 3
    raw = open(a.report, "rb").read()
    lines = raw.decode("utf-8").splitlines()
    bad = []
    if len(lines) > a.max_lines:
        bad.append(f"{len(lines)} lines > {a.max_lines}")
    if len(raw) > a.max_bytes:
        bad.append(f"{len(raw)} bytes > {a.max_bytes}")
    try:
        recs = [json.loads(x) for x in lines]
    except ValueError as e:
        print("not JSON lines: " + str(e))
        return 1
    first = recs[0]
    if first.get("kind") != "summary" or first.get("end") not in END:
        bad.append("first line is not a summary with a valid `end`")
    for k in ("refused_ratio", "versions", "model_calls"):
        if k not in first:
            bad.append("summary lacks " + k)
    for r in recs[1:]:
        if r.get("kind") == "stuck" and "tried" not in r:
            bad.append("a stuck item lacks `tried`")
        if r.get("kind") == "stuck" and "first_divergence" not in r:
            bad.append("a stuck item lacks the reserved `first_divergence` field")
        fd = r.get("first_divergence")
        if fd is not None and set(fd) != {"function", "call_order", "input", "expected", "actual"}:
            bad.append("first_divergence must be null or {function, call_order, input, expected, actual}")
    print(f"{len(lines)} lines, {len(raw)} bytes, end={first.get('end')}, refused_ratio={first.get('refused_ratio')}")
    for b in bad:
        print("FAIL: " + b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
