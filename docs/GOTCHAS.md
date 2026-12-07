# Gotchas
- Model-proposed inputs can hold lone surrogates: write results as ASCII JSON, not UTF-8 text with ensure_ascii=False.
- A "difference found" test needs a baseline: first run the same inputs on the unmodified build, count only new differences.
- Time only the converted calls, on an idle machine, and measure the original against itself first (should be about 1.00).
- Speed on test-suite inputs (small) does not predict speed on large inputs; report which workload was measured.
- `argparse.REMAINDER` swallows options written after a sub-command.
- Each parallel build needs its own CARGO_TARGET_DIR.
## How to run an attack-input experiment
Freeze criteria and commit; run the real builds; run seeded versions that the existing questions can see; subtract the unmodified build's differences.
