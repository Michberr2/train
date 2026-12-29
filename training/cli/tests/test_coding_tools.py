"""The coding tools on this computer: found once, remembered, and named to the agent only when a task is about them."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import nalu_tools as tools


class ToolsMemory(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.file = Path(self.dir.name) / "tools.json"
        self.patch = mock.patch.object(tools, "FILE", self.file)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def remember(self, found, age=0.0):
        self.file.write_text(json.dumps({"at": time.time() - age, "tools": found}))

    def test_a_task_about_github_is_told_it_is_ready_from_memory(self):
        self.remember([{"name": "GitHub", "bin": "gh", "version": "2.0", "signed_in": True, "as": "someone"}])
        with mock.patch.object(tools, "look", side_effect=AssertionError("looked again")):
            note = tools.note_for("open a pull request on GitHub")
        self.assertIn("GitHub is ready (signed in as someone)", note)
        self.assertIn("gh pr create", note)

    def test_a_task_about_nothing_of_the_kind_gets_no_note(self):
        self.remember([{"name": "GitHub", "bin": "gh", "version": "2.0", "signed_in": True, "as": "someone"}])
        self.assertEqual(tools.note_for("fix the failing tests in cart.py"), "")

    def test_a_tool_that_is_not_signed_in_names_its_own_sign_in(self):
        self.remember([{"name": "GitHub", "bin": "gh", "version": "2.0", "signed_in": False}])
        self.assertIn("gh auth login", tools.note_for("list my github issues"))

    def test_a_missing_tool_is_said_to_be_missing(self):
        self.remember([])
        self.assertIn("not installed", tools.note_for("build the docker image"))

    def test_old_memory_is_looked_up_again(self):
        self.remember([], age=tools.FRESH_SECONDS + 10)
        with mock.patch.object(tools, "look", return_value={"at": time.time(), "tools": []}) as looked:
            tools.known()
        looked.assert_called_once()

    def test_what_is_saved_holds_no_secret(self):
        with mock.patch.object(tools.shutil, "which", side_effect=lambda b: "/x/gh" if b == "gh" else None), \
             mock.patch.object(tools, "_say", side_effect=lambda cmd, seconds=6.0: (0, "gh version 2.83.0") if "--version" in cmd else (0, "github.com\n  ✓ Logged in to github.com account someone (keyring)\n  - Active account: true\n  - Token: gho_************\n")):
            state = tools.look()
        saved = self.file.read_text()
        self.assertNotIn("gho_", saved)
        self.assertEqual(state["tools"][0]["as"], "someone")

    def test_sign_in_commands(self):
        self.assertTrue(tools.login_command("github").startswith("gh auth login --web"))
        self.assertEqual(tools.login_command("gh"), tools.login_command("GitHub"))
        self.assertEqual(tools.login_command("nothing"), "")


if __name__ == "__main__":
    unittest.main()
