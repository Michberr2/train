"""The list of jobs Nalu works through unattended: read, run in order, marked, and reported."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import nalu_night as night


class Night(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        self.patches = [mock.patch.object(night, "QUEUE", root / "queue.md"), mock.patch.object(night, "REPORTS", root / "night")]
        for p in self.patches:
            p.start()
        self.work = root / "work"
        self.work.mkdir()
        # A stand-in for Nalu: prints the result object the real one prints, and records how it was called.
        self.fake = root / "fake.py"
        self.fake.write_text("import json, sys\nopen(sys.argv[0] + '.calls', 'a').write(json.dumps(sys.argv[1:]) + '\\n')\ntask = sys.argv[2]\nprint(json.dumps({'ok': 'fail' not in task, 'state': 'done' if 'fail' not in task else 'error', 'reply': 'answer to ' + task, 'changed': ['a.py'] if '--yes' in sys.argv else []}))\n")
        self.cli = [sys.executable, str(self.fake)]

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def calls(self):
        import json
        return [json.loads(line) for line in Path(str(self.fake) + ".calls").read_text().splitlines()]

    def test_a_line_is_read_as_a_job(self):
        job = night.parse("- [ ] ! add tests for cart.py @ ~/shop")
        self.assertEqual((job["task"], job["folder"], job["may_change"], job["mark"]), ("add tests for cart.py", "~/shop", True, " "))
        self.assertIsNone(night.parse("# a heading"))
        self.assertFalse(night.parse("- [ ] what changed this week?")["may_change"])

    def test_jobs_run_in_order_and_are_marked_and_reported(self):
        night.add("first question", str(self.work))
        night.add("this will fail", str(self.work))
        night.add("change things", str(self.work), may_change=True)
        said = []
        night.night(self.cli, say=said.append)
        self.assertEqual([state for state, _ in night.show()], ["done", "not done", "done"])
        day = next(night.REPORTS.iterdir())
        self.assertEqual(len(list(day.glob("[0-9]*.md"))), 3)
        self.assertIn("2 of 3 done", (day / "summary.md").read_text())
        self.assertIn("answer to first question", (day / "01-first-question.md").read_text())

    def test_only_a_job_marked_by_the_owner_runs_without_asking(self):
        night.add("just look", str(self.work))
        night.add("change things", str(self.work), may_change=True)
        night.night(self.cli, say=lambda _line: None)
        first, second = self.calls()
        self.assertNotIn("--yes", first)
        self.assertIn("--yes", second)

    def test_a_missing_folder_is_reported_and_nothing_runs(self):
        night.add("look here", str(self.work / "nowhere"))
        night.night(self.cli, say=lambda _line: None)
        self.assertEqual(night.show()[0][0], "not done")
        self.assertFalse(Path(str(self.fake) + ".calls").exists())

    def test_a_job_added_during_the_night_is_kept_when_another_is_marked(self):
        night.add("first", str(self.work))
        index = night.jobs()[0][0]
        night.add("added later", str(self.work))
        night._mark(index, "x")
        self.assertEqual([state for state, _ in night.show()], ["done", "waiting"])

    def test_the_result_is_read_whether_on_one_line_or_many(self):
        self.assertTrue(night._result('{"ok": true, "reply": "x"}')["ok"])
        self.assertEqual(night._result('some words\n{\n  "ok": false,\n  "state": "refused",\n  "steps": [\n    "a {b}"\n  ]\n}\n')["state"], "refused")
        self.assertEqual(night._result("no object here"), {})

    def test_done_jobs_are_not_run_again(self):
        night.add("once", str(self.work))
        night.night(self.cli, say=lambda _line: None)
        night.night(self.cli, say=lambda _line: None)
        self.assertEqual(len(self.calls()), 1)


if __name__ == "__main__":
    unittest.main()
