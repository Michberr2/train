#!/usr/bin/env python3
"""Tests for Nalu's own-engine local Database & Vector Store (nalu_store.py)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import math
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest

CLI_DIR = Path(__file__).resolve().parent.parent
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

import nalu_security_audit as sec_audit  # noqa: E402
import nalu_store as store  # noqa: E402


def _start_mock_server(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[HTTPServer, str, threading.Thread]:
    srv = HTTPServer(("127.0.0.1", 0), handler_cls)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, f"http://127.0.0.1:{port}", thread


class TestAccountIsolation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "nalu_home"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_offline_account_status_and_local_dir(self) -> None:
        ctx = store.NaluAccountContext(nalu_home=self.home, token="")
        st = ctx.account_status()
        self.assertFalse(st["signed_in"])
        self.assertEqual(st["mode"], "offline")
        self.assertEqual(st["account_id"], "local")
        self.assertIn("Local offline account", st["summary"])
        self.assertIn("nalu auth", st["summary"])
        self.assertTrue(str(ctx.store_dir).endswith(os.path.join("stores", "local")))

    def test_two_tokens_isolated_and_zero_token_leak(self) -> None:
        tok_alpha = "dummy-nalu-session-alpha-987654"
        tok_beta = "dummy-nalu-session-beta-123456"

        ctx_a = store.NaluAccountContext(nalu_home=self.home, token=tok_alpha)
        ctx_b = store.NaluAccountContext(nalu_home=self.home, token=tok_beta)
        ctx_off = store.NaluAccountContext(nalu_home=self.home, token="")

        self.assertNotEqual(ctx_a.account_id, ctx_b.account_id)
        self.assertNotEqual(ctx_a.store_dir, ctx_b.store_dir)
        self.assertNotEqual(ctx_a.store_dir, ctx_off.store_dir)

        with ctx_a.open_db("vault") as db_a:
            db_a.put("secrets", {"note": "alpha only record"}, id="r1")
        with ctx_a.open_vector("notes") as vec_a:
            vec_a.upsert("Alpha private delivery schedule", id="v1")

        # Account B and offline mode must see zero data from Account A.
        self.assertEqual(ctx_b.list_databases(), [])
        self.assertEqual(ctx_b.list_collections(), [])
        self.assertEqual(ctx_off.list_databases(), [])
        with ctx_b.open_db("vault") as db_b:
            self.assertIsNone(db_b.get("secrets", "r1"))
        with ctx_b.open_vector("notes") as vec_b:
            self.assertEqual(vec_b.count(), 0)

        # Tokens must never appear in repr, status, manifest, snapshot, CLI output, or DB files.
        snap_path = Path(self._tmp.name) / "snap_a.json"
        ctx_a.export_snapshot(snap_path)
        cli_buf = io.StringIO()
        store.handle_db_command(["status"], account=ctx_a, stream=cli_buf)

        leaks_check = [
            repr(ctx_a),
            json.dumps(ctx_a.account_status()),
            json.dumps(ctx_a.sync_manifest()),
            snap_path.read_text(encoding="utf-8"),
            cli_buf.getvalue(),
        ]
        for blob in leaks_check:
            self.assertNotIn(tok_alpha, blob)
            self.assertNotIn(tok_beta, blob)

        for sql_file in ctx_a.store_dir.rglob("*.sqlite"):
            raw = sql_file.read_bytes()
            self.assertNotIn(tok_alpha.encode("utf-8"), raw)

    def test_cli_json_loading_and_posix_permissions(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        cfg = {
            "token": "dummy-cli-json-session-xyz",
            "apiBase": "https://n4lu.ai",
            "user": {"id": "ada@n4lu.ai", "displayName": "Ada"},
        }
        (self.home / "cli.json").write_text(json.dumps(cfg), encoding="utf-8")

        prev_tok = os.environ.pop("NALU_TOKEN", None)
        prev_base = os.environ.pop("NALU_API_BASE", None)
        try:
            ctx = store.NaluAccountContext(nalu_home=self.home)
        finally:
            if prev_tok is not None:
                os.environ["NALU_TOKEN"] = prev_tok
            if prev_base is not None:
                os.environ["NALU_API_BASE"] = prev_base

        st = ctx.account_status()
        self.assertTrue(st["signed_in"])
        self.assertEqual(st["user"], "Ada")
        self.assertIn("Signed in to n4lu.ai — isolated personal vault", st["summary"])

        with ctx.open_db("app") as db:
            db.put("items", {"k": "v"})
            db_path = db.path
        snap = Path(self._tmp.name) / "out_snap.json"
        ctx.export_snapshot(snap)

        if os.name == "posix":
            for d in (ctx.stores_root, ctx.store_dir, ctx.db_dir, ctx.vector_dir):
                self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(db_path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(snap.stat().st_mode), 0o600)

    def test_env_token_override_and_line_session_fallback(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "cli.json").write_text(
            json.dumps({"token": "dummy-file-tok-111", "user": {"id": "alice@n4lu.ai"}}),
            encoding="utf-8",
        )
        prev_tok = os.environ.get("NALU_TOKEN")
        try:
            os.environ["NALU_TOKEN"] = "dummy-env-tok-222"
            ctx_env = store.NaluAccountContext(nalu_home=self.home)
            os.environ.pop("NALU_TOKEN", None)
            ctx_file = store.NaluAccountContext(nalu_home=self.home)
        finally:
            if prev_tok is None:
                os.environ.pop("NALU_TOKEN", None)
            else:
                os.environ["NALU_TOKEN"] = prev_tok

        # Overriding with NALU_TOKEN must isolate into a separate store and not inherit cli.json user.
        self.assertNotEqual(ctx_env.account_id, ctx_file.account_id)
        self.assertEqual(ctx_env.user_id, "")
        self.assertEqual(ctx_file.user_id, "alice@n4lu.ai")

        # Secondary fallback to chat_memory_line.json when cli.json is absent.
        alt_home = Path(self._tmp.name) / "line_home"
        alt_home.mkdir(parents=True, exist_ok=True)
        (alt_home / "chat_memory_line.json").write_text(
            json.dumps({"token": "dummy-line-session-333"}),
            encoding="utf-8",
        )
        prev_tok = os.environ.pop("NALU_TOKEN", None)
        try:
            ctx_line = store.NaluAccountContext(nalu_home=alt_home)
        finally:
            if prev_tok is not None:
                os.environ["NALU_TOKEN"] = prev_tok
        self.assertTrue(ctx_line.signed_in)
        self.assertTrue(ctx_line.account_id.startswith("acct_"))

    def test_rejects_third_party_backend_hosts_and_url_injection(self) -> None:
        bad_urls = (
            "https://api.pinecone.io",
            "https://evil.example.com",
            "http://n4lu.ai",
            "http://user:pass@127.0.0.1:18099",
            "http://@127.0.0.1:18099",
            "https://user@n4lu.ai",
            "http://127.0.0.1:18099\r\nX-Injected: 1",
            "https://n4lu.ai\nX-Injected: 1",
            "http://127.0.0.1:18099 ",
            "http://127.0.0.1:18099/path?x=1",
            "http://127.0.0.1:18099#frag",
        )
        for bad in bad_urls:
            with self.assertRaises(ValueError, msg=f"Should reject api_base {bad!r}"):
                store.NaluAccountContext(nalu_home=self.home, api_base=bad)
        for bad_loop in (
            "https://n4lu.ai",
            "http://user:pass@127.0.0.1:18099/x",
            "http://127.0.0.1:18099\r\nX-Injected: 1",
            "http://127.0.0.1:18099\t",
            "http://localhost:18099?q=1",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject loopback {bad_loop!r}"):
                store._validate_loopback_url(bad_loop)
        for good in ("https://n4lu.ai", "https://www.n4lu.com", "http://127.0.0.1:8787"):
            ctx = store.NaluAccountContext(nalu_home=self.home, api_base=good)
            self.assertEqual(ctx.api_base, good)

    def test_symlink_escape_rejected_for_stores_sidecars_and_exports(self) -> None:
        if os.name != "posix":  # pragma: no cover
            return
        outside_dir = Path(self._tmp.name) / "outside"
        outside_dir.mkdir()
        outside_file = outside_dir / "external.txt"
        outside_file.write_text("do-not-touch", encoding="utf-8")

        ctx = store.NaluAccountContext(nalu_home=self.home, token="dummy-symlink-test-tok")
        ctx.ensure_dirs()

        # 1. Symlinked SQLite DB inside databases/ must be rejected and skipped by list_databases.
        sym_db = ctx.db_dir / "symdb.sqlite"
        os.symlink(outside_file, sym_db)
        with self.assertRaises(ValueError):
            store.NaluDB("symdb", account=ctx)
        self.assertEqual(ctx.list_databases(), [])
        sym_db.unlink()

        # 2. Symlinked vector store inside vectors/ must be rejected and skipped by list_collections.
        sym_vec = ctx.vector_dir / "symvec.sqlite"
        os.symlink(outside_file, sym_vec)
        with self.assertRaises(ValueError):
            store.NaluVectorStore("symvec", account=ctx)
        self.assertEqual(ctx.list_collections(), [])
        sym_vec.unlink()

        # 3. Symlinked SQLite WAL sidecar must be rejected before opening.
        with ctx.open_db("legit") as db:
            db.put("items", {"k": "v"}, id="1")
        wal_path = Path(f"{ctx.db_dir / 'legit.sqlite'}-wal")
        wal_path.unlink(missing_ok=True)
        os.symlink(outside_file, wal_path)
        with self.assertRaises(ValueError):
            ctx.open_db("legit")
        wal_path.unlink()

        # 4. Export / backup / snapshot targets pointing via symlink must be refused.
        sym_export = Path(self._tmp.name) / "sym_out.json"
        os.symlink(outside_file, sym_export)
        with ctx.open_db("legit") as db:
            with self.assertRaises(ValueError):
                db.export_json(sym_export)
            with self.assertRaises(ValueError):
                db.backup(sym_export)
        with self.assertRaises(ValueError):
            ctx.export_snapshot(sym_export)
        with ctx.open_vector("notes") as vs:
            vs.upsert("hello world", id="n1")
            with self.assertRaises(ValueError):
                vs.export_jsonl(sym_export)
        self.assertEqual(outside_file.read_text(encoding="utf-8"), "do-not-touch")

        # 5. Replacing managed databases/ directory with an external symlink must be rejected.
        ctx_dir = store.NaluAccountContext(nalu_home=Path(self._tmp.name) / "home2", token="dummy-dir-sym-tok")
        ctx_dir.store_dir.mkdir(parents=True, exist_ok=True)
        os.symlink(outside_dir, ctx_dir.db_dir)
        with self.assertRaises(ValueError):
            ctx_dir.open_db("any")

    def test_redirects_blocked_for_auth_and_loopback_embed(self) -> None:
        sink_hits: list[str] = []

        class SinkHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:
                sink_hits.append(self.headers.get("Authorization", ""))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def do_GET(self) -> None:
                sink_hits.append(self.headers.get("Authorization", ""))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

        sink_srv, sink_url, _ = _start_mock_server(SinkHandler)

        class RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:
                self.send_response(302)
                self.send_header("Location", f"{sink_url}/steal")
                self.end_headers()

        redir_srv, redir_url, _ = _start_mock_server(RedirectHandler)
        try:
            ctx = store.NaluAccountContext(nalu_home=self.home, token="dummy-secret-no-redirect", api_base=redir_url)
            st = ctx.account_status(verify=True)
            self.assertFalse(st["verified"])
            self.assertIsNone(store.llama_server_embed("hello", base_url=redir_url))
            self.assertEqual(sink_hits, [])
        finally:
            redir_srv.shutdown()
            redir_srv.server_close()
            sink_srv.shutdown()
            sink_srv.server_close()

    def test_loopback_auth_verification(self) -> None:
        valid_tok = "dummy-verified-session-111"

        class AuthHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:
                auth = self.headers.get("Authorization", "")
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path == "/api/auth" and body.get("action") == "me":
                    if auth == f"Bearer {valid_tok}":
                        resp = {"user": {"id": "owner@n4lu.ai", "displayName": "Owner"}}
                    else:
                        resp = {"user": None}
                    raw = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        srv, base_url, _ = _start_mock_server(AuthHandler)
        try:
            ctx_ok = store.NaluAccountContext(nalu_home=self.home, token=valid_tok, api_base=base_url)
            st_ok = ctx_ok.account_status(verify=True)
            self.assertTrue(st_ok["verified"])
            self.assertEqual(st_ok["user"], "Owner")
            self.assertIn("isolated personal vault", st_ok["summary"])

            ctx_bad = store.NaluAccountContext(nalu_home=self.home, token="dummy-expired-session", api_base=base_url)
            st_bad = ctx_bad.account_status(verify=True)
            self.assertFalse(st_bad["verified"])
            self.assertIn("Session expired", st_bad["summary"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_snapshot_export_import_and_tamper_detection(self) -> None:
        ctx_src = store.NaluAccountContext(nalu_home=self.home, token="dummy-snap-source-tok")
        ctx_dst = store.NaluAccountContext(nalu_home=self.home, token="dummy-snap-dest-tok")

        with ctx_src.open_db("shop") as db:
            db.put("orders", {"item": "coffee", "qty": 2}, id="o1")
        with ctx_src.open_vector("faq") as vec:
            vec.upsert("Shipping takes 2 days nationwide", id="f1", metadata={"topic": "shipping"})

        manifest = ctx_src.sync_manifest()
        self.assertEqual(manifest["engine"], store.ENGINE_VERSION)
        self.assertEqual(len(manifest["databases"]), 1)
        self.assertEqual(len(manifest["collections"]), 1)
        self.assertEqual(manifest["databases"][0]["rows"], 1)
        self.assertEqual(manifest["collections"][0]["count"], 1)

        snap = Path(self._tmp.name) / "vault_snapshot.json"
        exp = ctx_src.export_snapshot(snap)
        self.assertEqual(exp["databases"], 1)
        self.assertEqual(exp["collections"], 1)

        imp = ctx_dst.import_snapshot(snap)
        self.assertEqual(imp["databases"], 1)
        self.assertEqual(imp["rows"], 1)
        self.assertEqual(imp["collections"], 1)
        self.assertEqual(imp["vectors"], 1)

        with ctx_dst.open_db("shop") as db:
            self.assertEqual(db.get("orders", "o1")["item"], "coffee")
        with ctx_dst.open_vector("faq") as vec:
            hits = vec.search("delivery time", top_k=1)
            self.assertEqual(hits[0]["id"], "f1")

        # Tampering with snapshot payload must fail SHA-256 verification.
        tampered = json.loads(snap.read_text(encoding="utf-8"))
        tampered["payload"]["databases"]["shop"]["tables"]["orders"]["rows"][0]["qty"] = 999
        bad_snap = Path(self._tmp.name) / "tampered.json"
        bad_snap.write_text(json.dumps(tampered), encoding="utf-8")
        with self.assertRaises(ValueError):
            ctx_dst.import_snapshot(bad_snap)


class TestNaluDB(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ctx = store.NaluAccountContext(nalu_home=Path(self._tmp.name) / "home", token="")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_crud_query_typed_and_doc_tables(self) -> None:
        with store.NaluDB("crm", account=self.ctx) as db:
            st = db.stats()
            self.assertEqual(st["journal_mode"], "wal")

            # Flexible doc table
            r1 = db.insert("contacts", {"name": "Ada", "tier": "pro", "score": 95, "active": True}, id="c1")
            self.assertEqual(r1["id"], "c1")
            with self.assertRaises(ValueError):
                db.insert("contacts", {"name": "Dup"}, id="c1")

            db.put("contacts", {"name": "Grace", "tier": "pro", "score": 99, "active": True}, id="c2")
            db.put("contacts", {"name": "Linus", "tier": "free", "score": 80, "active": False}, id="c3")
            db.put("contacts", {"name": "NumericFlag", "tier": "free", "score": 1, "active": 1}, id="c4")

            self.assertEqual(db.count("contacts"), 4)
            self.assertEqual(db.count("contacts", where={"tier": "pro"}), 2)
            # Bool filter must not match integer 1.
            self.assertEqual(len(db.query("contacts", where={"active": True})), 2)

            top = db.query("contacts", where={"tier": "pro"}, sort_by="score", descending=True, limit=1)
            self.assertEqual(top[0]["id"], "c2")

            updated = db.update("contacts", "c3", {"tier": "pro"})
            self.assertEqual(updated["tier"], "pro")
            self.assertEqual(updated["name"], "Linus")
            self.assertIsNone(db.update("contacts", "missing", {"x": 1}))

            self.assertTrue(db.delete("contacts", "c4"))
            self.assertFalse(db.delete("contacts", "c4"))
            self.assertIsNone(db.get("contacts", "c4"))

            # Typed table with extra JSON fields preserved
            db.create_table("orders", {"customer": "TEXT", "total": "REAL", "qty": "INTEGER"})
            db.put("orders", {"customer": "Ada", "total": 49.5, "qty": 3, "coupon": "SAVE10"}, id="o1")
            got = db.get("orders", "o1")
            self.assertEqual(got["customer"], "Ada")
            self.assertEqual(got["total"], 49.5)
            self.assertEqual(got["coupon"], "SAVE10")
            self.assertEqual(db.list_tables(), ["contacts", "orders"])

    def test_sql_identifier_and_name_safety(self) -> None:
        for bad_db in ("../escape", "a/b", "bad;drop", "", "db with space"):
            with self.assertRaises(ValueError):
                store.NaluDB(bad_db, account=self.ctx)

        with store.NaluDB("safe", account=self.ctx) as db:
            for bad_tbl in ("users; DROP TABLE users;--", "1starts_num", "_nalu_tables", "sqlite_master", "bad-dash"):
                with self.assertRaises(ValueError):
                    db.create_table(bad_tbl)
            with self.assertRaises(ValueError):
                db.create_table("ok_table", {"bad col": "TEXT"})
            with self.assertRaises(ValueError):
                db.create_table("ok_table", {"col": "TEXT; DROP TABLE x"})

    def test_wal_concurrency_shared_and_multi_connection(self) -> None:
        errors: list[Exception] = []

        # 1. Shared NaluDB across 6 threads
        with store.NaluDB("concurrent_shared", account=self.ctx) as db:
            db.create_table("events")

            def worker_shared(tid: int) -> None:
                try:
                    for i in range(15):
                        db.put("events", {"tid": tid, "i": i}, id=f"t{tid}_{i}")
                        db.get("events", f"t{tid}_{i}")
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=worker_shared, args=(t,)) for t in range(6)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            self.assertEqual(errors, [])
            self.assertEqual(db.count("events"), 90)

        # 2. Separate connections across 6 threads on same WAL database
        def worker_separate(tid: int) -> None:
            try:
                with store.NaluDB("concurrent_multi", account=self.ctx) as conn_db:
                    for i in range(12):
                        conn_db.put("logs", {"tid": tid, "seq": i}, id=f"m{tid}_{i}")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker_separate, args=(t,)) for t in range(6)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(errors, [])
        with store.NaluDB("concurrent_multi", account=self.ctx) as db:
            self.assertEqual(db.count("logs"), 72)

    def test_backup_export_and_import_json(self) -> None:
        bak_path = Path(self._tmp.name) / "crm_backup.sqlite"
        json_path = Path(self._tmp.name) / "crm_export.json"

        with store.NaluDB("crm", account=self.ctx) as db:
            db.create_table("items", {"name": "TEXT", "price": "REAL"})
            db.put("items", {"name": "Espresso", "price": 3.5}, id="i1")
            db.put("items", {"name": "Matcha", "price": 4.25}, id="i2")
            db.backup(bak_path)
            exp = db.export_json(json_path)
            self.assertEqual(exp["rows"], 2)

        with store.NaluDB(path=bak_path) as bak_db:
            self.assertEqual(bak_db.count("items"), 2)
            self.assertEqual(bak_db.get("items", "i2")["name"], "Matcha")

        with store.NaluDB("restored", account=self.ctx) as dst:
            dst.put("items", {"name": "Stale", "price": 1.0}, id="old")
            imp = dst.import_json(json_path, overwrite=True)
            self.assertEqual(imp["rows"], 2)
            self.assertIsNone(dst.get("items", "old"))
            self.assertEqual(dst.get("items", "i1")["name"], "Espresso")


class TestVectorMathAndEmbedder(unittest.TestCase):
    def test_embed_pack_unpack_and_cosine_math(self) -> None:
        v_a = store.embed_text("delivery time")
        v_b = store.embed_text("shipping takes 2 days")
        v_login = store.embed_text("login bug")
        v_auth = store.embed_text("auth sign-in error")
        v_food = store.embed_text("banana smoothie recipe")

        self.assertEqual(len(v_a), store.DEFAULT_EMBED_DIM)
        self.assertAlmostEqual(math.sqrt(sum(x * x for x in v_a)), 1.0, places=5)
        self.assertEqual(v_a, store.embed_text("delivery time"))
        self.assertEqual(store.embed_text("   "), [0.0] * store.DEFAULT_EMBED_DIM)

        # Semantic pairs score substantially higher than unrelated pairs.
        sim_ship = store.cosine_similarity(v_a, v_b)
        sim_auth = store.cosine_similarity(v_login, v_auth)
        sim_cross1 = store.cosine_similarity(v_a, v_login)
        sim_cross2 = store.cosine_similarity(v_a, v_food)
        self.assertGreater(sim_ship, 0.35)
        self.assertGreater(sim_auth, 0.40)
        self.assertGreater(sim_ship, sim_cross1 + 0.25)
        self.assertGreater(sim_ship, sim_cross2 + 0.25)
        self.assertAlmostEqual(store.cosine_similarity(v_login, v_login), 1.0, places=5)
        self.assertEqual(store.cosine_similarity([0.0, 0.0], [1.0, 0.0]), 0.0)

        # Float32 pack/unpack round-trip.
        blob = store.pack_vector(v_a)
        self.assertEqual(len(blob), store.DEFAULT_EMBED_DIM * 4)
        unpacked = store.unpack_vector(blob)
        self.assertAlmostEqual(store.cosine_similarity(v_a, unpacked), 1.0, places=5)

        with self.assertRaises(ValueError):
            store.cosine_similarity([1.0, 0.0], [1.0])
        with self.assertRaises(ValueError):
            store.unpack_vector(b"123")
        with self.assertRaises(ValueError):
            store.embed_text("hi", dim=0)

    def test_llama_server_embed_hook_and_fallback(self) -> None:
        class EmbedHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                if self.path == "/embedding":
                    raw = json.dumps({"embedding": [3.0, 4.0, 0.0]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        srv, base_url, _ = _start_mock_server(EmbedHandler)
        try:
            vec = store.llama_server_embed("hello", base_url=base_url)
            self.assertIsNotNone(vec)
            self.assertAlmostEqual(vec[0], 0.6, places=5)
            self.assertAlmostEqual(vec[1], 0.8, places=5)

            emb = store.make_embedder(use_llama_server=True, llama_url=base_url)
            self.assertEqual(len(emb("hello")), 3)
        finally:
            srv.shutdown()
            srv.server_close()

        # Non-loopback URL is rejected safely (returns None) and make_embedder falls back locally.
        self.assertIsNone(store.llama_server_embed("hello", base_url="https://api.openai.com"))
        fallback = store.make_embedder(dim=64, use_llama_server=True, llama_url="http://127.0.0.1:1")
        self.assertEqual(len(fallback("delivery time")), 64)

    def test_llama_server_embed_sends_local_api_key_bearer(self) -> None:
        expected_key = "dummy-loopback-bearer-key-42"
        seen_auth: list[str] = []

        class AuthedEmbedHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                auth = self.headers.get("Authorization", "")
                seen_auth.append(auth)
                if auth != f"Bearer {expected_key}":
                    self.send_response(401)
                    self.end_headers()
                    return
                raw = json.dumps({"embedding": [0.0, 1.0, 0.0]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)

        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "local_api_key").write_text(expected_key + "\n", encoding="utf-8")
            prev_home = os.environ.get("NALU_HOME")
            prev_key = os.environ.pop("NALU_LOCAL_API_KEY", None)
            srv, base_url, _ = _start_mock_server(AuthedEmbedHandler)
            try:
                os.environ["NALU_HOME"] = str(home)
                vec = store.llama_server_embed("hello", base_url=base_url)
                self.assertEqual(vec, [0.0, 1.0, 0.0])
                self.assertEqual(seen_auth, [f"Bearer {expected_key}"])
            finally:
                srv.shutdown()
                srv.server_close()
                if prev_home is None:
                    os.environ.pop("NALU_HOME", None)
                else:
                    os.environ["NALU_HOME"] = prev_home
                if prev_key is not None:
                    os.environ["NALU_LOCAL_API_KEY"] = prev_key


class TestNaluVectorStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ctx = store.NaluAccountContext(nalu_home=Path(self._tmp.name) / "home", token="")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_hybrid_semantic_search_filters_dedup_and_delete(self) -> None:
        with store.NaluVectorStore("kb", account=self.ctx) as vs:
            vs.upsert("Shipping takes 2 days for domestic orders", id="ship1", metadata={"topic": "shipping", "region": "us"})
            vs.upsert("Fix auth sign-in error on expired sessions", id="auth1", metadata={"topic": "auth", "region": "global"})
            vs.upsert("Banana smoothie recipe with oat milk", id="food1", metadata={"topic": "food"})
            vs.upsert("SQLite WAL backup keeps local vault safe", id="db1", metadata={"topic": "database"})

            # Semantic paraphrase beats partial-word distractor; exact match ranks #1 when present.
            vs.upsert("The time of day in Tokyo is noon", id="tokyo", metadata={"topic": "travel"})
            ship_hits = vs.search("delivery time", top_k=3)
            self.assertGreaterEqual(len(ship_hits), 1)
            self.assertEqual(ship_hits[0]["id"], "ship1")
            vs.delete("tokyo")

            auth_hits = vs.search("login bug", top_k=3)
            self.assertGreaterEqual(len(auth_hits), 1)
            self.assertEqual(auth_hits[0]["id"], "auth1")

            # Keyword mode & hybrid mode both work on exact terms.
            kw_hits = vs.search("oat milk", top_k=2, mode="keyword")
            self.assertEqual(kw_hits[0]["id"], "food1")
            self.assertEqual(kw_hits[0]["match_type"], "keyword")

            # Metadata filter restricts results.
            filtered = vs.search("delivery time", top_k=5, where={"topic": "auth"})
            for h in filtered:
                self.assertEqual(h["metadata"]["topic"], "auth")

            # Hostile FTS5 punctuation never crashes search.
            weird = vs.search('C++ "unclosed OR (NOT *): ---', top_k=3)
            self.assertIsInstance(weird, list)

            # Content-hash deduplication avoids duplicate rows and merges metadata.
            d1 = vs.upsert("  Shipping   takes 2 days for domestic orders ", metadata={"verified": True})
            self.assertTrue(d1["deduplicated"])
            self.assertEqual(d1["id"], "ship1")
            self.assertEqual(vs.count(), 4)
            self.assertTrue(vs.get("ship1")["metadata"]["verified"])

            # Delete removes from both vectors and FTS5.
            self.assertTrue(vs.delete("food1"))
            self.assertFalse(vs.delete("food1"))
            self.assertEqual(vs.search("oat milk", top_k=3, mode="keyword"), [])
            self.assertEqual(vs.count(), 3)

            cols = vs.list_collections()
            self.assertEqual([c["collection"] for c in cols], ["kb"])

    def test_injectable_embed_fn_and_jsonl_round_trip(self) -> None:
        def tiny_embed(text: str) -> list[float]:
            low = text.lower()
            if "cat" in low or "feline" in low:
                return [1.0, 0.0, 0.0, 0.0]
            if "dog" in low or "canine" in low:
                return [0.0, 1.0, 0.0, 0.0]
            return [0.0, 0.0, 1.0, 0.0]

        jsonl_path = Path(self._tmp.name) / "pets.jsonl"
        with store.NaluVectorStore("pets", account=self.ctx, dim=4, embed_fn=tiny_embed) as vs:
            vs.upsert("A quiet feline sleeping", id="p1", metadata={"kind": "cat"})
            vs.upsert("A playful canine fetching", id="p2", metadata={"kind": "dog"})
            hits = vs.search("cat", top_k=1, mode="vector")
            self.assertEqual(hits[0]["id"], "p1")
            self.assertAlmostEqual(hits[0]["cosine"], 1.0, places=5)

            exp = vs.export_jsonl(jsonl_path, include_vectors=True)
            self.assertEqual(exp["count"], 2)

        with store.NaluVectorStore("pets_copy", account=self.ctx, dim=4, embed_fn=tiny_embed) as vs2:
            imp1 = vs2.import_jsonl(jsonl_path)
            self.assertEqual(imp1["imported"], 2)
            self.assertEqual(imp1["deduplicated"], 0)
            imp2 = vs2.import_jsonl(jsonl_path)
            self.assertEqual(imp2["imported"], 0)
            self.assertEqual(imp2["deduplicated"], 2)
            self.assertEqual(vs2.count(), 2)

    def test_vector_wal_concurrent_upserts(self) -> None:
        errors: list[Exception] = []

        def worker(tid: int) -> None:
            try:
                with store.NaluVectorStore("shared_vecs", account=self.ctx) as vs:
                    for i in range(8):
                        vs.upsert(f"Shipping order {tid}-{i} takes 2 days", id=f"v{tid}_{i}")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(5)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(errors, [])
        with store.NaluVectorStore("shared_vecs", account=self.ctx) as vs:
            self.assertEqual(vs.count(), 40)
            self.assertEqual(vs.stats()["journal_mode"], "wal")


class TestCliAndSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ctx = store.NaluAccountContext(nalu_home=Path(self._tmp.name) / "home", token="")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_db(self, argv: list[str] | str) -> tuple[int, str]:
        buf = io.StringIO()
        rc = store.handle_db_command(argv, account=self.ctx, stream=buf)
        return rc, buf.getvalue()

    def _run_vec(self, argv: list[str] | str) -> tuple[int, str]:
        buf = io.StringIO()
        rc = store.handle_vector_command(argv, account=self.ctx, stream=buf)
        return rc, buf.getvalue()

    def test_db_cli_plain_english_workflow(self) -> None:
        rc, out = self._run_db(["status"])
        self.assertEqual(rc, 0)
        self.assertIn("Local offline account", out)

        rc, out = self._run_db(["create", "myapp", "tasks"])
        self.assertEqual(rc, 0)
        self.assertIn("Created database 'myapp'", out)

        rc, out = self._run_db(["put", "myapp", "tasks", '{"title": "Ship release", "status": "open"}', "--id", "t1"])
        self.assertEqual(rc, 0)
        self.assertIn("Saved record 't1'", out)

        # String-style REPL invocation also works cleanly.
        rc, out = self._run_db('put myapp tasks \'{"title": "Write docs", "status": "done"}\' --id t2')
        self.assertEqual(rc, 0)

        rc, out = self._run_db(["get", "myapp", "tasks", "t1"])
        self.assertEqual(rc, 0)
        self.assertIn("Ship release", out)

        rc, out = self._run_db(["query", "myapp", "tasks", "--where", "status=open"])
        self.assertEqual(rc, 0)
        self.assertIn("Ship release", out)
        self.assertNotIn("Write docs", out)

        rc, out = self._run_db(["list"])
        self.assertEqual(rc, 0)
        self.assertIn("myapp", out)

        exp_file = str(Path(self._tmp.name) / "myapp.json")
        rc, out = self._run_db(["export", "myapp", exp_file])
        self.assertEqual(rc, 0)
        self.assertIn("Exported database 'myapp'", out)

        rc, out = self._run_db(["import", "myapp_clone", exp_file])
        self.assertEqual(rc, 0)
        self.assertIn("Imported 2 record(s)", out)

        rc, out = self._run_db(["delete", "myapp", "tasks", "t1"])
        self.assertEqual(rc, 0)
        self.assertIn("Deleted record 't1'", out)

        # Plain-English errors on bad inputs.
        rc, out = self._run_db(["put", "myapp", "tasks", "not-json"])
        self.assertEqual(rc, 2)
        self.assertIn("valid JSON object", out)

        rc, out = self._run_db(["query", "myapp", "tasks", "--limit", "many"])
        self.assertEqual(rc, 2)
        self.assertIn("whole number", out)

    def test_vector_cli_plain_english_workflow(self) -> None:
        rc, out = self._run_vec(["status"])
        self.assertEqual(rc, 0)
        self.assertIn("Nalu local hybrid search", out)

        rc, out = self._run_vec(["create", "docs"])
        self.assertEqual(rc, 0)
        self.assertIn("Created vector collection 'docs'", out)

        rc, out = self._run_vec(["add", "docs", "Shipping takes 2 days", "--id", "d1", "--meta", "topic=shipping"])
        self.assertEqual(rc, 0)
        self.assertIn("Saved item 'd1'", out)

        rc, out = self._run_vec(["add", "docs", "Auth sign-in error on login", "--id", "d2", "--meta", "topic=auth"])
        self.assertEqual(rc, 0)

        rc, out = self._run_vec(["search", "docs", "delivery time", "--top", "2"])
        self.assertEqual(rc, 0)
        self.assertIn("d1", out)
        self.assertIn("%", out)

        rc, out = self._run_vec('search docs "login bug" --top 1 --json')
        self.assertEqual(rc, 0)
        hits = json.loads(out)
        self.assertEqual(hits[0]["id"], "d2")

        rc, out = self._run_vec(["list"])
        self.assertEqual(rc, 0)
        self.assertIn("docs", out)

        jsonl_file = str(Path(self._tmp.name) / "docs.jsonl")
        rc, out = self._run_vec(["export", "docs", jsonl_file])
        self.assertEqual(rc, 0)
        self.assertIn("Exported 2 item(s)", out)

        rc, out = self._run_vec(["import", "docs_copy", jsonl_file])
        self.assertEqual(rc, 0)
        self.assertIn("Imported 2 item(s)", out)

        rc, out = self._run_vec(["delete", "docs", "d1"])
        self.assertEqual(rc, 0)
        self.assertIn("Deleted item 'd1'", out)

        rc, out = self._run_vec(["help"])
        self.assertEqual(rc, 0)
        self.assertIn("nalu vector search", out)

    def test_security_audit_zero_high_or_critical(self) -> None:
        for target in (CLI_DIR / "nalu_store.py", Path(__file__).resolve()):
            report = sec_audit.scan_path(target)
            self.assertTrue(report["ok"])
            self.assertEqual(report["counts"]["CRITICAL"], 0, f"CRITICAL in {target}: {report['findings']}")
            self.assertEqual(report["counts"]["HIGH"], 0, f"HIGH in {target}: {report['findings']}")
            self.assertEqual(report["totalFindings"], 0, f"Findings in {target}: {report['findings']}")


if __name__ == "__main__":
    unittest.main()
