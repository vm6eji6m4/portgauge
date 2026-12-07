# Case study: converting `inflection` (Python) to Rust with PortGauge

Project: `inflection` 0.6.1 (public, MIT; 440 lines of source, 498 lines of tests). Pure Python, string inflection (camelize, pluralize, titleize, ...).
Goal: convert the 12 public functions from scratch, then run the **original, unmodified test file** against the Rust result.

## What was run
- Converter model: `gemini-4-neon-high` through a third-party agent CLI (`agy`) (`cmd:neon`). No Claude model was involved in the conversion loop. Max 3 rounds per function.
- PortGauge scanned the source, recorded golden outputs by running the Python on 12 input lists I wrote (from docstring examples and general word lists; the test file was not read for this), then ran `convert --batch`.
- Result of the loop: **12 of 12 functions passed their golden comparison in round 1.** About 2,100 lines of Rust were generated. Wall time per function 17 s to 493 s (mean about 240 s).

## Independent check: the original tests
The golden inputs are mine, so they prove little. The original tests are a separate set of inputs and expectations.
- Bridge (my code, listed in this folder): `bridge.rs` is a small Rust CLI over the 12 functions; `shim_inflection_init.py` is a Python package named `inflection` that forwards every call to it; `pytest_stub.py` replaces pytest (not installed here; installing needs approval) and supports only `mark.parametrize`; `run_tests.py` runs every test function with every parameter combination.
- Baseline, original Python: **517 of 517** cases pass under this runner.
- Rust port through the bridge: **516 of 517** pass.
- Negative control: a copy of the shim whose `pluralize` returns its input fails **89** cases, so the runner does detect wrong behaviour.

## The one failure, honestly
`test_uncountable_word_is_not_greedy` adds a word to the module-level set `inflection.UNCOUNTABLES` at run time and expects `pluralize` to honour it. The Rust port has the list baked in and no mutable module state, so the test cannot pass. PortGauge's cards do not model module-level mutable state; this is a real limit of the conversion, not a bridge artefact. The shim only reads `UNCOUNTABLES` from the original module so the parametrised tests can iterate it.

## Interventions
The maintainer steps below were done by an AI assistant session (Claude Sonnet 5.5) acting for the project owner, not by a person typing; the converter model was Gemini 4 Neon (High), so no Claude model wrote any of the Rust. Counted in `INTERVENTIONS.md` (here, 6 items). Inside the convert loop: **0** (no hints, no manual edits of generated Rust, no extra rounds). Outside it:
1. Choosing and cloning the project.
2. Writing 12 graph signature files and 12 golden input lists (`setup_case.py`).
3. Writing `Cargo.toml` by hand (the skeleton does not create it). I first listed `fancy-regex` and `unicode-normalization`, but offline cargo cannot fetch them, so they were removed; the model had to use `regex` and hand-written code instead.
4. Choosing the model adapter.
5. Relaunching the job after a launcher quoting problem.
6. Writing the test bridge after the run.

## Limits of this evidence
- One project, one run, one converter model. Not a benchmark.
- The bridge turns test arguments into Rust types (`int(number)` for the ordinal tests; strings pass as is). Tests that exercise the Python type system (not the case here beyond that) would not be covered.
- Only 12 public functions were converted; the module-level tables and the mutable-state API were not.
- Generated Rust was not code-reviewed by a human for style or performance; it was only checked by behaviour (golden plus original tests).
