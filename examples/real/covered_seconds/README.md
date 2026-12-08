# covered_seconds

Length of time covered by a list of segments, counting overlaps once.

`original.py` is the Python function, `lib.rs` + `Cargo.toml` the Rust version. Check it yourself (needs Rust and maturin):

    python ../verify.py covered_seconds

## Result (2026-12-08, Windows x64, Python 3.11)

- 20,000 generated inputs: 0 different (return type and value, exception type, changes to the arguments). A deliberately wrong implementation was caught.
- Time on the generated inputs: Python 0.080 s, Rust 0.028 s. These calls are tiny, so the saving in a real program is too small to notice.

For calls that are themselves wrong (bad argument names or counts) only the exception type is compared, not its wording.
