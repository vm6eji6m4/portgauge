"""No key or token of the person who runs portgauge reaches code portgauge did not write: the project's own program and tests, the converted
functions, and the build of the converted functions (Rust source can read the environment while it compiles: `option_env!`).
A made-up token is put into this process's environment; every test fails when the foreign code can see it.
Needs cargo (a missing cargo FAILS here, never skips); the test that runs a real pytest needs PG_TEST_PYTEST_PY."""
import ast
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_autoprep import PY, project  # noqa: E402
from test_pair import ADD, MOD, Base  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from portgauge.adapters.python_src import autoprep as A  # noqa: E402

NAME, VALUE = "PG_MADE_UP_TOKEN", "made-up-value"
SIG = "pub fn add(a: i64, b: i64) -> i64 { "


class WithToken(unittest.TestCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {NAME: VALUE})
        p.start()
        self.addCleanup(p.stop)


class ProjectCode(WithToken):
    def test_the_project_runner_passes_no_token(self):
        with tempfile.TemporaryDirectory() as d:
            show = Path(d) / "show.py"
            show.write_text("import os, json\nprint(json.dumps(dict(os.environ)))\n", encoding="utf-8")
            with mock.patch.object(A, "LAUNCH", show):
                r = A._run(sys.executable, [], d, 60)
        self.assertEqual((r.status, r.returncode), ("ok", 0), r.stderr)
        seen = json.loads(r.stdout)
        self.assertFalse(NAME in seen, "the token was passed on")             # never assertNotIn: its message prints the whole environment
        self.assertEqual(seen.get("PYTHONDONTWRITEBYTECODE"), "1")
        self.assertTrue("PATH" in {k.upper() for k in seen})                  # control: this is the real environment of the child

    @unittest.skipUnless(PY, "set PG_TEST_PYTEST_PY (an interpreter with pytest)")
    def test_the_projects_own_tests_cannot_read_a_token(self):
        body = f"import os\n\n\ndef test_look():\n    assert os.environ.get({NAME!r}) is None\n\n\ndef test_control():\n    assert os.environ.get('PATH')\n"
        with tempfile.TemporaryDirectory() as d:
            root = project(Path(d) / "p", body)
            unit = {"root": str(root), "paths": ["src"], "points": [], "name": "scale", "tests_args": ["tests"]}
            out, r = A.tests_outcomes(PY, unit, A._spec(d, "s", unit), d, "t")
        self.assertEqual({k.split("::")[1]: v[0] for k, v in out.items()}, {"test_look": "passed", "test_control": "passed"}, r.stdout[-600:])


class ConvertedCode(WithToken, Base):
    def ready(self, body):
        """-> cases that agree with the original, of 10 (a body that does not build has no such number and fails the test)"""
        self.graph(ADD, "add", [("a", "i64"), ("b", "i64")], "i64")
        self.rust(ADD, body)
        self.assertEqual(self.golden(ADD, self.NEG)[0], 0)
        rc, out, err = self.pair(ADD)
        self.assertTrue(out.startswith("{"), err[-600:])
        j = json.loads(out)
        self.assertEqual(j["cases_total"], 10)
        return j["cases_passed"]

    def test_the_converted_function_cannot_read_a_token_when_it_runs(self):
        self.assertEqual(self.ready(SIG + f'if std::env::var("{NAME}").is_ok() {{ return -1; }} a + b }}\n'), 10)

    def test_nor_while_it_is_built(self):
        self.assertEqual(self.ready(SIG + f'if option_env!("{NAME}").is_some() {{ return -1; }} a + b }}\n'), 10)

    def test_control_a_wrong_answer_is_still_seen(self):
        self.assertEqual(self.ready(SIG + "let _ = b; a }\n"), 0)

    def test_cargo_check_passes_no_token(self):
        self.rust(ADD, SIG + f'a + b }}\nconst _: () = assert!(option_env!("{NAME}").is_none());\n')
        from portgauge.adapters import rust_dst as R
        from test_rust import cargo_env
        with mock.patch.dict(os.environ, {"PATH": cargo_env()["PATH"]}):
            res = R.check(self.rs, ADD)
        self.assertTrue(res["ok"], res)


# Whole-environment copies that stay, each with its reason. Anything else has to go through limits.sandbox_env / limits.build_env.
FULL_ENV_OK = {
    ("portgauge/adapters/python_src/live.py", "run"): "the user's own program, started by the user's own command: it needs its own settings",
    ("portgauge/adapters/python_src/whole.py", "ask"): "the model program: it needs its own login",
}
# Programs started without `env=` (they inherit everything): none of them runs project code or generated code.
INHERIT_OK = {
    ("portgauge/adapters/rust_dst/__init__.py", 'cargo clean / "--version" of the tools'),
    ("portgauge/adapters/rust_dst/prepare_rs.py", "cargo fetch: downloads, builds nothing"),
    ("portgauge/models/__init__.py", "the model program: it needs its own login"),
}


def starts(tree):
    """-> [(function name, line, what)] for whole copies of os.environ and for programs started without env="""
    out = []

    def walk(node, fn):
        for c in ast.iter_child_nodes(node):
            name = c.name if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            if isinstance(c, ast.Call):
                f = ast.unparse(c.func)
                if (f == "dict" and c.args and ast.unparse(c.args[0]) == "os.environ") or f in ("os.environ.copy", "copy.copy", "copy.deepcopy") and "environ" in ast.unparse(c):
                    out.append((name, c.lineno, "copy"))
                if any(k.arg == "env" and ast.unparse(k.value) == "os.environ" for k in c.keywords):
                    out.append((name, c.lineno, "copy"))
                if f in ("subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_call", "subprocess.check_output") or f.endswith("run_limited"):
                    if not any(k.arg == "env" for k in c.keywords):
                        out.append((name, c.lineno, "inherit"))
            if isinstance(c, ast.Dict) and any(k is None and ast.unparse(v) == "os.environ" for k, v in zip(c.keys, c.values)):
                out.append((name, c.lineno, "copy"))          # {**os.environ, ...}
            walk(c, name)
    walk(tree, "")
    return out


class BuildNames(unittest.TestCase):
    PASS = ("TMPDIR", "RUSTC", "RUSTC_WRAPPER", "RUSTDOCFLAGS", "CARGO_ENCODED_RUSTFLAGS", "LIBRARY_PATH", "CPATH", "LIBCLANG_PATH",
            "VSCMD_ARG_TGT_ARCH", "VISUALSTUDIOVERSION", "WINDOWSLIBPATH", "WINDOWSSDKBINPATH", "SSL_CERT_FILE", "CARGO_HTTP_CAINFO",
            "CARGO_HTTP_CHECK_REVOKE")
    STOP = ("CARGO_REGISTRY_TOKEN", "CARGO_REGISTRIES_X_TOKEN", "HTTPS_PROXY", "CARGO_HTTP_PROXY", "MY_API_KEY")

    def test_toolchain_names_pass_and_secrets_do_not(self):
        from unittest import mock
        from portgauge import limits as L
        with mock.patch.dict(os.environ, {k: "v" for k in self.PASS + self.STOP}):
            env = L.build_env()
        self.assertEqual([k for k in self.PASS if k not in env], [])
        self.assertEqual([k for k in self.STOP if k in env], [])

    def test_control_the_search_finds_the_other_spellings(self):
        t = ast.parse("def f():\n    e = {**os.environ, 'A': '1'}\n    subprocess.run(['x'], env=os.environ)\n")
        self.assertEqual(starts(t), [("f", 2, "copy"), ("f", 3, "copy")])


class EveryPlace(unittest.TestCase):
    def test_no_other_place_hands_the_whole_environment_on(self):
        files, bad, used = 0, [], set()
        for p in sorted((ROOT / "portgauge").rglob("*.py")):
            files += 1
            rel = p.relative_to(ROOT).as_posix()
            for fn, line, what in starts(ast.parse(p.read_text(encoding="utf-8"))):
                if what == "copy" and (rel, fn) in FULL_ENV_OK:
                    used.add((rel, fn))
                elif what == "inherit" and (rel in {f for f, _ in INHERIT_OK} or rel == "portgauge/limits.py"):
                    used.add(rel)      # limits.py: run_limited itself and its command line for the user's own use
                else:
                    bad.append(f"{rel}:{line} {what} in {fn}")
        self.assertGreater(files, 20)
        self.assertEqual(bad, [])
        self.assertEqual(used, set(FULL_ENV_OK) | {f for f, _ in INHERIT_OK} | {"portgauge/limits.py"}, "a line of the lists above no longer applies")

    def test_control_the_search_finds_both_kinds(self):
        t = ast.parse("def f():\n    e = dict(os.environ, A='1')\n    subprocess.run(['x'])\n    subprocess.run(['x'], env=e)\n    os.environ.copy()\n")
        self.assertEqual(starts(t), [("f", 2, "copy"), ("f", 3, "inherit"), ("f", 5, "copy")])


if __name__ == "__main__":
    unittest.main()
