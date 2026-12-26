# Gotchas
- Model-proposed inputs can hold lone surrogates: write results as ASCII JSON, not UTF-8 text with ensure_ascii=False.
- A "difference found" test needs a baseline: first run the same inputs on the unmodified build, count only new differences.
- Time only the converted calls, on an idle machine, and measure the original against itself first (should be about 1.00).
- Speed on test-suite inputs (small) does not predict speed on large inputs; report which workload was measured.
- `argparse.REMAINDER` swallows options written after a sub-command.
- Each parallel build needs its own CARGO_TARGET_DIR.
## How to run an attack-input experiment
Freeze criteria and commit; run the real builds; run seeded versions that the existing questions can see; subtract the unmodified build's differences.

## What a model does when the differences will not go away
- It writes the unit back in the source language inside the native file, or builds methods by hand so they cannot be counted. Every comparison then
  passes. `whole.not_native` rejects both; keep its negative control test.
- A draft that stays far from clean after four rounds (a small string reader class). What was left, by kind: constructor error wording names __new__
  instead of __init__; a native instance has no __dict__, so attributes set on it (shadowing a method) are lost; __class__ assignment, pickling and
  __doc__ behave differently. These come from the object model, not from the logic: more rounds did not converge.
- Calls with badly formed arguments raise TypeError on both sides with different wording: listed on its own ("error wording differs"), not a difference.
- Model-proposed keyword names that are not text crash a comparison that sorts them: reject such inputs.

## A correct conversion that is slower: checks repeated on every internal call
A converted parser class was 1.5x slower in the first measurement (3.6x when re-timed). The draft asked on every internal call "is this exactly the
original class, with nothing patched?" by walking the instance dictionary and the class dictionary. Removing only that walk (diagnosis build, never
delivered) took the ratio from 3.6 to 1.40, so it is the largest cost. The remaining 1.40 is not explained (unconfirmed): state still lives in Python
attributes and every access crosses the boundary. Reason to give when advising against converting: small methods that call each other many times on a
Python object whose users may patch it.
- Every subprocess the tools start with `text=True` must also say `encoding="utf-8", errors="replace"`: on a Chinese Windows the default is cp950 and the child output (or a path with non-ASCII text) is decoded wrongly. A missing `rustc` on PATH looks like a test failure, not like a missing tool.
