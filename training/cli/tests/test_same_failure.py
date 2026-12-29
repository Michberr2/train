"""A command that fails exactly as before gets words that turn the model away from one more small change."""
import unittest

import nalu_agent


class SameFailure(unittest.TestCase):
    def setUp(self):
        self.agent = nalu_agent.Agent.__new__(nalu_agent.Agent)

    def test_the_first_failure_and_a_different_one_say_nothing(self):
        self.assertEqual(self.agent._same_failure("python3 t.py", False, "Error: a"), "")
        self.assertEqual(self.agent._same_failure("python3 t.py", False, "Error: b"), "")

    def test_the_same_failure_again_is_named_with_its_last_line(self):
        self.agent._same_failure("python3 t.py", False, "x\nError: File 'buy' not found.\n")
        said = self.agent._same_failure("python3 t.py", False, "x\nError: File 'buy' not found.\n")
        self.assertIn("exactly the failure from the last time", said)
        self.assertIn("Error: File 'buy' not found.", said)
        self.assertNotIn("several times", said)
        self.assertIn("several times", self.agent._same_failure("python3 t.py", False, "x\nError: File 'buy' not found.\n"))

    def test_a_pass_clears_it_and_other_commands_are_apart(self):
        self.agent._same_failure("a", False, "E")
        self.assertEqual(self.agent._same_failure("b", False, "E"), "")
        self.agent._same_failure("a", True, "ok")
        self.assertEqual(self.agent._same_failure("a", False, "E"), "")


if __name__ == "__main__":
    unittest.main()
