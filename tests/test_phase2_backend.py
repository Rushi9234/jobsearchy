"""
tests/test_phase2_backend.py — Unit tests for Phase 2 Backend Fixes
Covers:
  - Resend HTTPS REST API config & fallback variable names
  - SQLite & Turso database connectivity
  - Email HTML escaping against script injection
  - Email digest error handling
  - POST /api/send-digest HTTP 200 response
"""

import os
import sys
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import database.db as db
from notifiers.email_notifier import _get_config, _job_card, send_daily_digest
from web_portal import app


class TestPhase2Backend(unittest.TestCase):
    def setUp(self):
        import web_portal
        if hasattr(web_portal, "_digest_call_timestamps"):
            web_portal._digest_call_timestamps.clear()

    def tearDown(self):
        import web_portal
        if hasattr(web_portal, "_digest_call_timestamps"):
            web_portal._digest_call_timestamps.clear()

    def test_config_fallback_variable_names(self):
        with patch.dict(os.environ, {"RESEND_API_KEY": "re_test_key_123"}, clear=False):
            cfg = _get_config()
            self.assertEqual(cfg["resend_api_key"], "re_test_key_123")

    def test_database_connection_and_queries(self):
        db.init_db()
        stats = db.get_stats()
        self.assertIsInstance(stats, dict)
        self.assertIn("total_jobs", stats)

    def test_job_card_html_sanitization(self):
        malicious_job = {
            "title": "<script>alert('xss')</script> Backend Developer",
            "company": "SafeCorp & Co <img src=x onerror=alert(1)>",
            "match_score": 92.5,
            "location": "Remote",
            "stipend": "₹25,000",
            "duration": "6 months",
            "url": "https://example.com/apply?id=1&name=test",
            "description": "Building APIs <script>bad()</script>",
            "tags": ["python", "<tag>"],
        }
        card_html = _job_card(malicious_job)
        self.assertNotIn("<script>", card_html)
        self.assertNotIn("<img src=x", card_html)
        self.assertIn("&lt;script&gt;", card_html)

    def test_digest_html_escapes_candidate_name_b11(self):
        from notifiers.email_notifier import _build_html
        html_out = _build_html([], user_name="<b>John</b> <script>alert('xss')</script>")
        self.assertNotIn("<b>", html_out)
        self.assertNotIn("<script>", html_out)
        self.assertIn("&lt;b&gt;John&lt;/b&gt;", html_out)

    def test_send_daily_digest_empty_jobs(self):
        res = send_daily_digest(jobs=[], recipient_email="test@example.com")
        self.assertFalse(res)
        self.assertIsInstance(res, dict)
        self.assertFalse(res.get("ok"))
        self.assertEqual(res.get("sent"), 0)
        self.assertEqual(res.get("reason"), "no jobs")

    def test_send_digest_endpoint_zero_jobs(self):
        client = app.test_client()
        with patch.dict(os.environ, {"ADMIN_TOKEN": "secret-token", "DIGEST_TO": "owner@example.com"}):
            with patch("web_portal.get_jobs_filtered", return_value=[]):
                with patch("web_portal.get_top_jobs", return_value=[]):
                    resp = client.post(
                        "/api/send-digest",
                        json={"email": "tester@example.com"},
                        headers={"X-Admin-Token": "secret-token"}
                    )
                    self.assertEqual(resp.status_code, 400)
                    data = resp.get_json()
                    self.assertFalse(data.get("ok"))
                    self.assertIn("no jobs", data.get("error", "").lower())

    def test_send_digest_endpoint_success(self):
        client = app.test_client()
        with patch.dict(os.environ, {"ADMIN_TOKEN": "secret-token", "DIGEST_TO": "owner@example.com"}):
            with patch("web_portal.get_jobs_filtered", return_value=[{"id": 1, "title": "Dev"}]):
                with patch("web_portal.get_top_jobs", return_value=[{"id": 1, "title": "Dev"}]):
                    with patch("web_portal.send_daily_digest", return_value={"ok": True, "sent": 1, "reason": "sent"}):
                        resp = client.post(
                            "/api/send-digest",
                            json={"email": "tester@example.com"},
                            headers={"X-Admin-Token": "secret-token"}
                        )
                        self.assertEqual(resp.status_code, 200)
                        data = resp.get_json()
                        self.assertTrue(data.get("success"))

    def test_get_conn_caller_exception_propagates_cleanly(self):
        # B1: Exceptions raised inside the caller block must propagate as-is,
        # without being swallowed by Turso connection handling or causing RuntimeError.
        from unittest.mock import MagicMock
        mock_conn = MagicMock()
        with patch.dict(os.environ, {"TURSO_DATABASE_URL": "libsql://test.turso.io", "TURSO_AUTH_TOKEN": "secret"}):
            with patch.object(db, "TursoHttpConnection", return_value=mock_conn):
                with self.assertRaises(ValueError) as ctx:
                    with db.get_conn() as conn:
                        raise ValueError("custom caller error")
                self.assertEqual(str(ctx.exception), "custom caller error")
                mock_conn.rollback.assert_called_once()
                mock_conn.close.assert_called_once()

    def test_pipeline_watchdog_isolated_by_run_id_b5(self):
        # B5: Watchdog from old Run A must not kill new Run B
        import web_portal
        # Start simulated Run A
        run_a = "run-uuid-a"
        web_portal.pipeline_status = {"run_id": run_a, "running": True, "message": "Run A"}

        # Run A completes
        web_portal.pipeline_status = {"run_id": run_a, "running": False, "message": "Run A done"}

        # New Run B starts within 600s
        run_b = "run-uuid-b"
        web_portal.pipeline_status = {"run_id": run_b, "running": True, "message": "Run B running"}

        # Run A's watchdog fires
        web_portal._pipeline_watchdog(this_run_id=run_a, timeout_sec=0)

        # Run B must NOT be killed!
        self.assertTrue(web_portal.pipeline_status["running"])
        self.assertEqual(web_portal.pipeline_status["run_id"], run_b)
        self.assertEqual(web_portal.pipeline_status["message"], "Run B running")

        # Now when Run B's own watchdog fires, it DOES time out Run B
        web_portal._pipeline_watchdog(this_run_id=run_b, timeout_sec=0)
        self.assertFalse(web_portal.pipeline_status["running"])
        self.assertIn("timed out", web_portal.pipeline_status["message"])

    def test_run_pipeline_requires_admin_token_b10(self):
        import web_portal
        with web_portal._pipeline_rate_lock:
            web_portal._pipeline_requests_by_ip.clear()
        with web_portal._pipeline_lock:
            web_portal.pipeline_status = {"running": False, "message": "Idle", "progress": 0}

        client = app.test_client()
        with patch.dict(os.environ, {"ADMIN_TOKEN": "secret-admin-token"}):
            # Missing both tokens -> must return 401
            client.environ_base.pop("HTTP_X_USER_TOKEN", None)
            resp = client.post("/api/run-pipeline", json={"days": 1})
            self.assertEqual(resp.status_code, 401)
            # With valid admin token -> accepts request
            with patch("threading.Thread"):
                resp2 = client.post(
                    "/api/run-pipeline",
                    json={"days": 1},
                    headers={"X-Admin-Token": "secret-admin-token"}
                )
                self.assertEqual(resp2.status_code, 200)

    def test_notifier_header_injection_and_telegram_timeouts_fix5(self):
        import asyncio
        from notifiers.email_notifier import send_daily_digest, _job_card, _get_config
        from notifiers import telegram_notifier

        # 1. Invalid SMTP_PORT falls back to 465
        with patch.dict(os.environ, {"SMTP_PORT": "not-a-port"}):
            self.assertEqual(_get_config()["smtp_port"], 465)

        # 2. Strict URL scheme check in _job_card
        card_html = _job_card({"title": "SWE", "company": "Acme", "url": "httpfoo:alert(1)"})
        self.assertNotIn("httpfoo:", card_html)
        self.assertIn('href="#"', card_html)

        # 3. CRLF recipient injection rejected
        with patch.dict(os.environ, {"MAIL_FROM": "noreply@example.com", "MAIL_PASS": "x", "MAIL_TO": "a@b.com"}):
            res = send_daily_digest(
                [{"title": "SWE", "company": "Acme", "match_score": 80}],
                recipient_email="evil@b.com\r\nBcc: victim@c.com",
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["reason"], "invalid recipient")

        # 4. Telegram _send_async handles TimeoutError cleanly
        class _FakeBot:
            def __init__(self, token): pass
            async def send_message(self, **kwargs):
                raise asyncio.TimeoutError("timed out")

        with patch.object(telegram_notifier, "Bot", _FakeBot):
            ok = asyncio.run(telegram_notifier._send_async("tok", "123", "hi"))
            self.assertFalse(ok)

    def test_saved_is_per_user(self):
        """P0-2a: User 1 saving a job does not make it saved for User 2."""
        with db.get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO users (id, token) VALUES (1, 'user-1'), (2, 'user-2')")
            c1 = conn.execute("INSERT INTO jobs (job_id, source, title, url, scraped_at) VALUES ('j1', 'src', 'T1', 'http://1', '2026-01-01')")
            j1_id = c1.lastrowid
            c2 = conn.execute("INSERT INTO jobs (job_id, source, title, url, scraped_at) VALUES ('j2', 'src', 'T2', 'http://2', '2026-01-01')")
            j2_id = c2.lastrowid

        # User 1 saves j1
        self.assertTrue(db.toggle_saved(j1_id, user_id=1))
        # User 2 saves j2
        self.assertTrue(db.toggle_saved(j2_id, user_id=2))

        # Check saved lists
        u1_saved = [j["id"] for j in db.get_saved_jobs(user_id=1)]
        u2_saved = [j["id"] for j in db.get_saved_jobs(user_id=2)]
        self.assertIn(j1_id, u1_saved)
        self.assertNotIn(j2_id, u1_saved)
        self.assertIn(j2_id, u2_saved)
        self.assertNotIn(j1_id, u2_saved)

        # Toggle saved off for User 1
        self.assertFalse(db.toggle_saved(j1_id, user_id=1))
        self.assertNotIn(j1_id, [j["id"] for j in db.get_saved_jobs(user_id=1)])

    def test_hidden_is_per_user(self):
        """P0-2a: User 1 hiding a job does not hide it for User 2 in get_jobs_filtered."""
        from datetime import datetime
        now_str = datetime.now().isoformat()
        with db.get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO users (id, token) VALUES (1, 'user-1'), (2, 'user-2')")
            c = conn.execute("INSERT INTO jobs (job_id, source, title, url, scraped_at, match_score) VALUES ('jh1', 'src', 'HideMe', 'http://h', ?, 50.0)", (now_str,))
            job_id = c.lastrowid

        # User 1 hides the job
        db.record_feedback(job_id=str(job_id), action="hide", user_id=1)

        # User 1 query: should NOT contain job
        u1_jobs = [j["id"] for j in db.get_jobs_filtered(user_id=1)]
        self.assertNotIn(job_id, u1_jobs)

        # User 2 query: SHOULD contain job
        u2_jobs = [j["id"] for j in db.get_jobs_filtered(user_id=2)]
        self.assertIn(job_id, u2_jobs)

    def test_tracker_is_per_user_and_cannot_touch_other_users_rows(self):
        """P0-2a: User 1 tracker entries cannot be seen, edited, or deleted by User 2."""
        with db.get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO users (id, token) VALUES (1, 'user-1'), (2, 'user-2')")

        e1 = db.add_tracker_entry("Co A", "Dev", user_id=1)
        e2 = db.add_tracker_entry("Co B", "QA", user_id=2)

        # Isolation in listing
        u1_entries = [e["id"] for e in db.get_tracker_entries(user_id=1)]
        u2_entries = [e["id"] for e in db.get_tracker_entries(user_id=2)]
        self.assertIn(e1, u1_entries)
        self.assertNotIn(e2, u1_entries)
        self.assertIn(e2, u2_entries)
        self.assertNotIn(e1, u2_entries)

        # User 2 attempts to mutate User 1's entry -> returns False
        self.assertFalse(db.update_tracker_stage(e1, "Rejected", user_id=2))
        self.assertFalse(db.delete_tracker_entry(e1, user_id=2))

        # User 1's entry is still in "Applied" stage
        u1_e = [e for e in db.get_tracker_entries(user_id=1) if e["id"] == e1][0]
        self.assertEqual(u1_e["stage"], "Applied")

        # User 1 can update and delete their own entry
        self.assertTrue(db.update_tracker_stage(e1, "Interviewing", user_id=1))
        self.assertTrue(db.delete_tracker_entry(e1, user_id=1))

    def test_migration_backfills_default_user(self):
        """P0-2a: init_db backfills legacy rows without user_id with default user id."""
        with db.get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO users (token) VALUES ('default')")
            default_id = conn.execute("SELECT id FROM users WHERE token='default'").fetchone()[0]

            conn.execute("INSERT INTO app_tracker (company, role) VALUES ('LegacyCo', 'Intern')")
            conn.execute("INSERT INTO feedback (job_id, action) VALUES ('legacy-j', 'save')")
            conn.execute("INSERT INTO jobs (job_id, source, title, url, scraped_at, is_saved) VALUES ('ls1', 'src', 'LegacySave', 'http://s', '2026-01-01', 1)")

        # Run init_db again to trigger backfill migrations
        db.init_db()

        with db.get_conn() as conn:
            # Check app_tracker user_id is filled
            row_tr = conn.execute("SELECT user_id FROM app_tracker WHERE company='LegacyCo'").fetchone()
            self.assertEqual(row_tr[0], default_id)

            # Check feedback user_id is filled
            row_fb = conn.execute("SELECT user_id FROM feedback WHERE job_id='legacy-j'").fetchone()
            self.assertEqual(row_fb[0], default_id)

            # Check user_saved has the saved job for default user
            row_sv = conn.execute("SELECT user_id FROM user_saved WHERE user_id=?", (default_id,)).fetchall()
            self.assertTrue(len(row_sv) > 0)

    def test_get_all_user_profiles_returns_only_users_with_profiles(self):
        token_a = f"profile-usr-a-{uuid.uuid4().hex[:12]}"
        token_b = f"profile-usr-b-{uuid.uuid4().hex[:12]}"
        user_a = db.get_or_create_user(token_a)
        user_b = db.get_or_create_user(token_b)

        prof_a = {"name": "Candidate A", "skills": ["python", "flask"], "education": [{"degree": "B.Tech"}]}
        db.save_user_profile(user_a["id"], prof_a)

        profiles = db.get_all_user_profiles(limit=50)
        uids = [u for u, _ in profiles]
        self.assertIn(user_a["id"], uids)
        self.assertNotIn(user_b["id"], uids)

        # Confirm data loaded matches
        loaded = next(p for u, p in profiles if u == user_a["id"])
        self.assertEqual(loaded["name"], "Candidate A")

    def test_pipeline_runs_with_real_user_profiles(self):
        import web_portal
        from unittest.mock import patch

        token_c = f"pipe-user-c-{uuid.uuid4().hex[:12]}"
        user_c = db.get_or_create_user(token_c)
        prof_c = {
            "name": "Pipeline Tester",
            "skills": ["python", "fastapi"],
            "education": [{"degree": "B.Tech"}],
            "year_of_study": 4
        }
        db.save_user_profile(user_c["id"], prof_c)

        mock_job = {
            "job_id": f"test_pipe_job_{uuid.uuid4().hex[:8]}",
            "source": "internshala",
            "title": "Python Backend Intern",
            "company": "Tech Corp",
            "location": "Remote",
            "duration": "3 months",
            "stipend": "15000",
            "url": "https://example.com/pipe1",
            "tags": ["python", "fastapi"],
            "description": "Looking for python fastapi intern candidate with B.Tech background",
            "scraped_at": datetime.now().isoformat(),
        }

        def mock_run_scraper_fn(name, fn, kw, jtype, days):
            if name == "Internshala":
                j = dict(mock_job)
                j["job_type"] = jtype
                return [j]
            return []

        with patch("web_portal._run_scraper", side_effect=mock_run_scraper_fn):
            web_portal.run_pipeline_thread(days=7)

        # Status must not be "Upload resume first!" and must include live telemetry
        self.assertFalse(web_portal.pipeline_status.get("running"))
        self.assertEqual(web_portal.pipeline_status.get("progress"), 100)
        self.assertEqual(web_portal.pipeline_status.get("stage"), "done")
        self.assertGreaterEqual(web_portal.pipeline_status.get("raw_found", 0), 1)
        self.assertEqual(web_portal.pipeline_status.get("sources_done"), web_portal.pipeline_status.get("sources_total"))
        self.assertIn("Internshala", web_portal.pipeline_status.get("per_source", {}))
        self.assertEqual(web_portal.pipeline_status["per_source"]["Internshala"]["status"], "done")
        self.assertEqual(web_portal.pipeline_status["per_source"]["Internshala"]["count"], 1)
        self.assertTrue(len(web_portal.pipeline_status.get("events", [])) >= 2)
        self.assertNotIn("Upload resume first", web_portal.pipeline_status.get("message", ""))

        # Per-user scores for user_c must be persisted
        score_record = db.get_user_job_score(user_c["id"], mock_job["job_id"])
        self.assertIsNotNone(score_record)
        self.assertGreater(score_record["score"], 0)

    def test_touch_last_seen_refreshes_timestamp(self):
        """P0-4: touch_last_seen refreshes last_seen_at for existing jobs."""
        from datetime import datetime, timedelta
        test_jid = f"test_stale_touch_{uuid.uuid4().hex[:8]}"
        stale_date = (datetime.now() - timedelta(days=20)).isoformat()

        job_data = {
            "job_id": test_jid,
            "source": "internshala",
            "title": "Stale Job Touch Test",
            "company": "Stale Corp",
            "location": "Remote",
            "duration": "2 months",
            "stipend": "10000",
            "url": "https://example.com/stale-touch",
            "tags": ["python"],
            "description": "Python job stale test",
            "match_score": 75.0,
            "scraped_at": stale_date,
            "last_seen_at": stale_date,
        }
        db.insert_job(job_data)

        # Confirm it was inserted with stale last_seen_at
        with db.get_conn() as conn:
            row = conn.execute("SELECT last_seen_at FROM jobs WHERE job_id=?", (test_jid,)).fetchone()
            self.assertEqual(row[0], stale_date)

        # Call touch_last_seen
        touched = db.touch_last_seen([{"job_id": test_jid, "source": "internshala"}])
        self.assertEqual(touched, 1)

        # Verify last_seen_at is now fresh
        with db.get_conn() as conn:
            row2 = conn.execute("SELECT last_seen_at FROM jobs WHERE job_id=?", (test_jid,)).fetchone()
            self.assertNotEqual(row2[0], stale_date)
            # Ensure it is today's date
            self.assertTrue(row2[0].startswith(datetime.now().strftime("%Y-%m-%d")))

    def test_pipeline_fast_batch_dedup_and_save(self):
        """P0-5: Deduplication preserves same job_id from different sources and uses batch insert."""
        import web_portal
        from unittest.mock import patch

        token_d = f"pipe-user-d-{uuid.uuid4().hex[:12]}"
        user_d = db.get_or_create_user(token_d)
        db.save_user_profile(user_d["id"], {"name": "Batch Tester", "skills": ["python", "sql"]})

        shared_id = f"dup_{uuid.uuid4().hex[:8]}"
        job_src1 = {
            "job_id": shared_id,
            "source": "internshala",
            "title": "Python Intern",
            "company": "Alpha Corp",
            "location": "Remote",
            "duration": "2 months",
            "stipend": "10000",
            "url": "https://example.com/alpha",
            "tags": ["python"],
            "description": "Python internship at Alpha",
            "scraped_at": datetime.now().isoformat(),
        }
        job_src2 = {
            "job_id": shared_id,
            "source": "linkedin",
            "title": "Python Intern",
            "company": "Beta Corp",
            "location": "Remote",
            "duration": "3 months",
            "stipend": "12000",
            "url": "https://example.com/beta",
            "tags": ["python"],
            "description": "Python internship at Beta",
            "scraped_at": datetime.now().isoformat(),
        }

        def mock_run_scraper_multi(name, fn, kw, jtype, days):
            if name == "Internshala":
                return [job_src1]
            elif name == "LinkedIn":
                return [job_src2]
            return []

        with patch("web_portal._run_scraper", side_effect=mock_run_scraper_multi):
            web_portal.run_pipeline_thread(days=7)

        self.assertFalse(web_portal.pipeline_status.get("running"))
        # Both jobs with same job_id from different sources should be inserted
        with db.get_conn() as conn:
            rows = conn.execute("SELECT id, source FROM jobs WHERE job_id=?", (shared_id,)).fetchall()
            sources = {r[1] for r in rows}
            self.assertIn("internshala", sources)
            self.assertIn("linkedin", sources)

    def test_turso_connection_failure_raises_runtime_error_without_fallback(self):
        """P0-6: TURSO_DATABASE_URL connection failure raises RuntimeError when ALLOW_SQLITE_FALLBACK=0."""
        with patch.dict(os.environ, {"TURSO_DATABASE_URL": "libsql://invalid-turso.io", "ALLOW_SQLITE_FALLBACK": "0"}):
            with self.assertRaises(RuntimeError) as ctx:
                with db.get_conn():
                    pass
            self.assertIn("TURSO_DATABASE_URL is set", str(ctx.exception))

    def test_turso_connection_failure_falls_back_when_fallback_enabled(self):
        """P0-6: TURSO_DATABASE_URL connection failure falls back to SQLite when ALLOW_SQLITE_FALLBACK=1."""
        with patch.dict(os.environ, {"TURSO_DATABASE_URL": "libsql://invalid-turso.io", "ALLOW_SQLITE_FALLBACK": "1"}):
            with db.get_conn() as conn:
                row = conn.execute("SELECT 1").fetchone()
                self.assertEqual(row[0], 1)
            self.assertEqual(db.get_db_backend(), "sqlite")

    def test_healthz_reports_db_backend_and_turso_status(self):
        """P0-6: /healthz reports db_backend, returns 200 on healthy SQLite, and 503 if Turso is configured but inactive."""
        client = app.test_client()

        # Healthy SQLite
        with patch.dict(os.environ, {"TURSO_DATABASE_URL": "", "ALLOW_SQLITE_FALLBACK": "0"}):
            db.DB_BACKEND = "sqlite"
            resp = client.get("/healthz")
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertTrue(data.get("ok"))
            self.assertEqual(data.get("db_backend"), "sqlite")

        # Turso configured but fell back to SQLite -> 503
        with patch.dict(os.environ, {"TURSO_DATABASE_URL": "libsql://demo.turso.io", "ALLOW_SQLITE_FALLBACK": "1"}):
            db.DB_BACKEND = "sqlite"
            resp2 = client.get("/healthz")
            self.assertEqual(resp2.status_code, 503)
            data2 = resp2.get_json()
            self.assertFalse(data2.get("ok"))
            self.assertEqual(data2.get("error"), "turso_configured_but_inactive")

    def test_scraper_feature_flags_m7(self):
        """M7: ENABLE_LINKEDIN=0 and ENABLE_OPENJOBS=0 exclude those scrapers from execution."""
        from web_portal import run_pipeline_thread
        import web_portal

        executed_scrapers = []
        def mock_run_scraper(name, fn, kw, jtype, days=7):
            executed_scrapers.append(name)
            return []

        with patch.dict(os.environ, {"ENABLE_LINKEDIN": "0", "ENABLE_OPENJOBS": "0"}):
            with patch.object(web_portal, "_run_scraper", side_effect=mock_run_scraper):
                with patch("web_portal.get_all_user_profiles", return_value=[(1, {"skills": ["python"]})]):
                    run_pipeline_thread(days=1)

        self.assertNotIn("LinkedIn", executed_scrapers)
        self.assertNotIn("OpenJobs", executed_scrapers)
    def test_libsql_wrappers_emulate_sqlite3_row(self):
        """Verify LibsqlRow, TursoHttpConnection, TursoHttpCursor, and _split_sql_script."""
        from database.db import LibsqlRow, TursoHttpConnection, TursoHttpCursor, _split_sql_script, _turso_arg, _turso_val
        from unittest.mock import MagicMock
        import json

        row = LibsqlRow(["id", "Title", "match_score"], [42, "AI Engineer", 95.5])
        self.assertEqual(row["id"], 42)
        self.assertEqual(row["title"], "AI Engineer")
        self.assertEqual(row["TITLE"], "AI Engineer")
        self.assertEqual(row[0], 42)
        self.assertEqual(row[1], "AI Engineer")
        self.assertEqual(row[2], 95.5)
        self.assertEqual(row.get("id"), 42)
        self.assertEqual(row.get("nonexistent", "fallback"), "fallback")
        self.assertEqual(dict(row), {"id": 42, "Title": "AI Engineer", "match_score": 95.5})
        self.assertEqual(list(row), [42, "AI Engineer", 95.5])

        # Verify arg/val encoding round-trip including blobs
        self.assertEqual(_turso_val(_turso_arg(None)), None)
        self.assertEqual(_turso_val(_turso_arg(123)), 123)
        self.assertEqual(_turso_val(_turso_arg(3.5)), 3.5)
        self.assertEqual(_turso_val(_turso_arg(b"\x01\x02")), b"\x01\x02")
        self.assertEqual(_turso_val(_turso_arg("hello")), "hello")

        # Verify SQL script splitter handles comments and string literals
        stmts = _split_sql_script("CREATE TABLE a (x TEXT DEFAULT 'a;b'); -- comment;\nCREATE TABLE b (id INT);")
        self.assertEqual(len(stmts), 2)
        self.assertIn("'a;b'", stmts[0])

        # Test TursoHttpConnection & TursoHttpCursor with mocked HTTP response
        mock_payload = json.dumps({
            "results": [{
                "type": "ok",
                "response": {
                    "type": "execute",
                    "result": {
                        "cols": [{"name": "id"}, {"name": "title"}],
                        "rows": [
                            [{"type": "integer", "value": "1"}, {"type": "text", "value": "Test"}],
                            [{"type": "integer", "value": "2"}, {"type": "text", "value": "Test2"}],
                        ],
                        "affected_row_count": 0,
                        "last_insert_rowid": None,
                    }
                }
            }, {"type": "ok", "response": {"type": "close"}}]
        }).encode("utf-8")

        mock_resp = MagicMock()
        mock_resp.json.return_value = json.loads(mock_payload.decode("utf-8"))
        mock_resp.raise_for_status.return_value = None

        conn = TursoHttpConnection("libsql://demo.turso.io", token="tok", timeout=5)
        self.assertEqual(conn.endpoint, "https://demo.turso.io/v2/pipeline")
        conn.row_factory = "anything"

        with patch("requests.Session.post", return_value=mock_resp):
            cur = conn.execute("SELECT id, title FROM jobs")
            f_row = cur.fetchone()
            self.assertIsInstance(f_row, LibsqlRow)
            self.assertEqual(f_row["title"], "Test")
            rest = cur.fetchall()
            self.assertEqual(len(rest), 1)
            self.assertEqual(rest[0]["id"], 2)


if __name__ == "__main__":
    unittest.main()

