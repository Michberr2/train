#!/usr/bin/env python3
"""Regression tests for tight 4K context budgeting, LiveReply non-anim streaming, diffs, repo map, and multi-lang checks."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

CLI_DIR = Path(__file__).resolve().parents[1]
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

os.environ.setdefault("NALU_MEMORY_FILE", os.path.join(tempfile.mkdtemp(prefix="nalu-ux-mem-"), "m.sqlite"))

import nalu_agent as ag  # noqa: E402
import nalu_code_engine as ce  # noqa: E402
import nalu_ensemble as ens  # noqa: E402
import nalu_harness as harness  # noqa: E402
import nalu_logo as ui  # noqa: E402
import nalu_session as session  # noqa: E402
import nalu_swarm as swarm  # noqa: E402


class TestTight4KContextBudget(unittest.TestCase):
    def test_fit_trims_optional_intro_blocks_and_keeps_two_25_line_reads_intact(self) -> None:
        """On a 4096-ctx primary (room=2796), GROK.md + repo_map + long coding_blueprint must never chop recent small reads."""
        one = ag.Agent.__new__(ag.Agent)
        room = 2796  # 4096 - MAX_TOKENS(1100) - 200; budget = 8388 chars
        grok_md = "From GROK.md:\nAlways run python3 -m unittest tests/test_pricing.py and keep pricing pure.\n" * 4
        repo_map = "\n".join(f"- src/module_{i:02d}.py (40L): def fn_{i}, class Helper_{i}" for i in range(28))
        blueprint = (
            "Engineering blueprint from tied obliterated specialist (compact). "
            "Verify every file path against the real files on disk before editing:\n"
            + ("1. Inspect src/pricing.py line by line and fix tax + discount edge cases cleanly.\n" * 24)
        )
        start = (
            "Today is Friday, January 1, 2027. The current folder is /tmp/repoA.\n"
            f"{grok_md}\n"
            "Task: Fix all bugs in src/pricing.py so tests/test_pricing.py passes, and add a test for zero-price items.\n"
            f"\nRepository outline:\n{repo_map}\n"
            f"\n{blueprint}\n"
        )
        pricing_read = "Result:\n" + "\n".join(f"{i:>4} | def pricing_line_{i}(x): return x + {i}" for i in range(1, 26)) + "\n(end of file: it has 25 lines in all)"
        test_read = "Result:\n" + "\n".join(f"{i:>4} | def test_case_{i}(self): self.assertEqual({i}, {i})" for i in range(1, 26)) + "\n(end of file: it has 25 lines in all)"

        msgs = [
            {"role": "system", "content": ag.SYSTEM},
            {"role": "user", "content": start},
            {"role": "assistant", "content": '{"tool": "read", "path": "src/pricing.py", "from": 1}'},
            {"role": "user", "content": pricing_read},
            {"role": "assistant", "content": '{"tool": "read", "path": "tests/test_pricing.py", "from": 1}'},
            {"role": "user", "content": test_read},
        ]
        # Confirm this input WOULD exceed 8388 chars before _fit()
        self.assertGreater(sum(len(m["content"]) for m in msgs), room * 3)

        one._fit(msgs, room)

        self.assertLessEqual(sum(len(m["content"]) for m in msgs), room * 3)
        # Task and GROK.md rules stay intact while optional intro blocks yielded space
        self.assertIn("GROK.md", msgs[1]["content"])
        self.assertIn("Task: Fix all bugs in src/pricing.py", msgs[1]["content"])
        # BOTH 25-line file reads MUST remain 100% intact with zero "read on from there" chopping!
        self.assertEqual(msgs[3]["content"], pricing_read)
        self.assertEqual(msgs[5]["content"], test_read)
        self.assertNotIn("read on from there", msgs[3]["content"])
        self.assertNotIn("read on from there", msgs[5]["content"])

    def test_agent_run_4k_ctx_with_grok_md_and_long_blueprint_keeps_reads_whole(self) -> None:
        """End-to-end Agent.run() on simulated 4K context with GROK.md + tied blueprint preserves full file reads."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "GROK.md").write_text("Run python3 -m unittest tests/test_pricing.py after every change.\n", encoding="utf-8")
            (root / "src").mkdir()
            (root / "tests").mkdir()
            pricing_src = "\n".join(
                ["def price_item(amount, tax_rate=0.1):"]
                + [f"    # pricing detail line {i}" for i in range(1, 22)]
                + ["    if amount <= 0:", "        return 0.0", "    return round(amount * (1 - tax_rate), 2)", ""]
            )
            test_src = "\n".join(
                ["import unittest", "from src.pricing import price_item", "", "class TestPricing(unittest.TestCase):"]
                + [f"    # test note line {i}" for i in range(1, 18)]
                + ["    def test_basic(self):", "        self.assertEqual(price_item(100, 0.1), 110.0)", ""]
            )
            (root / "src" / "__init__.py").write_text("", encoding="utf-8")
            (root / "src" / "pricing.py").write_text(pricing_src, encoding="utf-8")
            (root / "tests" / "test_pricing.py").write_text(test_src, encoding="utf-8")

            st = ens.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")

            def fake_consult(role: str, msgs: list, **_kw) -> dict:
                sys_txt = str(msgs[0].get("content", "")).lower()
                if "adversarial" in sys_txt:
                    return {"ok": True, "role": role, "reply": "PASS: tax formula fixed and tests pass.", "elapsedSec": 0.1, "device": "cpu"}
                return {
                    "ok": True,
                    "role": role,
                    "reply": "Detailed blueprint:\n" + ("1. Fix src/pricing.py tax sign from (1 - tax_rate) to (1 + tax_rate) and verify zero-price items.\n" * 25),
                    "elapsedSec": 0.1,
                    "device": "cpu",
                }

            seen_msgs: list[list[dict]] = []
            steps = iter([
                json.dumps({"tool": "read", "path": "src/pricing.py", "from": 1}),
                json.dumps({"tool": "read", "path": "tests/test_pricing.py", "from": 1}),
                json.dumps({"tool": "edit", "path": "src/pricing.py", "old": "return round(amount * (1 - tax_rate), 2)", "new": "return round(amount * (1 + tax_rate), 2)"}),
                json.dumps({"tool": "run", "command": f"{sys.executable} -m unittest tests/test_pricing.py"}),
                json.dumps({"tool": "answer", "text": "Fixed tax calculation in src/pricing.py and verified tests pass."}),
            ])

            def fake_think(_url, msgs, **_kw) -> dict:
                seen_msgs.append([dict(m) for m in msgs])
                return {"ok": True, "reply": next(steps)}

            bot = ag.Agent(
                root,
                yes=True,
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"},
                think=fake_think,
                backup_dir=root / ".bk",
                ensemble=st,
                consult_fn=fake_consult,
            )
            with mock.patch.object(ag, "_context_size", return_value=4096), contextlib.redirect_stdout(io.StringIO()):
                res = bot.run("Fix all bugs in src/pricing.py so tests/test_pricing.py passes.")

            self.assertTrue(res["ok"], res)
            self.assertEqual(res["changed"], ["src/pricing.py"])
            # After reading BOTH files, step 3 must see BOTH complete files (not chopped to 500 chars!)
            step3_text = "\n".join(m["content"] for m in seen_msgs[2])
            self.assertIn("return round(amount * (1 - tax_rate), 2)", step3_text)
            self.assertIn("self.assertEqual(price_item(100, 0.1), 110.0)", step3_text)
            self.assertNotIn("read on from there", step3_text)
            # Total prompt sent on every step stayed within the 4K context budget
            for snap in seen_msgs:
                self.assertLessEqual(sum(len(m["content"]) for m in snap), 2796 * 3)

    def test_fit_drops_old_step_stubs_at_step_14_and_keeps_1300_char_read_whole(self) -> None:
        """At Step 14 on a 4K context (room=2796, budget=8388), old stub pairs drop so a 1300-char Read() stays 100% intact."""
        one = ag.Agent.__new__(ag.Agent)
        room = 2796  # budget = 8388
        start = (
            "Today is Friday, January 1, 2027. The current folder is /tmp/repoA.\n"
            "From GROK.md:\nRun python3 -m unittest tests/test_pricing.py.\n"
            "Task: Fix all bugs in src/pricing.py so tests/test_pricing.py passes, and add a test for zero-price items.\n"
            "\nRepository outline:\n- src/pricing.py (22L): def apply_discount, def subtotal\n- tests/test_pricing.py (18L)\n"
            "\nEngineering blueprint from tied obliterated specialist (compact):\n1. Fix discount and subtotal.\n"
        )
        msgs = [{"role": "system", "content": ag.SYSTEM}, {"role": "user", "content": start}]
        # Simulate 13 earlier tool steps (~175+ chars each even as stubs -> 2,300+ chars of dead stubs)
        for step in range(1, 14):
            msgs.append({"role": "assistant", "content": json.dumps({"tool": "run", "command": f"python3 -m unittest step_{step}"})})
            msgs.append({"role": "user", "content": f"Result:\nExit code 1.\nStep {step} failure trace: " + ("x" * 240)})
        # Latest Read() of 22-line src/pricing.py (~1,320 chars) including line 21 `total += price`
        latest_read = (
            "Result:\n"
            + "\n".join(f"{i:>4} | # line {i:02d} of src/pricing.py pricing calculation code here" for i in range(1, 21))
            + "\n  21 |     total += price\n  22 |     return round(total, 2)\n(end of file: it has 22 lines in all)"
        )
        self.assertGreater(len(latest_read), 1250)
        msgs.append({"role": "assistant", "content": '{"tool": "read", "path": "src/pricing.py", "from": 1}'})
        msgs.append({"role": "user", "content": latest_read})

        self.assertGreater(sum(len(m["content"]) for m in msgs), room * 3)
        one._fit(msgs, room)

        self.assertLessEqual(sum(len(m["content"]) for m in msgs), room * 3)
        # Alternating chat roles preserved cleanly after dropping old pairs
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["role"], "user")
        for idx in range(2, len(msgs), 2):
            self.assertEqual(msgs[idx]["role"], "assistant")
            self.assertEqual(msgs[idx + 1]["role"], "user")
        # Latest 1,300+ char Read() MUST be 100% untruncated, including line 21!
        self.assertEqual(msgs[-1]["content"], latest_read)
        self.assertIn("21 |     total += price", msgs[-1]["content"])
        self.assertNotIn("cut to save room", msgs[-1]["content"])

    def test_post_edit_first_test_failure_escalates_with_full_small_file_context(self) -> None:
        """When tied models are active and a post-edit test fails, escalate on the 1st failure with full edited file context."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "src").mkdir()
            pricing = root / "src" / "pricing.py"
            pricing.write_text(
                "def apply_discount(price, pct):\n    return price * (1 + pct / 100)\n\n"
                "def subtotal(items):\n    total = 0.0\n    for price, qty in items:\n        total += price\n    return total\n",
                encoding="utf-8",
            )
            st = ens.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
            seen_file_ctx: list[str] = []

            def fake_esc(task, cmd, out, file_context="", **_kw):
                seen_file_ctx.append(file_context)
                return "\n\nRoot-cause diagnosis from tied specialist (compact):\nLine 7: change `total += price` to `total += price * qty`."

            bot = ag.Agent(root, yes=True, backup_dir=root / ".bk", ensemble=st)
            with contextlib.redirect_stdout(io.StringIO()):
                bot.do_edit({"path": "src/pricing.py", "old": "1 + pct / 100", "new": "1 - pct / 100"})
                with mock.patch.object(ens, "escalate_failure", side_effect=fake_esc) as m_esc:
                    # 1st post-edit test failure escalates immediately and receives line 7 (`total += price`)
                    hint = bot._same_failure("python3 -m unittest tests/test_pricing.py", False, "AssertionError: 13.5 != 36.0\n")
                    self.assertIn("total += price * qty", hint)
                    self.assertIn("compact", bot._consulted_models)
                    self.assertEqual(m_esc.call_count, 1)
                    self.assertTrue(seen_file_ctx and "total += price" in seen_file_ctx[0], seen_file_ctx)
                    # Same failure a 2nd time does NOT redundantly re-call escalate_failure
                    hint2 = bot._same_failure("python3 -m unittest tests/test_pricing.py", False, "AssertionError: 13.5 != 36.0\n")
                    self.assertIn("exactly the failure from the last time", hint2)
                    self.assertEqual(m_esc.call_count, 1)

    def test_connect_default_upgrades_to_stronger_tied_cpu_specialist_and_keeps_solo_on_primary(self) -> None:
        """In auto/architect/council/direct mode, tied stronger CPU-safe specialist runs on AGENT_PORT; solo & verify stay on primary."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            # 1. Solo mode stays on backend.agent_server
            solo_st = ens.EnsembleState(primary="nalu", tied=[], mode="auto")
            bot_solo = ag.Agent(root, yes=True, backup_dir=root / ".bk", ensemble=solo_st)
            with mock.patch.object(ag.backend, "agent_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}) as m_primary:
                srv = bot_solo._connect_default("auto")
                self.assertEqual(srv["role"], "micro")
                m_primary.assert_called_once_with("auto")

            # 2. Verify-only mode stays on primary
            ver_st = ens.EnsembleState(primary="nalu", tied=["compact"], mode="verify")
            bot_ver = ag.Agent(root, yes=True, backup_dir=root / ".bk", ensemble=ver_st)
            with mock.patch.object(ag.backend, "agent_server", return_value={"url": "http://127.0.0.1:18099", "role": "micro", "port": 18099}) as m_primary:
                srv = bot_ver._connect_default("auto")
                self.assertEqual(srv["role"], "micro")
                m_primary.assert_called_once_with("auto")

            # 3. Auto mode with tied stronger CPU-safe coding model (compact, rank 8 > micro rank 6) upgrades to AGENT_PORT
            tied_st = ens.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
            bot_tied = ag.Agent(root, yes=True, backup_dir=root / ".bk", ensemble=tied_st)
            fake_reg = {
                "roles": {
                    "micro": {"codingRank": 6, "cpuSafeDuringGpuTraining": True},
                    "compact": {"codingRank": 8, "cpuSafeDuringGpuTraining": True, "tags": ["coding"]},
                    "gemma_cpu": {"codingRank": 7, "cpuSafeDuringGpuTraining": True, "tags": ["review"]},
                }
            }
            with mock.patch.object(ens, "load_registry", return_value=fake_reg), \
                 mock.patch.object(ens, "usable_tied_roles", return_value=(["compact", "gemma_cpu"], [])), \
                 mock.patch.object(ens, "assign_coding_roles", return_value={"architect": "compact", "reviewer": "gemma_cpu", "all": ["compact", "gemma_cpu"]}), \
                 mock.patch.object(ag.backend, "ensure_warm_cpu_server", return_value={"url": "http://127.0.0.1:18117", "role": "compact", "port": ag.backend.AGENT_PORT}) as m_warm, \
                 mock.patch.object(ag.backend, "_hold") as m_hold:
                srv = bot_tied._connect_default("auto")
                self.assertEqual(srv["role"], "compact")
                m_warm.assert_called_once_with("compact", port=ag.backend.AGENT_PORT)
                m_hold.assert_called_once_with(ag.backend.AGENT_PORT)
                self.assertIn("compact", bot_tied._consulted_models)

    def test_defer_confirmation_pushed_back_and_audit_issue_resets_seen_with_file_context(self) -> None:
        """Model asking 'Please confirm if you'd like me to add...' is pushed back, and audit_repo_diff receives file_context & resets seen."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "src").mkdir()
            (root / "tests").mkdir()
            (root / "src" / "pricing.py").write_text("def price(x):\n    return x - 1\n", encoding="utf-8")
            (root / "tests" / "test_pricing.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1, 1)\n", encoding="utf-8")
            st = ens.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")

            audit_calls: list[dict] = []

            def fake_audit(task, diff, file_context="", **kw):
                audit_calls.append({"diff": diff, "file_context": file_context})
                return {"ok": False, "skipped": False, "verdict": "ISSUE", "notes": "ISSUE: add zero-price test in tests/test_pricing.py", "role": "gemma_cpu"}

            steps = iter([
                json.dumps({"tool": "edit", "path": "src/pricing.py", "old": "return x - 1", "new": "return x"}),
                json.dumps({"tool": "run", "command": f"{sys.executable} -m unittest tests/test_pricing.py"}),
                # First answer tries to defer adding the requested test -> pushed back by _DEFER_CHANGE_RE
                json.dumps({"tool": "answer", "text": "Fixed pricing.py. Please confirm if you'd like me to add the zero-price test to tests/test_pricing.py."}),
                # Second answer triggers audit_repo_diff -> ISSUE -> resets seen
                json.dumps({"tool": "answer", "text": "Fixed pricing.py."}),
                json.dumps({"tool": "edit", "path": "tests/test_pricing.py", "old": "self.assertEqual(1, 1)", "new": "self.assertEqual(0, 0)"}),
                json.dumps({"tool": "run", "command": f"{sys.executable} -m unittest tests/test_pricing.py"}),
                json.dumps({"tool": "answer", "text": "Fixed pricing.py and added zero-price test."}),
            ])
            heard: list[str] = []

            def fake_think(_url, msgs, **_kw):
                heard.append(msgs[-1]["content"])
                return {"ok": True, "reply": next(steps)}

            bot = ag.Agent(
                root,
                yes=True,
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "compact"},
                think=fake_think,
                backup_dir=root / ".bk",
                ensemble=st,
            )
            with mock.patch.object(ens, "coding_blueprint", return_value=("", [])), \
                 mock.patch.object(ens, "audit_repo_diff", side_effect=fake_audit), \
                 contextlib.redirect_stdout(io.StringIO()):
                res = bot.run("Fix src/pricing.py and add a test for zero-price items in tests/test_pricing.py.")

            self.assertTrue(res["ok"], res)
            self.assertTrue(any("Do not ask for confirmation" in h for h in heard), heard)
            self.assertEqual(len(audit_calls), 1)
            self.assertIn("[Current file src/pricing.py]", audit_calls[0]["file_context"])
            self.assertIn("[Current file tests/test_pricing.py]", audit_calls[0]["file_context"])
            self.assertEqual(sorted(res["changed"]), ["src/pricing.py", "tests/test_pricing.py"])

    def test_node_test_non_test_file_and_masked_or_true_failures_caught(self) -> None:
        """node --test on a source file does not count as passing, and || true never masks test failures."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "src").mkdir()
            (root / "test").mkdir()
            (root / "src" / "slug.mjs").write_text("export function slugify(s) { return s; }\n", encoding="utf-8")
            (root / "test" / "slug.test.mjs").write_text(
                "import test from 'node:test';\n"
                "import assert from 'node:assert/strict';\n"
                "import { slugify } from '../src/slug.mjs';\n"
                "test('slug', () => { assert.equal(slugify('Hello World'), 'hello-world'); });\n",
                encoding="utf-8",
            )
            bot = ag.Agent(root, yes=True, backup_dir=root / ".bk")
            bot.unproven = True
            with contextlib.redirect_stdout(io.StringIO()):
                # 1. `node --test src/slug.mjs` warns, keeps unproven=True, and marks failing
                res1 = bot.do_run({"command": "node --test src/slug.mjs 2>&1 || true"})
                self.assertIn("only imported a source file", res1)
                self.assertIn("Run 'node --test'", res1)
                self.assertTrue(bot.unproven)
                self.assertIn("node --test", bot.failing)

                # 2. `node --test 2>&1 || true` with real test failure is treated as FAILED (exit code 1)
                res2 = bot.do_run({"command": "node --test 2>&1 || true"})
                self.assertIn("masked by '|| true'", res2)
                self.assertIn("Exit code 1.", res2)
                self.assertTrue(bot.failing)

                # 3. After fixing slug.mjs, real `node --test` passes and clears failing!
                (root / "src" / "slug.mjs").write_text(
                    "export function slugify(s) { return s.toLowerCase().trim().replace(/\\s+/g, '-'); }\n",
                    encoding="utf-8",
                )
                res3 = bot.do_run({"command": "node --test"})
                self.assertIn("Exit code 0.", res3)
                self.assertNotIn("only imported a source file", res3)
                self.assertEqual(bot.failing, {})


class TestSessionCompressionAndMemoryAwareness(unittest.TestCase):
    def test_multi_pass_compact_preserves_anchors_and_merges_prior_summary(self) -> None:
        """Multi-pass session.compact() prompts with 5 structured anchors + MERGE instructions and keeps concrete facts."""
        history = [
            {"role": "user", "content": "We are launching Project Orion on port 9442 with a budget of $48,500."},
            {"role": "assistant", "content": "Noted Project Orion on port 9442 with $48,500 budget."},
            {"role": "user", "content": "Also edited billing.py to fix invoice rounding; tests pass. Use concise bullets."},
            {"role": "assistant", "content": "billing.py updated and verified."},
            {"role": "user", "content": "Draft the rollout checklist next."},
            {"role": "assistant", "content": "Checklist drafted."},
            {"role": "user", "content": "Now review deployment latency."},
            {"role": "assistant", "content": "Latency looks good."},
        ]
        prompts: list[str] = []

        def fake_ask(prompt: str) -> str:
            prompts.append(prompt)
            if "PRIOR SUMMARY" in prompt:
                return (
                    "1. User Goal: Launch Project Orion cleanly.\n"
                    "2. Constraints & Facts: Project Orion, port 9442, budget $48,500, concise bullets, staging region us-west-2.\n"
                    "4. Files: billing.py fixed and tests pass; rollout.py reviewed."
                )
            return (
                "1. User Goal: Launch Project Orion cleanly.\n"
                "2. Constraints & Facts: Project Orion, port 9442, budget $48,500, concise bullets.\n"
                "4. Files: billing.py fixed and tests pass."
            )

        # Pass 1: initial compaction
        s1 = session.compact(history, fake_ask, keep_last=2)
        self.assertIn("Project Orion", s1)
        self.assertIn("9442", s1)
        self.assertIn("$48,500", s1)
        self.assertIn("billing.py", s1)
        self.assertIn("User Goal & Perspective", prompts[0])
        self.assertIn("Project Orion", prompts[0])
        self.assertIn("port 9442", prompts[0])
        self.assertIn("$48,500", prompts[0])
        self.assertIn("billing.py", prompts[0])
        self.assertNotIn("PRIOR SUMMARY", prompts[0])

        # Calling compact again with ZERO new turns beyond keep_last does not degrade summary
        self.assertEqual(session.compact(history, fake_ask, keep_last=2), "")
        self.assertEqual(len(prompts), 1)

        # Add more turns and run Pass 2 (repeated compaction)
        history.extend([
            {"role": "user", "content": "Deploy to staging region us-west-2 and check rollout.py."},
            {"role": "assistant", "content": "Checked rollout.py for us-west-2."},
            {"role": "user", "content": "What should we monitor on launch day?"},
            {"role": "assistant", "content": "Monitor 5xx errors and p95 latency."},
            {"role": "user", "content": "Great, keep going."},
            {"role": "assistant", "content": "Ready."},
        ])
        s2 = session.compact(history, fake_ask, keep_last=2)
        self.assertIn("PRIOR SUMMARY", prompts[1])
        self.assertIn("MERGE", prompts[1])
        self.assertIn("Project Orion", prompts[1])
        self.assertIn("rollout.py", prompts[1])
        for fact in ("Project Orion", "9442", "$48,500", "billing.py", "us-west-2"):
            self.assertIn(fact, s2)
        self.assertEqual(history[0]["content"], session.SUMMARY_PREFIX)
        self.assertEqual(history[1]["content"], s2)

    def test_compact_anchor_extractor_never_leaks_secrets(self) -> None:
        fake_key = "sk-" + "live-ABCDEF1234567890XYZ987654"
        text = f"Use Project Orion on port 9442. My key is {fake_key} and password is hunter2."
        anchors = session._extract_compact_anchors(text)
        joined = " ".join(anchors)
        self.assertNotIn("sk-live", joined)
        self.assertNotIn("ABCDEF", joined)
        self.assertNotIn("hunter2", joined)

    def test_run_hook_uses_cross_platform_shell_argv(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, root = Path(td) / "home", Path(td) / "proj"
            home.mkdir()
            root.mkdir()
            (home / "hooks.json").write_text('{"after_edit": "echo ok_hook"}', encoding="utf-8")
            with mock.patch.object(session, "HOME_DIR", home), \
                 mock.patch("nalu_agent_tools.shell_argv", return_value=[sys.executable, "-c", "print('hook-ran')"]) as m_argv:
                res = session.run_hook("after_edit", root, file=root / "a.py")
            m_argv.assert_called_once_with("echo ok_hook")
            self.assertEqual(res, (0, "hook-ran"))

    def test_cross_platform_date_time_formatting_has_no_unix_only_strftime(self) -> None:
        from datetime import datetime, timezone

        # Ensure no Unix-only '%-d' or '%-I' format directives remain in nalu_agent.py
        src = (CLI_DIR / "nalu_agent.py").read_text(encoding="utf-8")
        self.assertNotIn("%-d", src)
        self.assertNotIn("%-I", src)

        dt_am = datetime(2027, 1, 5, 9, 5, tzinfo=timezone.utc)
        dt_mid = datetime(2027, 1, 5, 0, 7, tzinfo=timezone.utc)
        dt_pm = datetime(2027, 1, 5, 13, 45, tzinfo=timezone.utc)
        self.assertEqual(ag._fmt_date(dt_am), "Tuesday, January 5, 2027")
        self.assertEqual(ag._fmt_month_day(dt_am), "January 5, 2027")
        self.assertEqual(ag._fmt_clock(dt_am), "9:05 AM")
        self.assertEqual(ag._fmt_clock(dt_mid), "12:07 AM")
        self.assertEqual(ag._fmt_clock(dt_pm), "1:45 PM")
        self.assertIn("Today is ", ag.today_is())
        self.assertIn("It's ", ag.instant("what time is it?") or "")
        self.assertIn("It's ", ag.instant("what is today's date?") or "")

    def test_agent_passes_recalled_memory_and_compacted_summary_to_blueprint_and_stays_visible(self) -> None:
        """Recalled memory + compacted summary reach coding_blueprint and remain visible in msgs[1] after _fit()."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "GROK.md").write_text("Keep endpoints async.\n", encoding="utf-8")
            (root / "api.py").write_text("def health():\n    return {'ok': False}\n", encoding="utf-8")
            st = ens.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
            bp_inputs: list[str] = []

            def fake_bp(task, repo_map, **_kw):
                bp_inputs.append(repo_map)
                return ("Engineering blueprint from tied obliterated specialist (compact):\n1. Return True in api.py.", ["compact"])

            seen_msgs: list[list[dict]] = []
            steps = iter([
                json.dumps({"tool": "edit", "path": "api.py", "old": "return {'ok': False}", "new": "return {'ok': True}"}),
                json.dumps({"tool": "run", "command": f"{sys.executable} -c 'import api; assert api.health()[\"ok\"]'"}),
                json.dumps({"tool": "answer", "text": "- Fixed health() to return True for FastAPI backend."}),
            ])

            def fake_think(_url, msgs, **_kw):
                seen_msgs.append([dict(m) for m in msgs])
                return {"ok": True, "reply": next(steps)}

            before_compacted = [
                {"role": "user", "content": session.SUMMARY_PREFIX},
                {"role": "assistant", "content": "Project Orion uses port 9442 and budget $48,500."},
                {"role": "user", "content": "t1"},
                {"role": "assistant", "content": "a1"},
                {"role": "user", "content": "t2"},
                {"role": "assistant", "content": "a2"},
            ]
            recalled = "Remembered: primary backend stack is FastAPI with PostgreSQL; prefer concise bullet summaries."
            bot = ag.Agent(
                root,
                yes=True,
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"},
                think=fake_think,
                backup_dir=root / ".bk",
                ensemble=st,
            )
            with mock.patch.object(ag, "_context_size", return_value=4096), \
                 mock.patch.object(ens, "coding_blueprint", side_effect=fake_bp), \
                 mock.patch.object(ens, "audit_repo_diff", return_value={"ok": True, "skipped": False, "verdict": "PASS", "notes": "PASS", "role": "gemma_cpu"}), \
                 contextlib.redirect_stdout(io.StringIO()):
                res = bot.run("Fix api.py so health() returns ok=True", before=before_compacted, notes=recalled)

            self.assertTrue(res["ok"], res)
            self.assertEqual(len(bp_inputs), 1)
            self.assertIn("FastAPI with PostgreSQL", bp_inputs[0])
            self.assertIn("Project Orion", bp_inputs[0])
            self.assertIn("GROK.md", bp_inputs[0])
            # Memory & compacted summary stay visible across every step in msgs[1] within 4K budget
            for snap in seen_msgs:
                self.assertIn("FastAPI with PostgreSQL", snap[1]["content"])
                self.assertIn("Project Orion", snap[1]["content"])
                self.assertLessEqual(sum(len(m["content"]) for m in snap), 2796 * 3)


class TestDirectEditFixAndDeleteRouting(unittest.TestCase):
    def test_wants_agent_routes_direct_edit_fix_delete_in_repo_and_plain_non_git_folder(self) -> None:
        """Direct edit/fix/delete prompts route to Agent in both git repos AND plain non-git folders, without grabbing plain Q&A."""
        with tempfile.TemporaryDirectory() as td:
            plain = Path(td).resolve()
            (plain / "worker.py").write_text("TIMEOUT = 10\ndef legacy_dead_helper():\n    return 1\n", encoding="utf-8")
            old_cwd = os.getcwd()
            os.chdir(plain)
            try:
                for q in (
                    "fix the bug",
                    "delete dead code",
                    "delete unused helper",
                    "remove the old login function",
                    "edit the timeout to 30",
                    "delete temp_notes.py",
                    "fix the code in /tmp/some-folder",
                    f"In {plain}, delete the leftover comment block in worker.py",
                ):
                    self.assertTrue(ag.wants_agent(q), q)
                for q in (
                    "how do I get rid of a cold",
                    "write me a poem",
                    "explain recursion",
                    "What is the capital of France?",
                    "hey, how are you?",
                ):
                    self.assertFalse(ag.wants_agent(q), q)
            finally:
                os.chdir(old_cwd)

    def test_direct_in_place_code_deletion_and_file_delete_in_non_git_folder(self) -> None:
        """Agent deletes dead code via edit(new='') with red '-' diff lines AND deletes files via do_delete in a plain non-git folder."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            trash = root / ".trash"
            bk = root / ".bk"
            worker = root / "worker.py"
            worker.write_text(
                "def compute(x):\n"
                "    return x - 1\n\n"
                "def legacy_dead_helper():\n"
                "    return 999\n",
                encoding="utf-8",
            )
            (root / "test_worker.py").write_text(
                "import unittest\nfrom worker import compute\n"
                "class T(unittest.TestCase):\n"
                "    def test_compute(self):\n"
                "        self.assertEqual(compute(5), 6)\n",
                encoding="utf-8",
            )
            (root / "temp_notes.txt").write_text("scratch\n", encoding="utf-8")

            steps = iter([
                # First try only describing the change -> rejected by _unfinished!
                json.dumps({"tool": "answer", "text": "Change x - 1 to x + 1 and delete legacy_dead_helper."}),
                json.dumps({"tool": "edit", "path": "worker.py", "old": "    return x - 1", "new": "    return x + 1"}),
                # Delete dead code block directly in-place with new=""
                json.dumps({"tool": "edit", "path": "worker.py", "old": "\ndef legacy_dead_helper():\n    return 999\n", "new": ""}),
                json.dumps({"tool": "delete", "path": "temp_notes.txt"}),
                json.dumps({"tool": "run", "command": f"{sys.executable} -m unittest test_worker.py"}),
                json.dumps({"tool": "answer", "text": "Fixed compute(), deleted legacy_dead_helper(), removed temp_notes.txt, and tests pass."}),
            ])
            heard: list[str] = []

            def fake_think(_url, msgs, **_kw):
                heard.append(msgs[-1]["content"])
                return {"ok": True, "reply": next(steps)}

            with mock.patch.dict(os.environ, {"NALU_TRASH": str(trash)}):
                bot = ag.Agent(
                    root,
                    yes=True,
                    ask=lambda _q: "y",
                    connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"},
                    think=fake_think,
                    backup_dir=bk,
                )
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    res = bot.run("Fix the bug in worker.py, delete legacy_dead_helper, and delete temp_notes.txt.")

            self.assertTrue(res["ok"], res)
            self.assertIn("no file was changed", heard[1])
            final_worker = worker.read_text(encoding="utf-8")
            self.assertIn("return x + 1", final_worker)
            self.assertNotIn("legacy_dead_helper", final_worker)
            self.assertFalse((root / "temp_notes.txt").exists())
            self.assertTrue((trash / "temp_notes.txt").is_file())
            rendered = out.getvalue()
            self.assertIn("-def legacy_dead_helper():", rendered)
            self.assertIn("Changes (2 files", rendered)


class TestGrok47P0P1Hardening(unittest.TestCase):
    def test_change_passes_expected_sha256_toctou_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            f = root / "app.py"
            f.write_text("x = 1\n", encoding="utf-8")
            seen_shas: list[str | None] = []
            orig_apply = ce.apply_transactional_edit

            def spy_apply(*args, **kwargs):
                if not kwargs.get("dry_run"):
                    seen_shas.append(kwargs.get("expected_sha256"))
                return orig_apply(*args, **kwargs)

            bot = ag.Agent(root, yes=True, backup_dir=root / ".bk")
            with mock.patch.object(ce, "apply_transactional_edit", side_effect=spy_apply), \
                 contextlib.redirect_stdout(io.StringIO()):
                out = bot.do_edit({"path": "app.py", "old": "x = 1", "new": "x = 2"})
            self.assertTrue(out.startswith("Saved."), out)
            self.assertEqual(len(seen_shas), 1)
            self.assertTrue(seen_shas[0] and len(seen_shas[0]) == 64)

    def test_trash_delete_recorded_and_restored_by_undo_and_rewind(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            bk = root / ".bk"
            trash = root / ".trash"
            f = root / "obsolete.py"
            f.write_text("def old():\n    return 1\n", encoding="utf-8")
            mark = session.edit_mark(bk)
            with mock.patch.dict(os.environ, {"NALU_TRASH": str(trash)}):
                bot = ag.Agent(root, yes=True, ask=lambda _q: "y", backup_dir=bk)
                with contextlib.redirect_stdout(io.StringIO()):
                    msg = bot.do_delete({"path": "obsolete.py"})
            self.assertIn("Moved to the Trash", msg)
            self.assertFalse(f.exists())
            # diff_since shows deleted file diff
            diffs = dict(session.diff_since(mark, bk))
            self.assertIn(str(f), diffs)
            self.assertIn("-def old():", diffs[str(f)])
            # session.rewind (via undo_last_edit) restores the deleted file from Trash!
            rew = session.rewind(mark, bk, ce.undo_last_edit)
            self.assertTrue(rew["ok"], rew)
            self.assertTrue(f.is_file())
            self.assertEqual(f.read_text(encoding="utf-8"), "def old():\n    return 1\n")

    def test_compact_retries_once_when_draft_drops_concrete_anchors(self) -> None:
        history = [
            {"role": "user", "content": "Launch Project Orion on port 9442 with budget $48,500 and fix billing.py."},
            {"role": "assistant", "content": "Got it."},
            {"role": "user", "content": "Keep summaries brief."},
            {"role": "assistant", "content": "Will do."},
            {"role": "user", "content": "Next turn."},
            {"role": "assistant", "content": "Done."},
        ]
        calls: list[str] = []

        def flaky_ask(prompt: str) -> str:
            calls.append(prompt)
            if len(calls) == 1:
                return "1. User Goal: Launch the project and fix a file with brief summaries."  # dropped anchors!
            return "1. User Goal: Launch Project Orion on port 9442 with budget $48,500; fix billing.py."

        summary = session.compact(history, flaky_ask, keep_last=1)
        self.assertEqual(len(calls), 2)
        self.assertIn("dropped these exact facts", calls[1])
        for tok in ("Project Orion", "9442", "$48,500", "billing.py"):
            self.assertIn(tok, summary)

    def test_nested_non_git_code_folder_routes_to_agent_and_clip_keeps_first_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "src" / "nested").mkdir(parents=True)
            (root / "src" / "nested" / "calc.py").write_text("x = 1\n", encoding="utf-8")
            self.assertTrue(ag._has_code_here(root))
            old_cwd = os.getcwd()
            os.chdir(root)
            try:
                self.assertTrue(ag.wants_agent("edit the timeout to 30"))
            finally:
                os.chdir(old_cwd)

        # _clip preserves the first real compiler error in the middle of a long log
        long_log = (
            "\n".join(f"compiling module {i} ..." for i in range(40))
            + "\nsrc/app.ts(12,5): error TS2322: Type 'string' is not assignable to type 'number'.\n"
            + "\n".join(f"secondary noise line {i}" for i in range(120))
        )
        clipped = ag._clip(long_log, 700)
        self.assertIn("error TS2322", clipped)
        self.assertIn("secondary noise line 119", clipped)

    def test_live_n_ctx_raises_max_steps_and_returns_structured_job_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
            steps = iter([
                json.dumps({"tool": "read", "path": "calc.py", "from": 1}),
                json.dumps({"tool": "edit", "path": "calc.py", "old": "a - b", "new": "a + b"}),
                json.dumps({"tool": "run", "command": f"{sys.executable} -c 'import calc; assert calc.add(2, 3) == 5'"}),
                json.dumps({"tool": "answer", "text": "Fixed add()."}),
            ])
            bot = ag.Agent(
                root,
                yes=True,
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "compact", "ctx": 16384},
                think=lambda *a, **k: {"ok": True, "reply": next(steps)},
                backup_dir=root / ".bk",
            )
            with mock.patch.object(ag, "_context_size", return_value=16384), \
                 contextlib.redirect_stdout(io.StringIO()):
                res = bot.run("Fix calc.py")
            self.assertTrue(res["ok"], res)
            led = res["ledger"]
            self.assertIn("calc.py", led["filesRead"])
            self.assertEqual(led["filesChanged"][0]["path"], "calc.py")
            self.assertEqual(len(led["commands"]), 1)
            self.assertTrue(led["commands"][0]["ok"])
            self.assertIn("Read: calc.py", res["ledgerText"])
            self.assertIn("Changed: calc.py", res["ledgerText"])

            # With n_ctx=16384 and NALU_MAX_STEPS unset, agent runs past 24 steps (up to 40)
            calls = {"n": 0}
            def many_steps(*_a, **_k):
                calls["n"] += 1
                if calls["n"] <= 26:
                    return {"ok": True, "reply": json.dumps({"tool": "list", "path": f"dir_{calls['n']}"})}
                return {"ok": True, "reply": json.dumps({"tool": "answer", "text": "Done after 26."})}
            bot2 = ag.Agent(root, yes=True, connect=lambda: {"url": "http://127.0.0.1:9", "role": "compact"}, think=many_steps, backup_dir=root / ".bk")
            with mock.patch.dict(os.environ, {"NALU_MAX_STEPS": ""}, clear=False), \
                 mock.patch.object(ag, "_context_size", return_value=16384), \
                 mock.patch.object(bot2, "do_list", side_effect=lambda a: f"listed {a['path']}"), \
                 contextlib.redirect_stdout(io.StringIO()):
                res2 = bot2.run("inspect folders")
            self.assertEqual((res2["ok"], calls["n"]), (True, 27))

    def test_is_tty_decoupled_from_no_color_and_cross_platform_where_i_am(self) -> None:
        with mock.patch.object(ui.sys.stdout, "isatty", return_value=True), \
             mock.patch.dict(os.environ, {"NO_COLOR": "1"}, clear=False):
            self.assertTrue(ui.is_tty())
            self.assertFalse(ui.color_enabled())
            self.assertFalse(ui.anim_enabled())
            self.assertEqual(ui.green("ok"), "ok")
        self.assertNotIn("own Mac", ag.where_i_am())

    def test_avoid_role_forwarded_to_blueprint_and_escalation_and_clip_prefers_assertions_over_warnings(self) -> None:
        # 1. _clip prioritizes pytest AssertionError / E assert / FAILED over earlier DeprecationWarnings
        pytest_log = (
            "\n".join(f"tests/warn.py:{i}: DeprecationWarning: legacy api error: deprecated" for i in range(45))
            + "\n>       assert backoff(2, cap=2.0) == 2.0\n"
            + "E       AssertionError: assert 30.0 == 2.0\n"
            + "FAILED tests/test_worker.py::test_backoff\n"
            + "\n".join(f"trailing summary line {i}" for i in range(90))
        )
        clipped = ag._clip(pytest_log, 700)
        self.assertIn("AssertionError: assert 30.0 == 2.0", clipped)
        self.assertIn("FAILED tests/test_worker.py::test_backoff", clipped)

        # 2. Agent.run tracks _active_agent_role and forwards avoid_role to coding_blueprint and escalate_failure
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "worker.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
            st = ens.EnsembleState(primary="nalu", tied=["compact", "gemma_cpu"], mode="auto")
            seen_bp_avoid: list[str] = []
            seen_esc_avoid: list[str] = []

            def fake_bp(task, repo_map, avoid_role="", **_kw):
                seen_bp_avoid.append(avoid_role)
                return ("Engineering blueprint:\n1. Fix worker.py.", ["gemma_cpu"])

            def fake_esc(task, cmd, out, file_context="", avoid_role="", **_kw):
                seen_esc_avoid.append(avoid_role)
                return "\n\nRoot-cause diagnosis from tied specialist (gemma_cpu):\nUse min(delay, cap)."

            steps = iter([
                json.dumps({"tool": "edit", "path": "worker.py", "old": "return x", "new": "return x + 1"}),
                json.dumps({"tool": "run", "command": f"{sys.executable} -c 'import worker; assert worker.f(1) == 99'"}),
                json.dumps({"tool": "edit", "path": "worker.py", "old": "return x + 1", "new": "return 99"}),
                json.dumps({"tool": "run", "command": f"{sys.executable} -c 'import worker; assert worker.f(1) == 99'"}),
                json.dumps({"tool": "answer", "text": "Fixed worker.py."}),
            ])
            bot = ag.Agent(
                root,
                yes=True,
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "compact", "ctx": 16384},
                think=lambda *a, **k: {"ok": True, "reply": next(steps)},
                backup_dir=root / ".bk",
                ensemble=st,
            )
            with mock.patch.object(ag, "_context_size", return_value=16384), \
                 mock.patch.object(ens, "coding_blueprint", side_effect=fake_bp), \
                 mock.patch.object(ens, "escalate_failure", side_effect=fake_esc), \
                 mock.patch.object(ens, "audit_repo_diff", return_value={"ok": True, "skipped": False, "verdict": "PASS", "notes": "PASS", "role": "gemma_cpu"}), \
                 contextlib.redirect_stdout(io.StringIO()):
                res = bot.run("Fix worker.py")
            self.assertTrue(res["ok"], res)
            self.assertEqual(bot._active_agent_role, "compact")
            self.assertEqual(seen_bp_avoid, ["compact"])
            self.assertEqual(seen_esc_avoid, ["compact"])


class TestLiveReplyAndDiffUX(unittest.TestCase):
    def test_live_reply_no_cr_or_redraw_when_no_anim_on_pty_or_piped(self) -> None:
        code = (
            f"import sys; sys.path.insert(0, {str(CLI_DIR)!r}); import nalu_logo as ui\n"
            "with ui.LiveReply('Thinking') as live:\n"
            "    for ch in ['Hel', 'lo ', 'world!\\n', 'Line ', 'two']:\n"
            "        live.feed(ch)\n"
        )
        # Piped (non-TTY)
        piped = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=10)
        self.assertEqual(piped.returncode, 0, piped.stderr)
        self.assertNotIn("\r", piped.stdout)
        self.assertNotIn("\033[", piped.stdout)
        self.assertEqual(piped.stdout.count("Hello world!"), 1)
        self.assertEqual(piped.stdout.count("Line two"), 1)

        # Real PTY with NALU_NO_ANIM=1
        master, slave = pty.openpty()
        proc = subprocess.Popen(
            [sys.executable, "-B", "-c", code],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            close_fds=True,
            env={**os.environ, "NALU_NO_ANIM": "1", "NO_COLOR": "", "TERM": "xterm-256color"},
        )
        os.close(slave)
        chunks: list[bytes] = []
        t0 = time.monotonic()
        try:
            while time.monotonic() - t0 < 5.0:
                if select.select([master], [], [], 0.1)[0]:
                    try:
                        data = os.read(master, 4096)
                    except OSError:
                        break
                    if not data:
                        break
                    chunks.append(data)
                elif proc.poll() is not None:
                    break
            proc.wait(timeout=3)
        finally:
            if proc.poll() is None:
                proc.kill()
            os.close(master)
        raw = b"".join(chunks).decode("utf-8", errors="replace").replace("\r\n", "\n")
        self.assertNotIn("\r", raw)
        self.assertNotIn("\033[J", raw)
        self.assertNotIn("\033[?2026", raw)
        plain = ui._ANSI_RE.sub("", raw)
        self.assertEqual(plain.count("Hello world!"), 1)
        self.assertEqual(plain.count("Line two"), 1)

    def test_format_codex_diff_git_multifile_and_crlf_edit_preservation(self) -> None:
        diff = (
            "diff --git a/README.md b/README.md\n"
            "index 1111..2222 100644\n"
            "--- a/README.md\n"
            "+++ b/README.md\n"
            "@@ -1,3 +1,3 @@\n"
            " # Hi\n"
            "----\n"
            "+***\n"
            "\\ No newline at end of file\n"
        )
        lines = ag.format_codex_diff(diff, indent="", force_color=False)
        joined = "\n".join(lines)
        self.assertIn("── README.md ──", joined)
        self.assertIn("----", joined)
        self.assertIn("\\ No newline at end of file", joined)
        self.assertNotIn("iff --git", joined)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bk = root / ".bk"
            f = root / "win.py"
            f.write_bytes(b"a = 1\r\nb = 2\r\n")
            res = ce.apply_transactional_edit(f, find_text="a = 1\nb = 2", replace_text="a = 1\nb = 3", backup_dir=bk)
            self.assertTrue(res["ok"])
            self.assertEqual(f.read_bytes(), b"a = 1\r\nb = 3\r\n")
            u = ce.undo_last_edit(backup_dir=bk)
            self.assertTrue(u["ok"])
            self.assertEqual(f.read_bytes(), b"a = 1\r\nb = 2\r\n")


class TestHarnessPickerAndControls(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name).resolve()
        self.hfile = self.tmp / "harness.json"
        self.hkfile = self.tmp / "hooks.json"
        self._env = mock.patch.dict(
            os.environ,
            {"NALU_HARNESS_FILE": str(self.hfile), "NALU_HOOKS_FILE": str(self.hkfile)},
            clear=False,
        )
        self._env.start()
        self.addCleanup(self._env.stop)
        self.st = harness.HarnessState()

    def test_all_five_harnesses_switch_persist_and_list(self) -> None:
        self.assertEqual(set(harness.HARNESSES), {"nalu", "codex", "claude", "grok", "council"})
        listed = harness.handle_harness_command(["list"], state=self.st)
        for name in ("nalu", "codex", "claude", "grok", "council"):
            self.assertIn(name, listed)
        for raw, expected in (("codex", "codex"), ("claude-code", "claude"), ("grok-build", "grok"), ("council", "council"), ("native", "nalu")):
            out = harness.handle_harness_command(raw, state=self.st)
            self.assertEqual(self.st.harness, expected, out)
            self.assertIn(expected, out)
        self.assertTrue(self.hfile.is_file())
        self.assertEqual(self.hfile.stat().st_mode & 0o777, 0o600)
        harness.set_harness("codex", state=self.st)
        reloaded = harness.HarnessState.load(self.hfile)
        self.assertEqual(reloaded.harness, "codex")

    def test_detect_external_harnesses_and_bridge(self) -> None:
        repo = self.tmp / "proj"
        (repo / ".claude").mkdir(parents=True)
        for fname in ("NALU.md", "CLAUDE.md", "AGENTS.md", "GROK.md", ".cursorrules"):
            (repo / fname).write_text(f"# {fname}\n", encoding="utf-8")
        fake_which = lambda n: f"/usr/local/bin/{n}" if n in ("claude", "codex") else None  # noqa: E731
        with mock.patch.object(harness.shutil, "which", side_effect=fake_which):
            det = harness.detect_external_harnesses(repo)
            bridge = harness.handle_harness_command("bridge", state=self.st, cwd=repo)
        self.assertEqual(det["installed"], ["claude", "codex"])
        self.assertIsNone(det["clis"]["grok"])
        self.assertEqual({x["name"] for x in det["instructions"]}, {"NALU.md", "CLAUDE.md", "AGENTS.md", "GROK.md", ".cursorrules"})
        self.assertIn("/usr/local/bin/claude", bridge)
        self.assertIn("GROK.md", bridge)
        self.assertIn("100% local", bridge)

    def test_approval_aliases_and_plan_toggle(self) -> None:
        for alias, expected in (
            ("suggest", "ask"),
            ("default", "ask"),
            ("acceptEdits", "auto-edit"),
            ("auto-edit", "auto-edit"),
            ("bypassPermissions", "full-auto"),
            ("yolo", "full-auto"),
            ("full-auto", "full-auto"),
            ("plan", "read-only"),
            ("read-only", "read-only"),
        ):
            msg = harness.handle_approvals_command(alias, state=self.st)
            self.assertEqual(self.st.approval_mode, expected, msg)
            self.assertEqual(self.st.plan_mode, expected == "read-only")

        harness.handle_plan_command("off", state=self.st)
        self.assertFalse(self.st.plan_mode)
        self.assertEqual(self.st.approval_mode, "auto-edit")
        harness.handle_plan_command([], state=self.st)
        self.assertTrue(self.st.plan_mode)
        self.assertEqual(self.st.agent_mode(), "plan")

    def test_effort_toggles_add_dir_and_config(self) -> None:
        for lvl in ("low", "medium", "high", "max"):
            harness.handle_effort_command(lvl, state=self.st)
            self.assertEqual(self.st.effort, lvl)
        self.st.effort = "low"
        low_steps, low_t = self.st.step_budget(24), self.st.temperature()
        self.st.effort = "max"
        max_steps, max_t = self.st.step_budget(24), self.st.temperature()
        self.assertLess(low_steps, max_steps)
        self.assertLess(low_t, max_t)

        harness.handle_fast_command("on", state=self.st)
        harness.handle_sandbox_command("on", state=self.st)
        harness.handle_vim_command("on", state=self.st)
        self.assertTrue(self.st.fast_mode and self.st.sandbox_mode and self.st.vim_mode)

        extra = self.tmp / "shared_lib"
        extra.mkdir()
        add_out = harness.handle_add_dir_command(str(extra), state=self.st, cwd=self.tmp)
        self.assertIn(str(extra), add_out)
        self.assertIn(str(extra), self.st.extra_dirs)
        self.assertIn("No folder found", harness.handle_add_dir_command(str(self.tmp / "missing"), state=self.st))
        rm_out = harness.handle_add_dir_command(["remove", str(extra)], state=self.st, cwd=self.tmp)
        self.assertIn("Removed", rm_out)
        self.assertEqual(self.st.extra_dirs, [])

        self.assertIn("effort = max", harness.handle_config_command("get effort", state=self.st))
        harness.handle_config_command("set harness grok", state=self.st)
        self.assertEqual(self.st.harness, "grok")
        harness.handle_config_command("reset", state=self.st)
        self.assertEqual((self.st.harness, self.st.approval_mode, self.st.effort, self.st.sandbox_mode), ("nalu", "auto-edit", "medium", False))

    def test_hooks_and_skills_and_agents_discovery(self) -> None:
        cmd = f"{sys.executable} -c \"print('hook-ok')\""
        self.assertIn("Saved post_edit", harness.handle_hooks_command(["add", "post_edit", cmd]))
        self.assertIn("post_edit", harness.handle_hooks_command("list"))
        tested = harness.handle_hooks_command(["test", "post_edit"], cwd=self.tmp)
        self.assertIn("passed (exit 0)", tested)
        self.assertIn("hook-ok", tested)
        self.assertEqual(self.hkfile.stat().st_mode & 0o777, 0o600)
        self.assertIn("Removed", harness.handle_hooks_command("remove post_edit"))
        self.assertEqual(harness.load_hooks(), {})

        proj = self.tmp / "workspace"
        (proj / ".nalu" / "skills" / "deploy-check").mkdir(parents=True)
        (proj / ".nalu" / "skills" / "deploy-check" / "SKILL.md").write_text(
            "---\nname: deploy-check\ndescription: Verify release gates locally\n---\n# Deploy Check\n",
            encoding="utf-8",
        )
        (proj / ".claude" / "agents").mkdir(parents=True)
        (proj / ".claude" / "agents" / "auditor.md").write_text(
            "---\nname: auditor\ndescription: Reviews diffs for edge cases\n---\nAudit instructions.\n",
            encoding="utf-8",
        )
        skills = harness.list_skills(proj, include_home=False)
        agents = harness.list_agents(proj, include_home=False)
        self.assertEqual([s["name"] for s in skills], ["deploy-check"])
        self.assertEqual([a["name"] for a in agents], ["auditor"])
        self.assertIn("deploy-check", harness.handle_skills_command("deploy-check", cwd=proj))
        self.assertIn("auditor", harness.handle_agents_command("auditor", cwd=proj))

    def test_clean_code_output_fixes_1_space_python_and_strips_filler(self) -> None:
        # 1. Valid 1-space Python with comments & multiline string -> exact 4-space Python with identical AST
        one_space = (
            "Certainly! Here is the code:\n\n"
            "```python\n"
            "def greet(names):\n"
            " # keep this comment\n"
            " template = \"\"\"hello\n"
            "  keep inside string\"\"\"\n"
            " out = []\n"
            " for n in names:\n"
            "  if n:\n"
            "   out.append(n)\n"
            " return out\n"
            "```"
        )
        cleaned = harness.clean_code_output(one_space)
        self.assertFalse(cleaned.startswith("Certainly!"))
        self.assertIn("    # keep this comment\n", cleaned)
        self.assertIn("  keep inside string\"\"\"\n", cleaned)
        self.assertIn("    for n in names:\n", cleaned)
        self.assertIn("        if n:\n", cleaned)
        self.assertIn("            out.append(n)\n", cleaned)
        self.assertIn("    return out\n", cleaned)

        # 2. Broken flat 1-space Python -> reconstructed to valid 4-space AST
        flat_broken = (
            "```py\n"
            "def total(xs):\n"
            " acc = 0\n"
            " for x in xs:\n"
            " acc += x\n"
            " return acc\n"
            "```"
        )
        fixed_flat = harness.clean_code_output(flat_broken)
        self.assertIn("    for x in xs:\n        acc += x\n", fixed_flat)

        # 3. Valid 4-space Python & non-Python fences stay untouched
        valid = "```python\ndef ok(x):\n    return x + 1\n```\n\n```js\nfunction f() {\n return 1;\n}\n```"
        self.assertEqual(harness.clean_code_output(valid), valid)

        # 4. Standalone short text is never emptied
        self.assertEqual(harness.clean_code_output("Sure!"), "Sure!")


class TestSessionParityUpgrades(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name).resolve()
        self.root = self.tmp / "repo"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src" / "app.py").write_text("def run():\n    return 42\n", encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {"NALU_SESSIONS_DIR": str(self.tmp / "sessions")}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_fork_rename_and_export_session(self) -> None:
        s = session.Session(self.root)
        s.add("first question", "first answer")
        s.add("second question", "second answer")

        forked = session.fork_session(s.path, name="try-new-parser")
        self.assertTrue(forked.is_file())
        self.assertEqual(forked.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(forked, s.path)
        loaded_fork = session.load_session(forked.stem, self.root)
        self.assertIsNotNone(loaded_fork)
        self.assertEqual(loaded_fork["title"], "try-new-parser")
        self.assertEqual(loaded_fork["turns"], 2)

        renamed = session.rename_session(s, "Release Prep")
        self.assertEqual(renamed, "Release Prep")
        loaded_orig = session.load_session(s.id, self.root)
        self.assertEqual(loaded_orig["title"], "Release Prep")

        md_path = session.export_session(loaded_orig["history"], self.tmp / "chat.md", meta={"title": "Release Prep", "harness": "nalu"})
        md_text = md_path.read_text(encoding="utf-8")
        self.assertIn("# Release Prep", md_text)
        self.assertIn("## You", md_text)
        self.assertIn("first question", md_text)
        self.assertEqual(md_path.stat().st_mode & 0o777, 0o600)

        js_path = session.export_session(loaded_orig["history"], self.tmp / "chat.json", meta={"harness": "codex"})
        js_data = json.loads(js_path.read_text(encoding="utf-8"))
        self.assertEqual(js_data["turns"], 2)
        self.assertEqual(js_data["meta"]["harness"], "codex")

    def test_context_breakdown_render_bar_and_compact_focus(self) -> None:
        hist = [
            {"role": "user", "content": "a" * 600},
            {"role": "assistant", "content": "b" * 600},
            {"role": "user", "content": "c" * 600},
            {"role": "assistant", "content": "d" * 600},
        ]
        info = session.context_breakdown(hist, system_text="s" * 400, memory_text="m" * 200, max_ctx=1000)
        self.assertEqual(info["turns"], 2)
        self.assertGreater(info["pct_used"], 70.0)
        bar = session.render_context_bar(info)
        self.assertIn("Context window: [", bar)
        self.assertIn("Instructions:", bar)
        self.assertIn("Memory:", bar)

        tight = session.context_breakdown([{"role": "user", "content": "x" * 3600}], max_ctx=1000)
        self.assertEqual(tight["status"], "tight")
        self.assertIn("/compact", session.render_context_bar(tight))

        seen_prompts: list[str] = []
        talk = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i} about auth.py"} for i in range(10)]
        summary = session.compact(talk, lambda p: seen_prompts.append(p) or "Auth migration summary for auth.py.", keep_last=1, focus="auth token migration")
        self.assertIn("auth token migration", seen_prompts[0])
        self.assertIn("auth.py", summary)

    def test_expand_at_file_mentions_workspace_confined_and_bounded(self) -> None:
        extra = self.tmp / "extra_pkg"
        extra.mkdir()
        (extra / "util.py").write_text("VALUE = 7\n", encoding="utf-8")
        outside = self.tmp / "secret_outside.txt"
        outside.write_text("DO_NOT_LEAK\n", encoding="utf-8")
        (self.root / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
        link = self.root / "escape.txt"
        link.symlink_to(outside)

        expanded, attached = session.expand_at_file_mentions(
            f"Check @src/app.py @util.py @../secret_outside.txt @{outside} @escape.txt @.env",
            self.root,
            extra_dirs=[extra],
        )
        self.assertIn("return 42", expanded)
        self.assertIn("VALUE = 7", expanded)
        self.assertNotIn("DO_NOT_LEAK", expanded)
        self.assertNotIn("API_KEY=secret", expanded)
        self.assertIn(str((self.root / "src" / "app.py").resolve()), attached)
        self.assertIn(str((extra / "util.py").resolve()), attached)
        self.assertNotIn(str(outside), attached)

        # Huge file is tightly bounded for 4K/16K context safety
        (self.root / "huge.txt").write_text("line of text\n" * 2000, encoding="utf-8")
        bounded, _ = session.expand_at_file_mentions("@huge.txt", self.root, max_file_chars=1200, max_total_chars=2000)
        self.assertLess(len(bounded), 2200)
        self.assertIn("not shown", bounded)


class TestAgentHarnessIntegration(unittest.TestCase):
    def test_plan_mode_and_read_only_block_edits_and_deletes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            f = root / "calc.py"
            f.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
            h = harness.HarnessState(harness="claude", plan_mode=True, approval_mode="read-only")
            steps = iter([
                json.dumps({"tool": "read", "path": "calc.py", "from": 1}),
                json.dumps({"tool": "edit", "path": "calc.py", "old": "a - b", "new": "a + b"}),
                json.dumps({"tool": "delete", "path": "calc.py"}),
                json.dumps({"tool": "answer", "text": "1. Change `a - b` to `a + b` in calc.py.\n2. Run unit tests."}),
            ])
            heard: list[str] = []

            def fake_think(_u, msgs, **_kw):
                heard.append(msgs[-1]["content"])
                return {"ok": True, "reply": next(steps)}

            bot = ag.Agent(root, yes=True, ask=lambda _q: "y", think=fake_think, connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"}, backup_dir=root / ".bk", harness=h)
            with contextlib.redirect_stdout(io.StringIO()):
                res = bot.run("Fix calc.py")
            self.assertEqual(bot.mode, "plan")
            self.assertTrue(f.exists())
            self.assertIn("a - b", f.read_text(encoding="utf-8"))
            self.assertEqual(res["changed"], [])
            self.assertIn("NOT saved", heard[2])
            self.assertIn("NOT deleted", heard[3])

    def test_approval_modes_full_auto_auto_edit_and_ask(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / "b.py").write_text("y = 1\n", encoding="utf-8")
            (root / "c.py").write_text("z = 1\n", encoding="utf-8")

            # ask: asks before edit
            asked_ask: list[str] = []
            bot_ask = ag.Agent(root, ask=lambda q: asked_ask.append(q) or "n", backup_dir=root / ".bk", harness=harness.HarnessState(approval_mode="ask"))
            with contextlib.redirect_stdout(io.StringIO()):
                bot_ask.do_edit({"path": "a.py", "old": "x = 1", "new": "x = 2"})
            self.assertEqual(len(asked_ask), 1)
            self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "x = 1\n")

            # auto-edit: saves workspace edit without asking, still asks before run & delete
            asked_auto: list[str] = []
            bot_auto = ag.Agent(root, ask=lambda q: asked_auto.append(q) or "n", backup_dir=root / ".bk", harness=harness.HarnessState(approval_mode="auto-edit"))
            with contextlib.redirect_stdout(io.StringIO()):
                bot_auto.do_edit({"path": "b.py", "old": "y = 1", "new": "y = 2"})
                bot_auto.do_run({"command": "echo hi"})
                bot_auto.do_delete({"path": "b.py"})
            self.assertEqual((root / "b.py").read_text(encoding="utf-8"), "y = 2\n")
            self.assertEqual(len(asked_auto), 2)
            self.assertTrue((root / "b.py").exists())

            # full-auto: saves edits and safe commands without asking, still confirms delete
            asked_full: list[str] = []
            bot_full = ag.Agent(root, ask=lambda q: asked_full.append(q) or "n", backup_dir=root / ".bk", harness=harness.HarnessState(approval_mode="full-auto"))
            with contextlib.redirect_stdout(io.StringIO()):
                bot_full.do_edit({"path": "c.py", "old": "z = 1", "new": "z = 2"})
                bot_full.do_run({"command": "echo ok"})
                bot_full.do_delete({"path": "c.py"})
            self.assertEqual((root / "c.py").read_text(encoding="utf-8"), "z = 2\n")
            self.assertEqual(len(asked_full), 1)
            self.assertTrue((root / "c.py").exists())

    def test_effort_scaling_and_final_answer_code_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            seen_temps: list[float] = []
            messy = "Certainly! Here is the code:\n\n```python\ndef sq(x):\n return x * x\n```"

            def fake_think(_u, _m, **kw):
                seen_temps.append(float(kw.get("temperature", 0.0)))
                return {"ok": True, "reply": json.dumps({"tool": "answer", "text": messy})}

            for lvl, exp_t in (("low", 0.10), ("high", 0.25), ("max", 0.30)):
                bot = ag.Agent(root, yes=True, think=fake_think, connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"}, backup_dir=root / ".bk", harness=harness.HarnessState(effort=lvl))
                with contextlib.redirect_stdout(io.StringIO()):
                    res = bot.run("show sq")
                self.assertAlmostEqual(seen_temps[-1], exp_t, places=2)
                self.assertFalse(res["answer"].startswith("Certainly!"))
                self.assertIn("    return x * x\n", res["answer"])

    def test_extra_dirs_and_sandbox_workspace_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            ws_dir = base / "app"
            extra = base / "shared"
            outside = base / "outside"
            for d in (ws_dir, extra, outside):
                d.mkdir()
            (extra / "lib.py").write_text("VAL = 1\n", encoding="utf-8")
            (outside / "private.txt").write_text("nope\n", encoding="utf-8")

            h = harness.HarnessState(approval_mode="auto-edit", sandbox_mode=True, extra_dirs=[str(extra)])
            asked: list[str] = []
            bot = ag.Agent(ws_dir, ask=lambda q: asked.append(q) or "y", backup_dir=base / ".bk", harness=h)
            with contextlib.redirect_stdout(io.StringIO()):
                read_extra = bot.do_read({"path": str(extra / "lib.py"), "from": 1})
                edit_extra = bot.do_edit({"path": str(extra / "lib.py"), "old": "VAL = 1", "new": "VAL = 2"})
                blocked_out = bot.do_read({"path": str(outside / "private.txt"), "from": 1})
            self.assertIn("VAL = 1", read_extra)
            self.assertTrue(edit_extra.startswith("Saved."), edit_extra)
            self.assertEqual((extra / "lib.py").read_text(encoding="utf-8"), "VAL = 2\n")
            self.assertEqual(asked, [])
            self.assertIn("Sandbox mode is ON", blocked_out)
            self.assertNotIn("nope", blocked_out)


class TestCrispLogoMultilineAndPersonality(unittest.TestCase):
    def test_crisp_logo_has_zero_bg_halos_zero_grey_smudge_and_zero_orb_residue(self) -> None:
        import nalu_brand as brand
        import nalu_logo_art as art

        old_ground = brand._ground
        try:
            with mock.patch.dict(os.environ, {"COLORTERM": "truecolor"}, clear=False):
                for bg_rgb, is_light in (((18, 20, 24), False), ((255, 255, 255), True)):
                    brand._ground = (bg_rgb, is_light)
                    for grid in (art.LOCKUP, art.LOCKUP_SMALL, art.MARK):
                        rows = brand.cells(grid)
                        bgs = {c[2] for r in rows for c in r if c[2] is not None}
                        fgs = {c[1] for r in rows for c in r if c[1] is not None}
                        self.assertEqual(bgs, set())
                        self.assertEqual(fgs, {brand.colour("ink")})
                        painted = "\n".join(brand.paint(r) for r in rows)
                        self.assertNotIn("48;2;", painted)
                        self.assertNotIn("48;5;", painted)

                # arrive() final settled output has zero braille orb dots and zero bg halos
                brand._ground = ((18, 20, 24), False)
                buf = io.StringIO()
                ticks = iter([0.0, 0.2, 2.5])
                with mock.patch.object(brand.sys, "stdout", buf), \
                     mock.patch.object(brand.time, "monotonic", side_effect=lambda: next(ticks, 3.0)), \
                     mock.patch.object(brand.time, "sleep", lambda _s: None):
                    brand.arrive(art.MARK)
                raw = buf.getvalue()
                final_frame = raw.rsplit("\033[?2026h", 1)[-1]
                self.assertIn("\033[0m", final_frame)
                self.assertIn("\r\033[2K", final_frame)
                self.assertIn("\033[?25h", final_frame)
                self.assertNotIn("48;2;", final_frame)
                self.assertNotIn("48;5;", final_frame)
                plain_final = ui._ANSI_RE.sub("", final_frame)
                self.assertFalse(any(0x2800 <= ord(ch) <= 0x28FF for ch in plain_final), plain_final)
        finally:
            brand._ground = old_ground

    def test_multiline_viewport_wide_display_width_footer_clamp_and_keys(self) -> None:
        # 1. Exact display width & panel alignment with wide emoji / CJK / combining marks
        self.assertEqual(ui.display_width("hello"), 5)
        self.assertEqual(ui.display_width("🚀🐺"), 4)
        self.assertEqual(ui.display_width("中文"), 4)
        self.assertEqual(ui.display_width("e\u0301"), 1)
        box_lines = ui.panel("Nalu 🚀", ["plain line", "emoji 🐺 + 中文 text", "x" * 200], width=60, force_color=False).splitlines()
        self.assertEqual(len({ui.display_width(ln) for ln in box_lines}), 1)
        self.assertLessEqual(ui.display_width(box_lines[0]), 58)

        # 2. _box_layout wraps wide Unicode cleanly within room (>= 8)
        rows, r, c = ui._box_layout(["🐺🚀中文ab"], 0, 6, 8)
        self.assertTrue(all(ui.display_width(txt) <= 8 for _, txt in rows), rows)
        self.assertEqual((r, c), (1, 2))

        # 3. Viewport scrolling caps 30-line prompt and tracks hidden_above / hidden_below
        thirty = [f"line {i}" for i in range(30)]
        all_rows, c_vrow, _ = ui._box_layout(thirty, 29, 0, 60)
        vis, top, above, below, c_view = ui._box_viewport(all_rows, c_vrow, max_visible=10, scroll_top=0)
        self.assertEqual(len(vis), 10)
        self.assertEqual((above, below, c_view), (20, 0, 9))
        vis2, top2, above2, below2, c_view2 = ui._box_viewport(all_rows, 5, max_visible=10, scroll_top=top)
        self.assertEqual((len(vis2), top2, above2, below2, c_view2), (10, 5, 5, 15, 0))
        self.assertEqual(ui.display_width(ui._border_line("╭", "╮", 50, "↑ 5 more")), 50)
        self.assertEqual(ui.display_width(ui._border_line("╰", "╯", 50, "↓ 15 more")), 50)

        # 4. Footer strictly stays <= w - 1 across narrow and wide widths
        for w in (24, 40, 60, 80, 112):
            ft = ui._format_footer(
                w,
                mode_name="full",
                badge="nalu",
                model_hint="compact+gemma_cpu",
                cwd_hint="/Users/someone/very/long/project/workspace/folder",
                status_hint="Enter send · Alt+Enter/Ctrl+J/\\ newline · /help",
                line_count=12,
                force_color=False,
            )
            self.assertLessEqual(ui.visible_width(ft), w - 1, f"width={w}: {ft!r}")

        # 5. Word navigation, Alt+Backspace, modified Enter, unbracketed paste, and stray escape filtering
        st = ui._MultilineEditorState()
        st.set_text("hello world again")
        self.assertEqual(ui._apply_tty_key(st, "\x1b[1;5D")[0], "redraw")
        self.assertEqual(st.col, 12)
        self.assertEqual(ui._apply_tty_key(st, "\x1b\x7f")[0], "redraw")
        self.assertEqual(st.text(), "hello again")
        self.assertEqual(ui._apply_tty_key(st, "\x1b[1;5C")[0], "redraw")
        self.assertEqual(st.col, len(st.text()))
        # Modified Enter variants insert newline
        for seq in ("\x1b[13;2u", "\x1b[27;2;13~", "\x1b[13;5u", "\x1b\r", "\n"):
            before_n = len(st.lines)
            self.assertEqual(ui._apply_tty_key(st, seq)[0], "redraw")
            self.assertEqual(len(st.lines), before_n + 1)
        # Unbracketed multiline paste keeps collecting lines instead of premature submit
        before_n = len(st.lines)
        self.assertEqual(ui._apply_tty_key(st, "\r", more_buffered=True)[0], "redraw")
        self.assertEqual(len(st.lines), before_n + 1)
        # Stray mouse / focus / unknown CSI sequences never corrupt text
        snap = st.text()
        for junk in ("\x1b[<64;12;8M", "\x1b[<0;5;3m", "\x1b[I", "\x1b[O", "\x1b[999~", "\x1b[M !#"):
            self.assertEqual(ui._apply_tty_key(st, junk)[0], "ignore")
        self.assertEqual(st.text(), snap)

        # 6. LiveReply._visual_rows accounts for wide emojis
        self.assertEqual(ui.LiveReply._visual_rows(["🚀" * 10], 10), 2)

    def test_witty_taglines_and_playful_spinner_quips(self) -> None:
        self.assertEqual(ui.TAGLINE, "Not your frontier bullshit.")
        self.assertGreaterEqual(len(ui.TAGLINES), 12)
        picks = [ui.pick_tagline() for _ in range(10)]
        self.assertTrue(all(p in ui.TAGLINES for p in picks))
        self.assertTrue(all(picks[i] != picks[i + 1] for i in range(len(picks) - 1)))

        default_banner = ui.render_nalu_logo(width=100, force_color=False)
        self.assertTrue(any(t in default_banner for t in ui.TAGLINES))
        custom_banner = ui.render_nalu_logo(subtitle="Exact custom subtitle", width=100, force_color=False)
        self.assertIn("Exact custom subtitle", custom_banner)

        self.assertGreaterEqual(len(ui.CODING_QUIPS), 20)
        spin = ui.ShootingStarSpinner("Nalu thinking")
        q0 = spin._display_label(0.0)
        q1 = spin._display_label(5.0)
        self.assertIn(q0, ui.CODING_QUIPS)
        self.assertIn(q1, ui.CODING_QUIPS)
        self.assertNotEqual(q0, q1)
        spin.set_detail("compact · Reading src/worker.py")
        spin._tall = True
        frame = ui._ANSI_RE.sub("", spin._frame(3.0))
        self.assertIn(q0, frame)
        self.assertIn("compact · Reading src/worker.py · 3s", frame)

        custom_spin = ui.ShootingStarSpinner("Reviewing the changes")
        self.assertEqual(custom_spin.label, "Reviewing the changes")
        self.assertIn("Reviewing the changes", custom_spin._detail_line(2.0))
        self.assertIn(custom_spin._display_label(0.0), ui.CODING_QUIPS)

        live_status = ui.LiveReply("Thinking", agent="nalu", task="Step 1 · Analyzing task")
        live_status.set_status("compact", "Step 2 · Editing calc.py")
        self.assertIn("compact · Step 2 · Editing calc.py", live_status._spin._detail_line(4.0))

    def test_live_reply_streams_thoughts_and_answers_in_non_tty_and_pty_and_agent(self) -> None:
        # 1. Non-TTY thought -> answer transition
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"NALU_HIDE_THOUGHTS": ""}, clear=False), \
             mock.patch.object(ui.sys, "stdout", buf):
            with ui.LiveReply("Thinking", force_color=False) as live:
                live.feed_thought("Checking ")
                live.feed_thought("calc.py\nline 2")
                live.feed("Fixed ")
                live.feed("calc.py.")
        out = buf.getvalue()
        self.assertIn("╭─ thinking", out)
        self.assertIn("│ Checking calc.py", out)
        self.assertIn("│ line 2", out)
        self.assertIn("╰─", out)
        self.assertIn("Fixed calc.py.", out)
        self.assertLess(out.index("╰─"), out.index("Fixed calc.py."))

        # 2. Thought-only turn closes thought block cleanly on __exit__
        buf2 = io.StringIO()
        with mock.patch.dict(os.environ, {"NALU_HIDE_THOUGHTS": ""}, clear=False), \
             mock.patch.object(ui.sys, "stdout", buf2):
            with ui.LiveReply("Thinking", force_color=False) as live:
                live.feed_thought("Need to edit calc.py first.")
        out2 = buf2.getvalue()
        self.assertIn("╭─ thinking", out2)
        self.assertIn("│ Need to edit calc.py first.", out2)
        self.assertIn("╰─", out2)

        # 3. NALU_HIDE_THOUGHTS=1 suppresses thoughts cleanly
        buf3 = io.StringIO()
        with mock.patch.dict(os.environ, {"NALU_HIDE_THOUGHTS": "1"}, clear=False), \
             mock.patch.object(ui.sys, "stdout", buf3):
            with ui.LiveReply("Thinking", force_color=False) as live:
                live.feed_thought("hidden reasoning")
                live.feed("Visible answer.")
        self.assertNotIn("hidden reasoning", buf3.getvalue())
        self.assertIn("Visible answer.", buf3.getvalue())

        # 4. Real PTY transition (animated TTY) produces dimmed thought box then clean answer
        code = (
            f"import sys; sys.path.insert(0, {str(CLI_DIR)!r}); import nalu_logo as ui\n"
            "with ui.LiveReply('Thinking') as live:\n"
            "    live.feed_thought('Step one: inspect file.')\n"
            "    live.feed('All done!')\n"
        )
        master, slave = pty.openpty()
        proc = subprocess.Popen(
            [sys.executable, "-B", "-c", code],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            close_fds=True,
            env={**os.environ, "NALU_HIDE_THOUGHTS": "", "NALU_NO_ANIM": "", "NO_COLOR": "", "TERM": "xterm-256color"},
        )
        os.close(slave)
        chunks: list[bytes] = []
        t0 = time.monotonic()
        try:
            while time.monotonic() - t0 < 5.0:
                if select.select([master], [], [], 0.1)[0]:
                    try:
                        data = os.read(master, 4096)
                    except OSError:
                        break
                    if not data:
                        break
                    chunks.append(data)
                elif proc.poll() is not None:
                    break
            proc.wait(timeout=3)
        finally:
            if proc.poll() is None:
                proc.kill()
            os.close(master)
        pty_plain = ui._ANSI_RE.sub("", b"".join(chunks).decode("utf-8", errors="replace").replace("\r\n", "\n"))
        self.assertIn("╭─ thinking", pty_plain)
        self.assertIn("Step one: inspect file.", pty_plain)
        self.assertIn("All done!", pty_plain)
        self.assertLess(pty_plain.index("Step one: inspect file."), pty_plain.index("All done!"))

        # 5. Agent.run() forwards on_thought live without leaking raw JSON tool payloads
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            events: list[dict] = []
            step_replies = iter([
                ("Checking a.py now.", json.dumps({"tool": "read", "path": "a.py", "from": 1})),
                ("Ready to reply.", json.dumps({"tool": "answer", "text": "x is 1."})),
            ])

            def fake_think(_url, _msgs, **kw):
                thought_txt, reply_txt = next(step_replies)
                if kw.get("on_thought"):
                    kw["on_thought"](thought_txt)
                if kw.get("on_chunk"):
                    kw["on_chunk"](reply_txt)
                return {"ok": True, "reply": reply_txt}

            bot = ag.Agent(
                root,
                yes=True,
                think=fake_think,
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"},
                backup_dir=root / ".bk",
                on_event=events.append,
            )
            agent_out = io.StringIO()
            with mock.patch.dict(os.environ, {"NALU_HIDE_THOUGHTS": ""}, clear=False), \
                 contextlib.redirect_stdout(agent_out):
                res = bot.run("inspect a.py")
            self.assertTrue(res["ok"], res)
            thoughts = [e["text"] for e in events if e.get("type") == "thought"]
            self.assertEqual(thoughts, ["Checking a.py now.", "Ready to reply."])
            rendered = agent_out.getvalue()
            self.assertIn("Checking a.py now.", rendered)
            self.assertNotIn('{"tool": "read"', rendered)

    def test_agent_labelled_thought_boxes_and_step_banners(self) -> None:
        # 1. LiveReply step_banner & multi-agent feed_thought switch thought headers cleanly
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"NALU_HIDE_THOUGHTS": ""}, clear=False), \
             mock.patch.object(ui.sys, "stdout", buf):
            with ui.LiveReply("Thinking", force_color=False, agent="nalu") as live:
                live.step_banner("Architect (compact)", "drafting coding solution")
                live.feed_thought("Check edge cases first.", agent="compact (architect)")
                live.step_banner("Critic (gemma_cpu)", "checking edge cases & bugs")
                live.feed_thought("Verify zero input.", agent="gemma_cpu (critic)")
                live.feed("Done.")
        txt = buf.getvalue()
        self.assertIn("● Architect (compact) · drafting coding solution", txt)
        self.assertIn("╭─ thinking · compact (architect)", txt)
        self.assertIn("● Critic (gemma_cpu) · checking edge cases & bugs", txt)
        self.assertIn("╭─ thinking · gemma_cpu (critic)", txt)
        self.assertIn("Done.", txt)

        # 2. Agent._ensemble_step and Agent._say attribute each specialist & active agent step clearly
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            bot = ag.Agent(root, yes=True, backup_dir=root / ".bk")
            bot._active_agent_role = "compact"
            bot._current_step = 2
            cap = io.StringIO()
            with contextlib.redirect_stdout(cap):
                bot._ensemble_step("Consult", "gemma_cpu · coding blueprint", "", "ice")
                bot._ensemble_step("Escalate", "gemma_cpu · diagnosing failing test", "", "warn")
                bot._ensemble_step("Review", "gemma_cpu · auditing final diff", "", "eye")
                bot.do_read({"path": "a.py", "from": 1})
            out = cap.getvalue()
            self.assertIn("● Architect (gemma_cpu) · coding blueprint", out)
            self.assertIn("● Escalate (gemma_cpu) · diagnosing failing test", out)
            self.assertIn("● Critic (gemma_cpu) · auditing final diff", out)
            self.assertIn("Read(a.py)", out)
            self.assertIn("Agent (compact) · Step 2", out)

    def test_esc_clears_prompt_and_cancels_inflight_without_arrow_false_positives(self) -> None:
        # 1. Bare Esc clears non-empty draft in prompt box, ignores when empty
        st = ui._MultilineEditorState()
        st.set_text("unfinished prompt\nline 2")
        self.assertEqual(ui._apply_tty_key(st, "\x1b"), ("redraw", ""))
        self.assertEqual(st.text(), "")
        self.assertEqual(ui._apply_tty_key(st, "\x1b"), ("ignore", ""))

        # 2. Spinner line 2 includes Esc cancel hint alongside live action & clock
        spin = ui.ShootingStarSpinner("Nalu thinking")
        spin.set_detail("nalu · Editing app.py")
        with mock.patch.dict(os.environ, {"NALU_NO_ESC_CANCEL": ""}, clear=False):
            self.assertIn("Esc cancel", spin._detail_line(2.0))

        # 3. EscCancelWatcher ignores arrow key \x1b[A and fires on bare \x1b
        r_fd, w_fd = os.pipe()
        fired = {"on_cancel": 0, "abort": 0}
        try:
            with ui.EscCancelWatcher(
                on_cancel=lambda: fired.__setitem__("on_cancel", fired["on_cancel"] + 1),
                fd=r_fd,
                esc_timeout=0.03,
            ) as watcher:
                watcher.register_abort(lambda: fired.__setitem__("abort", fired["abort"] + 1))
                os.write(w_fd, b"\x1b[A")
                time.sleep(0.09)
                self.assertFalse(watcher.cancelled.is_set())
                self.assertEqual(fired, {"on_cancel": 0, "abort": 0})

                # Bare Esc fires immediately and invokes both on_cancel and registered abort
                os.write(w_fd, b"\x1b")
                self.assertTrue(watcher.cancelled.wait(timeout=0.5))
                self.assertEqual(fired, {"on_cancel": 1, "abort": 1})
        finally:
            os.close(r_fd)
            os.close(w_fd)

        # 4. Agent.run handles UserCancelled cleanly with Interrupted (Esc)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()

            def cancelled_think(_url, _msgs, **kw):
                raise ui.UserCancelled("Interrupted (Esc)")

            bot = ag.Agent(
                root,
                yes=True,
                think=cancelled_think,
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"},
                backup_dir=root / ".bk",
            )
            cap = io.StringIO()
            with contextlib.redirect_stdout(cap):
                res = bot.run("check something")
            self.assertEqual(res["state"], "cancelled")
            self.assertFalse(res["ok"])
            self.assertIn("Interrupted (Esc)", cap.getvalue())

    def test_live_terminal_polish_no_echo_real_tty_size_rewind_and_tool_esc_pause(self) -> None:
        import nalu_brand as brand
        import nalu_logo_art as art

        # 1. arrive() clears termios.ECHO while waiting for skip key and restores saved attrs
        import termios

        fake_attrs = [0, 0, 0, termios.ECHO | termios.ICANON, 0, 0, [0] * 32]
        seen_lflags: list[int] = []

        def fake_tcsetattr(_fd, _when, attrs):
            seen_lflags.append(attrs[3])

        buf = io.StringIO()
        ticks = iter([0.0, 3.0])
        with mock.patch.object(brand.sys, "stdout", buf), \
             mock.patch.object(brand.sys.stdin, "fileno", return_value=0), \
             mock.patch.object(termios, "tcgetattr", side_effect=lambda _fd: list(fake_attrs)), \
             mock.patch.object(termios, "tcsetattr", side_effect=fake_tcsetattr), \
             mock.patch("tty.setcbreak", lambda _fd, _when=None: None), \
             mock.patch.object(brand.time, "monotonic", side_effect=lambda: next(ticks, 3.0)):
            brand.arrive(art.MARK)
        self.assertTrue(any((lf & termios.ECHO) == 0 for lf in seen_lflags), seen_lflags)
        self.assertEqual(seen_lflags[-1] & termios.ECHO, termios.ECHO)

        # 2. _terminal_size() prefers real kernel os.get_terminal_size over stale $COLUMNS
        with mock.patch.dict(os.environ, {"COLUMNS": "120", "LINES": "40"}, clear=False), \
             mock.patch.object(os, "get_terminal_size", return_value=os.terminal_size((70, 28))):
            self.assertEqual(ui._terminal_size(fd=1), (70, 28))
        # Falls back cleanly when kernel returns 0x0 (unsized PTY)
        with mock.patch.dict(os.environ, {"COLUMNS": "80", "LINES": "24"}, clear=False), \
             mock.patch.object(os, "get_terminal_size", return_value=os.terminal_size((0, 0))):
            self.assertEqual(ui._terminal_size(fd=1), (80, 24))

        # 3. _rewind_rows() scales jump when terminal shrank so old wrapped box borders are erased
        self.assertEqual(ui._rewind_rows(2, 111, 112, 30), 2)
        self.assertEqual(ui._rewind_rows(2, 111, 70, 30), 4)
        self.assertEqual(ui._rewind_rows(0, 111, 70, 30), 0)

        # 4. EscCancelWatcher stays active around tool steps and pauses cleanly during _ask()
        r_fd, w_fd = os.pipe()
        try:
            with ui.EscCancelWatcher(fd=r_fd, esc_timeout=0.03) as w:
                self.assertIsNotNone(w._thread)
                with w.pause():
                    self.assertIsNone(w._thread)
                self.assertIsNotNone(w._thread)
        finally:
            os.close(r_fd)
            os.close(w_fd)

        # Agent.run keeps _esc_watcher active during tool execution (do_read) and cancels on Esc
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            seen_watcher_during_tool: list[bool] = []
            steps = iter([
                json.dumps({"tool": "read", "path": "a.py", "from": 1}),
                json.dumps({"tool": "answer", "text": "done"}),
            ])

            bot = ag.Agent(
                root,
                yes=True,
                think=lambda *a, **k: {"ok": True, "reply": next(steps)},
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"},
                backup_dir=root / ".bk",
            )
            orig_read = bot.do_read

            def spy_read(act):
                seen_watcher_during_tool.append(bot._esc_watcher is not None)
                return orig_read(act)

            bot.do_read = spy_read  # type: ignore[method-assign]
            with contextlib.redirect_stdout(io.StringIO()):
                res = bot.run("read a.py")
            self.assertTrue(res["ok"], res)
            self.assertEqual(seen_watcher_during_tool, [True])
            self.assertIsNone(bot._esc_watcher)

    def test_fast_do_survey_and_json_field_streamer(self) -> None:
        # 1. do_survey skips giant cache/deps/dataset dirs and finishes fast
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "src").mkdir()
            (root / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
            for heavy in ("node_modules", ".venv-mlx", ".model-cache", "source-data"):
                d = root / heavy / "nested"
                d.mkdir(parents=True)
                (d / "giant.bin").write_bytes(b"0" * 1024)
            bot = ag.Agent(root, yes=True, backup_dir=root / ".bk")
            t0 = time.monotonic()
            with contextlib.redirect_stdout(io.StringIO()):
                out = bot.do_survey({"path": "."})
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.5)
            self.assertIn("- src:", out)
            self.assertIn("node_modules/ (deps/cache, skipped)", out)
            self.assertIn(".model-cache/ (deps/cache, skipped)", out)
            self.assertIn("source-data/ (deps/cache, skipped)", out)

        # 2. _JsonFieldStreamer incrementally decodes escapes (\n, \", \\, \t, \uXXXX) for done & thought
        got_ans: list[str] = []
        got_thought: list[str] = []
        streamer = ag._JsonFieldStreamer(on_answer=got_ans.append, on_thought=got_thought.append)
        payload = '{"thought": "Plan:\\n\\t1. Check \\"a\\"", "done": "Fixed!\\nPath: C:\\\\app\\u0021"}'
        for i in range(0, len(payload), 2):
            streamer.feed(payload[i : i + 2])
        self.assertTrue(streamer.thought_streamed)
        self.assertTrue(streamer.already_streamed)
        self.assertEqual("".join(got_thought), 'Plan:\n\t1. Check "a"')
        self.assertEqual("".join(got_ans), "Fixed!\nPath: C:\\app!")

        # 3. Does NOT stream `text` field of non-answer tool calls (e.g. search)
        search_ans: list[str] = []
        s2 = ag._JsonFieldStreamer(on_answer=search_ans.append)
        s2.feed('{"tool": "search", "text": "secret_query", "path": "."}')
        self.assertFalse(s2.already_streamed)
        self.assertEqual(search_ans, [])

        # 4. Streams `tool: answer` + `text` live without double-printing in Agent.run()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            reply_json = json.dumps({"tool": "answer", "text": "Line 1\nLine 2 \"ok\""})

            def stream_think(_url, _msgs, **kw):
                for i in range(0, len(reply_json), 4):
                    if kw.get("on_chunk"):
                        kw["on_chunk"](reply_json[i : i + 4])
                return {"ok": True, "reply": reply_json}

            bot = ag.Agent(
                root,
                yes=True,
                think=stream_think,
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"},
                backup_dir=root / ".bk",
            )
            cap = io.StringIO()
            with contextlib.redirect_stdout(cap):
                res = bot.run("say hello")
            self.assertTrue(res["ok"])
            self.assertEqual(cap.getvalue().count('Line 2 "ok"'), 1)

    def test_survey_loop_breaker_and_guaranteed_final_synthesis(self) -> None:
        # 1. Survey loop breaker: rejects cache dirs, duplicate path, and 4th consecutive survey
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            for name in ("a", "b", "c", "d", ".model-cache"):
                (root / name).mkdir()
                (root / name / "f.py").write_text("x = 1\n", encoding="utf-8")
            bot = ag.Agent(root, yes=True, backup_dir=root / ".bk")
            with contextlib.redirect_stdout(io.StringIO()):
                cache_msg = bot.do_survey({"path": ".model-cache"})
                self.assertIn("cache, or dataset folder", cache_msg)
                ok1 = bot.do_survey({"path": "a"})
                self.assertIn("Under ", ok1)
                dup = bot.do_survey({"path": "a"})
                self.assertIn("already surveyed", dup)
                bot.do_survey({"path": "b"})
                bot.do_survey({"path": "c"})
                fourth = bot.do_survey({"path": "d"})
                self.assertIn("Stop calling Survey()", fourth)

        # 2. Guaranteed final synthesis on hitting max_steps (never returns "I stopped after ... without finishing.")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "src").mkdir()
            (root / "src" / "dead.py").write_text("def unused_fn():\n    return 1\n", encoding="utf-8")
            calls = {"n": 0}

            def step_think(_url, msgs, **kw):
                calls["n"] += 1
                schema_opts = (kw.get("extra") or {}).get("response_format", {}).get("json_schema", {}).get("schema", {}).get("anyOf", [])
                if len(schema_opts) == 1 and schema_opts[0].get("properties", {}).get("tool", {}).get("const") == "answer":
                    return {"ok": True, "reply": json.dumps({"tool": "answer", "text": "Found dead code: unused_fn in src/dead.py."})}
                return {"ok": True, "reply": json.dumps({"tool": "list", "path": f"dir_{calls['n']}"})}

            bot = ag.Agent(
                root,
                yes=True,
                think=step_think,
                connect=lambda: {"url": "http://127.0.0.1:9", "role": "micro"},
                backup_dir=root / ".bk",
            )
            with mock.patch.dict(os.environ, {"NALU_MAX_STEPS": "4"}, clear=False), \
                 mock.patch.object(bot, "do_list", side_effect=lambda a: f"listed {a['path']}"), \
                 contextlib.redirect_stdout(io.StringIO()):
                res = bot.run("what dead code is in my repo")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["state"], "done")
            self.assertIn("unused_fn in src/dead.py", res["answer"])
            self.assertNotIn("without finishing", res["answer"])


class TestAlwaysOnParallelSwarm(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name).resolve()
        self.sfile = self.tmp / "swarm.json"
        self._env = mock.patch.dict(os.environ, {"NALU_SWARM_FILE": str(self.sfile)}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)
        self.st = swarm.SwarmState()

    def test_always_on_default_swarm_presets_sync_and_sub_swarms(self) -> None:
        self.assertTrue(self.st.always_on)
        self.assertEqual(self.st.mode, "parallel")
        self.assertEqual([w.name for w in self.st.active_workers()], ["scout", "architect", "coder", "critic"])
        self.assertEqual(self.st.total_slots(), 4)

        # Tie a model with a 2-worker sub-swarm and verify 0600 persistence
        r1 = swarm.tie_model_swarm("qwen25_coder_7b_obl", role="coder", workers=2, name="qwen-squad", state=self.st)
        self.assertTrue(r1["ok"], r1)
        self.assertEqual(r1["worker"]["count"], 2)
        self.assertEqual([s["name"] for s in r1["worker"]["sub_swarm"]], ["qwen-squad-1", "qwen-squad-2"])
        self.assertEqual(self.st.total_slots(), 6)
        self.assertEqual(self.sfile.stat().st_mode & 0o777, 0o600)
        reloaded = swarm.SwarmState.load(self.sfile)
        self.assertEqual(reloaded.total_slots(), 6)

        # Role-sharded sub-swarm
        r2 = swarm.tie_model_swarm("llama_cpu", name="llama-pair", sub_roles=("reviewer", "tester"), state=self.st)
        self.assertTrue(r2["ok"], r2)
        self.assertEqual([s["role"] for s in r2["worker"]["sub_swarm"]], ["reviewer", "tester"])

        # Core workers cannot be accidentally untied, custom workers untie cleanly
        core_deny = swarm.untie_worker("scout", state=self.st)
        self.assertFalse(core_deny["ok"])
        rm = swarm.untie_worker("qwen-squad", state=self.st)
        self.assertTrue(rm["ok"], rm)
        self.assertEqual(rm["removed"], ["qwen-squad"])

        # sync_tied_models mirrors tied models without duplicating existing workers
        added = swarm.sync_tied_models(["compact", "gemma_cpu", "devstral_24b_obl"], state=self.st)
        self.assertEqual(added, ["devstral_24b_obl"])
        self.assertEqual(swarm.sync_tied_models(["compact", "gemma_cpu", "devstral_24b_obl"], state=self.st), [])

        # Presets and modes via command handler
        self.assertIn("race", swarm.handle_swarm_command("mode race", state=self.st))
        self.assertEqual(self.st.mode, "race")
        self.assertIn("council", swarm.handle_swarm_command("preset council", state=self.st))
        self.assertEqual(self.st.preset, "council")
        self.assertIn("Swarm [", swarm.handle_swarm_command("status", state=self.st))
        self.assertIn("reset", swarm.handle_swarm_command("reset", state=self.st).lower())
        self.assertEqual(self.st.total_slots(), 4)

    def test_attach_external_swarm_cli_and_loopback_ssrf_guard(self) -> None:
        with mock.patch.object(swarm.shutil, "which", side_effect=lambda n: "/usr/local/bin/codex" if n == "codex" else None):
            r_cli = swarm.attach_external_swarm("codex", role="coder", workers=2, state=self.st)
        self.assertTrue(r_cli["ok"], r_cli)
        self.assertTrue(r_cli["installed"])
        self.assertEqual(r_cli["worker"]["kind"], "external_cli")
        self.assertEqual(r_cli["worker"]["count"], 2)

        # Valid loopback URLs accepted
        for ok_url in ("http://127.0.0.1:8080", "http://localhost:11434/v1", "http://[::1]:8000"):
            res = swarm.attach_external_swarm(ok_url, role="specialist", state=self.st)
            self.assertTrue(res["ok"], f"{ok_url}: {res}")
            self.assertEqual(res["worker"]["kind"], "http_loopback")

        # Non-loopback / metadata / credentialed URLs strictly refused (SSRF protection)
        for bad_url in (
            "http://example.com:8080",
            "https://api.openai.com/v1",
            "http://169.254.169.254/latest/meta-data",
            "http://10.0.0.5:8080",
            "http://192.168.1.20:8080",
            "http://user:pass@127.0.0.1:8080",
        ):
            res = swarm.attach_external_swarm(bad_url, state=self.st)
            self.assertFalse(res["ok"], f"Should have rejected {bad_url}: {res}")

    def test_parallel_workers_true_concurrency_and_race_returns_fast_winner(self) -> None:
        # 1. Parallel execution: 3 workers sleeping 0.15s finish in well under 0.40s
        def _sleep_worker(tag: str) -> str:
            time.sleep(0.15)
            return f"done:{tag}"

        t0 = time.monotonic()
        par = swarm.run_parallel_workers([
            ("w1", "task 1", lambda: _sleep_worker("1")),
            ("w2", "task 2", lambda: _sleep_worker("2")),
            ("w3", "task 3", lambda: _sleep_worker("3")),
        ])
        elapsed_par = time.monotonic() - t0
        self.assertLess(elapsed_par, 0.38, f"Expected parallel <0.38s, took {elapsed_par:.3f}s")
        self.assertEqual([r["result"] for r in par], ["done:1", "done:2", "done:3"])
        self.assertTrue(all(r["ok"] for r in par))

        # 2. Race execution: fast 0.03s worker wins immediately without waiting for 2.5s slow worker
        def _slow(cancel_event=None):
            if cancel_event is not None:
                cancel_event.wait(2.5)
            else:
                time.sleep(2.5)
            return "slow-answer"

        def _fast():
            time.sleep(0.03)
            return "fast-winner"

        def _broken():
            raise RuntimeError("boom")

        t1 = time.monotonic()
        raced = swarm.run_race_workers([
            ("broken", "fails", _broken),
            ("slow", "slow model", _slow),
            ("fast", "fast model", _fast),
        ])
        elapsed_race = time.monotonic() - t1
        self.assertTrue(raced["ok"], raced)
        self.assertEqual(raced["winner"], "fast")
        self.assertEqual(raced["result"], "fast-winner")
        self.assertLess(elapsed_race, 0.35, f"Race should return immediately, took {elapsed_race:.3f}s")

    def test_repo_scout_ast_dead_code_under_250ms_and_agent_parallel_swarm(self) -> None:
        repo = self.tmp / "sample_repo"
        (repo / "src").mkdir(parents=True)
        (repo / ".model-cache").mkdir()
        (repo / ".model-cache" / "ignored.py").write_text("import json\ndef cache_fn(): pass\n", encoding="utf-8")
        (repo / "src" / "service.py").write_text(
            "import os\n"
            "import math\n\n"
            "def active_fn(x):\n"
            "    return math.sqrt(x)\n"
            "    dead_after_return = 1\n\n"
            "def orphan_dead_helper(y):\n"
            "    return y * 2\n",
            encoding="utf-8",
        )
        (repo / "src" / "main.py").write_text("from src.service import active_fn\nprint(active_fn(9))\n", encoding="utf-8")

        rep = swarm.run_repo_scout(repo, "find dead code and unused imports", max_ms=250)
        self.assertTrue(rep["ok"])
        self.assertLess(rep["elapsed_ms"], 250.0)
        kinds = {(f["kind"], f["symbol"]) for f in rep["findings"]}
        self.assertIn(("unused_import", "os"), kinds)
        self.assertIn(("unreachable", "active_fn"), kinds)
        self.assertIn(("unused_def", "orphan_dead_helper"), kinds)
        # Never scans .model-cache
        self.assertFalse(any(".model-cache" in f["file"] for f in rep["findings"]))

        # Agent.run launches scout in parallel, renders Swarm banner, and feeds scout findings into context
        seen_first_prompt: list[str] = []

        def fake_think(_url, msgs, **_kw):
            seen_first_prompt.append(msgs[1]["content"])
            return {"ok": True, "reply": json.dumps({"tool": "answer", "text": "Found unused import os and orphan_dead_helper."})}

        bot = ag.Agent(
            repo,
            yes=True,
            think=fake_think,
            connect=lambda: {"url": "http://127.0.0.1:9", "role": "compact", "ctx": 16384},
            backup_dir=self.tmp / ".bk",
        )
        cap = io.StringIO()
        with mock.patch.object(ag, "_context_size", return_value=16384), \
             contextlib.redirect_stdout(cap):
            res = bot.run("what dead code is in this repo?")
        self.assertTrue(res["ok"], res)
        self.assertIn("Swarm [", cap.getvalue())
        self.assertIn("scout (local AST)", cap.getvalue())
        self.assertIn("orphan_dead_helper", seen_first_prompt[0])
        self.assertGreaterEqual(res["swarm"]["scoutFindings"], 3)

    def test_live_routing_followups_chat_disclaimer_handoff_and_repeat_synthesis(self) -> None:
        repo = self.tmp / "git_proj"
        (repo / ".git").mkdir(parents=True)
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        old_cwd = os.getcwd()
        os.chdir(repo)
        try:
            # All 6 live user prompts MUST route straight to Agent
            for q in (
                "ok then fix those issues in the code",
                "did these edits go to the repo?",
                "can you do it",
                "go ahead and apply those fixes",
                "apply the changes",
                "fix those security risks",
                "ok what are security risks of the repo?",
                "clean up the dead code",
            ):
                self.assertTrue(ag.wants_agent(q), q)

            # Short confirmation follow-ups route when had_repo_context=True, not for casual chat without context
            self.assertTrue(ag.wants_agent("go ahead", had_repo_context=True))
            self.assertTrue(ag.wants_agent("yes", had_repo_context=True))
            self.assertFalse(ag.wants_agent("go ahead", had_repo_context=False))
            self.assertFalse(ag.wants_agent("write me a poem"))
            self.assertFalse(ag.wants_agent("explain recursion"))
            self.assertFalse(ag.wants_agent("What is the capital of France?"))

            # Plain chat falsely claiming it cannot modify files triggers handoff to Agent
            self.assertTrue(ag.chat_offers_a_look("I cannot directly modify files in your repository."))
            self.assertTrue(ag.chat_offers_a_look("I can't edit files directly on disk."))
        finally:
            os.chdir(old_cwd)

        # seen[key] > 3 triggers clean answer-only synthesis when model honors answer_schema
        read_call = json.dumps({"tool": "read", "path": "app.py", "from": 1})

        def repeat_then_synth(_url, _msgs, **kw):
            opts = (kw.get("extra") or {}).get("response_format", {}).get("json_schema", {}).get("schema", {}).get("anyOf", [])
            if len(opts) == 1 and opts[0].get("properties", {}).get("tool", {}).get("const") == "answer":
                return {"ok": True, "reply": json.dumps({"tool": "answer", "text": "Security audit summary: app.py has no critical risks."})}
            return {"ok": True, "reply": read_call}

        bot = ag.Agent(
            repo,
            yes=True,
            think=repeat_then_synth,
            connect=lambda: {"url": "http://127.0.0.1:9", "role": "compact", "ctx": 16384},
            backup_dir=self.tmp / ".bk",
        )
        with contextlib.redirect_stdout(io.StringIO()):
            res = bot.run("ok what are security risks of the repo?")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["state"], "done")
        self.assertIn("Security audit summary", res["answer"])
        self.assertNotIn("kept repeating", res["answer"])

        # GitHub / git action verbs route straight to Agent inside a project
        os.chdir(repo)
        try:
            for gq in ("commit these changes", "push to github", "create a pr", "open a pull request"):
                self.assertTrue(ag.wants_agent(gq), gq)
        finally:
            os.chdir(old_cwd)

        # Duplicate Read() slice steers model immediately instead of re-reading same lines
        bot_dup = ag.Agent(repo, yes=True, backup_dir=self.tmp / ".bk")
        with contextlib.redirect_stdout(io.StringIO()):
            first_r = bot_dup.do_read({"path": "app.py", "from": 1})
            second_r = bot_dup.do_read({"path": "app.py", "from": 1})
        self.assertIn("x = 1", first_r)
        self.assertIn("already read lines 1-1", second_r)

        # Good draft report is preserved when a revision retries and hits repeat loop without returning a new answer
        draft_report = (
            "Security review of the repository:\n"
            "1. Validate user inputs in api routes.\n"
            "2. Ensure session cookies set HttpOnly and Secure.\n"
            "I can also check the remaining config files if you want."
        )
        script = iter([
            json.dumps({"tool": "answer", "text": draft_report}),
            read_call,
            read_call,
            read_call,
            read_call,
            read_call,
        ])
        bot_draft = ag.Agent(
            repo,
            yes=True,
            think=lambda *a, **k: {"ok": True, "reply": next(script, read_call)},
            connect=lambda: {"url": "http://127.0.0.1:9", "role": "compact", "ctx": 16384},
            backup_dir=self.tmp / ".bk",
        )
        with contextlib.redirect_stdout(io.StringIO()):
            res_draft = bot_draft.run("ok what are security risks of the repo?")
        self.assertTrue(res_draft["ok"], res_draft)
        self.assertIn("Security review of the repository", res_draft["answer"])
        self.assertNotIn("kept repeating", res_draft["answer"])

    def test_ide_edit_card_split_default_narrow_fallback_and_width_clamping(self) -> None:
        import nalu_agent as ag
        import nalu_code_engine as ce
        import nalu_logo as ui

        old_src = "def calc(a, b):\n    # old 中文 note 🚀\n    return a - b\n"
        new_src = "def calc(a, b):\n    # updated 中文 note 🚀 with a very long trailing explanation that must clamp cleanly\n    return a + b\n"
        diff = ce.make_unified_diff(old_src, new_src, "src/calc.py")

        # Wide terminal (>= 92 cols) defaults to framed side-by-side Current (-) | Updated (+)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NALU_DIFF_STYLE", None)
            wide_card = ag.render_edit_card("src/calc.py", diff, action="Edit", width=104, force_color=False)
            narrow_card = ag.render_edit_card("src/calc.py", diff, action="Edit", width=80, force_color=False)

        self.assertIn("╭─ Update src/calc.py (+2 -2)", wide_card)
        self.assertIn("Current (-)", wide_card)
        self.assertIn("Updated (+)", wide_card)
        self.assertIn("┼", wide_card)  # side-by-side split column divider
        self.assertIn("-    return a - b", wide_card)
        self.assertIn("+    return a + b", wide_card)

        # Every framed border/content line has identical exact display width (zero wrap / skew)
        wide_widths = {ui.visible_width(ln) for ln in wide_card.splitlines()}
        self.assertEqual(len(wide_widths), 1, f"Mismatched row widths: {wide_widths}\n{wide_card}")

        # Narrow terminal (< 92 cols) falls back to clean stacked Current (-) -> Updated (+)
        self.assertIn("Current (-)  →  Updated (+)", narrow_card)
        self.assertNotIn("┼", narrow_card)
        narrow_widths = {ui.visible_width(ln) for ln in narrow_card.splitlines()}
        self.assertEqual(len(narrow_widths), 1, f"Mismatched narrow widths: {narrow_widths}\n{narrow_card}")

        # Create and Delete cards render clean headers & exact widths
        create_diff = ce.make_unified_diff("", "print('hello')\nprint('world')\n", "hello.py")
        create_card = ag.render_edit_card("hello.py", create_diff, action="Create", width=100, force_color=False)
        self.assertIn("Create hello.py (+2)", create_card)
        self.assertEqual(len({ui.visible_width(ln) for ln in create_card.splitlines()}), 1)

        del_diff = ce.make_unified_diff("old_line_1\nold_line_2\n", "", "obsolete.py")
        del_card = ag.render_edit_card("obsolete.py", del_diff, action="Delete", width=100, force_color=False)
        self.assertIn("Delete obsolete.py (-2)", del_card)
        self.assertIn("-old_line_1", del_card)
        self.assertEqual(len({ui.visible_width(ln) for ln in del_card.splitlines()}), 1)

        # NALU_DIFF_STYLE=unified overrides wide default cleanly
        with mock.patch.dict(os.environ, {"NALU_DIFF_STYLE": "unified"}, clear=False):
            forced_uni = ag.render_edit_card("src/calc.py", diff, action="Edit", width=110, force_color=False)
        self.assertIn("Current (-)  →  Updated (+)", forced_uni)
        self.assertNotIn("┼", forced_uni)

    def test_bypass_auto_edit_live_side_by_side_and_running_ticker(self) -> None:
        import nalu_agent as ag
        import nalu_harness as harness

        repo = self.tmp / "bypass_repo"
        repo.mkdir()
        (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        asked: list[str] = []

        # Default HarnessState uses auto-edit (bypasses edit y/n prompts while rendering live side-by-side cards + ticker)
        h = harness.HarnessState()
        self.assertEqual(h.approval_mode, "auto-edit")
        bot = ag.Agent(repo, ask=lambda q: asked.append(q) or "n", backup_dir=self.tmp / ".bk", harness=h)
        self.assertEqual(bot.mode, "edits")

        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(buf):
            os.environ.pop("NALU_DIFF_STYLE", None)
            r1 = bot.do_edit({"path": "calc.py", "old": "return a - b", "new": "return a + b"})
            r2 = bot.do_write({"path": "helper.py", "content": "def ok():\n    return True\n"})
        out = buf.getvalue()
        self.assertEqual(asked, [])
        self.assertIn("Saved", r1)
        self.assertIn("Saved", r2)
        self.assertIn("╭─ Update calc.py (+1 -1)", out)
        self.assertIn("Current (-)", out)
        self.assertIn("Updated (+)", out)
        self.assertIn("Applied calc.py (+1 -1)", out)
        self.assertIn("Applied helper.py (+2)", out)
        self.assertIn("Session changes: M calc.py (+1 -1), A helper.py (+2)", out)

    def test_interactive_approval_menu_toggles_session_allow_and_feedback(self) -> None:
        import nalu_agent as ag

        repo = self.tmp / "menu_repo"
        repo.mkdir()
        long_old = "".join(f"line_{i} = {i}\n" for i in range(1, 50))
        long_new = long_old.replace("line_1 = 1", "line_1 = 100").replace("line_45 = 45", "line_45 = 450")
        (repo / "big.py").write_text(long_old, encoding="utf-8")
        (repo / "extra.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "drop.py").write_text("bye = True\n", encoding="utf-8")

        # 1. [s] toggles split<->unified, [d] renders full diff, then [n keep the helper] skips & forwards feedback
        answers = iter(["s", "d", "n keep the helper"])
        prompts: list[str] = []
        bot = ag.Agent(repo, mode="ask", ask=lambda q: prompts.append(q) or next(answers), backup_dir=self.tmp / ".bk")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            res_fb = bot.do_write({"path": "big.py", "content": long_new})
        out = buf.getvalue()
        self.assertEqual(len(prompts), 3)  # initial + after [s] + after [d]
        self.assertIn("Current (-)  →  Updated (+)", out)  # toggled to unified
        self.assertIn("line_45 = 450", out)  # full untruncated diff shown after [d]
        self.assertIn("said no", res_fb)
        self.assertIn("keep the helper", res_fb)
        self.assertEqual((repo / "big.py").read_text(encoding="utf-8"), long_old)

        # 2. [a] applies edit AND switches session mode to 'edits' (bypassing next edit prompt)
        asked2: list[str] = []
        bot2 = ag.Agent(repo, mode="ask", ask=lambda q: asked2.append(q) or "a", backup_dir=self.tmp / ".bk")
        with contextlib.redirect_stdout(io.StringIO()):
            r1 = bot2.do_edit({"path": "extra.py", "old": "x = 1", "new": "x = 2"})
            r2 = bot2.do_edit({"path": "extra.py", "old": "x = 2", "new": "x = 3"})
        self.assertIn("Saved", r1)
        self.assertIn("Saved", r2)
        self.assertEqual(bot2.mode, "edits")
        self.assertEqual(len(asked2), 1)
        self.assertEqual((repo / "extra.py").read_text(encoding="utf-8"), "x = 3\n")

        # 3. do_delete renders Delete preview card before confirmation and ticker after Trash move
        trash = self.tmp / "trash_menu"
        with mock.patch.dict(os.environ, {"NALU_TRASH": str(trash)}, clear=False):
            buf_del = io.StringIO()
            bot_del = ag.Agent(repo, mode="ask", ask=lambda _q: "y", backup_dir=self.tmp / ".bk")
            with contextlib.redirect_stdout(buf_del):
                r_del = bot_del.do_delete({"path": "drop.py"})
            out_del = buf_del.getvalue()
        self.assertIn("Moved to the Trash", r_del)
        self.assertIn("Delete drop.py (-1)", out_del)
        self.assertIn("-bye = True", out_del)
        self.assertIn("Deleted drop.py (-1)", out_del)
        self.assertFalse((repo / "drop.py").exists())

    def test_named_folder_no_hyphenated_hijack_and_same_failure_re_escalates(self) -> None:
        import nalu_agent as ag
        import nalu_ensemble as ens

        # 1. Regression for #145: "built-in train loop" in an empty /tmp dir or repo must NEVER hijack to ~/train
        empty_work = self.tmp / "showdown-nalu"
        empty_work.mkdir()
        prompt_nalu = (
            "Create train_ai.nalu that trains a model for 20,000 steps using "
            "NaluLang's built-in train loop and vectors/dot."
        )
        self.assertEqual(ag.named_folder(prompt_nalu, empty_work), empty_work.resolve())
        self.assertEqual(ag.named_folder("train a neural net in python", empty_work), empty_work.resolve())
        self.assertEqual(ag.named_folder(prompt_nalu, Path.home().resolve()), Path.home().resolve())
        # Explicit repo noun still resolves ~/train when ~/train exists
        train_dir = (Path.home() / "train").resolve()
        if train_dir.is_dir() and (train_dir / ".git").exists():
            self.assertEqual(ag.named_folder("check tests in the train repo", empty_work), train_dir)

        # 2. Regression for #145: _same_failure normalizes fluctuating float losses & escalates new error classes
        repo = self.tmp / "esc_repo"
        repo.mkdir()
        (repo / "train_ai.py").write_text("assert False\n", encoding="utf-8")
        st = ens.EnsembleState(primary="micro", tied=["gemma_cpu"])
        esc_calls: list[str] = []

        def fake_esc(_task, _cmd, out, _ctx, **_kw):
            esc_calls.append(out.strip())
            return "Diagnosis from tied specialist (gemma_cpu): remove synthetic noise floor."

        bot = ag.Agent(repo, yes=True, backup_dir=self.tmp / ".bk", ensemble=st)
        bot.changed.append("train_ai.py")
        with mock.patch.object(ens, "escalate_failure", side_effect=fake_esc):
            h1 = bot._same_failure("python3 train_ai.py", False, "Traceback:\nValueError: bad shape\n")
            self.assertIn("gemma_cpu", h1)
            # New failure class (AssertionError) escalates cleanly instead of being skipped
            h2 = bot._same_failure("python3 train_ai.py", False, "Traceback:\nAssertionError: Final loss 0.009652 is not < 0.001\n")
            self.assertIn("gemma_cpu", h2)
            # Fluctuating float on the same AssertionError is recognized as the SAME failure immediately
            h3 = bot._same_failure("python3 train_ai.py", False, "Traceback:\nAssertionError: Final loss 0.009814 is not < 0.001\n")
            self.assertIn("exactly the failure from the last time", h3)
            self.assertEqual(len(esc_calls), 2)

    def test_prior_report_context_preserved_and_fix_one_routing(self) -> None:
        import nalu_agent as ag

        repo = self.tmp / "memory_repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")

        # 1. wants_agent catches natural "fix one / fix this / one of the above" follow-ups in a repo
        old_cwd = os.getcwd()
        os.chdir(repo)
        try:
            for q in (
                "just fix one of the above",
                "fix one of the above",
                "ok can you fix one thing",
                "fix one",
                "fix this",
                "fix that",
                "fix it",
            ):
                self.assertTrue(ag.wants_agent(q), q)
        finally:
            os.chdir(old_cwd)

        # 2. Agent.run preserves full recent ~2,200-char report on n_ctx >= 8192 and adds prior-issue cue
        long_report = (
            "## Security Risks in Your Repo\n"
            + "".join(f"- Risk #{i}: detailed finding description padding text in api/handler_{i}.ts.\n" for i in range(1, 20))
            + "- Risk #20: CSRF token validation missing in api/auth.ts line 142.\n"
        )
        self.assertGreater(len(long_report), 1500)
        heard: list[str] = []

        def fake_think(_url, msgs, **_kw):
            heard.append(str(msgs[1]["content"]))
            return {"ok": True, "reply": json.dumps({"tool": "answer", "text": "Fixed Risk #20 in api/auth.ts."})}

        bot = ag.Agent(
            repo,
            yes=True,
            think=fake_think,
            connect=lambda: {"url": "http://127.0.0.1:9", "role": "compact", "ctx": 16384},
            backup_dir=self.tmp / ".bk",
        )
        before = [
            {"role": "user", "content": "what are my security risks with this repo"},
            {"role": "assistant", "content": long_report},
        ]
        with contextlib.redirect_stdout(io.StringIO()):
            res = bot.run("just fix one of the above", before=before)
        self.assertTrue(res["ok"])
        self.assertIn("Risk #20: CSRF token validation missing in api/auth.ts line 142.", heard[0])
        self.assertIn("Pick the concrete issue from Earlier talk", heard[0])

    def test_per_worker_github_binding_persistence_banner_validation_and_clear(self) -> None:
        import nalu_swarm as swarm

        sw_file = self.tmp / "swarm_gh.json"
        st = swarm.SwarmState()
        with mock.patch.dict(os.environ, {"NALU_SWARM_FILE": str(sw_file)}, clear=False):
            # 1. Bind two independent agents to two different GitHub accounts/repos/branches
            r1 = swarm.bind_worker_github("coder", "alice/frontend", account="alice", branch="feat/ui", remote="alice-fe", state=st)
            self.assertTrue(r1["ok"], r1)
            r2 = swarm.attach_external_swarm(
                "codex",
                name="codex-be",
                role="backend",
                github="git@github.com:bob/backend.git",
                gh_account="bob",
                branch="feat/api",
                state=st,
            )
            self.assertTrue(r2["ok"], r2)
            # 3. Tie a multi-worker sub-swarm with its own GitHub + account-only bind on scout
            r3 = swarm.tie_model_swarm(
                "llama_cpu",
                role="research",
                workers=2,
                name="ml-team",
                github="https://github.com/org/ml-lab",
                gh_account="mlbot",
                branch="exp/v2",
                state=st,
            )
            self.assertTrue(r3["ok"], r3)
            out_acc = swarm.handle_swarm_command("github scout --account carol", state=st)
            self.assertIn("gh:@carol", out_acc)

            # Expanded slots inherit each worker's independent GitHub binding
            slots = {s["name"]: s for s in st.expanded_workers()}
            self.assertEqual(slots["coder"]["github_repo"], "alice/frontend")
            self.assertEqual(slots["coder"]["github_account"], "alice")
            self.assertEqual(slots["coder"]["github_branch"], "feat/ui")
            self.assertEqual(slots["codex-be"]["github_repo"], "bob/backend")
            self.assertEqual(slots["codex-be"]["github_url"], "git@github.com:bob/backend.git")
            self.assertEqual(slots["codex-be"]["github_account"], "bob")
            self.assertEqual(slots["ml-team-1"]["github_repo"], "org/ml-lab")
            self.assertEqual(slots["ml-team-2"]["github_account"], "mlbot")
            self.assertEqual(slots["scout"]["github_account"], "carol")
            self.assertEqual(slots["scout"]["github_repo"], "")

            # Banner renders independent gh tags cleanly
            banner = swarm.render_swarm_banner(st.active_workers(), mode=st.mode, force_color=False)
            self.assertIn("gh:alice@alice/frontend#feat/ui", banner)
            self.assertIn("gh:bob@bob/backend#feat/api", banner)
            self.assertIn("gh:@carol", banner)

            # /swarm github list shows bindings and folder defaults
            listing = swarm.handle_swarm_command("github list", state=st)
            self.assertIn("alice@alice/frontend#feat/ui", listing)
            self.assertIn("remote=alice-fe", listing)
            self.assertIn("folder default", listing)  # critic / architect still unbound

            # Persistence (0600) + reload + zero secret storage + tampered JSON sanitization
            if os.name == "posix":
                self.assertEqual(sw_file.stat().st_mode & 0o777, 0o600)
            reloaded = swarm.SwarmState.load(sw_file)
            self.assertEqual(swarm.get_worker_github("coder", state=reloaded)["github_repo"], "alice/frontend")
            self.assertEqual(swarm.get_worker_github("codex-be", state=reloaded)["github_account"], "bob")

            tampered = json.loads(sw_file.read_text(encoding="utf-8"))
            tampered["workers"][0]["github_branch"] = "--upload-pack=evil"
            tampered["workers"][0]["github_account"] = "-evil;id"
            tampered["workers"][0]["github_url"] = "https://evil.example/a/b"
            tampered_worker = swarm.SwarmWorker.from_dict(tampered["workers"][0])
            self.assertIsNotNone(tampered_worker)
            self.assertEqual(tampered_worker.github_branch, "")
            self.assertEqual(tampered_worker.github_account, "")
            self.assertEqual(tampered_worker.github_repo, "")

            # Clear only coder's binding; other agents remain intact
            clr = swarm.handle_swarm_command("github coder clear", state=st)
            self.assertIn("Cleared GitHub binding for worker `coder`", clr)
            self.assertFalse(swarm.get_worker_github("coder", state=st)["bound"])
            self.assertEqual(swarm.get_worker_github("codex-be", state=st)["github_repo"], "bob/backend")

            # Strict validation rejects flag/shell/path injection on account, branch, remote, and repo
            for bad_acc in ("-flag", "alice;id", "alice/bob", "bad-", "a" * 45):
                self.assertFalse(swarm.validate_github_account(bad_acc)[0], bad_acc)
            for bad_br in ("-f", "feat..bad", "main.lock", "a@{0}", "br;whoami", "/lead", "trail/"):
                self.assertFalse(swarm.validate_git_branch(bad_br)[0], bad_br)
            for bad_rem in ("-evil", "a..b", "bad remote", "a/b"):
                self.assertFalse(swarm.validate_git_remote(bad_rem)[0], bad_rem)
            self.assertFalse(swarm.bind_worker_github("coder", "--upload-pack=evil", state=st)["ok"])
            self.assertFalse(swarm.bind_worker_github("coder", "https://evil.example/a/b", state=st)["ok"])

    def test_red_team_hardening_weights_mentions_only_looks_symlinks_ssrf_and_eval_rule(self) -> None:
        import nalu_agent as ag
        import nalu_permissions as perms
        import nalu_security_audit as sec_audit
        import nalu_security_review as sec_rev
        import nalu_session as sess
        import nalu_workspace_agent as ws

        # 1. Model weights & sensitive ~/.nalu files blocked in is_safe_target_path + Agent._path
        home = Path.home().resolve()
        for protected in (
            home / ".nalu" / "cli.json",
            home / ".nalu" / "phone_bridge_secret",
            home / ".nalu" / "chat_memory_line.json",
            home / ".nalu" / "models" / "nalu.gguf",
            self.tmp / "model.gguf",
            self.tmp / "weights.safetensors",
            self.tmp / "custom.nalum",
            self.tmp / "training" / ".model-cache" / "m.bin",
            self.tmp / "training" / "runs" / "ckpt.pt",
        ):
            ok, _ = ws.is_safe_target_path(protected)
            self.assertFalse(ok, str(protected))

        # 2. expand_mentions blocks outside paths and escaping symlinks
        ws_dir = self.tmp / "ws_mention"
        out_dir = self.tmp / "ws_outside"
        ws_dir.mkdir()
        out_dir.mkdir()
        (out_dir / "secret.txt").write_text("TOP_SECRET_DATA\n", encoding="utf-8")
        (ws_dir / "link.txt").symlink_to(out_dir / "secret.txt")
        text, attached = sess.expand_mentions(f"check @link.txt and @{out_dir / 'secret.txt'}", ws_dir)
        self.assertEqual(attached, [])
        self.assertNotIn("TOP_SECRET_DATA", text)

        # 3. only_looks blocks plan-mode bypasses & sensitive paths
        for bypass_cmd in (
            "find . -okdir sh -c id \\;",
            "find . -fprintf /tmp/x hi",
            "find . -fprint0 /tmp/x",
            "git diff --output=/tmp/x",
            "git diff --ext-diff",
            "git show --output=/tmp/x HEAD",
            "sort -o /tmp/x file.txt",
            "cat ~/.nalu/cli.json",
            "cat model.gguf",
        ):
            self.assertFalse(perms.only_looks(bypass_cmd), bypass_cmd)

        # 4. Rules.decide resolves symlinks (blocks symlink bypass on deny Read/Run)
        real_sec = ws_dir / "secrets" / "key.txt"
        real_sec.parent.mkdir()
        real_sec.write_text("k\n", encoding="utf-8")
        sym_sec = ws_dir / "innocent.txt"
        sym_sec.symlink_to(real_sec)
        rules_file = self.tmp / "rules.json"
        rules_file.write_text(json.dumps({"permissions": {"deny": ["Read(secrets/**)"]}}), encoding="utf-8")
        rules = perms.Rules(root=ws_dir, user_file=rules_file)
        self.assertEqual(rules.decide("Read", str(sym_sec))[0], "deny")
        self.assertEqual(rules.decide("Run", f"cat {sym_sec}")[0], "deny")

        # 5. Agent.do_web blocks internal SSRF URLs (loopback / metadata / RFC1918)
        bot = ag.Agent(ws_dir, yes=True, backup_dir=self.tmp / ".bk")
        with contextlib.redirect_stdout(io.StringIO()):
            for ssrf_url in ("http://127.0.0.1:18099/v1/models", "http://169.254.169.254/latest/meta-data", "http://10.0.0.1/"):
                res_w = bot.do_web({"url": ssrf_url})
                self.assertIn("blocked non-public address", res_w)

        # 6. read_referenced_files blocks prefix collision & symlinks
        ws_pref = self.tmp / "ws_mention_evil"
        ws_pref.mkdir()
        (ws_pref / "leak.txt").write_text("PREFIX_LEAK\n", encoding="utf-8")
        refs = ws.read_referenced_files("read link.txt and ../ws_mention_evil/leak.txt", ws_dir)
        self.assertNotIn("TOP_SECRET_DATA", refs)
        self.assertNotIn("PREFIX_LEAK", refs)

        # 7. nalu_security_review rejects git option-injection base (`--ext-diff`, `--output=/tmp/x`)
        top_rev, files_rev = sec_rev.changed_lines(Path(__file__).resolve().parents[3], base="--ext-diff")
        self.assertEqual(files_rev, {})
        top_rev2, files_rev2 = sec_rev.changed_lines(Path(__file__).resolve().parents[3], base="--output=/tmp/evil_diff")
        self.assertEqual(files_rev2, {})

        # 8. SEC-PY-EVAL-EXEC skips mx.eval while still catching bare dynamic code execution
        mx_file = self.tmp / "mlx_ok.py"
        mx_file.write_text("import mlx.core as mx\nmx.eval(x)\n", encoding="utf-8")
        self.assertEqual(sec_audit.scan_file(mx_file), [])
        bad_eval = self.tmp / "bad_eval.py"
        bad_eval.write_text("x = " + "ev" + "al(user_input)\n", encoding="utf-8")
        self.assertTrue(any(f.rule_id == "SEC-PY-EVAL-EXEC" for f in sec_audit.scan_file(bad_eval)))


if __name__ == "__main__":
    unittest.main()
