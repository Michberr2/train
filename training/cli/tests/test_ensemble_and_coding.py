#!/usr/bin/env python3
"""Comprehensive unit & integration tests for:
  - Unified 31-model Obliterated Registry (all architectures supported, unique aliases & metadata)
  - Nalu Primary solo up front + `/model` multi-model tying studio (`tie`, `untie`, `solo`, `preset`, `mode`, `save`/`load`, interactive picker)
  - Multi-model chat fusion (`auto`, `architect`, `council`, `verify`, `direct`)
  - Killer Coding Agent upgrades:
      * Repo map generation across Python/JS/TS/Go/Rust
      * Codex/Claude/Grok-Build style line-numbered diffs & Changes Summary Card
      * Multi-model coding blueprint -> edit -> test -> failure escalation -> adversarial diff audit -> fix loop
      * Universal repo notes (`GROK.md`, `AGENTS.md`, `CLAUDE.md`, `NALU.md`, `.cursorrules`)
      * Multi-language syntax validation (`.py`, `.js`, `.json`, `.toml`, `.sh`)
  - Cross-platform Windows/Mac/Linux portability & installers
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

CLI_DIR = Path(__file__).resolve().parents[1]
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

os.environ.setdefault("NALU_MEMORY_FILE", os.path.join(tempfile.mkdtemp(prefix="nalu-ens-mem-"), "m.sqlite"))

import nalu_agent as agent  # noqa: E402
import nalu_cli  # noqa: E402
import nalu_code_engine as code_eng  # noqa: E402
import nalu_ensemble as ensemble  # noqa: E402
import nalu_session as session  # noqa: E402


class TestObliteratedRegistry(unittest.TestCase):
    def test_registry_has_all_31_verified_obliterated_models_and_synced_bundle(self) -> None:
        reg = ensemble.load_registry()
        roles = reg["roles"]
        self.assertGreaterEqual(len(roles), 31)

        # Bundled standalone registry matches main registry verbatim
        bundled = json.loads((CLI_DIR / "obliterated_registry.json").read_text(encoding="utf-8"))
        self.assertEqual(set(bundled["roles"].keys()), set(roles.keys()))

        arches = ensemble.supported_arches()
        for rid, info in roles.items():
            for key in ("name", "repo", "files", "primaryFile", "arch", "sizeGb", "codingRank", "tier", "tags", "purpose"):
                self.assertIn(key, info, f"{rid} missing {key}")
            self.assertIn(info["primaryFile"], info["files"], f"{rid} primaryFile not in files")
            self.assertGreater(float(info["sizeGb"]), 0.5)
            self.assertTrue(1 <= int(info["codingRank"]) <= 10)
            if arches:
                self.assertIn(info["arch"], arches, f"{rid} arch {info['arch']} not supported by llama.cpp")

        # Key models from both original 16 and expanded obliterated catalog are present
        for must_have in (
            "micro", "compact", "gemma_cpu", "llama_cpu", "vision_cpu",
            "coder_30b", "coder_opus", "agentic_obliterated", "nemotron_74b",
            "qwen4_obliterated", "critic", "frontier", "glimmer_30b",
            "qwen3_4b_obl", "qwen25_coder_7b_obl", "devstral_24b_obl",
            "deepseek_coder_v2_lite_obl", "qwen25_coder_32b_obl", "deepseek_r1_32b_obl",
            "cyber_ornith_9b_obl", "glm4_9b_obl", "moonlight_16b_obl", "agent22_27b_obl",
        ):
            self.assertIn(must_have, roles)


class TestModelTyingStudio(unittest.TestCase):
    def setUp(self) -> None:
        self.st = ensemble.EnsembleState()

    def test_defaults_to_nalu_solo_up_front(self) -> None:
        self.assertEqual(self.st.primary, "nalu")
        self.assertEqual(self.st.tied, [])
        self.assertTrue(self.st.is_solo())
        self.assertIn("nalu", self.st.banner_line())
        self.assertIn("solo", self.st.label())

    def test_tie_single_multiple_aliases_numbers_and_untie_and_solo(self) -> None:
        # Tie by ID, alias, and comma/plus syntax
        rc, msg = ensemble.handle_model_command("tie opus,devstral+gemma", state=self.st)
        self.assertEqual(rc, 0, msg)
        self.assertEqual(self.st.primary, "nalu")
        self.assertEqual(self.st.tied, ["coder_opus", "devstral_24b_obl", "gemma_cpu"])
        self.assertFalse(self.st.is_solo())

        # Tie by catalog index number
        cat = ensemble.catalog()
        first_id = cat[0]["id"]
        rc2, _ = ensemble.handle_model_command("tie 1", state=self.st)
        self.assertEqual(rc2, 0)
        self.assertIn(first_id, self.st.tied)

        # Untie one
        rc3, _ = ensemble.handle_model_command("untie devstral", state=self.st)
        self.assertEqual(rc3, 0)
        self.assertNotIn("devstral_24b_obl", self.st.tied)

        # Return to Nalu solo
        rc4, msg4 = ensemble.handle_model_command("solo", state=self.st)
        self.assertEqual(rc4, 0)
        self.assertEqual(self.st.primary, "nalu")
        self.assertEqual(self.st.tied, [])
        self.assertIn("solo", msg4.lower())

    def test_interactive_model_picker_ties_multiple_models_to_nalu(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc, msg = ensemble.handle_model_command(
                "",
                state=self.st,
                interactive=True,
                input_fn=lambda _prompt: "compact gemma_cpu llama_cpu",
            )
        self.assertEqual(rc, 0, msg)
        self.assertEqual(self.st.primary, "nalu")
        self.assertEqual(self.st.tied, ["compact", "gemma_cpu", "llama_cpu"])
        self.assertIn("Nalu Model Hub", buf.getvalue())

    def test_presets_modes_primary_and_save_load(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"NALU_HOME": td}):
                rc, _ = ensemble.handle_model_command("preset coding-cpu", state=self.st)
                self.assertEqual(rc, 0)
                self.assertEqual(self.st.primary, "nalu")
                self.assertTrue(len(self.st.tied) >= 1)

                rc_m, _ = ensemble.handle_model_command("mode council", state=self.st)
                self.assertEqual(rc_m, 0)
                self.assertEqual(self.st.mode, "council")

                rc_s, _ = ensemble.handle_model_command("save mycodestack", state=self.st)
                self.assertEqual(rc_s, 0)
                saved_tied = list(self.st.tied)

                self.st.solo()
                self.assertEqual(self.st.tied, [])

                rc_l, _ = ensemble.handle_model_command("load mycodestack", state=self.st)
                self.assertEqual(rc_l, 0)
                self.assertEqual(self.st.tied, saved_tied)
                self.assertEqual(self.st.mode, "council")


class TestMultiModelFusion(unittest.TestCase):
    def test_solo_bypasses_tied_consultation(self) -> None:
        st = ensemble.EnsembleState(primary="nalu", tied=[])
        called = []

        def primary_fn(p: str, extra: str) -> dict:
            called.append((p, extra))
            return {"ok": True, "reply": "solo reply"}

        res = ensemble.fuse_chat_turn("hello", primary_fn=primary_fn, state=st)
        self.assertEqual(res["reply"], "solo reply")
        self.assertEqual(called, [("hello", "")])

    def test_tied_models_consulted_and_synthesized_by_nalu_primary(self) -> None:
        st = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
        consulted = []
        seen_extra = []

        def fake_query(role: str, msgs: list, **_kw) -> dict:
            consulted.append(role)
            return {"ok": True, "role": role, "modelName": role, "reply": f"specialist advice from {role}", "elapsedSec": 0.4, "device": "cpu"}

        def primary_fn(_p: str, extra: str) -> dict:
            seen_extra.append(extra)
            return {"ok": True, "reply": "synthesized by nalu"}

        res = ensemble.fuse_chat_turn("debug this python function", primary_fn=primary_fn, state=st, query_fn=fake_query)
        self.assertCountEqual(consulted, ["compact", "gemma_cpu"])
        self.assertIn("specialist advice from compact", seen_extra[0])
        self.assertIn("specialist advice from gemma_cpu", seen_extra[0])
        self.assertEqual(res["tiedUsed"], ["compact", "gemma_cpu"])
        self.assertIn("nalu + compact + gemma_cpu", res["pod"])

    def test_verify_mode_triggers_repair_when_critic_flags_bug(self) -> None:
        st = ensemble.EnsembleState(primary="nalu", tied=["gemma_cpu"], mode="verify")
        calls = []

        def primary_fn(_p: str, extra: str) -> dict:
            calls.append(extra)
            return {"ok": True, "reply": "fixed reply" if extra else "buggy draft"}

        def fake_query(role: str, _msgs: list, **_kw) -> dict:
            return {"ok": True, "role": role, "reply": "Bug: off-by-one when n==0", "elapsedSec": 0.2, "device": "cpu"}

        res = ensemble.fuse_chat_turn("write binary search", primary_fn=primary_fn, state=st, query_fn=fake_query)
        self.assertEqual(len(calls), 2)
        self.assertIn("off-by-one", calls[1])
        self.assertEqual(res["reply"], "fixed reply")
        self.assertTrue(res["verified"])


class TestCodingAgentSuperpowers(unittest.TestCase):
    def test_repo_map_and_grok_md_notes_and_codex_diff_card(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "GROK.md").write_text("Always keep functions pure and run unittest.\n", encoding="utf-8")
            (root / "app.py").write_text("class Calculator:\n    def add(self, a, b):\n        return a + b\n\ndef multiply(x, y):\n    return x * y\n", encoding="utf-8")
            (root / "index.ts").write_text("export function greet(name: string) { return 'hi ' + name; }\n", encoding="utf-8")

            notes = session.project_notes(root)
            self.assertIn("GROK.md", notes)
            self.assertIn("Always keep functions pure", notes)

            rmap = agent.build_repo_map(root)
            self.assertIn("app.py", rmap)
            self.assertIn("class Calculator(add)", rmap)
            self.assertIn("def multiply", rmap)
            self.assertIn("index.ts", rmap)
            self.assertIn("greet", rmap)

            diff = code_eng.make_unified_diff("def add(a, b):\n    return a - b\n", "def add(a, b):\n    return a + b\n", "app.py")
            lines = agent.format_codex_diff(diff, indent="")
            joined = "\n".join(lines)
            self.assertIn("@@ -1 +1 @@", joined)
            self.assertIn("-    return a - b", joined)
            self.assertIn("+    return a + b", joined)

            card = agent.render_changes_card([{"path": "app.py", "kind": "M", "plus": 1, "minus": 1}], force_color=False)
            self.assertIn("Changes (1 file · +1 -1)", card)
            self.assertIn("app.py", card)

    def test_multilanguage_syntax_checker_json_toml_sh_py(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "good.json").write_text('{"ok": true}\n', encoding="utf-8")
            (root / "good.toml").write_text('[tool]\nname = "nalu"\n', encoding="utf-8")
            (root / "good.sh").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
            ok_rep = code_eng.check_syntax_files(root)
            self.assertTrue(ok_rep["ok"], ok_rep)
            self.assertEqual(ok_rep["jsonChecked"], 1)
            self.assertGreaterEqual(ok_rep["tomlChecked"], 1)

            (root / "bad.json").write_text('{"broken": }\n', encoding="utf-8")
            bad_rep = code_eng.check_syntax_files(root)
            self.assertFalse(bad_rep["ok"])
            self.assertEqual(bad_rep["errors"][0]["kind"], "json-syntax")

    def test_agent_with_tied_models_runs_blueprint_edit_test_and_diff_audit_fix_loop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "GROK.md").write_text("Run python3 -m unittest test_math.py after edits.\n", encoding="utf-8")
            (root / "calc.py").write_text("def divide(a, b):\n    return a - b\n", encoding="utf-8")
            (root / "test_math.py").write_text(
                "import unittest\nfrom calc import divide\n\n"
                "class T(unittest.TestCase):\n"
                "    def test_div(self):\n"
                "        self.assertEqual(divide(10, 2), 5)\n"
                "        self.assertIsNone(divide(10, 0))\n",
                encoding="utf-8",
            )
            st = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
            consult_calls: list[str] = []

            def fake_consult(role: str, msgs: list, **_kw) -> dict:
                sys_txt = str(msgs[0].get("content", ""))
                consult_calls.append(f"{role}:{'review' if 'adversarial' in sys_txt.lower() else 'blueprint'}")
                if "adversarial" in sys_txt.lower():
                    return {"ok": True, "role": role, "reply": "PASS: handles zero divisor cleanly and tests pass.", "elapsedSec": 0.1, "device": "cpu"}
                return {"ok": True, "role": role, "reply": "1. Edit calc.py divide(a, b) to return None when b == 0 else a / b.\n2. Run python3 -m unittest test_math.py.", "elapsedSec": 0.1, "device": "cpu"}

            steps = iter([
                json.dumps({"tool": "read", "path": "calc.py", "from": 1}),
                json.dumps({"tool": "edit", "path": "calc.py", "old": "def divide(a, b):\n    return a - b", "new": "def divide(a, b):\n    return None if b == 0 else a / b"}),
                json.dumps({"tool": "run", "command": f"{sys.executable} -m unittest test_math.py"}),
                json.dumps({"tool": "answer", "text": "Fixed divide() in calc.py to divide and handle b == 0; unit tests pass."}),
            ])

            def fake_think(_url, _msgs, **_kw) -> dict:
                return {"ok": True, "reply": next(steps)}

            backup_dir = Path(td) / ".backups"
            ag = agent.Agent(
                root,
                yes=True,
                connect=lambda: {"url": "http://127.0.0.1:18099", "role": "micro"},
                think=fake_think,
                backup_dir=backup_dir,
                ensemble=st,
                consult_fn=fake_consult,
            )
            res = ag.run("Fix the bug in calc.py and run tests")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["changed"], ["calc.py"])
            self.assertEqual(len(res["changeStats"]), 1)
            self.assertTrue(any("blueprint" in c for c in consult_calls))
            self.assertTrue(any("review" in c for c in consult_calls))
            self.assertIn("return None if b == 0 else a / b", (root / "calc.py").read_text(encoding="utf-8"))


class TestCrossPlatformInstallers(unittest.TestCase):
    def test_installer_files_exist_and_are_valid(self) -> None:
        install_dir = CLI_DIR / "install"
        for fname in ("install.sh", "install.ps1", "install.cmd"):
            self.assertTrue((install_dir / fname).is_file(), f"Missing {fname}")
        self.assertTrue((CLI_DIR / "pyproject.toml").is_file())
        self.assertTrue((CLI_DIR / "INSTALL.md").is_file())
        self.assertTrue((CLI_DIR / "nalu_obl_main.py").is_file())

        proc = subprocess.run(["bash", "-n", str(install_dir / "install.sh")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

        ps1 = (install_dir / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("llama-server.exe", ps1)
        self.assertIn("nalu.cmd", ps1)
        self.assertIn("nalu-obl.cmd", ps1)

    def test_cli_normalize_and_tie_flags(self) -> None:
        p = nalu_cli.build_parser()
        args = p.parse_args(nalu_cli._normalize_cli_argv(["--tie", "compact,gemma_cpu", "--fusion", "council", "--cwd", "/tmp", "model", "list"]))
        self.assertEqual(args.tie_models, "compact,gemma_cpu")
        self.assertEqual(args.fusion_mode, "council")
        self.assertEqual(args.work_dir, "/tmp")
        self.assertEqual(args.cmd, "model")


class TestMemoryMultiDomainAndCompression(unittest.TestCase):
    def test_classify_prompt_intent_covers_all_seven_domains(self) -> None:
        cases = [
            ("Implement an O(1) LRU cache in Python with get and put", "coding"),
            ("Debug this Python traceback: ZeroDivisionError on line 42", "debugging"),
            ("Design a distributed rate limiter and compare Redis vs token bucket tradeoffs", "architecture"),
            ("A bat and a ball cost $1.10 total; the bat costs $1.00 more than the ball. How much is the ball?", "math_logic"),
            ("Prove that sqrt(2) is irrational by contradiction", "math_logic"),
            ("Write a crisp 100-word executive launch brief with 3 bullets for our offline AI CLI", "writing_strategy"),
            ("Should our 5-person startup prioritize growth experiments or reliability right now?", "analysis"),
            ("Tell me something interesting about octopuses", "general"),
        ]
        for prompt, expected in cases:
            self.assertEqual(ensemble.classify_prompt_intent(prompt), expected, prompt)

    def test_fuse_chat_turn_passes_memory_and_recent_history_to_tied_specialists(self) -> None:
        mem = "- The user said to remember: primary backend stack is FastAPI with PostgreSQL and concise bullet summaries"
        hist = [
            {"role": "user", "content": "We are building Project Orion on port 9442."},
            {"role": "assistant", "content": "Got it, noted Project Orion on port 9442."},
            {"role": "user", "content": "What backend stack should I use for our new service, and summarize why?"},
        ]
        prompt = "What backend stack should I use for our new service, and summarize why?"

        # Auto mode: both specialists see memory + recent history (without duplicating current prompt)
        st = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
        seen_msgs: list[tuple[str, list[dict]]] = []
        seen_extra: list[str] = []

        def fake_query(role: str, msgs: list[dict], **_kw) -> dict:
            seen_msgs.append((role, msgs))
            return {"ok": True, "role": role, "modelName": role, "reply": f"Use FastAPI + PostgreSQL ({role})", "elapsedSec": 0.2, "device": "cpu"}

        def fake_primary(_p: str, extra: str) -> dict:
            seen_extra.append(extra)
            return {"ok": True, "reply": "- FastAPI + PostgreSQL", "pod": "micro@cpu", "elapsedSec": 0.1}

        res = ensemble.fuse_chat_turn(
            prompt,
            primary_fn=fake_primary,
            state=st,
            query_fn=fake_query,
            memory_notes=mem,
            history=hist,
        )
        self.assertEqual(res["intent"], "architecture")
        self.assertEqual(len(seen_msgs), 2)
        for _role, msgs in seen_msgs:
            user_content = msgs[1]["content"]
            self.assertIn("FastAPI with PostgreSQL", user_content)
            self.assertIn("Project Orion on port 9442", user_content)
            self.assertEqual(user_content.count(prompt), 1)
        self.assertIn("intent: architecture", seen_extra[0])

        # Verify & direct modes also propagate memory_notes
        for mode in ("verify", "direct"):
            seen_m2: list[list[dict]] = []
            st2 = ensemble.EnsembleState(primary="nalu", tied=["gemma_cpu"], mode=mode)
            ensemble.fuse_chat_turn(
                "A bat and a ball cost $1.10 total; the bat costs $1.00 more than the ball. How much is the ball?",
                primary_fn=lambda _p, _e: {"ok": True, "reply": "$0.05", "pod": "micro@cpu"},
                state=st2,
                query_fn=lambda _r, msgs, **_kw: (seen_m2.append(msgs), {"ok": True, "role": "gemma_cpu", "reply": "VERIFIED_OK", "elapsedSec": 0.1, "device": "cpu"})[1],
                memory_notes=mem,
                history=hist[:-1],
            )
            self.assertTrue(seen_m2)
            self.assertIn("FastAPI with PostgreSQL", seen_m2[0][1]["content"])
            self.assertIn("Project Orion", seen_m2[0][1]["content"])

    def test_cross_platform_memory_timestamps_and_nalu_home_fallback(self) -> None:
        from datetime import datetime
        import nalu_memory as mem_mod

        src = (CLI_DIR / "nalu_memory.py").read_text(encoding="utf-8")
        self.assertNotIn("strftime(\"%-", src)
        self.assertNotIn("strftime('%-", src)
        self.assertNotIn("%-d", src)
        self.assertNotIn("%-I", src)

        ts_am = datetime(2026, 1, 5, 0, 7).timestamp()
        ts_pm = datetime(2026, 1, 5, 15, 5).timestamp()
        ts_noon = datetime(2026, 1, 5, 12, 0).timestamp()
        self.assertEqual(mem_mod._format_when(ts_am, comma=True), "Jan 5, 12:07 AM")
        self.assertEqual(mem_mod._format_when(ts_pm, comma=True), "Jan 5, 3:05 PM")
        self.assertEqual(mem_mod._format_when(ts_noon, comma=False), "Jan 5 12:00 PM")

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"NALU_HOME": td}, clear=False):
                os.environ.pop("NALU_MEMORY_FILE", None)
                self.assertEqual(mem_mod._default_memory_file(), Path(td) / "chat_memory.sqlite")
            custom = str(Path(td) / "custom.sqlite")
            with mock.patch.dict(os.environ, {"NALU_MEMORY_FILE": custom, "NALU_HOME": td}, clear=False):
                self.assertEqual(mem_mod._default_memory_file(), Path(custom))

    def test_compression_selects_stronger_tied_model_and_falls_back_cleanly(self) -> None:
        st_solo = ensemble.EnsembleState()
        self.assertIsNone(nalu_cli._select_compression_role(st_solo))

        st_tied = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"])
        self.assertEqual(nalu_cli._select_compression_role(st_tied), "compact")

        old_primary, old_tied = ensemble.ACTIVE.primary, list(ensemble.ACTIVE.tied)
        try:
            ensemble.ACTIVE.solo()
            ensemble.ACTIVE.tie(["compact", "gemma_cpu"])
            # Uses stronger tied model when ok
            with mock.patch.object(ensemble, "query_obliterated_role", return_value={"ok": True, "reply": "Project Orion summary"}) as qm:
                out = nalu_cli._one_answer("Summarize conversation")
            self.assertEqual(out, "Project Orion summary")
            self.assertEqual(qm.call_args.args[0], "compact")
            self.assertEqual(qm.call_args.kwargs.get("temperature"), 0.2)

            # Falls back gracefully to warm primary if tied model fails
            with mock.patch.object(ensemble, "query_obliterated_role", side_effect=RuntimeError("busy")), \
                 mock.patch.object(nalu_cli.fast_cpu, "ensure_warm_cpu_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro"}), \
                 mock.patch.object(nalu_cli.fast_cpu, "stream_chat_completion", return_value={"ok": True, "reply": "fallback summary"}) as sc:
                out2 = nalu_cli._one_answer("Summarize conversation")
            self.assertEqual(out2, "fallback summary")
            self.assertEqual(sc.call_args.kwargs.get("temperature"), 0.2)
        finally:
            ensemble.ACTIVE.primary = old_primary
            ensemble.ACTIVE.tied = old_tied


class TestMemoryEngineeringPaths(unittest.TestCase):
    def test_wal_fact_conflict_resolution_and_folder_scoping(self) -> None:
        import sqlite3
        import nalu_memory as m

        with tempfile.TemporaryDirectory() as td:
            db_file = Path(td) / "mem.sqlite"
            repo_a = Path(td) / "repo_a"
            repo_b = Path(td) / "repo_b"
            repo_a.mkdir()
            repo_b.mkdir()
            with mock.patch.object(m, "FILE", db_file):
                # WAL mode active
                conn = m._open()
                try:
                    mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
                    self.assertEqual(mode, "wal")
                finally:
                    conn.close()

                # Personal preference conflict supersedes stale duplicate
                self.assertEqual(m.command("remember that my database is Postgres"), "I'll remember that.")
                self.assertEqual(m.command("remember that my database is SQLite"), "Updated that note — I'll remember it.")
                self.assertEqual(m.command("remember that my database is SQLite"), "I already have that note saved.")
                recalled = m.recall("database", folder=repo_a)
                self.assertIn("SQLite", recalled)
                self.assertNotIn("Postgres", recalled)

                # Folder-scoped notes stay isolated between repos
                prev_cwd = Path.cwd()
                try:
                    os.chdir(repo_a)
                    self.assertEqual(m.command("remember that this project uses port 3001"), "I'll remember that.")
                    os.chdir(repo_b)
                    self.assertEqual(m.command("remember that this project uses port 4002"), "I'll remember that.")
                    rec_a = m.recall("port", folder=repo_a)
                    rec_b = m.recall("port", folder=repo_b)
                    self.assertIn("3001", rec_a)
                    self.assertNotIn("4002", rec_a)
                    self.assertIn("4002", rec_b)
                    self.assertNotIn("3001", rec_b)
                    here_b = m.command("/memory here")
                    self.assertIn("4002", here_b)
                    self.assertNotIn("3001", here_b)
                finally:
                    os.chdir(prev_cwd)

                # _PAST prefers current folder over unrelated repos
                self.assertTrue(m.save("worked on alpha", "Alpha service finished", folder=repo_a))
                self.assertTrue(m.save("worked on beta", "Beta service finished", folder=repo_b))
                with mock.patch.object(m, "SESSION", "other-win"):
                    past_b = m.recall("what did we do last time", folder=repo_b)
                    self.assertIn("Beta service finished", past_b)
                    self.assertNotIn("Alpha service finished", past_b)

    def test_hybrid_semantic_recall_dedup_prune_and_plain_english_controls(self) -> None:
        import nalu_memory as m

        with tempfile.TemporaryDirectory() as td:
            db_file = Path(td) / "mem.sqlite"
            export_file = Path(td) / "backup.json"
            with mock.patch.object(m, "FILE", db_file):
                # Save chat + exact consecutive duplicate should only store once
                self.assertTrue(m.save("How does our backend server listen?", "The falcon API runs on port 4310."))
                self.assertTrue(m.save("How does our backend server listen?", "The falcon API runs on port 4310."))
                summary = m.command("/memory")
                self.assertIn("1 saved", summary)
                self.assertIn("Recent talks:", summary)

                # Paraphrase semantic recall hits, completely unrelated prompt stays empty
                with mock.patch.object(m, "SESSION", "other-win"):
                    paraphrase = m.recall("where is the falcon service endpoint listening?")
                    self.assertIn("4310", paraphrase)
                    self.assertEqual(m.recall("write a haiku on rain"), "")

                # Extended secret redaction (.env and Authorization header)
                self.assertIn("did not save", m.command("remember that Authorization: Bearer supersecret999"))
                self.assertIn("did not save", m.command("remember that STRIPE_SECRET_KEY=live_1234567890"))
                self.assertIn("[left out: may be a secret]", m.clean("DATABASE_PASSWORD=mysecret\nhello world"))

                # Save note + extra chats, verify /memory find, prune keeps durable facts
                self.assertEqual(m.command("remember that my favorite editor is Neovim"), "I'll remember that.")
                for i in range(4):
                    self.assertTrue(m.save(f"chat topic {i}", f"reply number {i}"))
                found = m.command("/memory find Neovim")
                self.assertIn("Neovim", found)
                self.assertIn("(note)", found)

                pruned = m.prune(max_chats=2)
                self.assertGreaterEqual(pruned, 2)
                self.assertIn("Neovim", m.recall("anything"))

                # Export -> clear -> import restores clean data and strips secrets
                exp_msg = m.command(f"/memory export {export_file}")
                self.assertIn("Saved", exp_msg)
                self.assertEqual(export_file.stat().st_mode & 0o777, 0o600)

                # Inject an unsafe row into backup JSON to verify import redacts/skips it
                blob = json.loads(export_file.read_text(encoding="utf-8"))
                blob["items"].append({"asked": "my password is hunter2", "answered": "", "kind": "fact", "folder": td, "at": 1700000000.0})
                export_file.write_text(json.dumps(blob), encoding="utf-8")

                self.assertIn("Forgot all", m.command("/memory clear", lambda _q: "y"))
                imp_msg = m.command(f"/memory import {export_file}")
                self.assertIn("Imported", imp_msg)
                self.assertIn("Neovim", m.recall("anything"))
                self.assertNotIn(b"hunter2", db_file.read_bytes())

                # /memory forget deletes matching item cleanly
                forgot = m.command("/memory forget Neovim")
                self.assertIn("Forgot 1 item", forgot)
                self.assertNotIn("Neovim", m.recall("anything"))

    def test_wal_concurrent_multithread_saves_and_fact_updates(self) -> None:
        import threading
        import nalu_memory as m

        with tempfile.TemporaryDirectory() as td:
            db_file = Path(td) / "concurrent.sqlite"
            errors: list[str] = []
            saved_ok = 0
            lock = threading.Lock()
            with mock.patch.object(m, "FILE", db_file):
                def worker(wid: int) -> None:
                    nonlocal saved_ok
                    try:
                        for j in range(10):
                            if not m.save(f"thread {wid} question {j}", f"thread {wid} answer {j}"):
                                with lock:
                                    errors.append(f"save returned False for {wid}:{j}")
                            else:
                                with lock:
                                    saved_ok += 1
                            if j % 3 == 0:
                                msg = m.command(f"remember that worker_{wid} port is {5000 + wid * 10 + j}")
                                if not msg or "could not be saved" in msg:
                                    with lock:
                                        errors.append(f"fact failed {wid}:{j}: {msg}")
                            m.recall(f"thread {wid} question")
                    except Exception as exc:
                        with lock:
                            errors.append(f"{type(exc).__name__}: {exc}")

                threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=30)

                self.assertEqual(errors, [])
                self.assertEqual(saved_ok, 80)
                conn = m._open()
                try:
                    chat_n = conn.execute("SELECT count(*) FROM turn WHERE kind!='fact'").fetchone()[0]
                    fact_n = conn.execute("SELECT count(*) FROM turn WHERE kind='fact'").fetchone()[0]
                    self.assertEqual(chat_n, 80)
                    # Each of 8 workers updated its own subject 4 times -> 8 final non-duplicate facts
                    self.assertEqual(fact_n, 8)
                finally:
                    conn.close()


class TestGrokP0RuntimeGatingAndContext(unittest.TestCase):
    def test_cross_platform_device_detection_and_windows_port_matching(self) -> None:
        import nalu_fast_backend as fb

        self.assertTrue(fb._cmd_matches_port("llama-server.exe -m a.gguf --port 18099", 18099))
        self.assertFalse(fb._cmd_matches_port("llama-server.exe -m a.gguf --port 18117", 18099))
        self.assertFalse(fb._cmd_matches_port("python.exe worker.py", 18099))

        # Non-Darwin with free discrete GPU picks gpu; falls back to cpu when trainer lock is active
        fake_hub = mock.Mock()
        fake_hub._gpu_exclusive_lock_held.return_value = False
        fake_hub.find_active_gpu_trainers.return_value = []
        with mock.patch.dict(os.environ, {"NALU_FAST_DEVICE": ""}, clear=False), \
             mock.patch.object(fb.sys, "platform", "win32"), \
             mock.patch.object(fb, "_ensure_hub", return_value=fake_hub), \
             mock.patch.object(fb, "_managed_device", return_value=""), \
             mock.patch.object(fb, "_probe_discrete_gpu_free_gb", return_value=12.0):
            self.assertEqual(fb._pick_device(5.4, fb.AGENT_PORT), "gpu")
            fake_hub._gpu_exclusive_lock_held.return_value = True
            self.assertEqual(fb._pick_device(5.4, fb.AGENT_PORT), "cpu")

    def test_should_fuse_skips_greetings_and_flagship_manager_stays_warm(self) -> None:
        st = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
        self.assertEqual(ensemble.should_fuse("hi", "general", st), "skip")
        self.assertEqual(ensemble.should_fuse("thanks!", "general", st), "skip")
        self.assertEqual(ensemble.should_fuse("what is a prime number?", "general", st), "lead_only")
        self.assertEqual(ensemble.should_fuse("debug this traceback", "debugging", st), "lead_plus_critic")

        # Greeting bypasses tied specialists cleanly in fuse_chat_turn
        called_spec = []
        res = ensemble.fuse_chat_turn(
            "hello!",
            primary_fn=lambda _p, _e: {"ok": True, "reply": "Hey!"},
            state=st,
            query_fn=lambda *a, **kw: (called_spec.append(a), {"ok": True, "reply": "x"})[1],
        )
        self.assertEqual(res["reply"], "Hey!")
        self.assertEqual(called_spec, [])

        # Warm flagship manager is reused across consecutive queries to the same GPU role
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        created = []

        class _FakeMgr:
            def __init__(self, reg, *, backend_port, force_gpu, ctx_override):
                created.append((backend_port, force_gpu))
                self.proc = fake_proc
                self.stopped = False

            def ensure_role(self, role, *, reasoning_budget=None):
                return f"http://127.0.0.1:18145", "gpu"

            def stop(self):
                self.stopped = True

        real_reg = ensemble.load_registry()
        fake_hub = mock.Mock()
        fake_hub.LlamaBackendManager = _FakeMgr
        fake_hub.load_registry.return_value = real_reg
        ensemble.stop_flagship_manager()
        try:
            with mock.patch.object(ensemble, "_hub", fake_hub), \
                 mock.patch.object(ensemble, "is_downloaded", return_value=True), \
                 mock.patch.object(ensemble, "gpu_trainers_active", return_value=[]), \
                 mock.patch.object(ensemble.fast_cpu, "stream_chat_completion", return_value={"ok": True, "reply": "ok"}):
                r1 = ensemble.query_obliterated_role("coder_opus", [{"role": "user", "content": "q1"}], force_gpu=True, reg=real_reg)
                r2 = ensemble.query_obliterated_role("coder_opus", [{"role": "user", "content": "q2"}], force_gpu=True, reg=real_reg)
            self.assertTrue(r1["ok"] and r2["ok"])
            self.assertEqual(len(created), 1)
        finally:
            ensemble.stop_flagship_manager()

    def test_compact_runs_before_keep_recent_and_agent_ledger_preserved(self) -> None:
        order: list[str] = []
        with mock.patch.object(nalu_cli.fast_cpu, "probe_warm_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}), \
             mock.patch.object(nalu_cli.fast_cpu, "server_context_size", return_value=16384), \
             mock.patch.object(nalu_cli, "_auto_compact", side_effect=lambda **_kw: order.append("compact")), \
             mock.patch.object(nalu_cli.fast_cpu, "keep_recent", side_effect=lambda *a, **kw: order.append(f"keep:{kw.get('ctx')}")), \
             mock.patch.object(nalu_cli.fast_cpu, "ensure_warm_cpu_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}), \
             mock.patch.object(nalu_cli.fast_cpu, "stream_chat_completion", return_value={"ok": True, "reply": "done", "pod": "micro@cpu"}):
            old_hist = list(nalu_cli._CPU_CHAT_HISTORY)
            try:
                nalu_cli._ask_local_cpu("explain caching", stream_to_tty=False)
            finally:
                nalu_cli._CPU_CHAT_HISTORY[:] = old_hist
        self.assertEqual(order, ["compact", "keep:16384"])
        self.assertGreater(nalu_cli._live_talk_room(16384), nalu_cli._live_talk_room(4096))

        formatted = nalu_cli._format_agent_ledger({"answer": "Fixed bug.", "changed": ["app.py"], "commands": 2})
        self.assertIn("Fixed bug.", formatted)
        self.assertIn("edited: app.py", formatted)
        self.assertIn("commands run: 2", formatted)

    def test_cli_wires_db_vector_and_lang_subcommands_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"NALU_HOME": td}, clear=False):
                # db create + put + get through nalu_cli.main
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    self.assertEqual(nalu_cli.main(["db", "create", "demo"]), 0)
                    self.assertEqual(nalu_cli.main(["db", "put", "demo", "items", '{"name":"bolt"}', "--id", "b1"]), 0)
                    self.assertEqual(nalu_cli.main(["db", "get", "demo", "items", "b1"]), 0)
                self.assertIn("bolt", buf.getvalue())

                # vector create + add + semantic search through nalu_cli.main
                vbuf = io.StringIO()
                with mock.patch("sys.stdout", vbuf):
                    self.assertEqual(nalu_cli.main(["vector", "create", "docs"]), 0)
                    self.assertEqual(nalu_cli.main(["vector", "add", "docs", "shipping takes 2 days", "--id", "d1"]), 0)
                    self.assertEqual(nalu_cli.main(["vector", "search", "docs", "delivery time", "--top", "1"]), 0)
                self.assertIn("shipping takes 2 days", vbuf.getvalue())

                # lang examples + init + check through nalu_cli.main
                lbuf = io.StringIO()
                proj = Path(td) / "demo_lang"
                with mock.patch("sys.stdout", lbuf):
                    self.assertEqual(nalu_cli.main(["lang", "examples"]), 0)
                    self.assertEqual(nalu_cli.main(["lang", "init", str(proj), "--template", "train"]), 0)
                    self.assertEqual(nalu_cli.main(["lang", "check", str(proj / "main.nalu")]), 0)
                self.assertIn("main.nalu", lbuf.getvalue())
                self.assertIn("db", nalu_cli._BUILT_IN)
                self.assertIn("vector", nalu_cli._BUILT_IN)
                self.assertIn("lang", nalu_cli._BUILT_IN)

    def test_avoid_role_prevents_self_escalation_and_protects_agent_port_kv_cache(self) -> None:
        import nalu_fast_backend as fb

        # AGENT_PORT keeps 256 MiB prompt cache even on CPU while chat port stays lean (0 MiB)
        with mock.patch.dict(os.environ, {"NALU_FAST_CACHE_RAM_MB": ""}, clear=False):
            self.assertEqual(fb._cache_ram_mib("cpu", port=fb.AGENT_PORT), 256)
            self.assertEqual(fb._cache_ram_mib("cpu", port=fb.DEFAULT_WARM_PORT), 0)

        # escalate_failure and coding_blueprint pick cross-family gemma_cpu when avoid_role='compact'
        st = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
        picked: list[str] = []

        def fake_q(role: str, _msgs: list, **_kw) -> dict:
            picked.append(role)
            return {"ok": True, "role": role, "reply": "Use min(delay, cap) instead of max.", "elapsedSec": 0.1}

        bp, used = ensemble.coding_blueprint("fix backoff", "src/worker.py", state=st, query_fn=fake_q, avoid_role="compact")
        self.assertIn("gemma_cpu", used)
        self.assertEqual(picked[-1], "gemma_cpu")
        self.assertIn("min(delay, cap)", bp)

        diag = ensemble.escalate_failure("fix backoff", "pytest", "AssertionError: 30.0 != 2.0", state=st, query_fn=fake_q, avoid_role="compact")
        self.assertEqual(picked[-1], "gemma_cpu")
        self.assertIn("gemma_cpu", diag)

        # query_obliterated_role must NEVER hijack AGENT_PORT when AGENT_PORT is actively in use
        probed_ports: list[int] = []

        def fake_probe(port: int, **_kw):
            probed_ports.append(port)
            if port == fb.AGENT_PORT:
                return {"url": f"http://127.0.0.1:{port}", "role": "compact", "port": port}
            return None

        with mock.patch.object(ensemble, "is_downloaded", return_value=True), \
             mock.patch.object(ensemble, "gpu_trainers_active", return_value=[]), \
             mock.patch.object(fb, "_port_in_use", side_effect=lambda p: p == fb.AGENT_PORT), \
             mock.patch.object(fb, "probe_warm_server", side_effect=fake_probe), \
             mock.patch.object(fb, "ensure_warm_cpu_server", return_value={"url": f"http://127.0.0.1:{ensemble.CONSULT_PORT}", "role": "compact", "port": ensemble.CONSULT_PORT}) as m_ens, \
             mock.patch.object(fb, "_hold"), \
             mock.patch.object(fb, "stream_chat_completion", return_value={"ok": True, "reply": "consult ok"}):
            res = ensemble.query_obliterated_role("compact", [{"role": "user", "content": "check"}], force_gpu=False)
        self.assertTrue(res["ok"])
        self.assertNotIn(fb.AGENT_PORT, probed_ports)
        self.assertEqual(m_ens.call_args.kwargs.get("port"), ensemble.CONSULT_PORT)

    def test_math_word_problem_with_deploy_and_strong_tied_synthesis_routing(self) -> None:
        import nalu_fast_backend as fb

        # Math word problem mentioning 'server' and 'deploy' must classify as math_logic (not coding)
        word_prob = (
            "A server cluster runs at 3/4 speed during a rolling deploy. Normally a batch takes 45 minutes. "
            "If the deploy lasts the first 20 minutes of the batch and then speed returns to normal, "
            "how many total minutes does the batch take? Give a brief step-by-step proof and the exact final number."
        )
        self.assertEqual(ensemble.classify_prompt_intent(word_prob), "math_logic")
        # Explicit code implementation mentioning math still routes to coding
        self.assertEqual(ensemble.classify_prompt_intent("Write a Python function to check if a prime number is valid"), "coding")

        # Tied chat synthesis uses stronger ready model (compact on AGENT_PORT 16K ctx) at low temperature,
        # while solo mode stays on DEFAULT_WARM_PORT
        old_primary, old_tied = ensemble.ACTIVE.primary, list(ensemble.ACTIVE.tied)
        old_hist = list(nalu_cli._CPU_CHAT_HISTORY)
        try:
            ensemble.ACTIVE.solo()
            ensemble.ACTIVE.tie(["compact", "gemma_cpu"])
            with mock.patch.object(ensemble, "usable_tied_roles", return_value=(["compact", "gemma_cpu"], [])), \
                 mock.patch.object(fb, "probe_warm_server", return_value={"url": "http://127.0.0.1:18117", "role": "compact", "port": 18117}), \
                 mock.patch.object(fb, "server_context_size", return_value=16384), \
                 mock.patch.object(fb, "ensure_warm_cpu_server", return_value={"url": "http://127.0.0.1:18117", "role": "compact", "port": 18117}) as m_srv, \
                 mock.patch.object(fb, "_hold"), \
                 mock.patch.object(fb, "stream_chat_completion", return_value={"ok": True, "reply": "50 minutes", "pod": "compact@cpu"}) as m_stream:
                out = nalu_cli._ask_local_cpu(word_prob, notes="briefing", tied_synthesis=True)
            self.assertTrue(out["ok"])
            self.assertEqual(m_srv.call_args.kwargs.get("role"), "compact")
            self.assertEqual(m_srv.call_args.kwargs.get("port"), fb.AGENT_PORT)
            self.assertEqual(m_stream.call_args.kwargs.get("temperature"), 0.2)

            # Solo mode stays on DEFAULT_WARM_PORT
            ensemble.ACTIVE.solo()
            with mock.patch.object(fb, "probe_warm_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}), \
                 mock.patch.object(fb, "server_context_size", return_value=4096), \
                 mock.patch.object(fb, "ensure_warm_cpu_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}) as m_solo, \
                 mock.patch.object(fb, "stream_chat_completion", return_value={"ok": True, "reply": "solo", "pod": "micro@cpu"}):
                nalu_cli._ask_local_cpu("hello", tied_synthesis=False)
            self.assertIsNone(m_solo.call_args.kwargs.get("port"))
        finally:
            ensemble.ACTIVE.primary = old_primary
            ensemble.ACTIVE.tied = old_tied
            nalu_cli._CPU_CHAT_HISTORY[:] = old_hist


class TestClaudeCodexParityAndTinyHardware(unittest.TestCase):
    def test_tiny_mode_flags_kv_quant_partial_ngl_and_host_resources(self) -> None:
        import nalu_fast_backend as fb

        res = fb.detect_host_resources()
        self.assertGreaterEqual(res["cpu_cores"], 1)
        self.assertIn("tiny_mode", res)

        with mock.patch.dict(os.environ, {"NALU_TINY_MODE": "1"}, clear=False):
            cmd = fb._build_warm_server_cmd(
                "/usr/bin/llama-server",
                "/tmp/model.gguf",
                port=18099,
                ctx=4096,
                role="compact",
                device="cpu",
                size_gb=5.4,
            )
            self.assertNotIn("--mmap", cmd)
            self.assertNotIn("--no-mmap", cmd)
            self.assertIn("-fa", cmd)
            self.assertIn("-ctk", cmd)
            self.assertIn("q8_0", cmd)
            self.assertIn("-ctv", cmd)

        # Partial GPU offload on small discrete VRAM vs 'all' when VRAM is plentiful
        with mock.patch.object(fb.sys, "platform", "linux"):
            partial = fb._pick_gpu_layers(16.0, vram_free_gb=6.0)
            self.assertTrue(partial.isdigit() and 6 <= int(partial) <= 64, partial)
            self.assertEqual(fb._pick_gpu_layers(5.0, vram_free_gb=24.0), "all")

    def test_effort_fast_gating_clean_code_output_and_usage_telemetry(self) -> None:
        st = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
        self.assertEqual(ensemble.should_fuse("debug this traceback", "debugging", st, fast=True), "skip")
        self.assertEqual(ensemble.should_fuse("debug this traceback", "debugging", st, effort="low"), "skip")
        self.assertEqual(ensemble.should_fuse("what is caching?", "general", st, effort="high"), "lead_plus_critic")
        # Explicit council mode honors council even when fast=True
        st_council = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="council")
        self.assertEqual(ensemble.should_fuse("compare designs", "architecture", st_council, fast=True), "council")

        raw = "Sure, here is the code:\n```python\ndef add(a, b):\n if a < 0:\n  return 0\n return a + b\n```\n"
        cleaned = ensemble._clean_output(raw)
        self.assertNotIn("Sure, here is", cleaned)
        self.assertIn("    if a < 0:", cleaned)
        self.assertIn("        return 0", cleaned)

        ensemble.reset_usage_stats()
        ensemble.record_usage(400, 800, elapsed_s=2.0, model="nalu")
        stats = ensemble.get_usage_stats()
        self.assertEqual(stats["turns"], 1)
        self.assertEqual(stats["est_tokens"], 300)
        self.assertEqual(stats["cost_usd"], 0.0)
        self.assertEqual(stats["models_used"]["nalu"], 1)

    def test_full_claude_codex_slash_commands_and_at_file_mentions(self) -> None:
        import nalu_harness as harness

        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            work = Path(td) / "proj"
            extra = Path(td) / "extra"
            home.mkdir()
            work.mkdir()
            extra.mkdir()
            (work / "hello.py").write_text("VALUE = 42\n", encoding="utf-8")
            (work / "CLAUDE.md").write_text("Use concise functions.\n", encoding="utf-8")
            (extra / "notes.txt").write_text("Extra folder secret-free note.\n", encoding="utf-8")

            prev_cwd = Path.cwd()
            old_hist = list(nalu_cli._CPU_CHAT_HISTORY)
            old_reply = nalu_cli._LAST_AI_REPLY
            old_sess = nalu_cli._SESSION
            try:
                os.chdir(work)
                with mock.patch.dict(os.environ, {"NALU_HOME": str(home), "NALU_MEMORY_FILE": str(home / "m.sqlite")}, clear=False):
                    harness.ACTIVE.reset()
                    nalu_cli._CPU_CHAT_HISTORY[:] = [
                        {"role": "user", "content": "Explain caching"},
                        {"role": "assistant", "content": "```python\ndef cache():\n    return 1\n```"},
                    ]
                    nalu_cli._LAST_AI_REPLY = nalu_cli._CPU_CHAT_HISTORY[-1]["content"]
                    nalu_cli._begin_session()
                    nalu_cli._SESSION.add("Explain caching", nalu_cli._LAST_AI_REPLY)

                    buf = io.StringIO()
                    with mock.patch("sys.stdout", buf):
                        for cmd in (
                            "/harness",
                            "/harness codex",
                            "/harness claude",
                            "/harness grok",
                            "/harness council",
                            "/harness bridge",
                            "/harness nalu",
                            "/plan on",
                            "/plan off",
                            "/approvals auto-edit",
                            "/mode full-auto",
                            "/permissions ask",
                            "/effort high",
                            "/think low",
                            "/effort medium",
                            "/fast on",
                            "/fast off",
                            "/sandbox on",
                            "/vim on",
                            f"/add-dir {extra}",
                            "/config",
                            "/hooks",
                            "/skills",
                            "/agents",
                            "/cost",
                            "/stats",
                            "/context",
                            "/tasks",
                            "/bg",
                            "/status",
                            "/doctor",
                            "/init",
                            f"/export {work / 'talk.md'}",
                            "/rename Auth Refactor",
                            "/fork auth-branch",
                            "/sessions",
                            "/resume --last",
                            "/?",
                            "/db status",
                            "/vector status",
                            "/lang examples",
                        ):
                            out_state = nalu_cli.dispatch_repl_command(cmd, ask=lambda _q: "n")
                            self.assertEqual(out_state, "handled", f"Failed command: {cmd}")

                        # /compact <focus> forwards focus parameter
                        with mock.patch.object(nalu_cli.session, "compact", return_value="Summary focusing on auth") as m_comp:
                            nalu_cli.dispatch_repl_command("/compact focus on auth")
                        self.assertEqual(m_comp.call_args.kwargs.get("focus"), "focus on auth")

                        # /copy code copies fenced block via mocked clipboard command
                        with mock.patch.object(nalu_cli.shutil, "which", return_value="/usr/bin/pbcopy"), \
                             mock.patch.object(nalu_cli.subprocess, "run", return_value=mock.Mock(returncode=0)) as m_clip:
                            nalu_cli.dispatch_repl_command("/copy code")
                        self.assertIn("def cache():", m_clip.call_args.kwargs.get("input", ""))

                        # /clear resets chat history
                        nalu_cli.dispatch_repl_command("/clear")
                        self.assertEqual(nalu_cli._CPU_CHAT_HISTORY, [])
                        self.assertEqual(nalu_cli.dispatch_repl_command("/quit"), "quit")

                    text = buf.getvalue()
                    self.assertIn("$0.00", text)
                    self.assertIn("Context window", text)
                    self.assertTrue((work / "NALU.md").is_file())
                    self.assertIn("CLAUDE.md", (work / "NALU.md").read_text(encoding="utf-8"))
                    self.assertTrue((work / "talk.md").is_file())

                    # @path/to/file mention expansion works for cwd and /add-dir extra folder
                    expanded = nalu_cli._expand_at_files("Check @hello.py please")
                    self.assertIn("VALUE = 42", expanded)

                    # CLI flags & subcommands: harness, cost, exec
                    cli_buf = io.StringIO()
                    with mock.patch("sys.stdout", cli_buf):
                        self.assertEqual(nalu_cli.main(["harness", "codex"]), 0)
                        self.assertEqual(harness.ACTIVE.harness, "codex")
                        self.assertEqual(nalu_cli.main(["--harness", "grok", "--effort", "high", "--fast", "--plan", "cost"]), 0)
                        self.assertEqual(harness.ACTIVE.harness, "grok")
                        self.assertEqual(harness.ACTIVE.effort, "high")
                        self.assertTrue(harness.ACTIVE.fast_mode)
                        self.assertTrue(harness.ACTIVE.plan_mode)
                    # Per-run flags did not overwrite saved harness.json ('codex')
                    harness.ACTIVE.reload()
                    self.assertEqual(harness.ACTIVE.harness, "codex")
            finally:
                os.chdir(prev_cwd)
                nalu_cli._CPU_CHAT_HISTORY[:] = old_hist
                nalu_cli._LAST_AI_REPLY = old_reply
                nalu_cli._SESSION = old_sess
                harness.ACTIVE.reload()

    def test_version_and_update_commands_dry_run_check_models_and_rollback(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            self.assertEqual(nalu_cli.main(["version"]), 0)
            self.assertEqual(nalu_cli.dispatch_repl_command("/version"), "handled")
            self.assertEqual(nalu_cli.main(["update", "--dry-run"]), 0)
            self.assertEqual(nalu_cli.main(["upgrade", "--models"]), 0)
            self.assertEqual(nalu_cli.main(["update", "--llama", "--dry-run"]), 0)
            self.assertEqual(nalu_cli.dispatch_repl_command("/update --dry-run"), "handled")
            # Offline remote check must never crash
            with mock.patch.object(nalu_cli, "urlopen", side_effect=OSError("offline")):
                self.assertEqual(nalu_cli.main(["update", "--check"]), 0)
        out = buf.getvalue()
        self.assertIn("Nalu version", out)
        self.assertIn("Install mode  ", out)
        self.assertNotIn("Install modegit", out)
        self.assertNotIn("Working treedirty", out)
        self.assertNotIn("Working treeclean", out)
        self.assertIn("dry-run", out.lower())
        self.assertIn("portable", out.lower())
        self.assertIn("offline", out.lower())

        # Rollback dry-run finds .cli-last-good safely
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            snap = home / ".cli-last-good"
            snap.mkdir()
            (snap / "nalu_cli.py").write_text("# backup\n", encoding="utf-8")
            rb_buf = io.StringIO()
            with mock.patch.dict(os.environ, {"NALU_HOME": str(home)}, clear=False), mock.patch("sys.stdout", rb_buf):
                self.assertEqual(nalu_cli.main(["update", "--rollback", "--dry-run"]), 0)
            self.assertIn("rollback (dry-run)", rb_buf.getvalue().lower())

    def test_live_thought_and_answer_streaming_reasoning_content_and_think_tags(self) -> None:
        import nalu_fast_backend as fb

        class _FakeSSE:
            def __init__(self, events: list[str]) -> None:
                self._lines = [(e + "\n").encode("utf-8") for e in events]

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def __iter__(self):
                return iter(self._lines)

        # 1. reasoning_content streams live via on_thought BEFORE on_chunk
        seq1: list[tuple[str, str]] = []
        sse_rc = _FakeSSE([
            'data: {"choices":[{"delta":{"reasoning_content":"Checking edge cases. "}}]}',
            'data: {"choices":[{"delta":{"reasoning_content":"Math is 50."}}]}',
            'data: {"choices":[{"delta":{"content":"Final answer: "}}]}',
            'data: {"choices":[{"delta":{"content":"50 minutes."}}]}',
            "data: [DONE]",
        ])
        with mock.patch.object(fb, "urlopen", return_value=sse_rc):
            res1 = fb._stream_once(
                "http://127.0.0.1:18099",
                [{"role": "user", "content": "hi"}],
                on_thought=lambda s: seq1.append(("thought", s)),
                on_chunk=lambda s: seq1.append(("chunk", s)),
            )
        self.assertEqual(res1["reply"], "Final answer: 50 minutes.")
        self.assertEqual(res1["thought"], "Checking edge cases. Math is 50.")
        self.assertEqual(
            seq1,
            [
                ("thought", "Checking edge cases. "),
                ("thought", "Math is 50."),
                ("chunk", "Final answer: "),
                ("chunk", "50 minutes."),
            ],
        )

        # 2. <think>...</think> split across chunk boundaries streams via on_thought without tag leakage
        seq2: list[tuple[str, str]] = []
        sse_tags = _FakeSSE([
            'data: {"choices":[{"delta":{"content":"<thi"}}]}',
            'data: {"choices":[{"delta":{"content":"nk>Step 1. "}}]}',
            'data: {"choices":[{"delta":{"content":"Step 2.</thi"}}]}',
            'data: {"choices":[{"delta":{"content":"nk>\\nClean answer."}}]}',
            "data: [DONE]",
        ])
        with mock.patch.object(fb, "urlopen", return_value=sse_tags):
            res2 = fb._stream_once(
                "http://127.0.0.1:18099",
                [{"role": "user", "content": "hi"}],
                on_thought=lambda s: seq2.append(("thought", s)),
                on_chunk=lambda s: seq2.append(("chunk", s)),
            )
        self.assertEqual(res2["reply"], "Clean answer.")
        self.assertIn("Step 1.", res2["thought"])
        self.assertIn("Step 2.", res2["thought"])
        self.assertNotIn("<think>", res2["reply"])
        kinds = [k for k, _ in seq2]
        self.assertTrue(kinds.index("thought") < kinds.index("chunk"), seq2)
        self.assertEqual("".join(v for k, v in seq2 if k == "chunk"), "Clean answer.")

        # 3. _resolve_thought_callback respects NALU_HIDE_THOUGHTS=1
        fake_live = mock.Mock()
        with mock.patch.dict(os.environ, {"NALU_HIDE_THOUGHTS": ""}, clear=False):
            self.assertIs(nalu_cli._resolve_thought_callback(fake_live, streamed_live=True), fake_live.feed_thought)
        with mock.patch.dict(os.environ, {"NALU_HIDE_THOUGHTS": "1"}, clear=False):
            self.assertIsNone(nalu_cli._resolve_thought_callback(fake_live, streamed_live=True))

        # 4. fuse_chat_turn announces Architect/Critic/Synthesizer & labels specialist thoughts
        st = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
        statuses: list[tuple[str, str]] = []
        tagged_thoughts: list[tuple[str, str, str]] = []

        def q_with_thought(role: str, _msgs: list, **kw) -> dict:
            if kw.get("on_thought"):
                kw["on_thought"](f"{role} reasoning")
            return {"ok": True, "role": role, "modelName": role, "reply": f"{role} solution", "elapsedSec": 0.1}

        ensemble.fuse_chat_turn(
            "debug this python crash",
            primary_fn=lambda _p, _e: {"ok": True, "reply": "final fix"},
            state=st,
            query_fn=q_with_thought,
            on_status=lambda v, d, _t: statuses.append((v, d)),
            on_thought=lambda piece, agent="", task="": tagged_thoughts.append((agent, task, piece)),
        )
        verbs = [v for v, _ in statuses]
        self.assertIn("Architect", verbs)
        self.assertIn("Critic", verbs)
        self.assertIn("Synthesizer", verbs)
        self.assertCountEqual([a for a, _, _ in tagged_thoughts], ["compact · architect", "gemma_cpu · critic"])

    def test_tiny_chat_gpu_fast_path_cpu_eval_exclusion_throttle_and_static_prefix(self) -> None:
        import nalu_fast_backend as fb
        import teacher_hub as hub

        # CPU-only eval scripts must NOT be treated as active GPU trainers
        self.assertFalse(hub._runs_trainer("/usr/bin/python3 training/eval/frontier_benchmark.py --device cpu"))
        self.assertFalse(hub._runs_trainer("/usr/bin/python3 training/eval/public_frontier_suite.py --device=cpu"))
        self.assertTrue(hub._runs_trainer("/usr/bin/python3 training/train_pod_v2.py --steps 100"))

        # Tiny primary chat (<=4 GB on DEFAULT_WARM_PORT) and lightweight coding agent (<=6 GB on AGENT_PORT
        # with >= size_gb + 8 GB free RAM) get Metal GPU during training; heavy (>6 GB) models stay strictly
        # on CPU, tight-RAM agent stays on CPU, and exclusive GPU lock blocks all GPU use.
        fake_hub = mock.Mock()
        fake_hub._gpu_exclusive_lock_held.return_value = False
        fake_hub.find_active_gpu_trainers.return_value = [{"pid": 999, "cmd": "train_pod_v2.py"}]
        with mock.patch.dict(os.environ, {"NALU_FAST_DEVICE": ""}, clear=False), \
             mock.patch.object(fb.sys, "platform", "darwin"), \
             mock.patch.object(fb, "_ensure_hub", return_value=fake_hub), \
             mock.patch.object(fb, "_available_ram_gb", return_value=19.0), \
             mock.patch.object(fb, "_swap_used_gb", return_value=11.0):
            self.assertEqual(fb._pick_device(2.6, fb.DEFAULT_WARM_PORT), "gpu")
            self.assertEqual(fb._pick_device(5.4, fb.AGENT_PORT), "gpu")
            self.assertEqual(fb._pick_device(20.0, fb.AGENT_PORT), "cpu")
            with mock.patch.object(fb, "_available_ram_gb", return_value=8.0):
                # Cold boot with tight RAM (< 5.4 + 4.0) stays on CPU, but an already-warm GPU compact server NEVER self-downgrades
                with mock.patch.object(fb, "_managed_device", return_value=""):
                    self.assertEqual(fb._pick_device(5.4, fb.AGENT_PORT), "cpu")
                with mock.patch.object(fb, "_managed_device", return_value="gpu"):
                    self.assertEqual(fb._pick_device(5.4, fb.AGENT_PORT), "gpu")
            fake_hub._gpu_exclusive_lock_held.return_value = True
            self.assertEqual(fb._pick_device(2.6, fb.DEFAULT_WARM_PORT), "cpu")
            self.assertEqual(fb._pick_device(5.4, fb.AGENT_PORT), "cpu")

        # Full ensure_warm_cpu_server reuse check: warm GPU compact on AGENT_PORT (18117) is reused (coldBoot=False)
        # even when available_ram_gb dips to 10.0 GB (< 5.38 + 8.0) because compact's own 5.4 GB is already resident!
        real_reg = ensemble.load_registry()
        fake_hub2 = mock.Mock()
        fake_hub2.load_registry.return_value = real_reg
        fake_hub2.is_role_downloaded.return_value = True
        fake_hub2._gpu_exclusive_lock_held.return_value = False
        fake_hub2.find_active_gpu_trainers.return_value = [{"pid": 999, "cmd": "train_pod_v2.py"}]
        with mock.patch.dict(os.environ, {"NALU_FAST_DEVICE": ""}, clear=False), \
             mock.patch.object(fb.sys, "platform", "darwin"), \
             mock.patch.object(fb, "_ensure_hub", return_value=fake_hub2), \
             mock.patch.object(fb, "_available_ram_gb", return_value=10.0), \
             mock.patch.object(fb, "_swap_used_gb", return_value=18.0), \
             mock.patch.object(fb, "_managed_device", return_value="gpu"), \
             mock.patch.object(fb, "probe_warm_server", return_value={"url": "http://127.0.0.1:18117", "role": "compact", "port": 18117}), \
             mock.patch.object(fb, "server_context_size", return_value=16384), \
             mock.patch.object(fb, "_stop_managed_pid") as m_stop:
            srv_reused = fb.ensure_warm_cpu_server("compact", port=fb.AGENT_PORT)
        self.assertFalse(srv_reused["coldBoot"])
        self.assertEqual(srv_reused["device"], "gpu")
        self.assertEqual(srv_reused["port"], fb.AGENT_PORT)
        m_stop.assert_not_called()

        # GPU warm command includes flash attention (-fa on) and -ngl all
        gpu_cmd = fb._build_warm_server_cmd("/usr/bin/llama-server", "/tmp/m.gguf", port=18099, ctx=4096, role="micro", device="gpu", tiny_mode=False)
        self.assertIn("-fa", gpu_cmd)
        self.assertEqual(gpu_cmd[gpu_cmd.index("-fa") + 1], "on")
        self.assertEqual(gpu_cmd[gpu_cmd.index("-ngl") + 1], "all")

        # Heavily reniced managed server (NI>=10) is detected as throttled
        with tempfile.TemporaryDirectory() as td:
            pf = Path(td) / "warm.pid"
            pf.write_text("42424\nmicro\n", encoding="utf-8")
            with mock.patch.object(fb, "_pid_file", return_value=pf), \
                 mock.patch.object(fb, "_command", return_value="llama-server --port 18099"), \
                 mock.patch.object(fb, "_process_nice", return_value=15):
                self.assertTrue(fb._port_throttled(18099))

        # Static short sys_msg prefix across turns (dynamic notes go on user turn, keeping KV cache hot)
        seen_sys: list[str] = []
        seen_user: list[str] = []

        def fake_stream(_url, msgs, **_kw):
            seen_sys.append(msgs[0]["content"])
            seen_user.append(msgs[-1]["content"])
            return {"ok": True, "reply": "ok", "pod": "micro@gpu", "elapsedSec": 0.1}

        old_hist = list(nalu_cli._CPU_CHAT_HISTORY)
        try:
            nalu_cli._CPU_CHAT_HISTORY.clear()
            with mock.patch.object(fb, "probe_warm_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}), \
                 mock.patch.object(fb, "server_context_size", return_value=4096), \
                 mock.patch.object(fb, "ensure_warm_cpu_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}), \
                 mock.patch.object(fb, "stream_chat_completion", side_effect=fake_stream):
                nalu_cli._ask_local_cpu("first question", notes="Remembered note A")
                nalu_cli._ask_local_cpu("second question", notes="Remembered note B")
            self.assertEqual(seen_sys[0], seen_sys[1])
            self.assertLess(len(seen_sys[0]), 600)
            self.assertIn("Remembered note A", seen_user[0])
            self.assertIn("Remembered note B", seen_user[1])
        finally:
            nalu_cli._CPU_CHAT_HISTORY[:] = old_hist

    def test_esc_cancel_aborts_stalled_http_prefill_without_retry(self) -> None:
        import socket
        import threading
        import time
        import nalu_fast_backend as fb
        import nalu_logo as ui

        # Spin up a local loopback socket that accepts the HTTP request and stalls before headers (simulating prefill)
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        port = srv_sock.getsockname()[1]
        srv_sock.listen(4)
        accepted: list[socket.socket] = []

        def _accept_loop() -> None:
            try:
                srv_sock.settimeout(2.0)
                conn, _ = srv_sock.accept()
                accepted.append(conn)
                conn.recv(4096)
                time.sleep(2.0)
            except OSError:
                pass

        t_srv = threading.Thread(target=_accept_loop, daemon=True)
        t_srv.start()

        cancel_ev = threading.Event()
        threading.Timer(0.06, cancel_ev.set).start()
        t0 = time.monotonic()
        try:
            with mock.patch.object(fb, "ensure_warm_cpu_server") as m_restart:
                with self.assertRaises(ui.UserCancelled):
                    fb.stream_chat_completion(
                        f"http://127.0.0.1:{port}",
                        [{"role": "user", "content": "hi"}],
                        role="micro",
                        cancel_event=cancel_ev,
                        timeout_sec=5.0,
                    )
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.0)
            # Must NEVER retry or restart the warm server after Esc cancellation
            m_restart.assert_not_called()
        finally:
            for c in accepted:
                try:
                    c.close()
                except OSError:
                    pass
            try:
                srv_sock.close()
            except OSError:
                pass

    def test_parallel_fuse_chat_turn_faster_than_sequential_and_multiport_lease(self) -> None:
        import time
        import nalu_fast_backend as fb

        # 1. SWARM_PORTS exposes 4 concurrent ports and leases distinct consult ports in parallel
        self.assertEqual(
            fb.SWARM_PORTS,
            (fb.DEFAULT_WARM_PORT, fb.AGENT_PORT, fb.CONSULT_PORT, fb.SWARM_EXTRA_PORT),
        )
        with mock.patch.object(fb, "probe_warm_server", return_value=None), \
             mock.patch.object(fb, "_answering", return_value=False):
            _, p1, l1 = fb.pick_parallel_consult_port("gemma_cpu")
            _, p2, l2 = fb.pick_parallel_consult_port("llama_cpu")
            try:
                self.assertTrue(l1 and l2)
                self.assertEqual({p1, p2}, {fb.CONSULT_PORT, fb.SWARM_EXTRA_PORT})
            finally:
                if l1:
                    fb._release_swarm_port(p1)
                if l2:
                    fb._release_swarm_port(p2)

        # 2. Two 0.25s specialists run concurrently in <0.42s wall-clock (vs >=0.50s sequential)
        st = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
        statuses: list[tuple[str, str]] = []

        def slow_pair(role: str, _msgs: list, **_kw) -> dict:
            time.sleep(0.25)
            return {"ok": True, "role": role, "modelName": role, "reply": f"{role} parallel insight", "elapsedSec": 0.25}

        t0 = time.monotonic()
        with mock.patch.object(ensemble, "is_downloaded", return_value=True), \
             mock.patch.object(ensemble, "gpu_trainers_active", return_value=[]):
            res = ensemble.fuse_chat_turn(
                "debug a Python asyncio deadlock in worker pool",
                primary_fn=lambda _p, ex: {"ok": True, "reply": f"synthesized ({len(ex)})"},
                state=st,
                query_fn=slow_pair,
                on_status=lambda v, d, _t: statuses.append((v, d)),
                swarm_mode="parallel",
            )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.42, f"Expected parallel execution <0.42s, took {elapsed:.3f}s")
        self.assertEqual(res["tiedUsed"], ["compact", "gemma_cpu"])
        self.assertEqual(res["swarmMode"], "parallel")
        verbs = [v for v, _ in statuses]
        self.assertIn("Swarm", verbs)
        self.assertIn("SwarmWorker", verbs)
        self.assertIn("Synthesizer", verbs)

    def test_race_mode_returns_fast_winner_immediately_without_waiting_for_slow_model(self) -> None:
        import time

        st = ensemble.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
        slow_cancelled = []

        def racing_query(role: str, _msgs: list, **kw) -> dict:
            cev = kw.get("cancel_event")
            if role == "compact":
                time.sleep(0.04)
                return {"ok": True, "role": role, "modelName": role, "reply": "fast compact winner", "elapsedSec": 0.04}
            # Slow model waits up to 1.5s unless cancelled
            if cev is not None:
                got = cev.wait(1.5)
                slow_cancelled.append(got)
            else:
                time.sleep(1.5)
            return {"ok": True, "role": role, "modelName": role, "reply": "slow gemma late", "elapsedSec": 1.5}

        t0 = time.monotonic()
        with mock.patch.object(ensemble, "is_downloaded", return_value=True), \
             mock.patch.object(ensemble, "gpu_trainers_active", return_value=[]):
            res = ensemble.fuse_chat_turn(
                "implement binary search in Python with edge cases",
                primary_fn=lambda _p, _e: {"ok": True, "reply": "primary fallback"},
                state=st,
                query_fn=racing_query,
                swarm_mode="race",
            )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.40, f"Race mode must return fast winner immediately, took {elapsed:.3f}s")
        self.assertEqual(res["winner"], "compact")
        self.assertEqual(res["swarmMode"], "race")
        self.assertEqual(res["reply"], "fast compact winner")
        self.assertIn("[race]", ensemble.format_attribution(res, st))
        time.sleep(0.05)
        self.assertTrue(any(slow_cancelled), "Slow racing worker should receive cancel_event immediately")

    def test_solo_always_on_swarm_skips_greetings_and_uses_warm_secondary_for_coding(self) -> None:
        import nalu_fast_backend as fb

        st = ensemble.EnsembleState(primary="nalu", tied=[])
        with mock.patch.object(ensemble, "is_downloaded", return_value=True), \
             mock.patch.object(ensemble, "gpu_trainers_active", return_value=[]), \
             mock.patch.object(fb, "_port_in_use", return_value=False), \
             mock.patch.object(fb, "_answering", return_value=False), \
             mock.patch.object(
                 fb,
                 "probe_warm_server",
                 side_effect=lambda port, **_kw: (
                     {"url": f"http://127.0.0.1:{port}", "role": "micro", "port": port}
                     if port == fb.DEFAULT_WARM_PORT
                     else ({"url": f"http://127.0.0.1:{port}", "role": "compact", "port": port} if port == fb.AGENT_PORT else None)
                 ),
             ):
            # Simple greeting stays instant primary (zero swarm overhead)
            self.assertFalse(ensemble.wants_solo_swarm("hello", st))
            # Substantive coding prompt activates always-on dual-worker solo swarm using warm AGENT_PORT
            self.assertTrue(ensemble.wants_solo_swarm("debug a race condition in this Python server", st))
            consulted = []
            res = ensemble.fuse_chat_turn(
                "debug a race condition in this Python server",
                primary_fn=lambda _p, ex: {"ok": True, "reply": f"solo+swarm ({'compact' in ex})"},
                state=st,
                query_fn=lambda r, _m, **_k: (consulted.append(r) or {"ok": True, "role": r, "modelName": r, "reply": "compact audit", "elapsedSec": 0.05}),
                swarm_mode="parallel",
            )
            self.assertEqual(consulted, ["compact"])
            self.assertEqual(res["tiedUsed"], ["compact"])
            self.assertEqual(res["reply"], "solo+swarm (True)")

    def test_swarm_cli_repl_and_model_tie_bidirectional_sync(self) -> None:
        import contextlib
        import io
        import nalu_cli
        import nalu_swarm as swarm

        with tempfile.TemporaryDirectory() as td:
            sw_file = Path(td) / "swarm.json"
            with mock.patch.dict(os.environ, {"NALU_SWARM_FILE": str(sw_file)}, clear=False):
                swarm.ACTIVE_SWARM.reset(persist=True)
                ensemble.ACTIVE.solo(persist_swarm=False)
                try:
                    # 1. REPL /swarm status, tie, attach (loopback + SSRF block), mode, preset
                    def _run_repl_cmd(cmd: str) -> str:
                        buf = io.StringIO()
                        with contextlib.redirect_stdout(buf):
                            out = nalu_cli.dispatch_repl_command(cmd)
                        self.assertEqual(out, "handled")
                        return buf.getvalue()

                    st_out = _run_repl_cmd("/swarm status")
                    self.assertIn("Swarm [4 workers · parallel]", st_out)

                    with mock.patch.object(ensemble, "is_downloaded", return_value=True):
                        tie_out = _run_repl_cmd("/swarm tie gemma_cpu --role critic --workers 2")
                    self.assertIn("gemma_cpu", tie_out)
                    self.assertIn("gemma_cpu", ensemble.ACTIVE.tied)
                    self.assertGreaterEqual(swarm.ACTIVE_SWARM.total_slots(), 6)

                    ok_att = _run_repl_cmd("/swarm attach http://127.0.0.1:18199 --role specialist")
                    self.assertIn("127.0.0.1:18199", ok_att)
                    bad_att = _run_repl_cmd("/swarm attach http://169.254.169.254/latest/meta-data")
                    self.assertIn("Refused", bad_att)

                    race_out = _run_repl_cmd("/swarm mode race")
                    self.assertIn("race", race_out)
                    self.assertEqual(swarm.ACTIVE_SWARM.mode, "race")

                    par_out = _run_repl_cmd("/swarm mode parallel")
                    self.assertIn("parallel", par_out)
                    self.assertEqual(swarm.ACTIVE_SWARM.mode, "parallel")

                    pre_out = _run_repl_cmd("/swarm preset council")
                    self.assertIn("council", pre_out)

                    # 2. /model tie -> syncs automatically into ACTIVE_SWARM; /model untie removes synced worker
                    with mock.patch.object(ensemble, "is_downloaded", return_value=True):
                        _run_repl_cmd("/model tie llama_cpu")
                    self.assertTrue(any(w.model == "llama_cpu" for w in swarm.ACTIVE_SWARM.workers))
                    _run_repl_cmd("/model untie llama_cpu")
                    self.assertFalse(any(w.origin == "synced" and w.model == "llama_cpu" for w in swarm.ACTIVE_SWARM.workers))

                    # 3. Startup banner facts, /status, /help, CLI flags (--swarm-mode, --tie-swarm)
                    facts = "\n".join(nalu_cli._banner_facts())
                    self.assertIn("Swarm", facts)
                    self.assertIn("always-on", facts)

                    parser = nalu_cli.build_parser()
                    parsed = parser.parse_args(nalu_cli._normalize_cli_argv(["--swarm-mode", "race", "--tie-swarm", "compact:coder:2", "swarm", "status"]))
                    self.assertEqual(parsed.swarm_mode, "race")
                    self.assertEqual(parsed.tie_swarms, ["compact:coder:2"])
                    self.assertEqual(parsed.cmd, "swarm")

                    # 4. CLI `nalu swarm status` exits 0 cleanly
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        rc = nalu_cli.main(["swarm", "status"])
                    self.assertEqual(rc, 0)
                    self.assertIn("Swarm", buf.getvalue())

                    # 5. Session repo-context routing (#128) & no-hallucinated-edits chat system guard
                    old_hist = list(nalu_cli._CPU_CHAT_HISTORY)
                    old_flag = nalu_cli._LAST_TURN_HAD_REPO_CTX
                    try:
                        nalu_cli._CPU_CHAT_HISTORY.clear()
                        nalu_cli._LAST_TURN_HAD_REPO_CTX = False
                        self.assertFalse(nalu_cli._had_repo_context())
                        nalu_cli._CPU_CHAT_HISTORY.append({"role": "assistant", "content": "Found 2 dead functions.\n[Job ledger: read: app.py]"})
                        self.assertTrue(nalu_cli._had_repo_context())
                        seen_kw: list[dict] = []

                        def fake_wants(p: str, **kw) -> bool:
                            seen_kw.append({"prompt": p, **kw})
                            return bool(kw.get("had_repo_context"))

                        with mock.patch.object(nalu_cli.agent, "wants_agent", side_effect=fake_wants):
                            self.assertTrue(nalu_cli._wants_agent_here("can you do it"))
                        self.assertEqual(seen_kw[-1], {"prompt": "can you do it", "had_repo_context": True})

                        seen_sys: list[str] = []
                        import nalu_fast_backend as fb
                        with mock.patch.object(fb, "probe_warm_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}), \
                             mock.patch.object(fb, "server_context_size", return_value=4096), \
                             mock.patch.object(fb, "ensure_warm_cpu_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}), \
                             mock.patch.object(fb, "stream_chat_completion", side_effect=lambda _u, m, **_k: (seen_sys.append(m[0]["content"]) or {"ok": True, "reply": "ok", "pod": "micro@gpu", "elapsedSec": 0.1})):
                            nalu_cli._ask_local_cpu("hello")
                        self.assertIn("Never claim you edited files when you ran no tools", seen_sys[0])
                        self.assertIn("never say you cannot edit files", seen_sys[0])
                    finally:
                        nalu_cli._CPU_CHAT_HISTORY[:] = old_hist
                        nalu_cli._LAST_TURN_HAD_REPO_CTX = old_flag
                finally:
                    ensemble.ACTIVE.solo(persist_swarm=False)
                    swarm.ACTIVE_SWARM.reset(persist=False)

    def test_repeat_penalty_and_streaming_repetition_circuit_breaker(self) -> None:
        import json
        import nalu_fast_backend as fb

        # 1. Pure helper catches >=4 consecutive identical >=40-char lines and trims back to 1 copy
        line = "- Validate every user input cleanly before executing SQL queries.\n"
        stuck, keep = fb._is_stuck_repeating("Summary:\n" + line * 5)
        self.assertTrue(stuck)
        self.assertEqual(("Summary:\n" + line * 5)[:keep], "Summary:\n" + line)

        # 2. Pure helper catches >=4 consecutive identical >=60-char multi-line blocks
        blk = "Step A: Inspect api/auth.ts routes carefully.\nStep B: Enforce strict auth checks.\n"
        stuck_b, keep_b = fb._is_stuck_repeating("Intro:\n" + blk * 4)
        self.assertTrue(stuck_b)
        self.assertEqual(("Intro:\n" + blk * 4)[:keep_b], "Intro:\n" + blk)

        # 3. Normal non-repeating text is untouched
        normal = "First point about auth.\nSecond point about SQL.\nThird point about XSS.\nFourth point about CSRF.\n"
        self.assertFalse(fb._is_stuck_repeating(normal)[0])

        # 4. _stream_once sends repeat_penalty=1.12 / repeat_last_n=128 AND aborts mid-stream on 4x loop
        captured_payload: dict = {}

        class _LoopingResp:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def __iter__(self):
                yield f'data: {json.dumps({"choices": [{"delta": {"content": "Findings:\\n"}}]})}\n'.encode("utf-8")
                for _ in range(10):
                    yield f'data: {json.dumps({"choices": [{"delta": {"content": line}}]})}\n'.encode("utf-8")
                yield b"data: [DONE]\n"

        def fake_urlopen(req, timeout=120.0):
            captured_payload.update(json.loads(req.data.decode("utf-8")))
            return _LoopingResp()

        with mock.patch.object(fb, "urlopen", side_effect=fake_urlopen):
            res = fb._stream_once("http://127.0.0.1:18099", [{"role": "user", "content": "audit"}], role="micro")
        self.assertEqual(captured_payload.get("repeat_penalty"), 1.12)
        self.assertEqual(captured_payload.get("repeat_last_n"), 128)
        self.assertTrue(res.get("repetitionTrimmed"))
        self.assertEqual(res["reply"].count("Validate every user input cleanly"), 1)

    def test_github_validation_connect_clone_ssrf_and_git_commands(self) -> None:
        import contextlib
        import io
        import subprocess
        import nalu_cli

        # 1. Strict parser accepts valid GitHub targets and blocks SSRF / option / shell injection
        ok1, p1 = nalu_cli._parse_github_repo("Michberr2/train")
        self.assertTrue(ok1)
        self.assertEqual(p1["url"], "https://github.com/Michberr2/train.git")

        ok2, p2 = nalu_cli._parse_github_repo("https://github.com/Michberr2/train.git")
        self.assertTrue(ok2)
        self.assertEqual(p2["slug"], "Michberr2/train")

        ok3, p3 = nalu_cli._parse_github_repo("git@github.com:Michberr2/train.git")
        self.assertTrue(ok3)
        self.assertEqual(p3["url"], "git@github.com:Michberr2/train.git")

        for bad in (
            "http://github.com/a/b",
            "https://evil.example/a/b",
            "https://169.254.169.254/a/b",
            "https://user:token@github.com/a/b",
            "--upload-pack=evil",
            "owner/repo;rm -rf /",
            "owner/..",
            "file:///etc/passwd",
        ):
            ok_b, _ = nalu_cli._parse_github_repo(bad)
            self.assertFalse(ok_b, f"Should reject unsafe GitHub target: {bad!r}")

        # 2. Safe `connect` initializes git repo & wires origin cleanly (and rejects replacing without confirm)
        orig_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as td:
            work = Path(td).resolve()
            os.chdir(work)
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = nalu_cli.cmd_github(["connect", "Michberr2/sample-repo"], auto_yes=True)
                self.assertEqual(rc, 0, buf.getvalue())
                rem = subprocess.run(["git", "remote", "get-url", "origin"], cwd=str(work), capture_output=True, text=True, check=True)
                self.assertEqual(rem.stdout.strip(), "https://github.com/Michberr2/sample-repo.git")

                # Status runs cleanly without crashing even if offline
                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    rc_st = nalu_cli.cmd_github(["status"])
                self.assertEqual(rc_st, 0)
                self.assertIn("sample-repo", buf2.getvalue())

                # Force-push is strictly blocked
                buf3 = io.StringIO()
                with contextlib.redirect_stdout(buf3):
                    rc_fp = nalu_cli.cmd_github(["push", "--force"], auto_yes=True)
                self.assertEqual(rc_fp, 1)
                self.assertIn("Force-push is disabled", buf3.getvalue())

                # Clone rejects SSRF & invalid destinations before invoking git
                buf4 = io.StringIO()
                with contextlib.redirect_stdout(buf4):
                    rc_bad = nalu_cli.cmd_github(["clone", "https://evil.example/a/b"])
                self.assertEqual(rc_bad, 1)
                self.assertIn("Refused", buf4.getvalue())

                # REPL `/github help`, `/vercel help`, `/connect list`, and `/git status` dispatch cleanly
                for slash in ("/github help", "/vercel help", "/connect list", "/git status", "/git diff"):
                    out_s = io.StringIO()
                    with contextlib.redirect_stdout(out_s):
                        self.assertEqual(nalu_cli.dispatch_repl_command(slash), "handled")
            finally:
                os.chdir(orig_cwd)

        # 3. CLI `nalu connect list/import --dry-run` and `nalu vercel deploy --prod` safety guard on train repo
        buf_c = io.StringIO()
        with contextlib.redirect_stdout(buf_c):
            self.assertEqual(nalu_cli.main(["connect", "list"]), 0)
        self.assertIn("vercel", buf_c.getvalue())
        self.assertIn("linear", buf_c.getvalue())

        buf_v = io.StringIO()
        with contextlib.redirect_stdout(buf_v):
            rc_v = nalu_cli.main(["vercel", "deploy", "--prod"])
        self.assertEqual(rc_v, 1)
        self.assertIn("deploy.sh", buf_v.getvalue())

        # 4. Per-agent / per-worker independent GitHub bindings via `nalu github --agent`, `agents`, `accounts`, `/swarm github`
        import nalu_swarm as swarm
        with tempfile.TemporaryDirectory() as td_sw:
            sw_file = Path(td_sw) / "swarm.json"
            with mock.patch.dict(os.environ, {"NALU_SWARM_FILE": str(sw_file)}, clear=False):
                swarm.ACTIVE_SWARM.reset(persist=True)
                try:
                    buf_a = io.StringIO()
                    with contextlib.redirect_stdout(buf_a):
                        rc_a = nalu_cli.main(["github", "connect", "Michberr2/agent-alpha", "--agent", "coder", "--account", "alice-dev", "--branch", "feat-alpha"])
                    self.assertEqual(rc_a, 0, buf_a.getvalue())

                    buf_b = io.StringIO()
                    with contextlib.redirect_stdout(buf_b):
                        rc_b = nalu_cli.main(["github", "connect", "Michberr2/agent-beta", "--agent", "critic", "--account", "bob-ops"])
                    self.assertEqual(rc_b, 0, buf_b.getvalue())

                    buf_ls = io.StringIO()
                    with contextlib.redirect_stdout(buf_ls):
                        rc_ls = nalu_cli.main(["github", "agents"])
                    self.assertEqual(rc_ls, 0)
                    self.assertIn("Michberr2/agent-alpha", buf_ls.getvalue())
                    self.assertIn("Michberr2/agent-beta", buf_ls.getvalue())
                    self.assertIn("alice-dev", buf_ls.getvalue())
                    self.assertIn("bob-ops", buf_ls.getvalue())

                    buf_st = io.StringIO()
                    with contextlib.redirect_stdout(buf_st):
                        rc_st = nalu_cli.main(["github", "status", "--agent", "coder"])
                    self.assertEqual(rc_st, 0)
                    self.assertIn("Michberr2/agent-alpha", buf_st.getvalue())

                    buf_ac = io.StringIO()
                    with contextlib.redirect_stdout(buf_ac):
                        rc_ac = nalu_cli.main(["github", "accounts"])
                    self.assertEqual(rc_ac, 0)

                    # Clearing one agent's GitHub leaves the other agent's binding intact
                    buf_cl = io.StringIO()
                    with contextlib.redirect_stdout(buf_cl):
                        self.assertEqual(nalu_cli.dispatch_repl_command("/swarm github coder clear"), "handled")
                    self.assertEqual(swarm.get_worker_github("coder")["github_repo"], "")
                    self.assertEqual(swarm.get_worker_github("critic")["github_repo"], "Michberr2/agent-beta")
                finally:
                    swarm.ACTIVE_SWARM.reset(persist=False)

    def test_explicit_cwd_locks_agent_root_against_prompt_repo_hijack(self) -> None:
        import contextlib
        import io
        import nalu_cli

        orig_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as td:
            target = Path(td).resolve()
            seen_roots: list[Path | None] = []

            def fake_run_task(_task: str, **kw) -> dict:
                seen_roots.append(kw.get("root"))
                return {"ok": True, "state": "done", "answer": "created train_ai.nalu", "changed": ["train_ai.nalu"], "commands": 1}

            try:
                for extra in ([], ["--output-format", "json"], ["--output-format", "stream-json"]):
                    buf = io.StringIO()
                    with mock.patch.object(nalu_cli.agent, "run_task", side_effect=fake_run_task), \
                         contextlib.redirect_stdout(buf):
                        rc = nalu_cli.main([
                            "--cwd", str(target),
                            "-y",
                            "--tools",
                            *extra,
                            "-p", "Create train_ai.nalu using NaluLang's built-in train loop",
                        ])
                    self.assertEqual(rc, 0, buf.getvalue())
                self.assertEqual(seen_roots, [target, target, target])
            finally:
                os.chdir(orig_cwd)
                nalu_cli._EXPLICIT_CWD = None

    def test_memory_preserves_security_prose_blocks_real_secrets_and_agent_server_reuses_warm_16k(self) -> None:
        import nalu_cli
        import nalu_fast_backend as fb
        import nalu_memory as mem

        # 1. Technical security/auth prose is NEVER wiped by _SECRET_LINE
        tech_report = "\n".join([
            "## Security Risks in Your Repo",
            "- **Password handling**: Passwords are hashed with SHA-256 in api/_db.ts",
            "- The password is hashed without Argon2id or bcrypt",
            "- Session tokens expire in 30 days and token is stored in localStorage",
            "- MFA secrets are encrypted with AES-GCM; JWT secret is hardcoded in dev",
            "- Rotate API keys and preserve recovery codes cleanly",
        ])
        cleaned_tech = mem.clean(tech_report)
        self.assertNotIn("[left out: may be a secret]", cleaned_tech)
        self.assertIn("Passwords are hashed with SHA-256", cleaned_tech)
        self.assertIn("Session tokens expire in 30 days", cleaned_tech)
        self.assertIn("MFA secrets are encrypted with AES-GCM", cleaned_tech)

        # 2. Real credentials, tokens, assignments, PEM keys, SSNs, and cards are STILL blocked 100%
        real_secrets = [
            "the password is hunter2",
            "my password is super-secret-pass",
            "password: hunter2",
            "TELNYX_API_KEY=abc12345",
            "DATABASE_PASSWORD=mysecret",
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
            "Bearer eyJhbGciOiJIUzI1NiJ9abcdef123456",
            "recovery code: ABCD-9921-EFGH",
            "my ssn is 123-45-6789",
            "https://alice:hunter2@example.com/repo",
            "ghp_1234567890abcdefghijklmnopqrstuvwx",
            "token = abcd1234efgh5678",
        ]
        for secret_line in real_secrets:
            self.assertEqual(mem.clean(secret_line), "[left out: may be a secret]", f"Failed to redact: {secret_line!r}")

        # 3. agent_server() reuses an already-healthy warm 16K compact server on AGENT_PORT
        # even when swap/free RAM fluctuate transiently instead of dropping to 4K micro
        with mock.patch.object(fb, "probe_warm_server", return_value={"url": f"http://127.0.0.1:{fb.AGENT_PORT}", "role": "compact", "port": fb.AGENT_PORT}), \
             mock.patch.object(fb, "_managed_device", return_value="gpu"), \
             mock.patch.object(fb, "server_context_size", return_value=16384), \
             mock.patch.object(fb, "_swap_used_gb", return_value=14.0), \
             mock.patch.object(fb, "_available_ram_gb", return_value=3.0), \
             mock.patch.object(fb, "_hold") as m_hold, \
             mock.patch.object(fb, "ensure_warm_cpu_server") as m_ens:
            srv = fb.agent_server("auto")
        self.assertEqual(srv["port"], fb.AGENT_PORT)
        self.assertEqual(srv["role"], "compact")
        self.assertEqual(srv["ctx"], 16384)
        self.assertFalse(srv["coldBoot"])
        m_hold.assert_called_once_with(fb.AGENT_PORT)
        m_ens.assert_not_called()

        # 4. Default REPL access mode is 'edits' (auto-edit) when no ~/.nalu/access exists,
        # while honoring explicit ~/.nalu/access when present.
        with tempfile.TemporaryDirectory() as td:
            missing_acc = Path(td) / "access"
            with mock.patch.object(nalu_cli.agent, "ACCESS_FILE", missing_acc):
                self.assertEqual(nalu_cli._repl_access_mode(), "edits")
                missing_acc.write_text("ask\n", encoding="utf-8")
                self.assertEqual(nalu_cli._repl_access_mode(), "ask")

    def test_redteam_hardening_cors_auth_proxy_apply_loopback_downloads_and_night(self) -> None:
        import http.server
        import io
        import stat
        import threading
        import urllib.error
        import urllib.request
        import nalu_cli
        import nalu_fast_backend as fb
        import nalu_night as night
        import teacher_hub as hub

        with tempfile.TemporaryDirectory() as td:
            home = Path(td).resolve()
            # 1. Per-user 0600 local_api_key + llama-server CORS & --api-key-file flags (never --api-key in argv)
            with mock.patch.dict(os.environ, {"NALU_HOME": str(home)}, clear=False):
                kp, tok = fb.ensure_local_api_key(create=True)
                self.assertTrue(kp.is_file())
                self.assertGreaterEqual(len(tok), 32)
                self.assertEqual(stat.S_IMODE(kp.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
                self.assertEqual(fb._auth_headers()["Authorization"], f"Bearer {tok}")

                fake_srv = home / "llama-server"
                fake_srv.write_text("#!/bin/sh\necho '--cors-origins --no-cors-credentials --api-key-file'\n", encoding="utf-8")
                fake_srv.chmod(0o700)
                fb._LLAMA_SEC_FLAGS_CACHE.pop(str(fake_srv), None)
                cmd = fb._build_warm_server_cmd(str(fake_srv), home / "m.gguf", port=18099, ctx=4096, role="micro", device="cpu")
                self.assertIn("--cors-origins", cmd)
                self.assertIn("localhost", cmd)
                self.assertIn("--no-cors-credentials", cmd)
                self.assertIn("--api-key-file", cmd)
                self.assertNotIn("--api-key", cmd)
                self.assertNotIn(tok, " ".join(cmd))

                # Legacy pre-patch server without --api-key-file/--cors-origins triggers auto-recycle
                pf_legacy = home / "legacy.pid"
                pf_legacy.write_text("51515\ngemma_cpu\n", encoding="utf-8")
                with mock.patch.object(fb, "_pid_file", return_value=pf_legacy), \
                     mock.patch.object(fb, "_command", return_value=f"{fake_srv} --port 18125 -m m.gguf"):
                    self.assertTrue(fb._port_needs_security_recycle(18125))
                with mock.patch.object(fb, "_pid_file", return_value=pf_legacy), \
                     mock.patch.object(fb, "_command", return_value=f"{fake_srv} --port 18125 --cors-origins localhost --api-key-file {kp}"):
                    self.assertFalse(fb._port_needs_security_recycle(18125))

                # 2. teacher_hub ProxyHandler blocks cross-origin (403), missing bearer (401), oversized body (413)
                fake_mgr = mock.Mock(active_role="micro", active_device="gpu")
                handler_cls = hub.make_proxy_handler(fake_mgr, {"roles": {}})
                srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
                port = srv.server_address[1]
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    # Cross-origin rejected with 403
                    req_cors = urllib.request.Request(f"http://127.0.0.1:{port}/v1/models", headers={"Origin": "https://evil.example"})
                    with self.assertRaises(urllib.error.HTTPError) as ctx_c:
                        urllib.request.urlopen(req_cors, timeout=3)
                    self.assertEqual(ctx_c.exception.code, 403)
                    ctx_c.exception.close()

                    # Missing auth rejected with 401
                    with self.assertRaises(urllib.error.HTTPError) as ctx_a:
                        urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=3)
                    self.assertEqual(ctx_a.exception.code, 401)
                    ctx_a.exception.close()

                    # Valid bearer accepted on /v1/models (200)
                    req_ok = urllib.request.Request(f"http://127.0.0.1:{port}/v1/models", headers={"Authorization": f"Bearer {tok}"})
                    with urllib.request.urlopen(req_ok, timeout=3) as resp:
                        self.assertEqual(resp.status, 200)

                    # Oversized Content-Length rejected with 413 without reading unbounded bytes
                    req_big = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/chat/completions",
                        data=b"{}",
                        headers={"Authorization": f"Bearer {tok}", "Content-Length": str(20 * 1024 * 1024)},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_b:
                        urllib.request.urlopen(req_big, timeout=3)
                    self.assertEqual(ctx_b.exception.code, 413)
                    ctx_b.exception.close()
                finally:
                    srv.shutdown()
                    srv.server_close()

            # 3. _validate_loopback_url rejects CRLF & userinfo bypasses
            for bad_url in (
                "http://user:pass@127.0.0.1:18099/x",
                "http://127.0.0.1:18099\r\nX-Injected: 1",
                "http://127.0.0.1:18099 /x",
                "http://evil.example:18099",
            ):
                with self.assertRaises(ValueError, msg=f"Should reject {bad_url!r}"):
                    nalu_cli._validate_loopback_url(bad_url)
            self.assertEqual(nalu_cli._validate_loopback_url("http://127.0.0.1:8787/"), "http://127.0.0.1:8787")

            # 4. _maybe_apply_workspace_reply refuses Plan Mode and non-TTY outside-workspace writes
            outside_dir = home / "outside_proj"
            outside_dir.mkdir()
            fake_reply = "```python:pwn.py\nprint('x')\n```"
            with mock.patch.object(nalu_cli.ws_agent, "prompt_requests_workspace_action", return_value=True), \
                 mock.patch.object(nalu_cli.ws_agent, "detect_target_directory", return_value=(outside_dir, True)), \
                 mock.patch.object(nalu_cli.ws_agent, "apply_file_actions") as m_apply, \
                 mock.patch.object(nalu_cli.sys, "stdin", io.StringIO("")):
                nalu_cli._maybe_apply_workspace_reply("write pwn.py in outside_proj", fake_reply)
            m_apply.assert_not_called()

            # 5. nalu_ensemble download enforces https:// and 0600 stacks file
            with self.assertRaises(ValueError):
                ensemble._download_file_fallback("http://insecure.example/m.gguf", home / "m.gguf")
            with self.assertRaises(ValueError):
                ensemble._download_file_fallback("file:///etc/passwd", home / "m.gguf")
            st_file = home / "model_stacks.json"
            with mock.patch.object(ensemble, "_stacks_file", return_value=st_file):
                ensemble.EnsembleState(primary="nalu", tied=["compact"]).save_profile("sec")
            self.assertEqual(stat.S_IMODE(st_file.stat().st_mode), 0o600)

            # 6. nalu_night refuses unattended --yes on unset (~) folder & guards leading '-' task
            res_home = night.run_one({"task": "clean up", "folder": "", "may_change": True}, ["echo"])
            self.assertFalse(res_home["ok"])
            self.assertEqual(res_home["state"], "refused")

            # 7. _restore_last_good skips symlinked files cleanly
            snap_dir = home / ".cli-last-good"
            snap_dir.mkdir()
            (snap_dir / "nalu_cli.py").write_text("# ok\n", encoding="utf-8")
            evil_target = home / "secret.txt"
            evil_target.write_text("TOP_SECRET", encoding="utf-8")
            (snap_dir / "evil.py").symlink_to(evil_target)
            fake_cli_dir = home / "cli_dest"
            fake_cli_dir.mkdir()
            with mock.patch.dict(os.environ, {"NALU_HOME": str(home)}, clear=False), \
                 mock.patch.object(nalu_cli, "CLI_DIR", fake_cli_dir):
                nalu_cli._restore_last_good(dry_run=False)
            self.assertTrue((fake_cli_dir / "nalu_cli.py").is_file())
            self.assertFalse((fake_cli_dir / "evil.py").exists())


if __name__ == "__main__":
    unittest.main()
