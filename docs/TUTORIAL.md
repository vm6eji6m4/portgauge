# Tutorial: port three small functions

About ten minutes. You need Python 3.11+, a Rust toolchain (`cargo`, `rustc`) and PortGauge installed (`python -m pip install -e .` from the
repository root). No AI model is needed for the first two functions; that is the point of the ladder: a conversion only goes to a model
when the knowledge tables cannot solve it.

The example lives in [`examples/mini`](../examples/mini): three functions in `src/stats.py`, a golden-input file per function
(`inputs/`), the typed signature of each target function (`graph/`), and a Rust crate (`rust/`) for the converted code.

```python
def clamp(x, lo, hi):      return max(lo, min(x, hi))
def floor_div(a, b):       return a // b
def hypot(a, b):           return math.sqrt(a * a + b * b)
```

Work on a copy so the example stays clean:

```
cp -r examples/mini /tmp/mini && cd /tmp/mini        # any directory will do
```

## 1. Enumerate what exists

```
portgauge inventory build
portgauge inventory todo functions
```

`portgauge.toml` is already in the example (`scan_dirs = ["src"]`); in your own project run `portgauge init` and edit it. The build reads
every function, environment/config read and external-library call with the Python AST and stores them in `portgauge.db`.
Rebuilding later keeps everything you entered by hand.

## 2. Decide what is to be converted

```
portgauge inventory set functions 1 target_replace=yes
portgauge inventory set functions 2 target_replace=yes
portgauge inventory set functions 3 target_replace=yes
```

The number is the row id printed by `inventory todo`.

## 3. Record what the Python function really does (golden cases)

```
portgauge golden record --key "src/stats.py::clamp"     --inputs inputs/clamp.json
portgauge golden record --key "src/stats.py::floor_div" --inputs inputs/floor_div.json
portgauge golden record --key "src/stats.py::hypot"     --inputs inputs/hypot.json
```

Each inputs file is a list of argument lists. PortGauge calls the **Python** function on them and stores the outputs. These are the
expected values; nobody types them. Put the awkward inputs in (negative numbers, a zero divisor, `lo > hi`): the check is only as strong
as the cases.

## 4. Write the skeleton

```
portgauge skeleton
cargo fetch --manifest-path rust/Cargo.toml          # first time only: downloads serde_json
```

This writes one signature-only Rust file per row from `graph/*.json` (types are never guessed; you wrote them) and adds the modules to
`rust/src/lib.rs`. An existing body is never overwritten. From here on every build runs offline, so code written by a model cannot pull in
packages.

## 5. Convert

```
portgauge convert --batch --adapter claude          # dry run: shows which rows have a free candidate
portgauge convert --batch --adapter claude --yes
```

For `clamp` and `floor_div` the ladder finds a candidate in the template table (steps 3-5), compiles it, runs the golden cases against it and
marks the row passed. **No model is called.** `status` shows how each row was solved:

```
portgauge status
# ladder (latest per row): std-one-to-one 1, library-mapping 1, cheap-model 1; stuck/blocked 0; ... solved without a model 0.667
```

`hypot` calls `math.sqrt`, which the table does not cover as a whole function body, so this one goes to the model named by `--adapter`
(`claude`, `agy`, or `cmd:<name>` for your own command): PortGauge builds a conversion card from the function, the golden cases and the
relevant knowledge rows, asks the model, and feeds compile errors and golden differences back for up to three rounds.

## 6. Check the result yourself

```
portgauge pair --key "src/stats.py::clamp"
# ok 6/6 cases
```

The generated code is in `rust/src/`. A row only becomes `row-passed` when the compile check and the golden comparison are green on the
current source and target file (`portgauge row-pass`). If you change the Python function later, `portgauge stale` lists the checks that no
longer apply.

## What the example teaches

The sixth `clamp` case is `[5, 10, 0]` (`lo > hi`). Rust's own `i64::clamp` panics there while the Python body returns `lo`. An early
version of the `clamp` template used `clamp` and was caught by exactly this kind of case, so the template now uses `min` then `max`.
A free candidate is still only a candidate: the golden comparison decides.

## Where next

* `portgauge kb semantics "integer division"` and `portgauge kb equiv numpy` look things up in the knowledge tables.
* `portgauge scan` flags unfinished or unsafe constructs in generated code.
* [`ADAPTER.md`](../ADAPTER.md) describes how another language pair plugs in.
