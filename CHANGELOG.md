# Changelog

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
