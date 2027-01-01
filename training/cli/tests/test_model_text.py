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

    def test_find_starts_with_its_exact_count(self):
        from pathlib import Path as P
        with tempfile.TemporaryDirectory() as d:
            root = P(d).resolve()
            for n in range(3):
                (root / f"part{n}.test.mjs").write_text("x\n")
            bot = a.Agent(root, yes=True, ask=lambda q: "y")
            with contextlib.redirect_stdout(io.StringIO()):
                out = bot.do_find({"tool": "find", "name": "*.test.*", "path": "."})
                self.assertTrue(out.startswith("(counted exactly: 3 files fit)"), out)
                (root / "deep" / "tests").mkdir(parents=True)
                (root / "deep" / "tests" / "more.test.mjs").write_text("x\n")
                self.assertTrue(bot.do_find({"tool": "find", "name": "*.test.*", "path": "."}).startswith("(counted exactly: 4 files fit: 1 in deep/tests/, 3 at the top)"))
                (root / "only.cfg").write_text("x\n")
                self.assertTrue(bot.do_find({"tool": "find", "name": "only.cfg", "path": "."}).startswith("(counted exactly: 1 file fits)"))
                for n in range(60):
                    (root / f"many{n}.log").write_text("x\n")
                many = bot.do_find({"tool": "find", "name": "*.log", "path": "."})
            self.assertTrue(many.startswith("(more than 50 files fit"), many[:80])
            self.assertEqual(sum(1 for ln in many.splitlines() if ".log" in ln), 50)

    def test_what_is_sent_always_fits_a_small_model(self):
        one = a.Agent.__new__(a.Agent)
        msgs = [{"role": "system", "content": "s" * 2000}, {"role": "user", "content": "the request"}]
        for n in range(3):
            msgs += [{"role": "assistant", "content": '{"tool": "read", "path": "f.py", "from": 1}'}, {"role": "user", "content": "Result:\n" + f"line {n}\n" * 900}]
        room = 2796  # tokens left on a 4,096-token model
        one._fit(msgs, room)
        self.assertLessEqual(sum(len(m["content"]) for m in msgs), room * 3)
        self.assertTrue(msgs[-1]["content"].startswith("Result:\nline 2\n"))  # the start of the newest result is kept
        self.assertIn("cut to save room", msgs[-1]["content"])
        self.assertEqual(msgs[1]["content"], "the request")

    def test_reading_a_folder_gives_what_it_holds(self):
        from pathlib import Path as P
        with tempfile.TemporaryDirectory() as d:
            root = P(d).resolve()
            (root / "src").mkdir()
            (root / "src" / "app.mjs").write_text("x\n")
            bot = a.Agent(root, yes=True, ask=lambda q: "y")
            with contextlib.redirect_stdout(io.StringIO()):
                out = bot.do_read({"tool": "read", "path": "src", "from": 1})
            self.assertIn("app.mjs", out)
            self.assertNotIn("No file at", out)
            with contextlib.redirect_stdout(io.StringIO()):
                past = bot.do_read({"tool": "read", "path": "src/app.mjs", "from": 1000})
            self.assertIn("has only 1 lines", past)

    def test_the_ways_to_run_a_project_are_given_ahead(self):
        from pathlib import Path as P
        with tempfile.TemporaryDirectory() as d:
            root = P(d).resolve()
            self.assertEqual(a.entry_points(root), "")
            (root / "package.json").write_text('{"scripts": {"dashboard": "node src/dashboard/server.mjs", "test": "node --test"}}')
            (root / "Makefile").write_text("build: deps\n\tcc x.c\nVAR := 1\nclean:\n\trm x\n")
            (root / "scripts").mkdir()
            (root / "scripts" / "install-iphone.sh").write_text("#!/bin/sh\n")
            (root / "Open Dashboard.command").write_text("#!/bin/sh\n")
            said = a.entry_points(root)
            for want in ("npm run dashboard  ->  node src/dashboard/server.mjs", "make build, make clean", "scripts/install-iphone.sh", "Open Dashboard.command"):
                self.assertIn(want, said)
            self.assertNotIn("make VAR", said)
            heard = []
            def think(url, msgs, **kw):
                heard.append(msgs[1]["content"])
                return {"reply": '{"tool": "answer", "text": "npm run dashboard"}'}
            for task, given in (("how do I start the dashboard?", True), ("what does add return?", False)):
                bot = a.Agent(root, yes=True, ask=lambda q: "n", think=think, connect=lambda: {"url": "", "role": "micro"}, backup_dir=root / "bk")
                with contextlib.redirect_stdout(io.StringIO()):
                    bot.run(task)
                self.assertEqual("npm run dashboard  ->" in heard[-1], given, task)

    def test_a_read_that_overlaps_the_last_one_goes_on_from_its_end(self):
        from pathlib import Path as P
        with tempfile.TemporaryDirectory() as d:
            root = P(d).resolve()
            (root / "long.txt").write_text("".join(f"row {n} " + "x" * 60 + "\n" for n in range(1, 401)))
            bot = a.Agent(root, yes=True, ask=lambda q: "y")
            bot.__dict__["_read_shown"] = 1500
            with contextlib.redirect_stdout(io.StringIO()):
                first = bot.do_read({"tool": "read", "path": "long.txt", "from": 1})
                last = bot.__dict__["_shown_upto"][str(root / "long.txt")][1]
                again = bot.do_read({"tool": "read", "path": "long.txt", "from": last - 3})
                back = bot.do_read({"tool": "read", "path": "long.txt", "from": 1})
            self.assertIn(f"row {last} ", first)
            self.assertNotIn(f"row {last} ", again)  # nothing is shown twice
            self.assertIn(f"row {last + 1} ", again)
            self.assertIn("row 1 ", back)  # going back to an earlier line is still a fresh read

    def test_the_model_is_told_the_day(self):
        import datetime
        day = datetime.datetime.now().strftime("%B %-d, %Y")
        self.assertIn(day, a.today_is())
        self.assertIn(day, a.where_i_am())

    def test_a_listed_folder_names_the_others_with_its_name(self):
        from pathlib import Path as P
        with tempfile.TemporaryDirectory() as d:
            root = P(d).resolve()
            for sub in ("tests", "tool/tests", "node_modules/x/tests", "src"):
                (root / sub).mkdir(parents=True)
            bot = a.Agent(root, yes=True, ask=lambda q: "y")
            with contextlib.redirect_stdout(io.StringIO()):
                out = bot.do_list({"tool": "list", "path": "tests"})
                alone = bot.do_list({"tool": "list", "path": "src"})
            self.assertIn("one of 2 folders named tests", out)
            self.assertIn("tool/tests", out)
            self.assertNotIn("node_modules", out)
            self.assertNotIn("folders named", alone)

    def test_a_chat_guess_that_offers_to_open_files_is_not_kept(self):
        import os
        from pathlib import Path as P
        guess = "Those are almost certainly X and Y.\n\nIf you need the exact list, I can open the source files to show them to you."
        with tempfile.TemporaryDirectory() as d:
            root = P(d).resolve()
            was = os.getcwd()
            os.chdir(root)
            try:
                self.assertFalse(a.chat_offers_a_look(guess))  # not a project: nothing here to open
                (root / "package.json").write_text("{}")
                self.assertTrue(a.chat_offers_a_look(guess))
                self.assertFalse(a.chat_offers_a_look("It posts to eight networks."))
                (root / "src").mkdir()
                (root / "local-models").mkdir()
                (root / ".env.example").write_text("")
                for told in ("I can't see the specific configuration of your Mac right now. Please say what it is.",
                             "To answer this, please open the **src/** folder and share the relevant code.",
                             "Check the **`.env.example`** file. Then ensure your **`local-models/`** folder exists."):
                    self.assertTrue(a.chat_offers_a_look(told), told)
                for fine in ("Use `src/` for your code, as most projects do.", "Please share more about what you want the poem to say.", "I can't see the future, but rain is likely."):
                    self.assertFalse(a.chat_offers_a_look(fine), fine)
                self.assertFalse(a.chat_offers_a_look("I can write that function for you."))
            finally:
                os.chdir(was)

    def test_a_question_that_names_a_part_of_the_project_is_read_from_the_project(self):
        import os
        from pathlib import Path as P
        with tempfile.TemporaryDirectory() as d:
            root = P(d).resolve()
            (root / "package.json").write_text("{}")
            (root / "dashboard").mkdir()
            (root / "src").mkdir()
            (root / "src" / "scheduler.mjs").write_text("x")
            was = os.getcwd()
            os.chdir(root)
            try:
                for q in ("what port does the dashboard use?", "how does the scheduler decide the time?", "where are dashboards set up", "when was the last change made here?", "what is broken here", "how do I install it on my phone?"):
                    self.assertTrue(a.wants_agent(q), q)
                for q in ("which phone should I buy", "write me a poem about a dashboard", "how are you?", "here is a joke", "I am here, say hello"):
                    self.assertFalse(a.wants_agent(q), q)
            finally:
                os.chdir(was)
            self.assertFalse(a._names_a_part_here("what port does the dashboard use?"))  # outside a project nothing is named


if __name__ == "__main__":
    unittest.main()
