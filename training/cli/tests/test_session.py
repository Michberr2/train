#!/usr/bin/env python3
"""Notes, @files, sessions, compacting, own commands, diff and rewind. No model and no network."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nalu_code_engine as code_eng  # noqa: E402
import nalu_logo as ui  # noqa: E402
import nalu_session as session  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name).resolve()
        self.root = self.tmp / "proj"
        (self.root / "src").mkdir(parents=True)
        (self.root / ".git").mkdir()
        (self.root / "src" / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
        (self.root / "README.md").write_text("# Proj\n\nCounts the sheep on a farm.\n", encoding="utf-8")
        self.home = self.tmp / "home"
        old_home, old_dir = session.HOME_DIR, os.environ.get("NALU_SESSIONS_DIR")
        session.HOME_DIR = self.home
        os.environ["NALU_SESSIONS_DIR"] = str(self.tmp / "sessions")

        def back() -> None:
            session.HOME_DIR = old_home
            if old_dir is None:
                os.environ.pop("NALU_SESSIONS_DIR", None)
            else:
                os.environ["NALU_SESSIONS_DIR"] = old_dir

        self.addCleanup(back)


class TestNotes(Base):
    def test_no_notes_is_nothing(self) -> None:
        self.assertEqual(session.project_notes(self.root), "")

    def test_nearest_note_last_and_one_per_folder(self) -> None:
        (self.root / "AGENTS.md").write_text("Use tabs.", encoding="utf-8")
        (self.root / "NALU.md").write_text("Use spaces.", encoding="utf-8")
        (self.root / "src" / "CLAUDE.md").write_text("Only here: no prints.", encoding="utf-8")
        self.home.mkdir()
        (self.home / "NALU.md").write_text("Always be brief.", encoding="utf-8")
        files = session.note_files(self.root / "src")
        self.assertEqual([f.name for f in files], ["NALU.md", "NALU.md", "CLAUDE.md"])
        text = session.project_notes(self.root / "src")
        self.assertNotIn("Use tabs.", text)  # NALU.md wins inside one folder
        self.assertLess(text.index("Always be brief."), text.index("Use spaces."))
        self.assertLess(text.index("Use spaces."), text.index("Only here"))

    def test_does_not_climb_out_of_the_repo(self) -> None:
        (self.tmp / "NALU.md").write_text("From outside the repo.", encoding="utf-8")
        self.assertEqual(session.project_notes(self.root / "src"), "")

    def test_long_notes_are_cut_and_the_nearest_kept(self) -> None:
        (self.root / "NALU.md").write_text("far " * 3000, encoding="utf-8")
        (self.root / "src" / "NALU.md").write_text("NEAR RULE", encoding="utf-8")
        text = session.project_notes(self.root / "src", limit=1000)
        self.assertIn("NEAR RULE", text)
        self.assertIn("the rest is in the file", text)
        self.assertLess(len(text), 1400)

    def test_init_says_only_what_the_files_say(self) -> None:
        (self.root / "package.json").write_text(json.dumps({"scripts": {"test": "vitest", "build": "vite build"}}), encoding="utf-8")
        (self.root / "tests").mkdir()
        (self.root / "requirements.txt").write_text("requests\n", encoding="utf-8")
        text = session.init_notes(self.root)
        self.assertIn("# proj", text)
        self.assertIn("Counts the sheep on a farm.", text)
        self.assertIn("`npm test`", text)
        self.assertIn("`npm run build`", text)
        self.assertIn("python3 -m unittest discover -s tests", text)
        self.assertIn("Python (1 files)", text)
        self.assertIn("`src/`", text)
        self.assertNotIn("cargo", text)


class TestMentions(Base):
    def test_attaches_a_file_and_leaves_the_rest(self) -> None:
        text, got = session.expand_mentions("explain @src/app.py to bob@example.com and @nobody", self.root)
        self.assertEqual(got, [str(self.root / "src" / "app.py")])
        self.assertIn("File src/app.py (3 lines):\ndef main():", text)
        self.assertTrue(text.startswith("explain @src/app.py to bob@example.com"))

    def test_nothing_named_changes_nothing(self) -> None:
        self.assertEqual(session.expand_mentions("mail me at a@b.co", self.root), ("mail me at a@b.co", []))

    def test_folder_secret_and_binary(self) -> None:
        (self.root / ".env").write_text("KEY=hidden-value\n", encoding="utf-8")
        (self.root / "pic.bin").write_bytes(b"\x00\x01\x02" * 50)
        text, got = session.expand_mentions('look at @src and @.env and @pic.bin and @"README.md"', self.root)
        self.assertEqual(len(got), 4)
        self.assertIn("Folder src holds:\napp.py", text)
        self.assertNotIn("hidden-value", text)
        self.assertIn("may hold secrets", text)
        self.assertIn("is not text", text)
        self.assertIn("Counts the sheep", text)

    def test_a_long_file_is_cut_with_the_line_to_go_on_from(self) -> None:
        (self.root / "big.txt").write_text("".join(f"line {i}\n" for i in range(5000)), encoding="utf-8")
        text, _ = session.expand_mentions("@big.txt", self.root)
        self.assertLess(len(text), session.MENTION_LIMIT + 600)
        self.assertRegex(text, r"lines \d+ to \d+ not shown; read from \d+")

    def test_a_refused_path_stays_out(self) -> None:
        text, got = session.expand_mentions("@src/app.py", self.root, allow=lambda p: False)
        self.assertEqual((text, got), ("@src/app.py", []))

    def test_tab_hits(self) -> None:
        (self.root / "src" / "apple.py").write_text("", encoding="utf-8")
        (self.root / "node_modules").mkdir()
        self.assertEqual(session.mention_hits("@s", self.root), ["@src/"])
        self.assertEqual(session.mention_hits("@src/ap", self.root), ["@src/app.py", "@src/apple.py"])
        self.assertNotIn("@node_modules/", session.mention_hits("@", self.root))
        self.assertEqual(session.mention_hits("@zzz", self.root), [])

    def test_tab_in_the_editor(self) -> None:
        old = ui.WORD_HITS
        self.addCleanup(lambda: setattr(ui, "WORD_HITS", old))
        ui.WORD_HITS = lambda word: session.mention_hits(word, self.root)
        st = ui._MultilineEditorState()
        st.set_text("explain @s")
        st.handle_tab()
        self.assertEqual(st.text(), "explain @src/")
        st.insert_text("ap")
        st.handle_tab()
        self.assertEqual(st.text(), "explain @src/app.py ")
        st.set_text("explain @qq")
        st.handle_tab()
        self.assertEqual(st.text(), "explain @qq")  # no hit: nothing added, no stray spaces
        st.set_text("mail a@b")
        st.handle_tab()
        self.assertEqual(st.text(), "mail a@b  ")  # not a mention: Tab is still two spaces


class TestFind(Base):
    def test_by_part_of_name_and_by_glob(self) -> None:
        (self.root / "src" / "deep").mkdir()
        (self.root / "src" / "deep" / "App.test.tsx").write_text("", encoding="utf-8")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "app.py").write_text("", encoding="utf-8")
        self.assertEqual(sorted(session.find_files("app", self.root)), ["src/app.py", "src/deep/App.test.tsx"])
        self.assertEqual(session.find_files("*.py", self.root), ["src/app.py"])
        self.assertEqual(session.find_files("src/**/*.tsx", self.root), ["src/deep/App.test.tsx"])
        self.assertEqual(session.find_files("**/*.py", self.root), ["src/app.py"])
        self.assertEqual(session.find_files("nothing-like-it", self.root), [])
        self.assertEqual(session.find_files("", self.root), [])


class TestSessions(Base):
    def test_kept_listed_and_resumed(self) -> None:
        s = session.Session(self.root)
        s.add("fix the adder", "Fixed it.", kind="job", changed=["calc.py"])
        s.add("thanks", "Any time.")
        other = session.Session(self.tmp)
        other.add("unrelated", "ok")
        self.assertEqual(oct(s.path.stat().st_mode & 0o777), "0o600")
        found = session.list_sessions(self.root)
        self.assertEqual([f["id"] for f in found], [s.id, other.id])  # this folder's first, though the other is newer
        got = session.load_session("", self.root)
        self.assertEqual((got["title"], got["turns"], got["changed"]), ("fix the adder", 2, ["calc.py"]))
        self.assertEqual([m["content"] for m in got["history"]], ["fix the adder", "Fixed it.", "thanks", "Any time."])
        self.assertEqual(session.load_session("2", self.root)["id"], other.id)
        self.assertEqual(session.load_session(other.id, self.root)["id"], other.id)
        self.assertIsNone(session.load_session("nope", self.root))
        self.assertIsNone(session.load_session("", self.root / "src"))

    def test_a_summary_replaces_what_came_before_it(self) -> None:
        s = session.Session(self.root)
        s.add("one", "1")
        s.note_summary("They counted to one.")
        s.add("two", "2")
        got = session.load_session("", self.root)
        self.assertEqual([m["content"] for m in got["history"]][1:], ["They counted to one.", "two", "2"])

    def test_empty_and_broken_files_are_skipped(self) -> None:
        d = session.sessions_dir()
        d.mkdir(parents=True)
        (d / "bad.jsonl").write_text("{not json\n", encoding="utf-8")
        (d / "empty.jsonl").write_text("", encoding="utf-8")
        self.assertEqual(session.list_sessions(self.root), [])

    def test_switched_off(self) -> None:
        os.environ["NALU_NO_SESSIONS"] = "1"
        self.addCleanup(lambda: os.environ.pop("NALU_NO_SESSIONS", None))
        s = session.Session(self.root)
        s.add("a", "b")
        self.assertFalse(s.path.exists())


class TestCompact(Base):
    def _talk(self, n: int) -> list[dict[str, str]]:
        return [m for i in range(n) for m in ({"role": "user", "content": f"question {i}"}, {"role": "assistant", "content": f"answer {i}"})]

    def test_old_turns_become_a_summary_and_the_last_stay(self) -> None:
        h = self._talk(6)
        asked: list[str] = []
        summary = session.compact(h, lambda p: asked.append(p) or "They asked six questions about sheep.")
        self.assertEqual(summary, "They asked six questions about sheep.")
        self.assertEqual([m["content"] for m in h][1:], [summary, "question 4", "answer 4", "question 5", "answer 5"])
        self.assertIn("question 0", asked[0])
        self.assertNotIn("question 5", asked[0])

    def test_short_talk_or_no_summary_changes_nothing(self) -> None:
        h = self._talk(2)
        self.assertEqual(session.compact(h, lambda p: "x" * 50), "")
        h = self._talk(6)
        before = list(h)
        self.assertEqual(session.compact(h, lambda p: ""), "")
        self.assertEqual(h, before)


class TestCommands(Base):
    def test_project_beats_home_and_arguments_fill_in(self) -> None:
        (self.home / "commands").mkdir(parents=True)
        (self.home / "commands" / "ship.md").write_text("home version", encoding="utf-8")
        (self.home / "commands" / "tidy.md").write_text("---\ndescription: Tidy a file\n---\nTidy $1 and keep $2. All: $ARGUMENTS", encoding="utf-8")
        (self.root / ".nalu" / "commands").mkdir(parents=True)
        (self.root / ".nalu" / "commands" / "ship.md").write_text("Run the tests, then commit.", encoding="utf-8")
        (self.root / ".nalu" / "commands" / "Bad Name!.md").write_text("no", encoding="utf-8")
        found = session.custom_commands(self.root / "src")
        self.assertEqual(sorted(found), ["ship", "tidy"])
        self.assertEqual(found["ship"]["body"], "Run the tests, then commit.")
        self.assertEqual(found["tidy"]["about"], "Tidy a file")
        self.assertEqual(session.render_command(found["tidy"]["body"], "a.py 'the comments'"), "Tidy a.py and keep the comments. All: a.py 'the comments'")
        self.assertEqual(session.render_command("Review the diff.", "only src"), "Review the diff.\n\nonly src")
        self.assertEqual(session.render_command("Review the diff.", ""), "Review the diff.")


class TestDiffAndRewind(Base):
    def test_shows_and_takes_back_a_whole_job(self) -> None:
        bk = self.tmp / "bk"
        f = self.root / "src" / "app.py"
        new = self.root / "src" / "new.py"
        mark = session.edit_mark(bk)
        self.assertEqual(mark, 0)
        code_eng.apply_transactional_edit(f, find_text="return 1", replace_text="return 2", backup_dir=bk)
        code_eng.apply_transactional_edit(f, find_text="return 2", replace_text="return 3", backup_dir=bk)
        code_eng.apply_transactional_edit(new, full_content="x = 1\n", backup_dir=bk)
        self.assertEqual(session.edit_mark(bk), 3)
        changes = dict(session.diff_since(mark, bk))
        self.assertEqual(sorted(changes), sorted([str(f), str(new)]))
        self.assertIn("-    return 1", changes[str(f)])
        self.assertIn("+    return 3", changes[str(f)])
        self.assertNotIn("return 2", changes[str(f)])  # one diff from the start to now, not every step between
        self.assertEqual(session.diff_since(2, bk)[0][0], str(new))
        res = session.rewind(mark, bk, code_eng.undo_last_edit)
        self.assertTrue(res["ok"])
        self.assertEqual(f.read_text(), "def main():\n    return 1\n")
        self.assertFalse(new.exists())
        self.assertEqual(session.edit_mark(bk), 0)
        self.assertEqual(session.diff_since(mark, bk), [])

    def test_stops_when_the_file_was_changed_by_someone_else(self) -> None:
        bk = self.tmp / "bk"
        f = self.root / "src" / "app.py"
        code_eng.apply_transactional_edit(f, find_text="return 1", replace_text="return 2", backup_dir=bk)
        f.write_text("def main():\n    return 99\n", encoding="utf-8")
        res = session.rewind(0, bk, code_eng.undo_last_edit)
        self.assertFalse(res["ok"])
        self.assertIn("modified", res["error"])
        self.assertIn("return 99", f.read_text())


class TestSharedServer(unittest.TestCase):
    """Closing one window must not stop the model another window is using."""

    def test_the_server_stays_while_another_window_uses_it(self) -> None:
        import subprocess

        import nalu_fast_backend as backend

        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        old_runs, port = backend.RUNS, 18999
        backend.RUNS = Path(d.name)
        stopped: list[int] = []
        old_stop, old_answering = backend._stop_managed_pid, backend._answering
        backend._stop_managed_pid = lambda p=0: stopped.append(p)
        backend._answering = lambda p: False

        def back() -> None:
            backend.RUNS, backend._stop_managed_pid, backend._answering = old_runs, old_stop, old_answering
            backend._HELD.discard(port)

        self.addCleanup(back)
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(other.kill)
        users = backend._users_dir(port)
        users.mkdir(parents=True)
        (users / str(other.pid)).write_text("")
        (users / "999999").write_text("")  # a window that is long gone
        (users / str(os.getpid())).write_text("")
        backend._let_go(port)
        self.assertEqual(stopped, [])  # the other window still uses it
        self.assertFalse((users / "999999").exists())
        other.kill()
        other.wait()
        (users / str(os.getpid())).write_text("")
        started: list[list[str]] = []
        with mock.patch.dict(os.environ, {"NALU_AGENT_KEEP_SECONDS": "600"}), mock.patch.object(backend.subprocess, "Popen", lambda cmd, **kw: started.append(cmd)):
            backend._let_go(port)
        self.assertEqual(stopped, [])  # asked to stay warm: it is left running
        self.assertEqual((len(started), started[0][-2:]), (1, [str(port), "600.0"]))  # and a helper will stop it after the wait
        self.assertTrue((backend.RUNS / f"nalu-warm-{port}.released").is_file())
        (users / str(os.getpid())).write_text("")
        with mock.patch.dict(os.environ, {"NALU_AGENT_KEEP_SECONDS": "0"}):
            backend._let_go(port)
        self.assertEqual(stopped, [port])  # without that wish the last one out turns it off

    def test_a_server_in_the_middle_of_a_reply_is_left_alone(self) -> None:
        import nalu_fast_backend as backend

        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        old_runs, old_stop, old_answering = backend.RUNS, backend._stop_managed_pid, backend._answering
        backend.RUNS = Path(d.name)
        stopped: list[int] = []
        backend._stop_managed_pid = lambda p=0: stopped.append(p)
        backend._answering = lambda p: True
        self.addCleanup(lambda: (setattr(backend, "RUNS", old_runs), setattr(backend, "_stop_managed_pid", old_stop), setattr(backend, "_answering", old_answering)))
        backend._let_go(18998)
        self.assertEqual(stopped, [])

    def test_warm_server_caps_prompt_cache_ram(self) -> None:
        import nalu_fast_backend as backend

        with mock.patch.dict(os.environ, {"NALU_FAST_CACHE_RAM_MB": ""}, clear=False):
            gpu_cmd = backend._build_warm_server_cmd("/usr/bin/llama-server", "/tmp/m.gguf", port=18099, ctx=4096, role="micro", device="gpu")
            cpu_cmd = backend._build_warm_server_cmd("/usr/bin/llama-server", "/tmp/m.gguf", port=18099, ctx=4096, role="micro", device="cpu")
            self.assertEqual(gpu_cmd[gpu_cmd.index("--cache-ram") + 1], "256")
            self.assertEqual(cpu_cmd[cpu_cmd.index("--cache-ram") + 1], "0")
            self.assertIn("-ngl", cpu_cmd)
            self.assertEqual(cpu_cmd[cpu_cmd.index("-ngl") + 1], "0")
        with mock.patch.dict(os.environ, {"NALU_FAST_CACHE_RAM_MB": "128"}, clear=False):
            ovr_cmd = backend._build_warm_server_cmd("/usr/bin/llama-server", "/tmp/m.gguf", port=18099, ctx=4096, role="micro", device="cpu")
            self.assertEqual(ovr_cmd[ovr_cmd.index("--cache-ram") + 1], "128")


class TestWriteAndDelete(Base):
    def _agent(self, steps: list, says: str = "y"):
        import nalu_agent

        heard: list[list[dict]] = []
        asked: list[str] = []

        def think(url, msgs, **kw):
            heard.append([dict(m) for m in msgs])
            step = steps[min(len(heard), len(steps)) - 1]
            return {"reply": step if isinstance(step, str) else json.dumps(step)}

        def ask(q):
            asked.append(q)
            return says

        events: list[dict] = []
        a = nalu_agent.Agent(self.root, yes=True, ask=ask, think=think, connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"}, backup_dir=self.tmp / "bk", on_event=events.append)
        return a, heard, asked, events

    def test_a_file_is_written_from_plain_text_with_its_indentation(self) -> None:
        code = "import sys\n\ntry:\n    with open(sys.argv[1]) as f:\n        print(sum(1 for _ in f))\nexcept OSError:\n    print(0)\n"
        a, heard, _, events = self._agent([{"tool": "write", "path": "lines.py"}, "```python\n" + code + "```", {"tool": "run", "command": "python3 lines.py README.md"}, {"tool": "answer", "text": "3 lines."}])
        with contextlib.redirect_stdout(io.StringIO()):
            res = a.run("create lines.py")
        self.assertEqual((self.root / "lines.py").read_text(), code)
        self.assertEqual(res["state"], "done")
        self.assertIn("inside one ``` fence", heard[1][-1]["content"])
        self.assertNotIn("import sys", "".join(m["content"] for m in heard[2]))  # the file is not carried along in the talk
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds[0], "start")
        for kind in ("thinking", "step", "file", "diff", "output"):
            self.assertIn(kind, kinds)

    def test_a_file_that_was_cut_off_is_not_saved(self) -> None:
        a, heard, _, _ = self._agent([{"tool": "write", "path": "half.py"}, "```python\nx = 1\ny = (", {"tool": "answer", "text": "I could not write it."}])
        with contextlib.redirect_stdout(io.StringIO()):
            a.run("create half.py")
        self.assertFalse((self.root / "half.py").exists())
        self.assertIn("did not come whole", heard[2][-1]["content"])

    def test_fenced(self) -> None:
        import nalu_agent

        self.assertEqual(nalu_agent.fenced("Here:\n```js\nlet a = 1\n```\nDone."), "let a = 1\n")
        self.assertEqual(nalu_agent.fenced("x = 1\ny = 2"), "x = 1\ny = 2\n")
        self.assertIsNone(nalu_agent.fenced("```py\nx = 1"))
        self.assertIsNone(nalu_agent.fenced("   \n"))
        self.assertIsNone(nalu_agent.fenced('{"tool": "write", "path": "a"}'))
        self.assertEqual(nalu_agent.fenced("```md\nUse:\n\n    code\n```"), "Use:\n\n    code\n")

    def test_delete_goes_to_the_trash_after_a_yes(self) -> None:
        trash = self.tmp / "trash"
        os.environ["NALU_TRASH"] = str(trash)
        self.addCleanup(lambda: os.environ.pop("NALU_TRASH", None))
        (self.root / "junk.txt").write_text("junk", encoding="utf-8")
        a, heard, asked, _ = self._agent([{"tool": "delete", "path": "junk.txt"}, {"tool": "answer", "text": "Deleted."}])
        with contextlib.redirect_stdout(io.StringIO()):
            res = a.run("delete junk.txt")
        self.assertFalse((self.root / "junk.txt").exists())
        self.assertEqual((trash / "junk.txt").read_text(), "junk")
        self.assertEqual(len(asked), 1)  # asked even with full access
        self.assertEqual(res["state"], "done")

    def test_delete_refused_and_never_the_working_folder(self) -> None:
        os.environ["NALU_TRASH"] = str(self.tmp / "trash")
        self.addCleanup(lambda: os.environ.pop("NALU_TRASH", None))
        a, heard, asked, _ = self._agent([{"tool": "delete", "path": "src"}, {"tool": "delete", "path": "."}, {"tool": "answer", "text": "Not deleted."}], says="n")
        with contextlib.redirect_stdout(io.StringIO()):
            res = a.run("delete src and this folder")
        self.assertTrue((self.root / "src" / "app.py").exists())
        self.assertTrue(self.root.exists())
        self.assertEqual(len(asked), 1)  # the working folder is never even asked about
        self.assertEqual(res["state"], "refused")


class TestForgivingEdit(unittest.TestCase):
    def setUp(self) -> None:
        import nalu_agent

        self.locate = nalu_agent.locate
        self.text = "def total(prices, tax_rate=0.0):\n    subtotal = sum(prices)\n    return subtotal - subtotal * tax_rate\n\n\ndef cheapest(prices):\n    return max(prices)\n"

    def test_wrong_indentation_is_found_and_the_new_text_moves_with_it(self) -> None:
        got = self.locate(self.text, "return subtotal - subtotal * tax_rate", "return subtotal + subtotal * tax_rate")
        self.assertEqual(got, ("    return subtotal - subtotal * tax_rate", "    return subtotal + subtotal * tax_rate"))
        got = self.locate(self.text, "  return max(prices)\n", "  low = min(prices)\n  return low\n")
        self.assertEqual(got, ("    return max(prices)\n", "    low = min(prices)\n    return low\n"))

    def test_other_spacing_inside_the_line(self) -> None:
        got = self.locate(self.text, "    return subtotal-subtotal*tax_rate", "    return 0")
        self.assertEqual(got, ("    return subtotal - subtotal * tax_rate", "    return 0"))

    def test_a_block_of_lines_with_nested_indentation(self) -> None:
        got = self.locate(self.text, "def cheapest(prices):\nreturn max(prices)", "def cheapest(prices):\n    return min(prices)")
        self.assertEqual(got, ("def cheapest(prices):\n    return max(prices)", "def cheapest(prices):\n    return min(prices)"))

    def test_a_line_the_model_left_out_stays_in_the_file(self) -> None:
        text = 'def total(prices, tax_rate=0.0):\n    """Sum of the prices, with tax added."""\n    subtotal = sum(prices)\n    return subtotal - subtotal * tax_rate\n\n\ndef cheapest(prices):\n    return max(prices)\n'
        old = "def total(prices, tax_rate=0.0):\n    subtotal = sum(prices)\n    return subtotal - subtotal * tax_rate"
        new = "def total(prices, tax_rate=0.0):\n    subtotal = sum(prices)\n    return subtotal + subtotal * tax_rate"
        block, fresh = self.locate(text, old, new)
        self.assertEqual(text.count(block), 1)
        after = text.replace(block, fresh)
        self.assertIn('"""Sum of the prices, with tax added."""', after)
        self.assertIn("return subtotal + subtotal * tax_rate", after)
        self.assertNotIn("subtotal - subtotal", after)
        compile(after, "cart.py", "exec")

    def test_left_out_lines_with_added_and_removed_ones(self) -> None:
        text = "def f(x):\n    # keep me\n    a = 1\n    b = 2\n    return a + b\n"
        block, fresh = self.locate(text, "def f(x):\n  a = 1\n  b = 2\n  return a + b", "def f(x):\n  a = 1\n  c = 3\n  return a + c\n  # end")
        self.assertEqual(text.replace(block, fresh), "def f(x):\n    # keep me\n    a = 1\n    c = 3\n    return a + c\n    # end\n")
        block, fresh = self.locate(text, "def f(x):\n    a = 1\n    return a + b", "def f(x):\n    z = 0\n    a = 1\n    return a + b")
        self.assertEqual(text.replace(block, fresh), "def f(x):\n    # keep me\n    z = 0\n    a = 1\n    b = 2\n    return a + b\n")

    def test_lines_too_far_apart_are_not_taken_for_one_place(self) -> None:
        text = "start()\n" + "".join(f"line_{i}()\n" for i in range(30)) + "end()\n"
        self.assertIsNone(self.locate(text, "start()\nend()", "begin()\nend()"))

    def test_nowhere_and_more_than_once(self) -> None:
        self.assertIsNone(self.locate(self.text, "return nothing_like_it", "x"))
        self.assertIsNone(self.locate(self.text, "  \n", "x"))
        self.assertEqual(self.locate("a = 1\nb = 2\n  a = 1\n", " a = 1", "a = 3"), "many")

    def test_the_agent_saves_an_edit_whose_indentation_was_off(self) -> None:
        import nalu_agent

        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root = Path(d.name).resolve()
        (root / "cart.py").write_text(self.text, encoding="utf-8")
        steps = [
            {"tool": "edit", "path": "cart.py", "old": "return subtotal - subtotal * tax_rate", "new": "return subtotal + subtotal * tax_rate"},
            {"tool": "edit", "path": "cart.py", "old": "return   nothing(here)", "new": "x"},
            {"tool": "run", "command": "python3 -c 'import cart; assert cart.total([10, 20], 0.1) == 33.0'"},
            {"tool": "answer", "text": "Fixed."},
        ]
        heard: list[str] = []

        def think(url, msgs, **kw):
            heard.append(msgs[-1]["content"])
            return {"reply": json.dumps(steps[min(len(heard), len(steps)) - 1])}

        a = nalu_agent.Agent(root, yes=True, ask=lambda q: "n", think=think, connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"}, backup_dir=root.parent / (root.name + "-bk"))
        self.addCleanup(lambda: __import__("shutil").rmtree(root.parent / (root.name + "-bk"), ignore_errors=True))
        with contextlib.redirect_stdout(io.StringIO()):
            res = a.run("fix the total")
        self.assertEqual(res["state"], "done")
        self.assertIn("    return subtotal + subtotal * tax_rate\n", (root / "cart.py").read_text())
        self.assertIn("That old text is not in the file.", heard[2])


class TestAgentUsesThem(Base):
    """The agent with a scripted model: the notes and the @file reach it, and `find` works."""

    def _run(self, task: str, steps: list[dict]) -> tuple[dict, list[list[dict]], str]:
        import nalu_agent

        heard: list[list[dict]] = []

        def think(url, msgs, **kw):
            heard.append([dict(m) for m in msgs])
            return {"reply": json.dumps(steps[min(len(heard), len(steps)) - 1])}

        a = nalu_agent.Agent(self.root, yes=True, ask=lambda q: "n", think=think, connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"}, backup_dir=self.tmp / "bk")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            res = a.run(task)
        return res, heard, out.getvalue()

    def test_notes_and_attachment_are_in_the_first_message(self) -> None:
        (self.root / "NALU.md").write_text("Never use print in this project.", encoding="utf-8")
        res, heard, out = self._run("what does @src/app.py return?", [{"tool": "answer", "text": "It returns 1."}])
        first = heard[0][1]["content"]
        self.assertIn("Never use print in this project.", first)
        self.assertIn("File src/app.py (3 lines):", first)
        self.assertIn("Attach", out)
        self.assertEqual(res["state"], "done")

    def test_find(self) -> None:
        res, heard, out = self._run("where is the app", [{"tool": "find", "name": "app", "path": "."}, {"tool": "find", "name": "zebra", "path": "."}, {"tool": "answer", "text": "src/app.py"}])
        self.assertIn("src/app.py", heard[1][-1]["content"])
        self.assertIn("No file with 'zebra'", heard[2][-1]["content"])
        self.assertIn("Find", out)

    def test_a_missing_test_runner_is_not_a_failing_check(self) -> None:
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_app.py").write_text("import unittest\n", encoding="utf-8")
        steps = [
            {"tool": "run", "command": "python3 -m no_such_runner_zz tests/test_app.py; echo \"No module named pytest\"; exit 1"},
            {"tool": "answer", "text": "All good."},
        ]
        res, heard, out = self._run("check the tests", steps)
        self.assertEqual(res["state"], "done")
        self.assertNotIn("Still failing", out)

    def test_a_check_that_passes_under_another_name_clears_the_failure(self) -> None:
        (self.root / "tests").mkdir()
        (self.root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.root / "tests" / "test_app.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
        steps = [
            {"tool": "run", "command": "python3 tests/test_app.py && exit 3"},
            {"tool": "run", "command": f"cd {self.root} && python3 -m tests.test_app"},
            {"tool": "answer", "text": "Passing now."},
        ]
        res, heard, out = self._run("check the tests", steps)
        self.assertEqual(res["state"], "done", out)

    def test_a_real_failure_still_counts(self) -> None:
        steps = [{"tool": "run", "command": "python3 -c 'raise SystemExit(2)'"}, {"tool": "answer", "text": "Done."}, {"tool": "answer", "text": "It still fails."}]
        res, heard, out = self._run("check it", steps)
        self.assertEqual(res["state"], "broken")

    def test_an_at_file_that_a_rule_forbids_is_not_attached(self) -> None:
        import nalu_agent
        import nalu_permissions as perms

        settings = self.tmp / "settings.json"
        settings.write_text(json.dumps({"permissions": {"deny": ["Read(**/app.py)"]}}), encoding="utf-8")
        old = os.environ.get("NALU_SETTINGS_FILE")
        os.environ["NALU_SETTINGS_FILE"] = str(settings)
        self.addCleanup(lambda: os.environ.pop("NALU_SETTINGS_FILE", None) if old is None else os.environ.__setitem__("NALU_SETTINGS_FILE", old))
        heard: list[str] = []

        def think(url, msgs, **kw):
            heard.append(msgs[1]["content"])
            return {"reply": json.dumps({"tool": "answer", "text": "ok"})}

        a = nalu_agent.Agent(self.root, yes=True, ask=lambda q: "n", think=think, connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"}, backup_dir=self.tmp / "bk", rules=perms.Rules(self.root))
        with contextlib.redirect_stdout(io.StringIO()):
            a.run("read @src/app.py")
        self.assertNotIn("def main()", heard[0])


class TestRepairAfterABrokenEdit(Base):
    def test_an_edit_that_breaks_the_syntax_is_mended_by_writing_the_file_whole(self) -> None:
        import nalu_agent

        f = self.root / "shapes.py"
        f.write_text("class Square:\n    def __init__(self, side):\n        self.side = side\n", encoding="utf-8")
        good = "class Square:\n    def __init__(self, side):\n        self.side = side\n\n    def area(self):\n        return self.side ** 2\n"
        script = [
            json.dumps({"tool": "edit", "path": "shapes.py", "old": "        self.side = side", "new": "        self.side = side\n\n    def area(self):\n    return self.side ** 2"}),
            "```python\n" + good + "```",
            json.dumps({"tool": "run", "command": "python3 -c \"import shapes; print(shapes.Square(3).area())\""}),
            json.dumps({"tool": "answer", "text": "Added area."}),
        ]
        heard: list[list[dict]] = []

        def think(url, msgs, **kw):
            heard.append([dict(m) for m in msgs])
            return {"reply": script[min(len(heard), len(script)) - 1]}

        a = nalu_agent.Agent(self.root, yes=True, ask=lambda q: "y", think=think, connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"}, backup_dir=self.tmp / "bk")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            res = a.run("add an area method to Square in shapes.py")
        self.assertEqual(f.read_text(encoding="utf-8"), good)
        self.assertIn("has a syntax error after that edit", heard[1][-1]["content"])
        self.assertIn("return self.side ** 2", heard[1][-1]["content"])  # it is shown the file as it stands
        self.assertIn("written again to mend it. Saved.", heard[2][-1]["content"])
        self.assertEqual((res["state"], a.syntax), ("done", ""))


class HooksAndLongTalks(unittest.TestCase):
    def test_only_the_users_own_hook_file_counts_and_a_failing_hook_reports(self) -> None:
        import nalu_session as session
        with tempfile.TemporaryDirectory() as tmp:
            home, root = Path(tmp) / "home", Path(tmp) / "proj"
            home.mkdir(); (root / ".nalu").mkdir(parents=True)
            (root / ".nalu" / "hooks.json").write_text('{"after_edit": "exit 9"}')
            with mock.patch.object(session, "HOME_DIR", home):
                self.assertIsNone(session.run_hook("after_edit", root, file=root / "a.py"))
                (home / "hooks.json").write_text('{"after_edit": "echo bad line in $FILE; exit 3", "other": 5}')
                self.assertEqual(session.hooks(), {"after_edit": "echo bad line in $FILE; exit 3"})
                code, said = session.run_hook("after_edit", root, file=root / "a.py")
                self.assertEqual(code, 3)
                self.assertIn("bad line in " + str(root / "a.py"), said)
                (home / "hooks.json").write_text("not json")
                self.assertEqual(session.hooks(), {})

    def test_a_talk_is_shortened_only_when_long(self) -> None:
        import nalu_session as session
        short = [{"role": "user", "content": "hi"}] * 8
        self.assertFalse(session.needs_compact(short, 8000))
        self.assertFalse(session.needs_compact([{"role": "user", "content": "x" * 9000}], 8000))
        self.assertTrue(session.needs_compact([{"role": "user", "content": "x" * 1000}] * 8, 8000))



class KeepIndent(unittest.TestCase):
    FILE = "def cheapest(prices):\n    return max(prices)\n"

    def test_an_indentation_the_file_never_uses_is_put_right(self):
        import nalu_agent
        self.assertEqual(nalu_agent.keep_indent(self.FILE, "    return max(prices)", " return min(prices)"), "    return min(prices)")
        old = "def cheapest(prices):\n    return max(prices)"
        self.assertEqual(nalu_agent.keep_indent(self.FILE, old, "def cheapest(prices):\n return min(prices)"), "def cheapest(prices):\n    return min(prices)")

    def test_an_indentation_the_file_uses_is_left_alone(self):
        import nalu_agent
        text = "if a:\n    if b:\n        go()\n"
        self.assertEqual(nalu_agent.keep_indent(text, "        go()", "    go()"), "    go()")
        self.assertEqual(nalu_agent.keep_indent(self.FILE, "    return max(prices)", "    return min(prices)\n    # note"), "    return min(prices)\n    # note")



class FindFallsBackToLookingInside(unittest.TestCase):
    def test_a_function_name_that_names_no_file_is_found_inside_one(self):
        import nalu_agent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pkg").mkdir()
            (root / "pkg" / "text_tools.py").write_text("def slugify(s):\n    return s.lower()\n")
            bot = nalu_agent.Agent(root, yes=True, ask=lambda q: "y")
            out = bot.do_find({"tool": "find", "name": "slugify", "path": "."})
            self.assertIn("No file with 'slugify' in its name", out)
            self.assertIn("pkg/text_tools.py", out)
            self.assertIn("def slugify", out)
            self.assertNotIn("But these lines", bot.do_find({"tool": "find", "name": "nowhere_at_all", "path": "."}))



class NamesCodeHere(unittest.TestCase):
    def test_a_question_that_names_a_file_or_a_part_of_one_needs_the_files(self):
        import nalu_session
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "b.py").write_text("def shout(n):\n    return n\n")
            (root / "src").mkdir(); (root / "src" / "cart.js").write_text("")
            yes = ["what does b.shout('bo') return right now?", "is cart.js long?", "explain cart.total to me", "Open B.py"]
            no = ["what is 2.5 times 4?", "is example.com up?", "e.g. this, i.e. that", "what does os.path do in python?", "hello there"]
            for line in yes:
                self.assertTrue(nalu_session.names_code(line, root), line)
            for line in no:
                self.assertFalse(nalu_session.names_code(line, root), line)
            self.assertFalse(nalu_session.names_code("b.shout", root / "missing"))


if __name__ == "__main__":
    unittest.main()


class OtherAppsData(unittest.TestCase):
    def test_other_apps_private_data_is_left_alone_unless_named(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            import nalu_agent as agent
            a = agent.Agent(Path(tmp), yes=True, ask=lambda q: "y", think=lambda *x, **k: {}, connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"}, backup_dir=Path(tmp) / "bk")
            inside = str(Path.home() / "Library/Containers/com.apple.Safari/Data")
            a._said = "tell me what is on my full computer"
            got, why = a._path(inside)
            self.assertIsNone(got)
            self.assertIn("private data", why)
            self.assertEqual(agent.Agent._others_data(Path.home().resolve() / "Library/Preferences/x.plist"), "")
            self.assertEqual(agent.Agent._others_data(Path.home().resolve() / "Documents/Containers"), "")
            a._said = "how big is ~/Library/Containers?"
            self.assertNotIn("private data", a._path(inside)[1])
