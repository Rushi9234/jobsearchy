"""
tests/test_security.py — Phase 1 Security Test Suite
Tests for:
  - S1: Open email relay on /api/send-digest
"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web_portal import app


class TestSecurityS1(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()
        os.environ["ADMIN_TOKEN"] = "test-secret-token-12345"
        os.environ["DIGEST_TO"] = "owner@domain.com"

    def tearDown(self):
        os.environ.pop("ADMIN_TOKEN", None)
        os.environ.pop("DIGEST_TO", None)

    def test_send_digest_unauthorized_without_token(self):
        # Without X-User-Token or X-Admin-Token -> must be 401
        self.client.environ_base.pop("HTTP_X_USER_TOKEN", None)
        res = self.client.post("/api/send-digest", json={"email": "victim@evil.com"})
        self.assertEqual(res.status_code, 401)

    def test_send_digest_unauthorized_with_wrong_token(self):
        # Anonymous caller with incorrect X-Admin-Token and no X-User-Token -> must be 401
        self.client.environ_base.pop("HTTP_X_USER_TOKEN", None)
        res = self.client.post(
            "/api/send-digest",
            json={"email": "victim@evil.com"},
            headers={"X-Admin-Token": "wrong-token"}
        )
        self.assertEqual(res.status_code, 401)

    @patch("web_portal.send_daily_digest")
    def test_send_digest_ignores_body_email_and_uses_digest_to(self, mock_send):
        mock_send.return_value = True

        res = self.client.post(
            "/api/send-digest",
            json={"email": "attacker-choice@evil.com"},
            headers={"X-Admin-Token": "test-secret-token-12345"}
        )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data.get("ok"), True)

        # Verify mock was called with owner@domain.com, NOT attacker-choice@evil.com
        mock_send.assert_called_once()
        _, kwargs = mock_send.call_args
        self.assertEqual(kwargs.get("recipient_email"), "owner@domain.com")

    @patch("web_portal.send_daily_digest")
    def test_send_digest_rate_limit(self, mock_send):
        mock_send.return_value = True

        # Clear any existing timestamps for rate limit
        import web_portal
        if hasattr(web_portal, "_digest_call_timestamps"):
            web_portal._digest_call_timestamps.clear()

        headers = {"X-Admin-Token": "test-secret-token-12345"}

        # 3 calls should succeed
        for _ in range(3):
            r = self.client.post("/api/send-digest", headers=headers)
            self.assertEqual(r.status_code, 200)

        # 4th call within same hour must hit rate limit
        r4 = self.client.post("/api/send-digest", headers=headers)
        self.assertEqual(r4.status_code, 429)
        self.assertEqual(r4.get_json().get("ok"), False)


class TestSecurityS2(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()
        os.environ["ADMIN_TOKEN"] = "test-secret-token-12345"

    def tearDown(self):
        os.environ.pop("ADMIN_TOKEN", None)

    def test_profile_unauthorized_without_token(self):
        # Anonymous GET /api/profile without user token must return 401
        self.client.environ_base.pop("HTTP_X_USER_TOKEN", None)
        res = self.client.get("/api/profile")
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.get_json().get("error"), "missing_or_invalid_user_token")

    def test_upload_resume_unauthorized_without_token(self):
        # Anonymous POST /api/upload-resume without user token must return 401
        self.client.environ_base.pop("HTTP_X_USER_TOKEN", None)
        res = self.client.post("/api/upload-resume")
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.get_json().get("error"), "missing_or_invalid_user_token")

    def test_joby_chat_unauthorized_without_token(self):
        # Anonymous POST /api/joby-chat without user token must return 401
        self.client.environ_base.pop("HTTP_X_USER_TOKEN", None)
        res = self.client.post("/api/joby-chat", json={"message": "hello"})
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.get_json().get("error"), "missing_or_invalid_user_token")

    def test_profile_authorized_with_token(self):
        # With valid user token (default on client), request reaches profile logic (not 401)
        res = self.client.get("/api/profile")
        self.assertIn(res.status_code, [200, 404])

    def test_upload_resume_works_with_user_token_no_admin(self):
        """P0-1: POST a tiny valid PDF fixture with user token (no admin); must not be 401."""
        import io
        minimal_pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\nxref\n0 2\n0000000000 65535 f \n0000000009 00000 n \ntrailer<<>>startxref\n25\n%%EOF\n"
        data = {"resume": (io.BytesIO(minimal_pdf), "sample.pdf")}
        res = self.client.post(
            "/api/upload-resume",
            data=data,
            content_type="multipart/form-data"
        )
        self.assertNotEqual(res.status_code, 401)

    def test_no_user_token_returns_401_on_api_jobs(self):
        """P0-1: Client with environ_base header removed -> 401 on /api/jobs."""
        self.client.environ_base.pop("HTTP_X_USER_TOKEN", None)
        res = self.client.get("/api/jobs")
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.get_json().get("error"), "missing_or_invalid_user_token")

    def test_run_pipeline_needs_admin_token(self):
        """Anonymous caller -> 401; valid X-User-Token or X-Admin-Token -> 200/202."""
        import web_portal
        with web_portal._pipeline_rate_lock:
            web_portal._pipeline_requests_by_ip.clear()

        # 1. Truly anonymous (no X-User-Token, no X-Admin-Token) -> 401
        anon_client = app.test_client()
        anon_client.environ_base.pop("HTTP_X_USER_TOKEN", None)
        res = anon_client.post("/api/run-pipeline")
        self.assertEqual(res.status_code, 401)

        # 2. Visitor with X-User-Token (no ADMIN_TOKEN) -> 200 or 202
        with web_portal._pipeline_lock:
            web_portal.pipeline_status = {"running": False, "message": "Idle", "progress": 0}
        with patch("threading.Thread"):
            res_user = self.client.post("/api/run-pipeline")
            self.assertIn(res_user.status_code, [200, 202])

        # 3. Correct X-Admin-Token -> 200 or 202
        with web_portal._pipeline_lock:
            web_portal.pipeline_status = {"running": False, "message": "Idle", "progress": 0}
        with patch("threading.Thread"):
            res_auth = self.client.post(
                "/api/run-pipeline",
                headers={"X-Admin-Token": "test-secret-token-12345"}
            )
            self.assertIn(res_auth.status_code, [200, 202])

    def test_invalid_token_format_rejected(self):
        """P0-1: Token 'abc' (< 16 chars) must be rejected with 401."""
        res = self.client.get(
            "/api/jobs",
            headers={"X-User-Token": "abc"}
        )
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.get_json().get("error"), "missing_or_invalid_user_token")


class TestSecurityS3(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()
        os.environ["ADMIN_TOKEN"] = "test-secret-token-12345"

    def tearDown(self):
        os.environ.pop("ADMIN_TOKEN", None)

    def test_pipeline_reset_unauthorized_without_token(self):
        # Anonymous POST /api/pipeline-reset must return 401
        res = self.client.post("/api/pipeline-reset")
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.get_json().get("ok"), False)

    def test_pipeline_reset_authorized_with_token(self):
        # Authorized POST /api/pipeline-reset must return 200
        res = self.client.post(
            "/api/pipeline-reset",
            headers={"X-Admin-Token": "test-secret-token-12345"}
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json().get("success"), True)


class TestSecurityS4(unittest.TestCase):

    def test_no_hardcoded_debug_true_on_all_interfaces(self):
        # S4: app.run(debug=True, host="0.0.0.0") must not exist
        wp_path = Path(__file__).resolve().parent.parent / "web_portal.py"
        with open(wp_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertNotIn("debug=True", content)
        self.assertNotIn('host="0.0.0.0"', content)


class TestSecurityS5(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()

    def test_unknown_api_route_returns_404_json(self):
        # GET /api/nope must return 404 JSON, not HTML index.html with 200
        res = self.client.get("/api/nope")
        self.assertEqual(res.status_code, 404)
        data = res.get_json()
        self.assertIsNotNone(data)
        self.assertEqual(data.get("error"), "not found")

    def test_unwhitelisted_static_file_returns_404(self):
        # Disallowed static files like preview_ui.html or non-existent files must return 404
        res1 = self.client.get("/preview_ui.html")
        self.assertEqual(res1.status_code, 404)

        res2 = self.client.get("/preview_x.html")
        self.assertEqual(res2.status_code, 404)

        res3 = self.client.get("/index.html.bak")
        self.assertEqual(res3.status_code, 404)

    def test_whitelisted_static_file_allowed(self):
        # Allowed static files like index.html must return 200
        res = self.client.get("/index.html")
        self.assertEqual(res.status_code, 200)


class TestSecurityS6(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()
        os.environ["ADMIN_TOKEN"] = "test-secret-token-12345"

    def tearDown(self):
        os.environ.pop("ADMIN_TOKEN", None)

    def test_upload_file_exceeding_max_content_length_returns_413_json(self):
        import io
        # 6MB file
        large_data = b"a" * (6 * 1024 * 1024)
        file_obj = (io.BytesIO(large_data), "huge.pdf")
        res = self.client.post(
            "/api/upload-resume",
            data={"resume": file_obj},
            content_type="multipart/form-data",
            headers={"X-Admin-Token": "test-secret-token-12345"}
        )
        self.assertEqual(res.status_code, 413)
        data = res.get_json()
        self.assertEqual(data.get("ok"), False)
        self.assertIn("file too large", data.get("error", ""))

    def test_upload_fake_pdf_fails_magic_bytes(self):
        import io
        # Text file masquerading as .pdf
        fake_data = b"Plain text without PDF magic bytes"
        file_obj = (io.BytesIO(fake_data), "fake.pdf")
        res = self.client.post(
            "/api/upload-resume",
            data={"resume": file_obj},
            content_type="multipart/form-data",
            headers={"X-Admin-Token": "test-secret-token-12345"}
        )
        self.assertEqual(res.status_code, 400)
        data = res.get_json()
        self.assertEqual(data.get("ok"), False)
        self.assertIn("not a valid PDF", data.get("error", ""))


class TestSecurityS7(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()
        os.environ["ADMIN_TOKEN"] = "test-secret-token-12345"
        import web_portal
        if hasattr(web_portal, "_llm_requests_by_ip"):
            web_portal._llm_requests_by_ip.clear()

    def tearDown(self):
        os.environ.pop("ADMIN_TOKEN", None)

    def test_joby_chat_message_exceeding_500_chars_rejected(self):
        # 600-char message must return 400
        long_msg = "x" * 600
        res = self.client.post(
            "/api/joby-chat",
            json={"message": long_msg},
            headers={"X-Admin-Token": "test-secret-token-12345"}
        )
        self.assertEqual(res.status_code, 400)
        data = res.get_json()
        self.assertEqual(data.get("ok"), False)
        self.assertIn("input too long", data.get("error", ""))

    @patch("web_portal.generate_joby_reply", return_value={"reply": "Mock reply", "model": "mock", "status": "success"})
    def test_llm_rate_limiting_11th_request_returns_429(self, mock_joby):
        # 10 requests allowed per minute per IP, 11th returns 429
        headers = {"X-Admin-Token": "test-secret-token-12345"}
        for i in range(10):
            res = self.client.post(
                "/api/joby-chat",
                json={"message": f"Hello {i}"},
                headers=headers
            )
            self.assertEqual(res.status_code, 200)

        # 11th call
        res_11 = self.client.post(
            "/api/joby-chat",
            json={"message": "11th request"},
            headers=headers
        )
        self.assertEqual(res_11.status_code, 429)
        self.assertEqual(res_11.get_json().get("ok"), False)

    @patch("web_portal.generate_joby_reply", return_value={"reply": "Mock reply", "model": "mock", "status": "success"})
    def test_llm_rate_limiter_pruning(self, mock_joby):
        import web_portal
        import time
        headers = {"X-Admin-Token": "test-secret-token-12345"}
        old_time = time.time() - 100
        with web_portal._llm_rate_limit_lock:
            web_portal._llm_requests_by_ip.clear()
            for i in range(5005):
                web_portal._llm_requests_by_ip[f"10.0.0.{i}"] = [old_time]

        # Making a request should trigger pruning down to only the active request IP
        res = self.client.post("/api/joby-chat", json={"message": "hello"}, headers=headers)
        self.assertEqual(res.status_code, 200)
        with web_portal._llm_rate_limit_lock:
            self.assertLessEqual(len(web_portal._llm_requests_by_ip), 5)



class TestSecurityS8(unittest.TestCase):

    def setUp(self):
        self.index_path = Path(__file__).resolve().parent.parent / "static" / "index.html"
        with open(self.index_path, "r", encoding="utf-8") as f:
            self.content = f.read()

    def test_safe_url_helper_defined(self):
        # S8: safeUrl helper must be defined in static/index.html
        self.assertIn("function safeUrl(", self.content)

    def test_no_raw_unwrapped_job_urls(self):
        # S8: All outbound href={job.url}, href={h.url}, href={e.url} must use safeUrl
        self.assertNotIn("href={job.url}", self.content)
        self.assertNotIn("href={h.url}", self.content)
        self.assertNotIn("href={e.url}", self.content)
        self.assertIn("href={safeUrl(job.url)}", self.content)


# ── Pytest functional test fixtures and cases for T2 ──────────────────────────
import pytest

@pytest.fixture
def auth_env(monkeypatch):
    token = "test-secret-token-12345"
    monkeypatch.setenv("ADMIN_TOKEN", token)
    monkeypatch.setenv("DIGEST_TO", "owner@domain.com")
    return token

@pytest.fixture
def test_client():
    return app.test_client()

def test_t2_anonymous_profile_returns_401(test_client, auth_env):
    test_client.environ_base.pop("HTTP_X_USER_TOKEN", None)
    res = test_client.get("/api/profile")
    assert res.status_code == 401

def test_t2_anonymous_send_digest_returns_401(test_client, auth_env):
    test_client.environ_base.pop("HTTP_X_USER_TOKEN", None)
    res = test_client.post("/api/send-digest", json={"email": "hacker@evil.com"})
    assert res.status_code == 401

def test_t2_anonymous_pipeline_reset_returns_401(test_client, auth_env):
    res = test_client.post("/api/pipeline-reset")
    assert res.status_code == 401

def test_t2_unknown_api_returns_404_json(test_client):
    res = test_client.get("/api/nope")
    assert res.status_code == 404
    assert res.get_json() == {"error": "not found"}

def test_t2_preview_returns_404(test_client):
    res = test_client.get("/preview_x.html")
    assert res.status_code == 404

def test_security_headers_attached(test_client):
    res = test_client.get("/healthz")
    assert res.headers.get("X-Content-Type-Options") == "nosniff"
    assert res.headers.get("X-Frame-Options") == "DENY"
    assert res.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"

def test_cdn_scripts_have_sri_and_crossorigin():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for lib in ("react.production.min.js", "react-dom.production.min.js", "babel.min.js"):
        assert lib in html
    assert html.count('integrity="sha384-') >= 3
    assert html.count('crossorigin="anonymous"') >= 3

def test_mutating_tracker_and_job_routes_require_user_token(test_client):
    test_client.environ_base.pop("HTTP_X_USER_TOKEN", None)
    assert test_client.post("/api/tracker", json={"company": "Acme", "role": "SWE"}).status_code == 401
    assert test_client.patch("/api/tracker/1", json={"stage": "Offer"}).status_code == 401
    assert test_client.delete("/api/tracker/1").status_code == 401
    assert test_client.post("/api/jobs/1/save").status_code == 401
    assert test_client.post("/api/jobs/1/hide").status_code == 401
    assert test_client.post("/api/jobs/1/unhide").status_code == 401

def test_tracker_sanitizes_javascript_url(test_client, auth_env):
    res = test_client.post(
        "/api/tracker",
        json={"company": "Acme", "role": "SWE", "url": "javascript:alert(1)"},
        headers={"X-Admin-Token": auth_env},
    )
    assert res.status_code == 200
    entry_id = res.get_json()["id"]
    entries = test_client.get("/api/tracker").get_json()
    created = next(e for e in entries if e["id"] == entry_id)
    assert created["url"] == ""
    test_client.delete(f"/api/tracker/{entry_id}", headers={"X-Admin-Token": auth_env})

def test_db_union_type_hints_and_upload_cleanup_no_error_leak(test_client, auth_env, monkeypatch):
    import io
    import typing
    import database.db as db_mod
    import web_portal

    hints_job = typing.get_type_hints(db_mod.get_job_by_id)
    hints_unhide = typing.get_type_hints(db_mod.unhide_job)
    assert "job_id_or_pk" in hints_job and "job_id_or_pk" in hints_unhide

    upload_dir = ROOT / "uploads"
    before_files = set(p.name for p in upload_dir.glob("*")) if upload_dir.exists() else set()

    # Force an internal RuntimeError during parse to verify finally cleanup + no str(e) leak
    def _boom(_path):
        raise RuntimeError("secret_internal_db_path_leak")

    monkeypatch.setattr(web_portal, "parse_resume_hybrid", _boom)
    res = test_client.post(
        "/api/upload-resume",
        data={"resume": (io.BytesIO(b"%PDF-1.4\n%fake"), "my_resume.pdf")},
        content_type="multipart/form-data",
        headers={"X-Admin-Token": auth_env},
    )
    assert res.status_code == 500
    body = res.get_json()
    assert body["error"] == "Failed to parse resume"
    assert "secret_internal_db_path_leak" not in str(body)

    after_files = set(p.name for p in upload_dir.glob("*")) if upload_dir.exists() else set()
    assert after_files == before_files

def test_input_validation_csv_formula_and_pipeline_lock_fix2(test_client, auth_env):
    import web_portal

    # Non-integer query/body params return 400, never 500
    assert test_client.get("/api/jobs?min_score=abc").status_code == 400
    assert test_client.get("/api/jobs?min_coverage=abc").status_code == 400
    assert test_client.get("/api/jobs/top?limit=abc").status_code == 400
    assert test_client.post(
        "/api/run-pipeline",
        json={"days": "abc"},
        headers={"X-Admin-Token": auth_env},
    ).status_code == 400

    # Pipeline lock rejects concurrent run with 409
    with web_portal._pipeline_lock:
        web_portal.pipeline_status["running"] = True
    try:
        res_conflict = test_client.post(
            "/api/run-pipeline",
            json={"days": 7},
            headers={"X-Admin-Token": auth_env},
        )
        assert res_conflict.status_code == 409
    finally:
        with web_portal._pipeline_lock:
            web_portal.pipeline_status["running"] = False

    # CSV export allowlist & formula neutralization
    assert test_client.get("/api/export-jobs-csv?type=../../etc").status_code == 400
    assert web_portal._csv_safe("=HYPERLINK(\"http://evil\")").startswith("'")
    assert web_portal._csv_safe("+1+1").startswith("'")
    assert web_portal._csv_safe("Normal Title") == "Normal Title"

    # WhatsApp share rejects invalid phone
    assert test_client.post("/api/whatsapp-share", json={"phone": "not-a-phone!"}).status_code == 400


class TestSecurityAuditFixes(unittest.TestCase):
    def setUp(self):
        import web_portal
        self.client = app.test_client()
        os.environ["ADMIN_TOKEN"] = "test-secret-token-12345"
        if hasattr(web_portal, "_digest_call_timestamps"):
            web_portal._digest_call_timestamps.clear()

    def tearDown(self):
        import web_portal
        os.environ.pop("ADMIN_TOKEN", None)
        if hasattr(web_portal, "_digest_call_timestamps"):
            web_portal._digest_call_timestamps.clear()

    def test_non_ascii_admin_token_does_not_500(self):
        """Non-ASCII X-Admin-Token must return 401, not 500 TypeError."""
        res = self.client.post(
            "/api/pipeline-reset",
            headers={"X-Admin-Token": "bad-\u00e9-token"},
        )
        self.assertEqual(res.status_code, 401)

    def test_send_digest_rate_limit_survives_token_rotation(self):
        """Rotating X-User-Token from the same IP must not bypass /api/send-digest rate limit."""
        with patch("web_portal.send_daily_digest", return_value={"ok": True, "sent": 1}):
            for i in range(3):
                r = self.client.post(
                    "/api/send-digest",
                    headers={"X-User-Token": f"rotate-token-user-{i}-12345"},
                    json={"email": "student@example.com"},
                )
                self.assertEqual(r.status_code, 200)
            r4 = self.client.post(
                "/api/send-digest",
                headers={"X-User-Token": "rotate-token-user-99-12345"},
                json={"email": "student@example.com"},
            )
            self.assertEqual(r4.status_code, 429)

    def test_joby_copilot_handles_dict_skills_and_whitespace_name(self):
        """generate_joby_reply must handle dict-formatted skills (Demo Profile) without TypeError."""
        from utils.joby_copilot import generate_joby_reply
        res = generate_joby_reply(
            message="analyze resume",
            history=[{"sender": "joby", "text": "hi"}, "bad-item"],
            profile={"name": "   ", "skills": {"technical": ["Python", "SQL"], "soft": ["Teamwork"]}},
            top_jobs=[{"title": "Intern", "company": "Acme", "match_score": None, "url": "https://example.com"}],
            career_gps={},
        )
        self.assertEqual(res.get("status"), "success")

    def test_pdf_generator_handles_unsafe_urls_and_none_scores(self):
        """generate_digest_pdf must not crash on whitespace names or None scores and skips non-http URLs."""
        from utils.pdf_generator import generate_digest_pdf
        pdf_bytes = generate_digest_pdf(
            jobs=[{"title": "Test", "company": "Co", "match_score": None, "url": "javascript:alert(1)"}],
            user_name="   ",
            all_skills=["Python"],
        )
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        self.assertNotIn(b"javascript:alert", pdf_bytes)

    def test_profile_update_rejects_non_dict_json(self):
        """Non-dict JSON body on /api/profile/add-skill returns 400, not 500."""
        res = self.client.post(
            "/api/profile/add-skill",
            headers={"X-User-Token": "test-user-token-1234567"},
            json=[1, 2, 3],
        )
        self.assertEqual(res.status_code, 400)


if __name__ == "__main__":
    unittest.main()








