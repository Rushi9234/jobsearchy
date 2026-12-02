"""
tests/test_phase7_govt_and_range.py — Unit tests for Government Verification & Search Range Filtering
Covers:
  1. Strict Government classification (rejects private companies like The Wedding Company, Axentriax, etc.)
  2. Positive Government classification for official portals & institutions (PMIS, ISRO, AICTE, IIT SURGE, etc.)
  3. Static government portal URL integrity (IIT SURGE point to surge.iitk.ac.in, not 404)
  4. Real-time Days range filtering and days_ago computation via /api/jobs?days=N
  5. Email notifier category grouping synchronization with classify_job
"""

import sys
import unittest
from pathlib import Path
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from web_portal import app, classify_job, _calc_days_ago
from scrapers.govt_scraper import _static_govt_portals


class TestGovtAndRange(unittest.TestCase):

    def setUp(self):
        self.client = app.test_client()

    def test_strict_govt_rejects_private_companies(self):
        """Private companies should NEVER be classified as 'govt' even if sourced from internshala."""
        private_examples = [
            {"title": "Data Science Intern", "company": "The Wedding Company", "source": "govt_internshala"},
            {"title": "AI Research Intern", "company": "Axentriax by Elevate Labs", "source": "govt_internshala"},
            {"title": "Software Developer Intern", "company": "Maxgen Technologies Private Limited", "source": "govt_internshala"},
            {"title": "Research Analyst", "company": "Ozibook Tech Solutions Private Limited", "source": "govt_internshala"},
            {"title": "Operations Trainee", "company": "PPS Anantams Corporation Private Limited", "source": "govt_internshala"},
            {"title": "Marketing Associate", "company": "Tax-O-Smart LLP", "source": "govt_internshala"},
        ]
        for job in private_examples:
            classification = classify_job(job)
            self.assertNotEqual(
                classification, "govt",
                f"Private company '{job['company']}' was incorrectly classified as govt!"
            )

    def test_positive_govt_entities_classified_as_govt(self):
        """Official government ministries, PSUs, and national institutes must be classified as 'govt'."""
        govt_examples = [
            {"title": "PM Internship Scheme — Top 500 Companies", "company": "Government of India (Ministry of Corporate Affairs)", "source": "govt_portal", "url": "https://pminternship.mca.gov.in"},
            {"title": "AICTE Technical Internship", "company": "AICTE (All India Council for Technical Education)", "source": "govt_portal", "url": "https://internship.aicte-india.org"},
            {"title": "ISRO Student Internship Programme", "company": "ISRO (Indian Space Research Organisation)", "source": "govt_portal", "url": "https://www.isro.gov.in/Careers.html"},
            {"title": "IIT Kanpur SURGE Summer Research", "company": "IIT Kanpur", "source": "govt_portal", "url": "https://surge.iitk.ac.in"},
            {"title": "IIT Roorkee SPARK Summer Internship", "company": "IIT Roorkee", "source": "govt_portal", "url": "https://spark.iitr.ac.in"},
            {"title": "Young Professional Internship", "company": "NITI Aayog (Government of India)", "source": "govt_portal", "url": "https://www.niti.gov.in/internship"},
            {"title": "DRDO Research Internship", "company": "DRDO", "source": "govt_portal", "url": "https://drdo.gov.in/drdo/careers"},
        ]
        for job in govt_examples:
            classification = classify_job(job)
            self.assertEqual(
                classification, "govt",
                f"Government entity '{job['company']}' was not classified as govt!"
            )

    def test_static_govt_portal_urls_non_broken(self):
        """Verify static portals in govt_scraper do not contain the old 404 IIT Bombay SURGE URL."""
        portals = _static_govt_portals()
        for p in portals:
            url = p.get("url", "")
            self.assertNotIn("iitb.ac.in/en/education/surge-program", url, "Found broken IIT SURGE URL!")
            if "surge" in p.get("title", "").lower():
                self.assertIn("surge.iitk.ac.in", url)
            if "spark" in p.get("title", "").lower():
                self.assertIn("spark.iitr.ac.in", url)

    def test_calc_days_ago(self):
        """Verify days_ago correctly measures elapsed days."""
        now = datetime.now(timezone.utc)
        today_str = now.isoformat()
        three_days_ago = (now - timedelta(days=3)).isoformat()
        seven_days_ago = (now - timedelta(days=7)).isoformat()

        self.assertEqual(_calc_days_ago(today_str), 0)
        self.assertEqual(_calc_days_ago(three_days_ago), 3)
        self.assertEqual(_calc_days_ago(seven_days_ago), 7)
        self.assertEqual(_calc_days_ago(""), 0)

        # Non-ISO formats must be parsed accurately rather than defaulting to 0
        from email.utils import format_datetime
        sixty_five_days_ago_rfc = format_datetime(now - timedelta(days=65))
        self.assertGreaterEqual(_calc_days_ago(sixty_five_days_ago_rfc), 64)
        self.assertGreaterEqual(_calc_days_ago("2 months ago"), 59)
        self.assertEqual(_calc_days_ago("unparseable-junk", fallback_str=seven_days_ago), 7)

    def test_jobs_api_days_parameter(self):
        """Verify /api/jobs accepts days parameter and returns days_ago on all items."""
        resp = self.client.get("/api/jobs?days=30&limit=10")
        self.assertEqual(resp.status_code, 200)
        jobs = resp.get_json()
        self.assertIsInstance(jobs, list)
        for j in jobs:
            self.assertIn("days_ago", j)
            self.assertLessEqual(j["days_ago"], 30)
        resp.close()

    def test_jobs_api_govt_type_only_real_govt(self):
        """Verify /api/jobs?job_type=govt returns only verified government opportunities."""
        resp = self.client.get("/api/jobs?job_type=govt&limit=20")
        self.assertEqual(resp.status_code, 200)
        jobs = resp.get_json()
        self.assertIsInstance(jobs, list)
        for j in jobs:
            self.assertEqual(j.get("job_type"), "govt")
            company = (j.get("company") or "").lower()
            self.assertFalse(
                any(p in company for p in ["pvt ltd", "private limited", "wedding", "elevate labs"]),
                f"Private company found in govt list: {company}"
            )
    def test_govt_and_hackathon_false_positives_b3(self):
        # B3: Tests pass for 'Bluebex Pvt Ltd' (private), 'Shalimar Tech' (private), and 'Product Sprint Lead' (job)
        self.assertNotEqual(classify_job({"company": "Shalimar Tech", "title": "Software Engineer"}), "govt")
        self.assertNotEqual(classify_job({"company": "Bluebex Pvt Ltd", "title": "Associate"}), "govt")
        self.assertEqual(classify_job({"company": "Acme Inc", "title": "Product Sprint Lead"}), "job")

    def test_job_posted_20_days_ago_excluded_from_7_day_filter_d3(self):
        # D3: Job posted 20 days ago (even if scraped_at is today) must be excluded from last 7 days filter
        from database.db import init_db, insert_job, get_conn, get_jobs_filtered
        init_db()

        twenty_days_ago = (datetime.now() - timedelta(days=20)).isoformat()
        today = datetime.now().isoformat()

        job_20d = {
            "job_id": "test_d3_old_posted",
            "source": "internshala",
            "title": "Old Intern",
            "company": "Legacy Corp",
            "url": "https://example.com/job/old",
            "match_score": 90.0,
            "posted_at": twenty_days_ago,
            "scraped_at": today
        }
        with get_conn() as conn:
            conn.execute("DELETE FROM jobs WHERE job_id='test_d3_old_posted'")

        insert_job(job_20d)

        # 7-day query must EXCLUDE this job
        filtered_7d = get_jobs_filtered(days=7, limit=100)
        filtered_ids_7d = [j["job_id"] for j in filtered_7d]
        self.assertNotIn("test_d3_old_posted", filtered_ids_7d)

        # 30-day query must INCLUDE this job
        filtered_30d = get_jobs_filtered(days=30, limit=100)
        filtered_ids_30d = [j["job_id"] for j in filtered_30d]
        self.assertIn("test_d3_old_posted", filtered_ids_30d)

    def test_unstop_jobs_not_misclassified_as_hackathons_m6(self):
        # M6: Normal jobs & internships from Unstop must NOT be tagged as hackathons
        unstop_intern = {
            "title": "Software Development Intern",
            "company": "Tech Corp",
            "source": "unstop",
            "url": "https://unstop.com/internships/swe-123",
        }
        self.assertEqual(classify_job(unstop_intern), "internship")

        unstop_job = {
            "title": "Backend Software Engineer",
            "company": "Enterprise Ltd",
            "source": "unstop",
            "url": "https://unstop.com/jobs/backend-456",
        }
        self.assertEqual(classify_job(unstop_job), "job")

        unstop_hackathon = {
            "title": "AI Innovation Hackathon 2026",
            "company": "Tech Fest",
            "source": "unstop",
            "url": "https://unstop.com/competitions/ai-hack-789",
        }
        self.assertEqual(classify_job(unstop_hackathon), "hackathon")

        devfolio_item = {
            "title": "ETHIndia 2026",
            "company": "Devfolio Community",
            "source": "devfolio",
            "url": "https://devfolio.co/ethindia",
        }
        self.assertEqual(classify_job(devfolio_item), "hackathon")


if __name__ == "__main__":
    unittest.main()



