# Changelog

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
