"""A message longer than the model can hold keeps its start and its end; the whole of it is saved for the agent to read."""
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import nalu_agent as agent


class LongTask(unittest.TestCase):
    def test_a_short_message_is_left_alone(self):
        self.assertEqual(agent._fit_task("fix the tests"), "fix the tests")

    def test_a_long_message_keeps_both_ends_and_is_saved_whole(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"NALU_HOME": home}):
            text = "Here is the log.\n" + "\n".join(f"line {i} of noise" for i in range(5000)) + "\nThe ask: change report.py so the average of nothing is 0.0."
            out = agent._fit_task(text)
            self.assertLess(len(out), agent.LONG_TASK + 600)
            self.assertTrue(out.startswith("Here is the log."))
            self.assertTrue(out.rstrip().endswith("the average of nothing is 0.0."))
            saved = Path(re.search(r"saved in (\S+\.txt)", out).group(1))
            self.assertEqual(saved.read_text(), text)
            self.assertIn("line 2500 of noise", saved.read_text())
            self.assertNotIn("line 2500 of noise", out)


class MendPython(unittest.TestCase):
    FILE = "def average(values):\n    return sum(values) / len(values)\n\n\ndef summary(rows):\n    return {name: average(scores) for name, scores in rows.items()}\n"

    def test_flat_new_lines_are_set_out_as_blocks(self):
        old = "    return sum(values) / len(values)\n"
        new = " if not values:\n return 0.0\n return sum(values) / len(values)\n"
        mended = agent.mend_python(self.FILE, old, new)
        self.assertEqual(mended, "    if not values:\n        return 0.0\n    return sum(values) / len(values)\n")
        compile(self.FILE.replace(old, mended), "x", "exec")

    def test_an_edit_that_compiles_is_left_alone(self):
        old = "    return sum(values) / len(values)\n"
        new = "    if not values:\n        return 0.0\n    return sum(values) / len(values)\n"
        self.assertEqual(agent.mend_python(self.FILE, old, new), new)

    def test_an_edit_that_cannot_be_mended_is_left_as_written(self):
        old = "    return sum(values) / len(values)\n"
        new = " return sum(values) / len(values\n"
        self.assertEqual(agent.mend_python(self.FILE, old, new), new)

    def test_else_and_nested_blocks(self):
        old = "    return sum(values) / len(values)\n"
        new = " if values:\n for v in values:\n pass\n return sum(values) / len(values)\n else:\n return 0.0\n"
        mended = agent.mend_python(self.FILE, old, new)
        compile(self.FILE.replace(old, mended), "x", "exec")


if __name__ == "__main__":
    unittest.main()
