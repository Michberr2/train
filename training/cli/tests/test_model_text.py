"""What the model is given keeps its line breaks and indentation. The terminal cleaner removes them, and a file or a test
failure handed over as one long line cannot be read: the model loses the indentation and writes code back flat."""
from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nalu_agent as a  # noqa: E402

CODE = "def f(x):\n    if x:\n\treturn 1\n    return 2\n"


class ModelText(unittest.TestCase):
    def test_clean_keeps_lines_and_tabs_and_removes_what_is_unsafe(self):
        self.assertEqual(a.clean("a\n    b\n\tc"), "a\n    b\n\tc")
        self.assertEqual(a.clean("one\r\ntwo\rthree"), "one\ntwo\nthree")
        self.assertEqual(a.clean("red \x1b[31mtext\x1b[0m \x07bell \u202eflip \x1b]0;title\x07end"), "red text bell flip end")

    def test_clip_keeps_the_lines_of_what_it_shortens(self):
        self.assertEqual(a._clip("line1\n    line2\n\tline3"), "line1\n    line2\n\tline3")
        long = "\n".join(f"row {n}" for n in range(2000))
        cut = a._clip(long, 600)
        self.assertIn("\nrow 1\n", cut)
        self.assertIn("characters left out", cut)
        self.assertTrue(cut.endswith("row 1999"))

    def agent(self):
        d = Path(tempfile.mkdtemp())
        (d / "x.py").write_text(CODE, encoding="utf-8")
        return a.Agent(d, yes=True, ask=lambda q: "y", think=lambda *k, **kw: {"reply": ""}, connect=lambda: {"url": "", "role": "micro"}, backup_dir=d / "bk")

    def test_a_file_is_read_to_the_model_line_by_line_with_its_indentation(self):
        with contextlib.redirect_stdout(io.StringIO()):
            out = self.agent().do_read({"path": "x.py", "from": 1})
        lines = out.split("\n")
        self.assertGreaterEqual(len(lines), 5, out)
        self.assertTrue(lines[0].endswith("def f(x):"), lines[0])
        self.assertTrue(lines[1].endswith("    if x:"), lines[1])
        self.assertTrue(lines[2].endswith("\treturn 1"), lines[2])
        self.assertIn("4 lines in all", lines[-1])

    def test_a_command_s_output_reaches_the_model_with_its_lines(self):
        with contextlib.redirect_stdout(io.StringIO()):
            out = self.agent().do_run({"command": "printf 'first\\n    second\\nthird\\n'"})
        self.assertIn("first\n    second\nthird", out)


class NameDefinedElsewhere(unittest.TestCase):
    def test_the_file_that_defines_a_missing_name_is_named(self):
        import tempfile
        from pathlib import Path as P
        with tempfile.TemporaryDirectory() as d:
            (P(d) / "textstats.py").write_text("def word_count(text):\n    return 0\n")
            one = a.Agent.__new__(a.Agent)
            one.root = P(d)
            said = one._name_defined_elsewhere("NameError: name 'word_count' is not defined")
            self.assertIn("from textstats import word_count", said)
            self.assertEqual(one._name_defined_elsewhere("NameError: name 'nowhere' is not defined"), "")
            self.assertEqual(one._name_defined_elsewhere("AssertionError: 2 != 1"), "")


class Offers(unittest.TestCase):
    def test_an_offered_look_is_caught_and_an_offered_change_is_not(self):
        self.assertTrue(a._OFFER_RE.search("To see the exact files changed in each commit, I can run git show --name-only for any of them."))
        self.assertTrue(a._OFFER_RE.search("Would you like me to check the other files?"))
        self.assertFalse(a._OFFER_RE.search("I can delete the old file if you want."))
        self.assertFalse(a._OFFER_RE.search("The function returns 3."))


class Counted(unittest.TestCase):
    def test_a_python_file_comes_with_its_exact_counts(self):
        import tempfile
        from pathlib import Path as P
        with tempfile.TemporaryDirectory() as d:
            f = P(d) / "test_x.py"
            f.write_text("import unittest\nclass A(unittest.TestCase):\n    def test_one(self): pass\n    def test_two(self): pass\n    def helper(self): pass\n")
            one = a.Agent.__new__(a.Agent)
            said = one._counted(f)
            self.assertIn("3 functions", said)
            self.assertIn("2 are tests", said)
            self.assertIn("1 class: A", said)
            (P(d) / "notes.txt").write_text("x")
            self.assertEqual(one._counted(P(d) / "notes.txt"), "")


if __name__ == "__main__":
    unittest.main()
