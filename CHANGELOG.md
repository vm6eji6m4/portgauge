# Changelog

## 2026-12-29

- Changed: `portgauge run` says "correct" only when three things hold: the frozen questions are complete and unchanged, the converted code
  did the work itself, and inputs aimed at a difference were tried. With `--no-attack` a build that answers everything alike is now reported
  as a first match only; it is never recommended for use, also not with `--force`. Results saved by earlier versions do not count as correct.
- Changed: no question at all never passes. The right answers are taken off the disk while converted code runs.
- New: a build that calls the original function, a copy of it, or another program is not counted as correct. Python built-ins it still
  calls are listed. Not seen: Python code on threads started from Rust or with `_thread`.
- New: questions are also made without a model: edge values, small changes to recorded inputs, keywords and defaults, rare characters. In an exam
  with 5 planted mistakes the first version caught 2; the improved one caught 5 of 5 new ones and did not reject the right build (5 is a small
  number). Gaps found in the review were fixed after the exam; the exam was not repeated.
- New: inputs of a type the function was not made for are reported on their own and do not count for or against the build.
- New: every scoring also changes each right answer and checks that the comparison notices. If one goes unnoticed, nothing passes.
- New: a pass lists what was not tested; a difference comes with the smallest input found that still shows it.
- New: `portgauge app` compares two whole programs (arguments, input, files, exit code). It adds broken files and mistyped command lines by
  itself, and lists runs that say "ok" without having done what was asked.
- New: `scripts/selftest_judge.py`, 24 right, wrong and cheating builds that the judge has to tell apart.
- If an earlier version called your conversion correct, run it again.

## 2026-12-28

- Security: keys and tokens in your environment no longer reach code PortGauge did not write. Before, the project's own tests (in `run`),
  the converted functions (in `pair`), and the build of the converted code could read every environment variable. Now they get the system
  variables they need, by name (`portgauge/limits.py`: `sandbox_env`, `build_env`). Your own command in `record`/`shadow` and the model
  program you choose still get your whole environment. If a build needs a proxy, set it in cargo's own config file.

## 2026-12-25

- New, experimental: `python -m portgauge.adapters.python_src.sentence <module.py>` rewrites a module statement by statement from a rule table
  (`knowledge/py-rust/sentence_rules.tsv`, 86 rules) without calling a model, runs one `cargo check`, and can compare answers with the
  original. Statements without a rule stay `todo!()` and are listed. On three unseen public modules it covered 0%, 2% and 12%.
- New: `scripts/verify_sentence_rules.py` checks the rules on 45 examples to convert and 45 to refuse.
- Fixed: the version probes of `scripts/verify_semantics_probes.py` read their output as UTF-8 on a non-English Windows.
- README: what we learned from testing with real files.

## 2026-12-08

- New: `portgauge run` converts a module, a class or a function as a whole (record from the project's tests, convert, compare, search for
  differing inputs, repair, time, recommend). The function-by-function flow that `run` did before is now `run --per-function`.
- New: `record`, `shadow` and `speed --real` compare and time on the calls of your own command. Recorded calls stay on your machine, are
  ignored by git and are never sent to a model.
- New: speed is reported per function, with which ones are worth switching on.
- Fixed: the first run on a machine without cached Rust packages; `clean` with newer cargo; tests on Linux.
- New: `examples/real/` - three converted functions that are in use, each with a command to re-check it.
- A failed model call (quota, crash) stops with an error instead of counting as no answer.

## 0.0.1

First public version.
