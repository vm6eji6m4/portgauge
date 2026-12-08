# in_regions

Is a point inside any of the half-open regions? One line of Python.

`original.py` is the Python function, `lib.rs` + `Cargo.toml` the Rust version. Check it yourself (needs Rust and maturin):

    python ../verify.py in_regions

## Result (2026-12-08, Windows x64, Python 3.11)

- 20,000 generated inputs: 0 different (return type and value, exception type, changes to the arguments). A deliberately wrong implementation was caught.
- Time on the generated inputs: Python 0.0103 s, Rust 0.0040 s. In the real program this made no noticeable difference: there is almost nothing to speed up.

For calls that are themselves wrong (bad argument names or counts) only the exception type is compared, not its wording.
