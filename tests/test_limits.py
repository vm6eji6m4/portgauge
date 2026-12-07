"""Resource limits for foreign code: a run that sleeps, loops, eats memory or spawns children is stopped, the whole tree is gone
afterwards, and the result is "resource limit exceeded" (neither pass nor fail). Every control has a normal run beside it that must pass."""
import os
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from portgauge.limits import run_limited  # noqa: E402

PY = sys.executable


def alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout or b""
    return str(pid).encode() in out


class Limits(unittest.TestCase):
    def test_normal_run_is_ok(self):
        r = run_limited([PY, "-c", "print('hi')"], timeout_s=20, mem_mb=512)
        self.assertEqual((r.status, r.returncode, r.stdout.strip(), r.alive_after), ("ok", 0, "hi", 0))

    def test_a_failing_run_is_not_a_limit(self):
        r = run_limited([PY, "-c", "raise SystemExit(3)"], timeout_s=20, mem_mb=512)
        self.assertEqual((r.status, r.returncode), ("ok", 3))

    def test_long_sleep_is_stopped(self):
        t0 = time.time()
        r = run_limited([PY, "-c", "import time; time.sleep(600)"], timeout_s=2, mem_mb=512)
        self.assertEqual(r.status, "timeout")
        self.assertLess(time.time() - t0, 15)
        self.assertEqual(r.alive_after, 0)

    def test_infinite_loop_is_stopped(self):
        t0 = time.time()
        r = run_limited([PY, "-c", "while True: pass"], timeout_s=2, mem_mb=512)
        self.assertEqual(r.status, "timeout")
        self.assertLess(time.time() - t0, 15)
        self.assertEqual(r.alive_after, 0)

    def test_memory_blow_up_is_stopped_at_the_limit(self):
        t0 = time.time()
        r = run_limited([PY, "-c", "b=[]\nwhile True: b.append(bytearray(64<<20))"], timeout_s=60, mem_mb=512)
        self.assertEqual(r.status, "memory")
        self.assertLess(time.time() - t0, 30)
        self.assertLess(r.peak_mb, 700, "the limit held: the run never got near the machine's memory")
        self.assertEqual(r.alive_after, 0)

    def test_one_huge_allocation_is_stopped(self):
        r = run_limited([PY, "-c", "x = 'abcDef' * 2**31"], timeout_s=60, mem_mb=512)
        self.assertEqual(r.status, "memory", (r.returncode, r.stderr[-200:]))
        self.assertEqual(r.alive_after, 0)

    def test_self_spawned_child_dies_with_the_tree(self):
        code = ("import subprocess,sys,time\n"
                "c=subprocess.Popen([sys.executable,'-c','import time; time.sleep(600)'])\n"
                "print(c.pid, flush=True)\n"
                "time.sleep(600)\n")
        r = run_limited([PY, "-c", code], timeout_s=3, mem_mb=512)
        self.assertEqual(r.status, "timeout")
        self.assertEqual(r.alive_after, 0)
        pid = int(r.stdout.split()[0])
        time.sleep(0.5)
        self.assertFalse(alive(pid), "the grandchild outlived the run")

    def test_call_function_counts_the_input_that_hit_a_limit_and_keeps_the_rest(self):
        import tempfile
        from portgauge.adapters import python_src as S
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "m.py"), "w", encoding="utf-8") as f:
                f.write("def shout(s, n):\n    return s * n\n")
            res = S.call_function(d, "m.py", "shout", [["ab", 2], ["abcDef", 2 ** 31], ["x", 3]], python=PY, limit_s=20, limit_mb=512)
        self.assertEqual([r["ok"] for r in res], [True, False, True])
        self.assertEqual(res[0]["value"], "abab")
        self.assertEqual(res[1]["limit"], "memory")
        self.assertIn("resource limit exceeded", res[1]["error"])
        self.assertIn("not compared", res[1]["error"])
        self.assertNotIn("exc", res[1], "a limit is not an exception of the source: it must never become an 'error case'")


if __name__ == "__main__":
    unittest.main()
