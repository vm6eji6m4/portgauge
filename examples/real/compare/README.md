# compare

Aligns a text before and after correction and lists the changed spans (a `difflib.SequenceMatcher` loop).

`original.py` is the Python function, `lib.rs` + `Cargo.toml` the Rust version. Check it yourself (needs Rust and maturin):

    python ../verify.py compare

## Result (2026-12-08, Windows x64, Python 3.11)

- 20,000 generated inputs: 0 different (return type and value, exception type, changes to the arguments). A deliberately wrong implementation was caught.
- Time on the generated inputs: Python 12.12 s, Rust 0.34 s. One 13,000-character pair: 3.2 s to 0.046 s.
- The two thresholds are constants inside the Rust; changing them means rebuilding.

For calls that are themselves wrong (bad argument names or counts) only the exception type is compared, not its wording.
