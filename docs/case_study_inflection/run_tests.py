"""usage: python run_tests.py <label>  -- runs every test of test_inflection.py (cwd) with the stub pytest; prints per-case failures."""
import sys, importlib, traceback
sys.path.insert(0, "stub")
t = importlib.import_module("test_inflection")
ok = bad = 0
fails = []
for name in sorted(dir(t)):
    fn = getattr(t, name)
    if not name.startswith("test_") or not callable(fn): continue
    import itertools
    plist = getattr(fn, "_plist", [])
    combos = [{}]
    for ns, vals in plist:
        new = []
        for c in combos:
            for v in vals:
                if len(ns) == 1 and not isinstance(v, (tuple, list)): v = (v,)
                new.append({**c, **dict(zip(ns, v))})
        combos = new
    for kw in combos:
        try: fn(**kw); ok += 1
        except BaseException as e:
            bad += 1; fails.append((name, repr(kw)[:90], type(e).__name__ + ": " + (str(e).splitlines()[0][:100] if str(e) else "")))
print(sys.argv[1], "passed", ok, "failed", bad)
for f in fails: print(" FAIL", *f)
