# Adapters

PortGauge's core knows no language. A conversion is `source language -> target language`; either side is an adapter chosen in `portgauge.toml` (`source_lang`, `target_lang`). Any language can be a source or a target. Knowledge tables are shared per unordered pair (`py-rust` serves both directions; column `direction` says `both` or one way).

## Source adapter (front-end) — `portgauge.adapters.<name>`
- `enumerate_source(cfg) -> (rows_by_table, report)`: functions, config/environment reads, external-library calls.
- `call_function(source_root, file, qualname, inputs) -> [{ok, value|error}]`: run the function on positional-argument lists (used by `golden record`).
- `lib_defaults(package, function, file)`: library default-parameter capture.
Implemented: `python` (stdlib AST).

## Target adapter (back-end)
- `check(workspace, key, offline, target_dir)`: compile/type-check one row, keep only that row's diagnostics, return `{ok, diagnostics, fingerprint, seconds, other_file_errors, target_sha256}`; missing toolchain -> error exit 2, never green.
- `scan(scope, allow_path)`: text scan for unfinished/unsafe constructs; 0 files scanned -> exit 3.
- `run_pair(cfg, c, key, workspace, target_dir)`: run the golden cases against the converted function.
- `target_file(workspace, key)`, `file_sha(workspace, key)`.
Implemented: `rust` (cargo).

## Planned: Rust -> Python (not implemented)
Needs a Rust source front-end and a Python target back-end. Differences the Python back-end must handle:
- Python has no compiler, so "instant compile errors" become: type checking + lint + the golden comparison. `check` would run those and report the same JSON shape; the golden comparison stays the real gate.
- The speed gate points the other way: converting to Python is not expected to be faster, so the project setting is "must not be slower than X" or the gate is switched off.
- Which Python checkers to use is decided with the project owner when this is implemented; it is scheduled after the first measured Python -> Rust run.
