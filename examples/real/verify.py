"""Rebuild one converted function and compare it with the Python original on generated inputs, then time both.

  python verify.py compare|covered_seconds|in_regions

Needs maturin on PATH and a Rust toolchain. All inputs are made here from a fixed seed; none are anyone's data.
"""
import copy
import importlib.util
import random
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = 20000
CHARS = "甲乙丙丁戊己庚辛的了是在一不有我他這中大來上國個到說們為子和你地出道也時年abc1 ，。𠀋😀"
ODD = [None, True, 0, -1, 10 ** 20, 0.0, -0.0, 2.5, float("inf"), float("nan"), "", "3.5", "x", [], {}]


def text(r, n):
    return "".join(r.choice(CHARS) for _ in range(n))


def edited(r, s):
    for _ in range(r.randint(0, 8)):
        i = r.randint(0, len(s))
        s = r.choice([s[:i] + text(r, r.choice([1, 2, 5, 60])) + s[i:], s[:i] + s[i + r.choice([1, 3, 60]):], s[:i] + text(r, 1) + s[i + 1:], s + s[:i]])
    return s


def number(r):
    return r.choice(ODD) if r.random() < 0.03 else round(r.uniform(-5, 600), r.choice([0, 3]))


def make(name, r):
    if name == "compare":
        pre = text(r, r.choice([0, 1, 5, 30, 200, 800]))
        return (pre, edited(r, pre) if r.random() < 0.85 else text(r, r.randint(0, 60)))
    if name == "covered_seconds":
        segs = []
        for _ in range(r.randint(0, 40)):
            a = number(r)
            s = {"start": a, "end": a + round(r.uniform(-2, 30), 3) if isinstance(a, float) else number(r)}
            if r.random() < 0.05:
                del s[r.choice(["start", "end"])]
            segs.append(s)
        return (None if r.random() < 0.02 else segs,)
    regions = [(number(r), number(r)) for _ in range(r.randint(0, 20))]
    if regions and r.random() < 0.02:
        regions[0] = (1.0,)
    return (number(r), regions)


def outcome(f, args):
    args = copy.deepcopy(args)
    try:
        v = f(*args)
        return ("ok", type(v).__name__, repr(v)), repr(args)
    except Exception as e:  # noqa: BLE001
        return ("raise", type(e).__name__), repr(args)       # the type is compared, the wording of a wrong call is not
    except BaseException as e:  # noqa: BLE001  a native panic
        return ("panic", type(e).__name__), repr(args)


def load(path, modname):
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build(name, tmp):
    crate = tmp / "crate"
    (crate / "src").mkdir(parents=True)
    shutil.copy(HERE / name / "Cargo.toml", crate / "Cargo.toml")
    shutil.copy(HERE / name / "lib.rs", crate / "src" / "lib.rs")
    subprocess.run([shutil.which("maturin") or "maturin", "build", "--release", "-i", sys.executable, "-o", str(tmp / "wheel")], cwd=crate, check=True)
    zipfile.ZipFile(next((tmp / "wheel").glob("*.whl"))).extractall(tmp / "site")
    sys.path.insert(0, str(tmp / "site"))
    return getattr(__import__(f"{name}_rs"), name)


def main(name):
    original = getattr(load(HERE / name / "original.py", "original"), name)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        native = build(name, Path(tmp))
        r = random.Random(20261208)
        cases = [make(name, r) for _ in range(CASES)]
        different = sum(outcome(original, c) != outcome(native, c) for c in cases)
        # negative control: a wrong implementation must be reported, or the zero above means nothing
        caught = sum(outcome(original, c) != outcome(lambda *a: None, c) for c in cases[:200])
        fine = [c for c in cases if outcome(original, c)[0][0] == "ok"]
        times = []
        for f in (original, native):
            best = []
            for _ in range(5):
                batch = copy.deepcopy(fine)
                t = time.perf_counter()
                for c in batch:
                    f(*c)
                best.append(time.perf_counter() - t)
            times.append(min(best))
    print(f"{name}: {len(cases)} cases, {different} different, wrong-answer control caught {caught}/200, "
          f"time on {len(fine)} normal cases: Python {times[0]:.4f} s, Rust {times[1]:.4f} s (ratio {times[1] / times[0]:.2f})")
    return 0 if different == 0 and caught else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
