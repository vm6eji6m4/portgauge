"""Target side of the hybrid build: a thin PyO3 binding crate over the converted pure-Rust crate, built with maturin into a directory
(no virtual environment is touched; the wheel is unpacked next to the Python shell).

The pure crate stays the product of the conversion; this layer only moves values across: Python int/float/bool/str/list -> Rust
i64/f64/bool/String/Vec and back. Overflow checks are on in the release profile so a wrapped integer can never pass as an answer.
"""
import os
import re
import subprocess
import zipfile

from ...core.db import PortGaugeError
from ...limits import build_env
from . import find_cargo

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
NATIVE_MODULE = "pg_native"
PYO3 = "0.23"


def package_name(workspace):
    t = open(os.path.join(workspace, "Cargo.toml"), encoding="utf-8").read()
    m = re.search(r'^\s*name\s*=\s*"([^"]+)"', t, re.M)
    if not m:
        raise PortGaugeError(f"{workspace}/Cargo.toml has no package name", 1)
    return m.group(1).replace("-", "_")


def write_binding(workspace, items, outdir):
    """items: [{slug, target_fn, params:[{name,type}], returns}]. Writes <outdir>/Cargo.toml, pyproject.toml, src/lib.rs. Returns the crate dir."""
    pkg = package_name(workspace)
    src = os.path.join(outdir, "src")
    os.makedirs(src, exist_ok=True)
    rel = os.path.relpath(os.path.abspath(workspace), os.path.abspath(outdir)).replace("\\", "/")
    dep_name = re.search(r'^\s*name\s*=\s*"([^"]+)"', open(os.path.join(workspace, "Cargo.toml"), encoding="utf-8").read(), re.M).group(1)
    toml = (f'[package]\nname = "{NATIVE_MODULE}"\nversion = "0.1.0"\nedition = "2021"\n\n'
            f'[lib]\nname = "{NATIVE_MODULE}"\ncrate-type = ["cdylib"]\n\n'
            f'[dependencies]\npyo3 = {{ version = "{PYO3}", features = ["extension-module"] }}\n'
            f'{dep_name} = {{ path = "{rel}" }}\n\n'
            f'[profile.release]\noverflow-checks = true\n')
    pyproject = (f'[build-system]\nrequires = ["maturin>=1.5,<2"]\nbuild-backend = "maturin"\n\n'
                 f'[project]\nname = "{NATIVE_MODULE}"\nversion = "0.1.0"\n\n[tool.maturin]\nmodule-name = "{NATIVE_MODULE}"\n')
    lines = ["use pyo3::prelude::*;", ""]
    regs = []
    for it in items:
        for p in it["params"]:
            if not IDENT.match(p["name"]):
                raise PortGaugeError(f"{it['slug']}: parameter name {p['name']!r} is not an identifier", 1)
        ps = ", ".join(f"{p['name']}: {p['type']}" for p in it["params"])
        call = ", ".join(p["name"] for p in it["params"])
        lines += ["#[pyfunction]", f'#[pyo3(name = "{it["slug"]}")]',
                  f"fn w_{it['slug']}({ps}) -> {it['returns']} {{", f"    {pkg}::{it['slug']}::{it['target_fn']}({call})", "}", ""]
        regs.append(f"    m.add_function(wrap_pyfunction!(w_{it['slug']}, m)?)?;")
    lines += [f"#[pymodule]", f"fn {NATIVE_MODULE}(m: &Bound<'_, PyModule>) -> PyResult<()> {{"] + regs + ["    Ok(())", "}", ""]
    for name, text in (("Cargo.toml", toml), ("pyproject.toml", pyproject), (os.path.join("src", "lib.rs"), "\n".join(lines))):
        with open(os.path.join(outdir, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    return outdir


def build(outdir, pkgdir, maturin, python):
    """maturin build --release -i <python>; unpack the wheel into pkgdir. Returns the wheel path. Network is needed only to fetch pyo3 once."""
    cargo = find_cargo()
    env = build_env()
    env["PATH"] = os.path.dirname(cargo) + os.pathsep + env.get("PATH", "")
    wheels = os.path.join(outdir, "wheels")
    p = subprocess.run([maturin, "build", "--release", "-i", python, "--out", wheels], cwd=outdir, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=1800)
    if p.returncode != 0:
        raise PortGaugeError("maturin build failed:\n" + "\n".join((p.stderr or p.stdout).strip().splitlines()[-25:]), 1)
    ws = sorted(f for f in os.listdir(wheels) if f.endswith(".whl"))
    if not ws:
        raise PortGaugeError("maturin reported success but produced no wheel", 1)
    wheel = os.path.join(wheels, ws[-1])
    os.makedirs(pkgdir, exist_ok=True)
    with zipfile.ZipFile(wheel) as z:
        z.extractall(pkgdir)
    return wheel
