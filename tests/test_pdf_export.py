"""
test_pdf_export.py — Tests for PDF digest generation and export route.
"""

import unittest
import os
from unittest.mock import patch
from utils.pdf_generator import generate_digest_pdf, _sanitize, _truncate
from web_portal import app


class TestPDFExport(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()
        os.environ["ADMIN_TOKEN"] = "test-token-xyz"
        os.environ.pop("DIGEST_TO", None)
        os.environ.pop("MAIL_TO", None)
        import web_portal
        if hasattr(web_portal, "_digest_call_timestamps"):
            web_portal._digest_call_timestamps.clear()

    def tearDown(self):
        os.environ.pop("ADMIN_TOKEN", None)
        os.environ.pop("DIGEST_TO", None)
        os.environ.pop("MAIL_TO", None)
        import web_portal
        if hasattr(web_portal, "_digest_call_timestamps"):
            web_portal._digest_call_timestamps.clear()

    def test_pdf_generation_valid_output(self):
        """Test that generate_digest_pdf returns valid PDF binary data."""
        jobs = [
            {
                "title": "Machine Learning Engineer",
                "company": "DeepMind",
                "location": "Bengaluru, Karnataka",
                "match_score": 88.5,
                "url": "https://careers.google.com/jobs/123",
                "duration": "6 Months",
                "stipend": "₹60,000 /month",
                "source": "LinkedIn",
            },
            {
                "title": "Data Analyst Intern",
                "company": "Infosys",
                "location": "Pune",
                "match_score": 62.0,
                "url": "https://infosys.com/careers/456",
                "duration": "3 Months",
                "stipend": "₹25,000 /month",
                "source": "Internshala",
            },
        ]
        pdf_bytes = generate_digest_pdf(
            jobs=jobs,
            user_name="Jayesh Patil",
            all_skills=["Python", "PyTorch", "SQL", "Pandas", "Scikit-Learn"],
        )
        self.assertIsInstance(pdf_bytes, (bytes, bytearray))
        self.assertTrue(len(pdf_bytes) > 1000)
        # PDF files always start with %PDF header
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_pdf_generation_empty_jobs(self):
        """Test that generate_digest_pdf handles empty jobs gracefully."""
        pdf_bytes = generate_digest_pdf(jobs=[], user_name="Anonymous")
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_pdf_sanitize_unicode(self):
        """Test that _sanitize converts fancy Unicode to ASCII without crashing."""
        text = "Job — Special • ‘Test’ “Quotes” → ₹10,000…"
        sanitized = _sanitize(text)
        self.assertNotIn("—", sanitized)
        self.assertNotIn("•", sanitized)
        self.assertNotIn("₹", sanitized)
        # Should encode to latin-1 cleanly
        sanitized.encode("latin-1")

    def test_export_pdf_route_requires_user_token(self):
        """GET /api/export-digest-pdf without user token returns 401."""
        client = app.test_client()
        client.environ_base.pop("HTTP_X_USER_TOKEN", None)
        resp = client.get("/api/export-digest-pdf")
        self.assertEqual(resp.status_code, 401)

    def test_export_pdf_route_success_with_user_token(self):
        """GET /api/export-digest-pdf with valid user token returns PDF."""
        resp = self.client.get(
            "/api/export-digest-pdf",
            headers={"X-User-Token": "test-user-token-1234567"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content_type, "application/pdf")
        self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
        self.assertTrue(resp.data.startswith(b"%PDF"))

    def test_send_digest_accepts_valid_email_with_admin(self):
        """POST /api/send-digest with valid admin token and user email."""
        with patch("web_portal.send_daily_digest") as mock_send:
            mock_send.return_value = {"ok": True, "sent": 5}
            resp = self.client.post(
                "/api/send-digest",
                headers={"X-Admin-Token": "test-token-xyz"},
                json={"email": "student@example.com"},
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertTrue(data.get("ok"))
            # Verify recipient passed to send_daily_digest is student@example.com
            mock_send.assert_called_once()
            _, kwargs = mock_send.call_args
            self.assertEqual(kwargs.get("recipient_email"), "student@example.com")

    def test_send_digest_rejects_malformed_email(self):
        """POST /api/send-digest rejects newline or spaces in email."""
        resp = self.client.post(
            "/api/send-digest",
            headers={"X-Admin-Token": "test-token-xyz"},
            json={"email": "bad\r\nemail@example.com"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_pdf_renders_freshness_and_matched_skills(self):
        """generate_digest_pdf handles days_ago freshness and coverage_matched skills cleanly."""
        jobs = [
            {
                "title": "Backend Python Intern",
                "company": "Acme Corp",
                "location": "Remote",
                "score": 78,
                "url": "https://example.com/1",
                "duration": "6 Months",
                "stipend": "30000 /month",
                "source": "Internshala",
                "days_ago": 0,
                "coverage_matched": ["Python", "SQL", "Flask", "Docker"],
            },
            {
                "title": "ML Intern",
                "company": "Beta AI",
                "location": "Pune",
                "score": 56,
                "url": "https://example.com/2",
                "source": "LinkedIn",
                "days_ago": 3,
                "coverage_matched": ["Python", "PyTorch"],
            },
        ]
        pdf_bytes = generate_digest_pdf(
            jobs=jobs,
            user_name="Jayesh Patil",
            all_skills=["Python", "SQL", "Flask", "Docker", "PyTorch"],
        )
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        self.assertGreater(len(pdf_bytes), 1200)


if __name__ == "__main__":
    unittest.main()
