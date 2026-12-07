"""Running somebody else's code: no network, no spawning, no inherited secrets, packages import by dotted name.
Negative control first: with the block switched off the same function really reaches a local server, so a 'blocked' result is not an artefact."""
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from portgauge.adapters import python_src as S  # noqa: E402

MOD = '''import os
import socket


def reach(port: int) -> bool:
    socket.create_connection(("127.0.0.1", port), timeout=3).close()
    return True


def lookup() -> str:
    return socket.gethostbyname("localhost")


def spawn() -> str:
    return os.popen("echo hi").read()


def secret() -> str:
    return os.environ.get("PG_TEST_SECRET", "none")


def echo(s: str) -> str:
    return s


def rude() -> int:
    import sys
    sys.__stdout__.buffer.write(bytes([255, 254]) + b" not text")
    sys.__stdout__.buffer.flush()
    return 1
'''


class Server:
    def __init__(self):
        self.s = socket.socket()
        self.s.bind(("127.0.0.1", 0))
        self.s.listen(5)
        self.s.settimeout(0.3)
        self.port = self.s.getsockname()[1]
        self.accepted = 0
        self.stop = False
        self.t = threading.Thread(target=self.loop, daemon=True)
        self.t.start()

    def loop(self):
        while not self.stop:
            try:
                c, _ = self.s.accept()
                self.accepted += 1
                c.close()
            except OSError:
                pass

    def close(self):
        self.stop = True
        self.t.join()
        self.s.close()


class Sandbox(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="pgsb_")
        os.makedirs(os.path.join(cls.d, "pkg", "sub"))
        for rel, text in (("m.py", MOD), ("pkg/__init__.py", ""), ("pkg/sub/__init__.py", ""),
                          ("pkg/base.py", "VALUE = 41\n"), ("pkg/sub/rel.py", "from ..base import VALUE\n\n\ndef bump(n: int) -> int:\n    return n + VALUE\n")):
            with open(os.path.join(cls.d, rel.replace("/", os.sep)), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def test_control_the_server_is_reachable_when_the_block_is_off(self):
        srv = Server()
        try:
            os.environ["PG_ALLOW_NET"] = "1"
            res = S.call_function(self.d, "m.py", "reach", [[srv.port]])
            self.assertTrue(res[0]["ok"], res)
            self.assertGreaterEqual(srv.accepted, 1, "negative control: without the block the connection really arrives")
        finally:
            os.environ.pop("PG_ALLOW_NET", None)
            srv.close()

    def test_network_is_blocked(self):
        srv = Server()
        try:
            res = S.call_function(self.d, "m.py", "reach", [[srv.port]])
            self.assertFalse(res[0]["ok"])
            self.assertIn("blocked by portgauge", res[0]["error"])
            self.assertEqual(srv.accepted, 0, "nothing reached the server")
        finally:
            srv.close()
        res = S.call_function(self.d, "m.py", "lookup", [[]])
        self.assertFalse(res[0]["ok"])
        self.assertIn("blocked by portgauge", res[0]["error"])

    def test_spawning_is_blocked(self):
        res = S.call_function(self.d, "m.py", "spawn", [[]])
        self.assertFalse(res[0]["ok"])
        self.assertIn("blocked by portgauge", res[0]["error"])

    def test_environment_is_cleared(self):
        os.environ["PG_TEST_SECRET"] = "hunter2"
        try:
            res = S.call_function(self.d, "m.py", "secret", [[]])
        finally:
            os.environ.pop("PG_TEST_SECRET", None)
        self.assertEqual(res[0]["value"], "none")

    def test_non_ascii_text_survives_a_legacy_console_code_page(self):
        text = "uber " + chr(0x65e5) + chr(0x672c) + chr(0x8a9e) + " " + chr(0x1f600)
        res = S.call_function(self.d, "m.py", "echo", [[text]])
        self.assertEqual(res[0]["value"], text)

    def test_unreadable_output_is_an_error_not_a_crash(self):
        from portgauge.core.db import PortGaugeError
        with self.assertRaises(PortGaugeError):
            S.call_function(self.d, "m.py", "rude", [[]])

    def test_package_modules_import_by_dotted_name(self):
        res = S.call_function(self.d, "pkg/sub/rel.py", "bump", [[1], [2]])
        self.assertEqual([r["value"] for r in res], [42, 43], res)


if __name__ == "__main__":
    unittest.main()
