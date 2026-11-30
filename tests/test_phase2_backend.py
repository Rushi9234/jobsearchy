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
            with patch.dict("sys.modules", {"libsql_experimental": MagicMock(connect=MagicMock(return_value=mock_conn))}):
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
        client = app.test_client()
        with patch.dict(os.environ, {"ADMIN_TOKEN": "secret-admin-token"}):
            # Missing token -> must return 401
            resp = client.post("/api/run-pipeline", json={"days": 1})
            self.assertEqual(resp.status_code, 401)
            # With valid token -> accepts request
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


if __name__ == "__main__":
    unittest.main()

