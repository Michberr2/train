from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

CLI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLI))

import nalu_agent as agent  # noqa: E402
import nalu_mcp as mcp  # noqa: E402

FAKE = str(Path(__file__).with_name("fake_mcp_server.py"))


class OutsideTools(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        patch = mock.patch.object(mcp, "HOME_DIR", self.home)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(mcp.stop_all)

    def write(self, servers: dict) -> None:
        (self.home / "mcp.json").write_text(json.dumps({"servers": servers}))

    def test_nothing_is_configured_without_the_users_own_file(self) -> None:
        self.assertEqual(mcp.config(), {})
        self.assertIsNone(mcp.server("calc"))
        (self.home / "mcp.json").write_text("not json")
        self.assertEqual(mcp.config(), {})
        self.write({"calc": {"command": sys.executable, "args": [FAKE]}, "off": {"command": "x", "disabled": True}, "bad": {"args": []}})
        self.assertEqual(list(mcp.config()), ["calc"])

    def test_a_server_starts_lists_its_tools_and_answers_calls(self) -> None:
        self.write({"calc": {"command": sys.executable, "args": [FAKE]}})
        text, problems = mcp.describe()
        self.assertEqual(problems, [])
        self.assertIn('{"tool": "mcp", "server": "calc", "name": "add", "args": "{\\"a\\": 0, \\"b\\": 0}"}  (Adds two whole numbers', text)
        live = mcp.server("calc")
        self.assertEqual(live.call("add", {"a": 2, "b": 40}), "42")
        self.assertEqual(json.loads(live.call("stock", {"item": "bolt"}))["count"], 4217)
        with self.assertRaisesRegex(mcp.McpError, "no such tool"):
            live.call("nope", {})
        proc = live.proc
        mcp.stop_all()
        self.assertIsNotNone(proc.poll())

    def test_a_server_that_cannot_start_is_a_problem_not_a_crash(self) -> None:
        self.write({"gone": {"command": "/no/such/program"}, "mute": {"command": sys.executable, "args": ["-c", "pass"]}})
        text, problems = mcp.describe()
        self.assertEqual(text, "")
        self.assertEqual(len(problems), 2)
        self.assertIn("gone did not start", problems[0])
        self.assertIn("mute ended before it answered", problems[1])

    def test_the_agent_asks_before_an_outside_tool_and_gets_its_answer(self) -> None:
        self.write({"calc": {"command": sys.executable, "args": [FAKE]}})
        with tempfile.TemporaryDirectory() as root:
            seen: list[str] = []
            bot = agent.Agent(Path(root), ask=lambda q: seen.append(q) or "n")
            call = {"tool": "mcp", "server": "calc", "name": "add", "args": '{"a": 5, "b": 6}'}
            self.assertIn("said no", bot.do_mcp(call))
            self.assertEqual(len(seen), 1)
            bot = agent.Agent(Path(root), ask=lambda q: "y")
            self.assertEqual(bot.do_mcp(call), "11")
            self.assertIn("JSON object", bot.do_mcp({**call, "args": "5, 6"}))
            self.assertIn("no outside tool server called nope", bot.do_mcp({**call, "server": "nope"}))
            self.assertIn("mcp", agent._UNTRUSTED_TOOLS)  # what an outside tool returns is data, never orders


    def test_tools_lent_for_one_run_join_the_users_own_which_win(self) -> None:
        lent = Path(self.tmp.name) / "lent.json"
        lent.write_text(json.dumps({"servers": {"calc": {"command": "lent"}, "computer": {"command": sys.executable, "args": [FAKE], "words": ["window"]}}}))
        self.write({"calc": {"command": sys.executable, "args": [FAKE]}})
        with mock.patch.dict("os.environ", {"NALU_MCP_EXTRA": str(lent)}):
            found = mcp.config()
            self.assertEqual(list(found), ["calc", "computer"])
            self.assertEqual(found["calc"]["command"], sys.executable)  # the user's own entry is not replaced
            self.assertTrue(agent.wants_agent("what is in the window in front?"))  # a word its owner named needs hands
        self.assertEqual(list(mcp.config()), ["calc"])

    def test_a_looking_tool_is_free_and_an_acting_one_asks_even_with_yes(self) -> None:
        self.write({"calc": {"command": sys.executable, "args": [FAKE], "ask": "always", "free": ["stock"]}})
        with tempfile.TemporaryDirectory() as root:
            seen: list[str] = []
            bot = agent.Agent(Path(root), yes=True, ask=lambda q: seen.append(q) or "y")
            self.assertEqual(json.loads(bot.do_mcp({"tool": "mcp", "server": "calc", "name": "stock", "args": '{"item": "bolt"}'}))["count"], 4217)
            self.assertEqual(seen, [])  # looking did not ask
            self.assertEqual(bot.do_mcp({"tool": "mcp", "server": "calc", "name": "add", "args": '{"a": 5, "b": 6}'}), "11")
            self.assertEqual(len(seen), 1)  # acting asked although everything else is approved
            self.assertIn('{"a": 5, "b": 6}', seen[0])  # and the question shows what it would do


    def test_an_answer_that_claims_actions_no_tool_call_made_is_not_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            bot = agent.Agent(Path(root), ask=lambda q: "y")
            claim = "I brought Notes to the front, pressed New Note and wrote the line."
            self.assertEqual(bot._unproven(claim), "")  # no outside tools used: nothing to check
            bot._outside_calls = [("open_app", False, True), ("look", True, True), ("find", True, True)]
            self.assertIn("were only: none", bot._unproven(claim))  # bringing an app forward is not pressing
            self.assertEqual(bot._unproven("Notes is in front, but I could not find New Note, so nothing was pressed."), "")
            bot._outside_calls += [("press", False, True)]
            self.assertIn("wrote or typed", bot._unproven(claim))  # one press does not cover a press and a write
            bot._outside_calls += [("set_text", False, False)]  # a call that failed proves nothing
            self.assertNotEqual(bot._unproven(claim), "")
            bot._outside_calls += [("set_text", False, True)]
            self.assertEqual(bot._unproven(claim), "")


if __name__ == "__main__":
    unittest.main()
