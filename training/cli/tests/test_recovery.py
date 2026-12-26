"""What the CLI does when things break: a server that dies, freezes or cuts a reply off, and checks that still fail."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import nalu_agent  # noqa: E402
import nalu_fast_backend as b  # noqa: E402

ASK = [{"role": "user", "content": "hi"}]


def server(parts, done=True):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            for p in parts:
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": p}}]}).encode() + b"\n\n")
            if done:
                self.wfile.write(b"data: [DONE]\n\n")

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_port}"


class TestRecovery(unittest.TestCase):
    def ask(self, url, second=None):
        port, got = int(url.rsplit(":", 1)[1]), []
        with mock.patch.object(b, "DEFAULT_WARM_PORT", port), mock.patch.object(b, "ensure_warm_cpu_server", return_value={"url": second or url}) as again, mock.patch.object(b, "_managed_device", return_value="gpu"):
            try:
                return b.stream_chat_completion(url, ASK, on_chunk=got.append), got, again
            except RuntimeError as exc:
                return exc, got, again

    def test_a_dead_server_is_started_again_and_asked_again(self):
        gone, dead = server([])
        gone.shutdown(), gone.server_close()
        _, up = server(["Hel", "lo"])
        res, got, again = self.ask(dead, up)
        self.assertEqual((res["reply"], "".join(got)), ("Hello", "Hello"))
        self.assertTrue(again.call_args.kwargs["fresh"])

    def test_dead_twice_is_said_plainly(self):
        gone, dead = server([])
        gone.shutdown(), gone.server_close()
        res, got, again = self.ask(dead)
        self.assertIn("did not answer", str(res))
        self.assertEqual((again.call_count, got), (1, []))

    def test_a_reply_that_breaks_off_is_kept_and_marked(self):
        _, url = server(["Half an ans"], done=False)
        res, got, again = self.ask(url)
        self.assertTrue(res["cut"] and res["reply"].startswith("Half an ans") and "stopped here" in "".join(got))
        again.assert_not_called()

    def test_another_command_does_not_hide_a_failing_test(self):
        steps = [{"tool": "run", "command": "python3 test_x.py"}, {"tool": "run", "command": "python3 -c 'print(1)'"}, {"tool": "answer", "text": "All good"}, {"tool": "answer", "text": "It fails"}]
        heard = []

        def think(_url, msgs, **_kw):
            heard.append(msgs[-1]["content"])
            return {"reply": json.dumps(steps[len(heard) - 1])}

        with tempfile.TemporaryDirectory() as d, mock.patch("sys.stdout"):
            (Path(d) / "test_x.py").write_text("raise SystemExit(1)\n")
            res = nalu_agent.Agent(Path(d), yes=True, think=think, connect=lambda: {"url": "http://127.0.0.1:9", "role": "x"}).run("look at it")
        self.assertEqual(res["state"], "broken")
        self.assertIn("Not finished", heard[3])


class TestStart(unittest.TestCase):
    def test_a_broken_edit_starts_the_last_working_copy(self):
        ok = "import sys\nprint('usage: fine')\n"
        with tempfile.TemporaryDirectory() as d:
            cli = Path(d).resolve() / "training" / "cli"
            cli.mkdir(parents=True)
            shutil.copy(Path(b.__file__).with_name("nalu_start.py"), cli)
            (cli / "nalu_cli.py").write_text(ok)
            (cli / "nalu-obl").write_text(ok)
            go = lambda: subprocess.run([sys.executable, "-B", str(cli / "nalu_start.py"), "nalu-obl"], capture_output=True, text=True, timeout=60)  # noqa: E731
            self.assertEqual(go().stderr, "")
            (cli / "nalu-obl").write_text("with x:\nprint(1)\n")
            hurt = go()
            self.assertIn("usage: fine", hurt.stdout)
            self.assertIn("last working copy", hurt.stderr)
            (cli / "nalu-obl").write_text(ok + "# mended\n")
            self.assertEqual(go().stderr, "")


if __name__ == "__main__":
    unittest.main()
