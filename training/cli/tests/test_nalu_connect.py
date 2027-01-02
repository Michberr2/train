#!/usr/bin/env python3
"""Isolated unit tests for Nalu Universal Connections Hub (nalu_connect.py)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

CLI_DIR = Path(__file__).resolve().parents[1]
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

import nalu_connect as nc  # noqa: E402


class TestNaluConnectCatalogAndStatus(unittest.TestCase):
    def test_builtin_catalogs_cover_expected_clis_and_mcps(self) -> None:
        expected_clis = {
            "github", "vercel", "cloudflare", "supabase", "neon", "docker",
            "fly", "railway", "aws", "stripe", "gcloud", "hf", "nalu",
        }
        expected_mcps = {
            "github", "vercel", "cloudflare", "linear", "sentry", "slack",
            "notion", "figma", "supabase", "neon", "stripe", "postgres",
            "filesystem", "playwright", "context7", "fetch",
        }
        self.assertTrue(expected_clis.issubset(nc.CLI_PROVIDERS.keys()))
        self.assertTrue(expected_mcps.issubset(nc.MCP_CATALOG.keys()))
        listing = nc.handle_connect_command("list")
        for cid in ("github", "vercel", "cloudflare", "supabase", "neon", "docker", "nalu"):
            self.assertIn(cid, listing)
        for mid in ("linear", "sentry", "slack", "notion", "figma", "playwright", "context7"):
            self.assertIn(mid, listing)

    def test_status_handles_missing_and_connected_binaries_without_tracebacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            nalu_home = Path(tmp) / ".nalu"
            nalu_home.mkdir(parents=True)
            (nalu_home / "cli.json").write_text(
                json.dumps({"baseUrl": "https://n4lu.com", "username": "alice"}),
                encoding="utf-8",
            )
            fake_bins = {"gh": "/usr/local/bin/gh", "vercel": "/usr/local/bin/vercel"}

            def fake_which(name: str) -> str | None:
                return fake_bins.get(name)

            def fake_run(argv: list[str], *, cwd: Path | None = None, timeout: float = 10.0) -> tuple[int, str]:
                if argv[0].endswith("gh"):
                    return 0, "Logged in to github.com account alice"
                if argv[0].endswith("vercel"):
                    return 1, "Not logged in"
                return 127, "not found"

            env = {"NALU_HOME": str(nalu_home), "NALU_MCP_FILE": str(nalu_home / "mcp.json")}
            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch.object(nc.shutil, "which", side_effect=fake_which), \
                 mock.patch.object(nc, "_run_safe", side_effect=fake_run):
                gh = nc.provider_status("github")
                vc = nc.provider_status("vercel")
                cf = nc.provider_status("cloudflare")
                nl = nc.provider_status("nalu")
                dash = nc.handle_connect_command("status", cwd=Path(tmp))

            self.assertEqual(gh["state"], "connected")
            self.assertEqual(vc["state"], "not_signed_in")
            self.assertEqual(cf["state"], "not_installed")
            self.assertEqual(nl["state"], "connected")
            self.assertIn("alice", nl["detail"])
            self.assertIn("CLI Connections:", dash)
            self.assertIn("github", dash)
            self.assertIn("vercel", dash)
            self.assertIn("cloudflare", dash)
            self.assertIn("nalu", dash)

    def test_nalu_status_never_leaks_session_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            nalu_home = Path(tmp) / ".nalu"
            nalu_home.mkdir(parents=True)
            fake_val = "sess_" + "z" * 32
            (nalu_home / "cli.json").write_text(
                json.dumps({"baseUrl": "https://n4lu.com", "username": "bob", "accessToken": fake_val}),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"NALU_HOME": str(nalu_home)}, clear=False):
                out = nc.handle_connect_command("nalu status")
            self.assertIn("bob", out)
            self.assertNotIn(fake_val, out)


class TestVercelGuardAndCommands(unittest.TestCase):
    def test_protected_deploy_repo_blocks_direct_vercel_deploy_and_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "protected_repo"
            nested = repo / "src" / "app"
            nested.mkdir(parents=True)
            (repo / "deploy.sh").write_text("#!/bin/sh\necho deploy\n", encoding="utf-8")
            (repo / "AGENTS.md").write_text("# Repo rules\n", encoding="utf-8")

            self.assertEqual(nc.is_protected_deploy_repo(repo), repo.resolve())
            self.assertEqual(nc.is_protected_deploy_repo(nested), repo.resolve())

            with mock.patch.object(nc, "_run_safe") as mock_run:
                for cmd in ("deploy", "deploy --prod", "prod", "--prod", "alias"):
                    res = nc.handle_vercel_command(cmd, cwd=nested, confirm_fn=lambda _: True)
                    self.assertIn("Blocked by release guard", res)
                    self.assertIn("./deploy.sh", res)
                    self.assertIn("npm run check:release", res)
                mock_run.assert_not_called()

    def test_real_train_repo_triggers_release_guard(self) -> None:
        train_root = CLI_DIR.parents[1]
        self.assertEqual(nc.is_protected_deploy_repo(train_root), train_root.resolve())
        self.assertEqual(nc.is_protected_deploy_repo(CLI_DIR), train_root.resolve())
        with mock.patch.object(nc, "_run_safe") as mock_run:
            res = nc.handle_vercel_command("deploy --prod", cwd=train_root, confirm_fn=lambda _: True)
        self.assertIn("Blocked by release guard", res)
        self.assertIn("./deploy.sh", res)
        mock_run.assert_not_called()

    def test_normal_repo_vercel_deploy_is_confirmation_gated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "normal_app"
            repo.mkdir()
            (repo / ".git").mkdir()
            (repo / ".vercel").mkdir()
            (repo / ".vercel" / "project.json").write_text(
                json.dumps({"projectName": "demo-site", "projectId": "prj_123"}),
                encoding="utf-8",
            )
            self.assertIsNone(nc.is_protected_deploy_repo(repo))

            calls: list[list[str]] = []

            def fake_run(argv: list[str], *, cwd: Path | None = None, timeout: float = 10.0) -> tuple[int, str]:
                calls.append(argv)
                return 0, "https://demo-site.vercel.app"

            with mock.patch.object(nc.shutil, "which", return_value="/usr/local/bin/vercel"), \
                 mock.patch.object(nc, "_run_safe", side_effect=fake_run):
                status = nc.handle_vercel_command("status", cwd=repo)
                self.assertIn("demo-site", status)
                calls.clear()

                cancelled = nc.handle_vercel_command("deploy --prod", cwd=repo, confirm_fn=lambda _: False)
                self.assertIn("Cancelled", cancelled)
                self.assertEqual(calls, [])

                confirmed = nc.handle_vercel_command("deploy --prod", cwd=repo, confirm_fn=lambda _: True)
                self.assertIn("https://demo-site.vercel.app", confirmed)
                self.assertEqual(calls, [["/usr/local/bin/vercel", "--prod"]])


class TestGitHubValidationAndCommands(unittest.TestCase):
    def test_validate_github_target_accepts_clean_and_rejects_injection(self) -> None:
        for raw, expected_url, expected_slug in (
            ("octocat/hello-world", "https://github.com/octocat/hello-world.git", "octocat/hello-world"),
            ("https://github.com/octocat/hello-world", "https://github.com/octocat/hello-world.git", "octocat/hello-world"),
            ("https://github.com/octocat/hello-world.git", "https://github.com/octocat/hello-world.git", "octocat/hello-world"),
            ("git@github.com:octocat/hello-world.git", "git@github.com:octocat/hello-world.git", "octocat/hello-world"),
        ):
            ok, url, slug = nc.validate_github_target(raw)
            self.assertTrue(ok, raw)
            self.assertEqual(url, expected_url)
            self.assertEqual(slug, expected_slug)

        for bad in (
            "",
            "--upload-pack=evil",
            "octocat/repo; rm -rf /",
            "octocat/repo && whoami",
            "https://evil.example/octocat/repo",
            "http://github.com/octocat/repo",
            "octocat/../escape",
            "octocat/.",
            "just-a-word",
        ):
            ok, _, slug = nc.validate_github_target(bad)
            self.assertFalse(ok, bad)
            self.assertEqual(slug, "")

    def test_github_connect_initializes_and_confirms_origin_replace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "proj"
            repo.mkdir()
            calls: list[list[str]] = []
            origin_url = ""

            def fake_run(argv: list[str], *, cwd: Path | None = None, timeout: float = 10.0) -> tuple[int, str]:
                nonlocal origin_url
                calls.append(argv)
                if "init" in argv:
                    (repo / ".git").mkdir(exist_ok=True)
                    return 0, "Initialized"
                if "get-url" in argv:
                    return (0, origin_url) if origin_url else (2, "no such remote")
                if "add" in argv and "origin" in argv:
                    origin_url = argv[-1]
                    return 0, ""
                if "set-url" in argv and "origin" in argv:
                    origin_url = argv[-1]
                    return 0, ""
                return 0, ""

            with mock.patch.object(nc, "_run_safe", side_effect=fake_run):
                bad = nc.handle_github_command("connect octocat/repo;whoami", cwd=repo)
                self.assertIn("clean GitHub repo", bad)
                self.assertEqual(calls, [])

                first = nc.handle_github_command("connect octocat/demo", cwd=repo)
                self.assertIn("Connected", first)
                self.assertEqual(origin_url, "https://github.com/octocat/demo.git")

                declined = nc.handle_github_command("connect octocat/other", cwd=repo, confirm_fn=lambda _: False)
                self.assertIn("Cancelled", declined)
                self.assertEqual(origin_url, "https://github.com/octocat/demo.git")

                replaced = nc.handle_github_command("connect octocat/other", cwd=repo, confirm_fn=lambda _: True)
                self.assertIn("Connected", replaced)
                self.assertEqual(origin_url, "https://github.com/octocat/other.git")

    def test_github_push_blocks_force_and_confirms_normal_push(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            calls: list[list[str]] = []

            def fake_run(argv: list[str], *, cwd: Path | None = None, timeout: float = 10.0) -> tuple[int, str]:
                calls.append(argv)
                if "rev-parse" in argv:
                    return 0, "main"
                return 0, "Everything up-to-date"

            with mock.patch.object(nc, "_run_safe", side_effect=fake_run):
                blocked = nc.handle_github_command("push --force", cwd=repo, confirm_fn=lambda _: True)
                self.assertIn("Force-push is blocked", blocked)
                self.assertEqual(calls, [])

                cancelled = nc.handle_github_command("push", cwd=repo, confirm_fn=lambda _: False)
                self.assertIn("Cancelled", cancelled)
                self.assertFalse(any("push" in c for c in calls))

                pushed = nc.handle_github_command("push", cwd=repo, confirm_fn=lambda _: True)
                self.assertIn("Everything up-to-date", pushed)
                self.assertIn(["git", "-C", str(repo.resolve()), "push", "origin", "main"], calls)


class TestMcpConnectAndExternalImport(unittest.TestCase):
    def test_connect_and_disconnect_catalog_and_custom_mcps_with_0600_perms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mcp_file = Path(tmp) / "mcp.json"
            with mock.patch.dict(os.environ, {"NALU_MCP_FILE": str(mcp_file)}, clear=False):
                r_cat = nc.connect_mcp("linear")
                self.assertTrue(r_cat["ok"])
                r_https = nc.connect_mcp("custom-api", transport_url="https://mcp.example.com/v1")
                self.assertTrue(r_https["ok"])
                r_local = nc.connect_mcp("local-dev", transport_url="http://127.0.0.1:4100/mcp")
                self.assertTrue(r_local["ok"])
                r_stdio = nc.connect_mcp("my-tool", command=["python3", "-m", "my_mcp"])
                self.assertTrue(r_stdio["ok"])

                # Reject insecure non-loopback HTTP & embedded URL credentials
                self.assertFalse(nc.connect_mcp("bad-http", transport_url="http://example.com/mcp")["ok"])
                self.assertFalse(nc.connect_mcp("bad-cred", transport_url="https://user:pass@example.com/mcp")["ok"])

                configured = nc.list_configured_mcps()
                self.assertEqual(set(configured.keys()), {"linear", "custom-api", "local-dev", "my-tool"})
                if os.name == "posix":
                    mode = stat.S_IMODE(mcp_file.stat().st_mode)
                    self.assertEqual(mode, 0o600)

                via_cmd = nc.handle_connect_command("add-mcp sentry")
                self.assertIn("Connected MCP server `sentry`", via_cmd)
                self.assertIn("sentry", nc.list_configured_mcps())

                rm_cmd = nc.handle_connect_command("remove-mcp sentry")
                self.assertIn("Disconnected MCP server `sentry`", rm_cmd)
                self.assertNotIn("sentry", nc.list_configured_mcps())

    def test_import_external_mcps_from_claude_codex_and_cursor_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            work = root / "project"
            mcp_file = root / "nalu_mcp.json"
            home.mkdir()
            work.mkdir()

            secret_env_val = "tok_" + "a" * 28
            secret_hdr_val = "Bearer " + "b" * 28
            secret_codex_val = "key_" + "c" * 28

            # Claude Code ~/.claude.json (global + project)
            (home / ".claude.json").write_text(
                json.dumps({
                    "mcpServers": {
                        "linear": {
                            "url": "https://mcp.linear.app/mcp",
                            "headers": {"Authorization": secret_hdr_val},
                        },
                        "already-here": {
                            "command": "node",
                            "args": ["external.js"],
                        },
                    },
                    "projects": {
                        str(work.resolve()): {
                            "mcpServers": {
                                "proj-db": {
                                    "command": "npx",
                                    "args": ["-y", "@modelcontextprotocol/server-postgres"],
                                    "env": {"DATABASE_URL": secret_env_val, "NODE_ENV": "development"},
                                }
                            }
                        }
                    },
                }),
                encoding="utf-8",
            )

            # Claude Code project .mcp.json
            (work / ".mcp.json").write_text(
                json.dumps({
                    "mcpServers": {
                        "sentry": {"url": "https://mcp.sentry.dev/mcp"},
                    }
                }),
                encoding="utf-8",
            )

            # Codex CLI ~/.codex/config.toml
            (home / ".codex").mkdir()
            (home / ".codex" / "config.toml").write_text(
                "\n".join([
                    "[mcp_servers.context7]",
                    'command = "npx"',
                    'args = ["-y", "@upstash/context7-mcp"]',
                    "",
                    "[mcp_servers.context7.env]",
                    f'{"API_" + "KEY"} = "{secret_codex_val}"',
                    "",
                    "[mcp_servers.insecure_skip]",
                    'url = "http://remote.example.com/mcp"',
                ]),
                encoding="utf-8",
            )

            # Cursor ~/.cursor/mcp.json
            (home / ".cursor").mkdir()
            (home / ".cursor" / "mcp.json").write_text(
                json.dumps({
                    "mcpServers": {
                        "figma": {"url": "https://mcp.figma.com/mcp"},
                        "disabled-one": {"command": "echo", "args": ["hi"], "disabled": True},
                    }
                }),
                encoding="utf-8",
            )

            # Pre-seed an existing entry to verify non-overwrite protection
            nc.connect_mcp("already-here", command=["python3", "mine.py"], mcp_path=mcp_file)

            dry = nc.import_external_mcps(dry_run=True, cwd=work, mcp_path=mcp_file, home_dir=home)
            self.assertTrue(dry["ok"])
            self.assertIn("linear", dry["imported"])
            self.assertIn("proj-db", dry["imported"])
            # Untrusted repo .mcp.json is skipped by default unless include_project=True
            self.assertNotIn("sentry", dry["found"])
            self.assertTrue(dry["skipped_untrusted_project"])
            self.assertIn("context7", dry["imported"])
            self.assertIn("figma", dry["imported"])
            self.assertIn("already-here", dry["skipped"])
            self.assertNotIn("insecure_skip", dry["found"])
            self.assertNotIn("disabled-one", dry["found"])
            # Dry run must not modify mcp_file
            self.assertEqual(set(nc.list_configured_mcps(mcp_path=mcp_file).keys()), {"already-here"})

            # Opting in explicitly with include_project=True includes .mcp.json
            dry_proj = nc.import_external_mcps(dry_run=True, include_project=True, cwd=work, mcp_path=mcp_file, home_dir=home)
            self.assertIn("sentry", dry_proj["imported"])
            self.assertFalse(dry_proj["skipped_untrusted_project"])

            # Real import (preserve existing)
            real = nc.import_external_mcps(dry_run=False, overwrite=False, cwd=work, mcp_path=mcp_file, home_dir=home)
            self.assertTrue(real["ok"])
            self.assertIn("already-here", real["skipped"])
            self.assertIn("DATABASE_URL", real["redacted_keys"])
            self.assertIn("Authorization", real["redacted_keys"])

            saved_text = mcp_file.read_text(encoding="utf-8")
            self.assertNotIn(secret_env_val, saved_text)
            self.assertNotIn(secret_hdr_val, saved_text)
            self.assertNotIn(secret_codex_val, saved_text)

            saved = nc.list_configured_mcps(mcp_path=mcp_file)
            self.assertEqual(saved["already-here"]["command"], "python3")
            self.assertEqual(saved["proj-db"]["env"]["DATABASE_URL"], "${DATABASE_URL}")
            self.assertEqual(saved["proj-db"]["env"]["NODE_ENV"], "development")
            self.assertEqual(saved["linear"]["command"], "npx")
            self.assertEqual(saved["linear"]["url"], "https://mcp.linear.app/mcp")

            # Overwrite replaces existing entry
            over = nc.import_external_mcps(dry_run=False, overwrite=True, cwd=work, mcp_path=mcp_file, home_dir=home)
            self.assertIn("already-here", over["imported"])
            self.assertEqual(nc.list_configured_mcps(mcp_path=mcp_file)["already-here"]["command"], "node")


class TestPerAgentGitHubBindings(unittest.TestCase):
    def test_multi_agent_github_isolation_env_token_and_origin_safety(self) -> None:
        import nalu_swarm as swarm

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "workspace"
            repo.mkdir()
            (repo / ".git").mkdir()
            sw_file = root / "swarm.json"
            st = swarm.SwarmState()

            tok_alice = "tok_alice_" + "x" * 24
            tok_bob = "tok_bob_" + "y" * 24
            leaked_pat = "gh" + "p_" + "z" * 28
            calls: list[tuple[list[str], dict[str, str] | None]] = []

            def fake_run(
                argv: list[str],
                *,
                cwd: Path | None = None,
                timeout: float = 10.0,
                env: dict[str, str] | None = None,
                scrub: str = "",
            ) -> tuple[int, str]:
                calls.append((list(argv), dict(env) if env is not None else None))
                if argv[:3] == ["/usr/local/bin/gh", "auth", "token"]:
                    user = argv[-1]
                    if user == "alice":
                        return 0, tok_alice
                    if user == "bob":
                        return 0, tok_bob
                    return 1, "not logged in"
                if argv[:3] == ["/usr/local/bin/gh", "auth", "status"]:
                    return 0, f"✓ Logged in to github.com account alice (token {leaked_pat})\n✓ Logged in to github.com account bob"
                if "rev-parse" in argv:
                    return 0, "main"
                if "remote" in argv and "get-url" in argv:
                    if argv[-1] == "origin":
                        return 0, "https://github.com/main/folder-repo.git"
                    return 2, "no such remote"
                if argv[:3] == ["/usr/local/bin/gh", "pr", "list"]:
                    out = f"#7 Fix auth (debug echo {tok_bob})"
                    return 0, (out.replace(scrub, "***REDACTED***") if scrub else out)
                if argv[:3] == ["/usr/local/bin/gh", "repo", "list"]:
                    return 0, "alice/repo-a\nalice/other"
                if "push" in argv:
                    out = f"To {argv[-2]} ok (echo {tok_alice})"
                    return 0, (out.replace(scrub, "***REDACTED***") if scrub else out)
                return 0, ""

            with mock.patch.dict(os.environ, {"NALU_SWARM_FILE": str(sw_file)}, clear=False), \
                 mock.patch.object(nc.shutil, "which", return_value="/usr/local/bin/gh"), \
                 mock.patch.object(nc, "_run_safe", side_effect=fake_run):
                # 1. Tie two different agents to two different GitHub accounts/repos/branches without touching origin
                c1 = nc.handle_github_command(
                    "connect alice/repo-a --agent coder --account alice --branch feat/a",
                    cwd=repo,
                    swarm_state=st,
                )
                c2 = nc.handle_github_command(
                    "connect bob/repo-b --agent critic --account bob --branch feat/b",
                    cwd=repo,
                    swarm_state=st,
                )
                self.assertIn("alice@alice/repo-a#feat/a", c1)
                self.assertIn("bob@bob/repo-b#feat/b", c2)
                self.assertEqual(calls, [])  # zero git remote mutations on origin

                # Refusing to clobber `origin` even if `--remote origin` is passed with `--agent`
                c_orig = nc.handle_github_command(
                    "connect alice/repo-a --agent coder --remote origin",
                    cwd=repo,
                    swarm_state=st,
                )
                self.assertIn("Skipped modifying `origin`", c_orig)

                # Dedicated `--remote alice-dev` confirms and adds only that remote
                c_rem = nc.handle_github_command(
                    "connect alice/repo-a --agent coder --remote alice-dev",
                    cwd=repo,
                    confirm_fn=lambda _: True,
                    swarm_state=st,
                )
                self.assertIn("Added git remote `alice-dev`", c_rem)
                self.assertTrue(any("add" in argv and "alice-dev" in argv for argv, _ in calls))
                calls.clear()

                # 2. /github agents & /github accounts (redacts tokens) & /github status --agent
                agents_out = nc.handle_github_command("agents", cwd=repo, swarm_state=st)
                self.assertIn("alice/repo-a", agents_out)
                self.assertIn("bob/repo-b", agents_out)
                self.assertIn("folder default", agents_out)

                accts_out = nc.handle_github_command("accounts", cwd=repo, swarm_state=st)
                self.assertIn("alice", accts_out)
                self.assertIn("bob", accts_out)
                self.assertNotIn(leaked_pat, accts_out)

                st_coder = nc.handle_github_command("status --agent coder", cwd=repo, swarm_state=st)
                self.assertIn("alice/repo-a", st_coder)
                self.assertIn("signed in as @alice", st_coder)
                self.assertNotIn(tok_alice, st_coder)

                # 3. /github repos & /github pr scope to agent's own account + repo, passing GH_TOKEN only in child env
                calls.clear()
                repos_out = nc.handle_github_command("repos 5 --agent coder", cwd=repo, swarm_state=st)
                self.assertIn("alice/repo-a", repos_out)
                repo_call_argv, repo_call_env = calls[-1]
                self.assertEqual(repo_call_argv, ["/usr/local/bin/gh", "repo", "list", "alice", "--limit", "5"])
                self.assertEqual((repo_call_env or {}).get("GH_TOKEN"), tok_alice)
                self.assertNotIn(tok_alice, " ".join(repo_call_argv))

                calls.clear()
                pr_out = nc.handle_github_command("pr list --agent critic", cwd=repo, swarm_state=st)
                self.assertIn("#7 Fix auth", pr_out)
                self.assertNotIn(tok_bob, pr_out)
                pr_argv, pr_env = calls[-1]
                self.assertEqual(pr_argv, ["/usr/local/bin/gh", "pr", "list", "-R", "bob/repo-b", "--limit", "10"])
                self.assertEqual((pr_env or {}).get("GH_TOKEN"), tok_bob)

                # 4. /github push --agent blocks force-push, refuses unbound agent, uses isolated GH_TOKEN + credential helper
                blk_force = nc.handle_github_command("push --force --agent coder", cwd=repo, confirm_fn=lambda _: True, swarm_state=st)
                self.assertIn("Force-push is blocked", blk_force)

                unbound_push = nc.handle_github_command("push --agent scout", cwd=repo, confirm_fn=lambda _: True, swarm_state=st)
                self.assertIn("no bound GitHub repo yet", unbound_push)

                calls.clear()
                push_out = nc.handle_github_command("push --agent coder", cwd=repo, confirm_fn=lambda _: True, swarm_state=st)
                self.assertIn("https://github.com/alice/repo-a.git", push_out)
                self.assertNotIn(tok_alice, push_out)
                push_argv, push_env = calls[-1]
                self.assertIn("credential.helper=!gh auth git-credential", push_argv)
                self.assertEqual(push_argv[-3:], ["--", "https://github.com/alice/repo-a.git", "HEAD:refs/heads/feat/a"])
                self.assertEqual((push_env or {}).get("GH_TOKEN"), tok_alice)
                self.assertNotIn(tok_alice, " ".join(push_argv))

                # Parent environment and swarm.json never contain any token
                self.assertNotIn("GH_TOKEN", os.environ)
                saved_json = sw_file.read_text(encoding="utf-8")
                self.assertNotIn(tok_alice, saved_json)
                self.assertNotIn(tok_bob, saved_json)

    def test_red_team_ssrf_args_secret_clone_escape_and_ansi_sanitization(self) -> None:
        # 1. _validate_mcp_url blocks cloud metadata, RFC1918, IPv4-mapped IPv6, link-local, 0.0.0.0, and CRLF
        for bad_url in (
            "https://169.254.169.254/latest/meta-data",
            "https://10.0.0.1/mcp",
            "https://[::ffff:169.254.169.254]/mcp",
            "https://[fe80::1]/mcp",
            "https://0.0.0.0/mcp",
            "https://mcp.example.com/v1\r\nX-Injected: 1",
        ):
            ok, _ = nc._validate_mcp_url(bad_url)
            self.assertFalse(ok, bad_url)

        # 2. _normalize_imported_mcp redacts raw secrets and URL creds inside args
        tok_inline = "sk-" + "ant-9876543210abcdef"
        pg_url = "postgres://admin:supersecret@db.internal:5432/prod"
        norm, red = nc._normalize_imported_mcp({
            "command": "npx",
            "args": ["-y", "tool", f"--token={tok_inline}", pg_url, "--api-key", "raw_secret_val"],
        })
        self.assertIsNotNone(norm)
        joined_args = " ".join(norm["args"])
        self.assertNotIn(tok_inline, joined_args)
        self.assertNotIn("supersecret", joined_args)
        self.assertNotIn("raw_secret_val", joined_args)
        self.assertTrue(len(red) >= 3)

        # 3. clone rejects absolute, ~, traversal, and escaping symlink destinations
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            outside = Path(tmp) / "outside"
            work.mkdir()
            outside.mkdir()
            sym = work / "escape_dir"
            sym.symlink_to(outside)
            with mock.patch.object(nc, "_run_safe") as mock_run:
                for bad_dest in ("/tmp/escape_clone", "~/escape_clone", "../outside", "escape_dir", "escape_dir/sub"):
                    out = nc.handle_github_command(f"clone octocat/demo {bad_dest}", cwd=work)
                    self.assertTrue("Invalid" in out or "Refused" in out, (bad_dest, out))
                mock_run.assert_not_called()

        # 4. _run_safe strips ANSI/OSC-52 escapes while preserving newlines
        osc52 = "\x1b]52;c;ZGF0YQ==\x07line1\n\x1b[31mline2\x1b[0m"
        clean = nc._sanitize_multiline(osc52)
        self.assertEqual(clean, "line1\nline2")


if __name__ == "__main__":
    unittest.main()
