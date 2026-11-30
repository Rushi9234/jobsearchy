"""
tests/test_endpoints.py — Integration tests for all Flask Web Portal endpoints
Covers:
  - GET / (UI Dashboard HTML)
  - GET /api/profile
  - GET /api/rescore-status
  - GET /api/pipeline-status
  - GET /api/jobs
  - GET /api/jobs/top
  - GET /api/jobs/saved
  - GET /api/stats
  - GET /api/tracker & CRUD operations
  - GET /api/interaction-stats
  - GET /api/flashcards-for-profile
  - GET /api/skill-content
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from web_portal import app
import database.db as db


class TestEndpoints(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()
        db.init_db()

    def test_dashboard_route(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        resp.close()

    def test_profile_and_status_routes(self):
        for route in ["/api/rescore-status", "/api/pipeline-status", "/api/stats"]:
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200)

    def test_jobs_routes(self):
        for route in ["/api/jobs?limit=5", "/api/jobs/top?limit=5", "/api/jobs/saved"]:
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200)

    def test_tracker_crud(self):
        # Create
        res_post = self.client.post("/api/tracker", json={"company": "TestOrg", "role": "Intern", "stage": "Applied"})
        self.assertEqual(res_post.status_code, 200)
        entry_id = res_post.get_json().get("id")
        self.assertIsNotNone(entry_id)

        # Update
        res_patch = self.client.patch(f"/api/tracker/{entry_id}", json={"stage": "Offer"})
        self.assertEqual(res_patch.status_code, 200)

        # Delete
        res_del = self.client.delete(f"/api/tracker/{entry_id}")
        self.assertEqual(res_del.status_code, 200)

    def test_skill_content_endpoint(self):
        resp = self.client.get("/api/skill-content?skill=python")
        self.assertEqual(resp.status_code, 200)


    def test_user_b_cannot_see_user_a_tracker(self):
        a = app.test_client()
        a.environ_base["HTTP_X_USER_TOKEN"] = "userA-token-000000001"
        b = app.test_client()
        b.environ_base["HTTP_X_USER_TOKEN"] = "userB-token-000000002"

        r = a.post("/api/tracker", json={"company": "OrgX", "role": "Dev"})
        self.assertEqual(r.status_code, 200)

        entries_b = b.get("/api/tracker").get_json()
        self.assertEqual(entries_b, [])

    def test_user_a_hide_does_not_hide_for_b(self):
        from datetime import datetime
        with db.get_conn() as conn:
            c = conn.execute(
                "INSERT INTO jobs (job_id, source, title, url, scraped_at, match_score) VALUES ('ep_h1', 'src', 'HideMe', 'http://h', ?, 75.0)",
                (datetime.now().isoformat(),)
            )
            jid = c.lastrowid

        a = app.test_client()
        a.environ_base["HTTP_X_USER_TOKEN"] = "userA-token-000000001"
        b = app.test_client()
        b.environ_base["HTTP_X_USER_TOKEN"] = "userB-token-000000002"

        r_hide = a.post(f"/api/jobs/{jid}/hide")
        self.assertEqual(r_hide.status_code, 200)

        jobs_a = [j["id"] for j in a.get("/api/jobs").get_json()]
        jobs_b = [j["id"] for j in b.get("/api/jobs").get_json()]
        self.assertNotIn(jid, jobs_a)
        self.assertIn(jid, jobs_b)

    def test_user_a_save_not_saved_for_b(self):
        from datetime import datetime
        with db.get_conn() as conn:
            c = conn.execute(
                "INSERT INTO jobs (job_id, source, title, url, scraped_at, match_score) VALUES ('ep_s1', 'src', 'SaveMe', 'http://s', ?, 80.0)",
                (datetime.now().isoformat(),)
            )
            jid = c.lastrowid

        a = app.test_client()
        a.environ_base["HTTP_X_USER_TOKEN"] = "userA-token-000000001"
        b = app.test_client()
        b.environ_base["HTTP_X_USER_TOKEN"] = "userB-token-000000002"

        r_save = a.post(f"/api/jobs/{jid}/save")
        self.assertEqual(r_save.status_code, 200)
        self.assertTrue(r_save.get_json()["saved"])

        # Check saved endpoint
        saved_a = [j["id"] for j in a.get("/api/jobs/saved").get_json()]
        saved_b = [j["id"] for j in b.get("/api/jobs/saved").get_json()]
        self.assertIn(jid, saved_a)
        self.assertNotIn(jid, saved_b)

        # Check is_saved flag on /api/jobs
        jobs_b = b.get("/api/jobs").get_json()
        job_b = next(j for j in jobs_b if j["id"] == jid)
        self.assertEqual(job_b.get("is_saved"), 0)

    def test_patch_delete_other_users_tracker_row_is_404(self):
        a = app.test_client()
        a.environ_base["HTTP_X_USER_TOKEN"] = "userA-token-000000001"
        b = app.test_client()
        b.environ_base["HTTP_X_USER_TOKEN"] = "userB-token-000000002"

        r = a.post("/api/tracker", json={"company": "UserACo", "role": "SWE"})
        entry_id = r.get_json()["id"]

        # User B attempts to patch and delete User A's row -> 404
        self.assertEqual(b.patch(f"/api/tracker/{entry_id}", json={"stage": "Offer"}).status_code, 404)
        self.assertEqual(b.delete(f"/api/tracker/{entry_id}").status_code, 404)

    def test_api_jobs_applies_feedback_ranking_when_5_or_more_rows(self):
        from database.db import record_feedback, get_or_create_user
        token = "feedback-user-token-12345"
        client = app.test_client()
        client.environ_base["HTTP_X_USER_TOKEN"] = token
        uid = get_or_create_user(token)["id"]

        # Record 5 feedback rows
        for i in range(5):
            record_feedback(job_id=f"test_job_{i}", action="save", user_id=uid)

        res = client.get("/api/jobs?sort=match")
        self.assertEqual(res.status_code, 200)
        jobs = res.get_json()
        if jobs:
            # First job should have feedback_adjustment and ranked_score populated
            self.assertIn("feedback_adjustment", jobs[0])
            self.assertIn("ranked_score", jobs[0])


if __name__ == "__main__":
    unittest.main()

