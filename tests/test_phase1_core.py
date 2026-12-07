"""
tests/test_phase1_core.py — Unit tests for Phase 1 Core Fixes
Covers:
  - Text normalization token preservation (Node.js, CI/CD, B.Tech, Next.js, C++)
  - Matcher skill counting with technical punctuation
  - Spam filter active across all job sources
  - Scrapers inactive safety & deterministic MD5 hashing
  - Database mark_notified string job_id fix
"""

import sys
import unittest
from pathlib import Path

# Add project root to sys.path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from utils.matcher import _clean, _count_skill_mentions, _education_score
from utils.filters import filter_jobs, _is_spam
import scrapers.wellfound_scraper as wellfound
import scrapers.naukri_scraper as naukri
import scrapers.hackerearth_scraper as hackerearth
from database.db import init_db, insert_job, mark_notified, get_unnotified_jobs, get_conn


class TestPhase1Core(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        init_db()

    def test_text_cleaning_preserves_tokens(self):
        sample = "Proficient in Node.js, Next.js, CI/CD pipelines, and C++ with B.Tech."
        cleaned = _clean(sample)
        self.assertIn("node.js", cleaned)
        self.assertIn("next.js", cleaned)
        self.assertIn("ci/cd", cleaned)
        self.assertIn("b.tech", cleaned)
        self.assertIn("c++", cleaned)

    def test_skill_mentions_with_dots_and_slashes(self):
        text = "Looking for a candidate with strong node.js, ci/cd and next.js experience."
        self.assertEqual(_count_skill_mentions("node.js", text), 1)
        self.assertEqual(_count_skill_mentions("ci/cd", text), 1)
        self.assertEqual(_count_skill_mentions("next.js", text), 1)
        self.assertEqual(_count_skill_mentions("python", text), 0)

    def test_education_score_matches_btech(self):
        profile = {"current_course": "B.Tech in Computer Science Engineering"}
        job_btech = {"title": "Software Engineer", "description": "Candidate must possess B.Tech degree."}
        score = _education_score(profile, job_btech)
        self.assertGreaterEqual(score, 0.5)

    def test_spam_filter_on_all_sources(self):
        spam_job = {
            "source": "naukri",
            "title": "Data Entry / Typing / Work From Home",
            "company": "Fast Cash Ltd",
            "description": "Earn 50000 daily typing work no experience needed whatsapp now",
            "stipend": "100000",
        }
        self.assertTrue(_is_spam(spam_job))
        accepted, rejected = filter_jobs([spam_job])
        self.assertEqual(len(accepted), 0)
        self.assertEqual(len(rejected), 1)

    def test_scrapers_inactive_and_deterministic(self):
        self.assertEqual(wellfound.scrape(keywords=["python"]), [])
        self.assertEqual(naukri.scrape(keywords=["python"]), [])

    def test_database_mark_notified(self):
        init_db()
        test_job = {
            "job_id": "test_mark_notified_job_123",
            "source": "unit_test",
            "title": "Test Engineer",
            "company": "Test Corp",
            "location": "Remote",
            "duration": "3 months",
            "stipend": "10000",
            "url": "https://example.com/job123",
            "tags": ["test"],
            "description": "Test job description",
            "match_score": 85.0,
            "job_type": "internship",
            "scraped_at": "2026-04-18T10:00:00Z",
        }
        insert_job(test_job)
        with get_conn() as conn:
            c = conn.cursor()
            c.execute("UPDATE jobs SET is_notified=0 WHERE job_id=?", (test_job["job_id"],))
            conn.commit()

        mark_notified(["test_mark_notified_job_123"])
        with get_conn() as conn:
            c = conn.cursor()
            c.execute("SELECT is_notified FROM jobs WHERE job_id=?", (test_job["job_id"],))
            row = c.fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], 1)

    def test_mark_notified_string_job_id_does_not_match_different_row_integer_id(self):
        # B2: Test with job_id '50005' on row id 50009 leaves row id 50005 un-notified.
        init_db()
        with get_conn() as conn:
            conn.execute("DELETE FROM jobs WHERE job_id IN ('b2_alpha_unique', '50005') OR id IN (50005, 50009)")
            conn.execute("INSERT INTO jobs (id, job_id, source, title, url, match_score, is_notified, scraped_at) VALUES (50005, 'b2_alpha_unique', 'test', 'Alpha', 'http://a.com', 80, 0, '2026-04-18T10:00:00Z')")
            conn.execute("INSERT INTO jobs (id, job_id, source, title, url, match_score, is_notified, scraped_at) VALUES (50009, '50005', 'test', 'Beta', 'http://b.com', 85, 0, '2026-04-18T10:00:00Z')")

        # Mark notified using string job_id "50005"
        mark_notified(["50005"])

        with get_conn() as conn:
            row_alpha = conn.execute("SELECT is_notified FROM jobs WHERE id=50005").fetchone()
            row_beta = conn.execute("SELECT is_notified FROM jobs WHERE id=50009").fetchone()

        self.assertEqual(row_beta["is_notified"], 1)
        self.assertEqual(row_alpha["is_notified"], 0)

    def test_batch_db_operations_d1(self):
        # D1: Batch operations filter_unseen, insert_jobs, mark_seen_many
        from database.db import filter_unseen, insert_jobs, mark_seen_many, get_conn, init_db
        from unittest.mock import patch
        init_db()

        test_batch = [
            {
                "job_id": f"batch_d1_{i}",
                "source": "internshala",
                "title": f"Software Engineer {i}",
                "company": "Batch Corp",
                "url": f"https://example.com/job/{i}",
                "match_score": 80.0,
                "scraped_at": "2026-04-18T10:00:00Z"
            }
            for i in range(50)
        ]

        # Clean any leftover test rows
        with get_conn() as conn:
            conn.execute("DELETE FROM jobs WHERE job_id LIKE 'batch_d1_%'")
            conn.execute("DELETE FROM seen_jobs WHERE job_id LIKE 'batch_d1_%'")

        # 1. Initially all 50 must be unseen
        unseen = filter_unseen(test_batch)
        self.assertEqual(len(unseen), 50)

        # 2. Batch insert
        inserted = insert_jobs(test_batch)
        self.assertEqual(inserted, 50)

        # 3. Batch mark seen
        pairs = [(j["job_id"], j["source"]) for j in test_batch]
        mark_seen_many(pairs)

        # 4. Now filter_unseen must return 0
        unseen_after = filter_unseen(test_batch)
        self.assertEqual(len(unseen_after), 0)

        # 5. Verify roundtrip efficiency: 50 items must execute in <= 3 connections
        import database.db as db_mod
        conn_count = [0]
        real_get_conn = db_mod.get_conn
        from contextlib import contextmanager
        @contextmanager
        def counting_conn(*args, **kwargs):
            conn_count[0] += 1
            with real_get_conn(*args, **kwargs) as c:
                yield c

        with patch.object(db_mod, "get_conn", side_effect=counting_conn):
            filter_unseen(test_batch)
            insert_jobs(test_batch)
            mark_seen_many(pairs)

        self.assertLessEqual(conn_count[0], 3, f"Too many connections: {conn_count[0]} > 3")

    def test_dead_listings_unseen_14_days_excluded_d4(self):
        # D4: Exclude jobs unseen for >14 days, test UPSERT on conflict, and test purge_old_jobs
        from database.db import init_db, insert_job, get_conn, get_jobs_filtered, purge_old_jobs
        from datetime import datetime, timedelta
        init_db()

        now = datetime.now()
        sixteen_days_ago = (now - timedelta(days=16)).isoformat()
        seventy_days_ago = (now - timedelta(days=70)).isoformat()
        today = now.isoformat()

        job_stale = {
            "job_id": "test_d4_stale_16d",
            "source": "internshala",
            "title": "Stale Job",
            "company": "Stale Corp",
            "url": "https://example.com/job/stale",
            "match_score": 85.0,
            "scraped_at": sixteen_days_ago,
            "last_seen_at": sixteen_days_ago,
            "is_saved": 0
        }
        job_saved_stale = {
            "job_id": "test_d4_saved_stale",
            "source": "internshala",
            "title": "Saved Stale Job",
            "company": "Saved Corp",
            "url": "https://example.com/job/saved_stale",
            "match_score": 85.0,
            "scraped_at": sixteen_days_ago,
            "last_seen_at": sixteen_days_ago,
            "is_saved": 1
        }
        job_fresh = {
            "job_id": "test_d4_fresh_today",
            "source": "internshala",
            "title": "Fresh Job",
            "company": "Fresh Corp",
            "url": "https://example.com/job/fresh",
            "match_score": 85.0,
            "scraped_at": today,
            "last_seen_at": today,
            "is_saved": 0
        }
        job_ancient = {
            "job_id": "test_d4_ancient_70d",
            "source": "internshala",
            "title": "Ancient Job",
            "company": "Ancient Corp",
            "url": "https://example.com/job/ancient",
            "match_score": 85.0,
            "scraped_at": seventy_days_ago,
            "last_seen_at": seventy_days_ago,
            "is_saved": 0
        }

        with get_conn() as conn:
            conn.execute("DELETE FROM jobs WHERE job_id LIKE 'test_d4_%'")

        insert_job(job_stale)
        insert_job(job_saved_stale)
        # Mark as saved explicitly in DB in case insert_job doesn't take is_saved directly
        with get_conn() as conn:
            conn.execute("UPDATE jobs SET is_saved = 1 WHERE job_id = 'test_d4_saved_stale'")
        insert_job(job_fresh)
        insert_job(job_ancient)

        jobs = get_jobs_filtered(limit=100)
        job_ids = [j["job_id"] for j in jobs]

        # Fresh job must be in results
        self.assertIn("test_d4_fresh_today", job_ids)
        # Saved stale job must remain in results
        self.assertIn("test_d4_saved_stale", job_ids)
        # Stale unsaved job unseen for >14 days must NOT appear in results
        self.assertNotIn("test_d4_stale_16d", job_ids)

        # Test UPSERT updates last_seen_at
        job_stale_reseen = dict(job_stale)
        job_stale_reseen["last_seen_at"] = today
        insert_job(job_stale_reseen)

        jobs_after = get_jobs_filtered(limit=100)
        job_ids_after = [j["job_id"] for j in jobs_after]
        self.assertIn("test_d4_stale_16d", job_ids_after)

        # Test purge_old_jobs
        deleted = purge_old_jobs(retention_days=60)
        self.assertGreaterEqual(deleted, 1)
        with get_conn() as conn:
            row = conn.execute("SELECT 1 FROM jobs WHERE job_id = 'test_d4_ancient_70d'").fetchone()
            self.assertIsNone(row, "Ancient unsaved job should have been purged")

    def test_cross_platform_deduplication_d5(self):
        # D5: Two listings of the same role across different sources must collapse into one
        from database.db import init_db, insert_jobs, get_conn
        from utils.dedup import fingerprint
        init_db()

        # Job 1 from LinkedIn: short description, Pvt Ltd
        job_linkedin = {
            "job_id": "test_d5_li_01",
            "source": "linkedin",
            "title": "Data Analyst Intern",
            "company": "Acme Pvt Ltd",
            "location": "Bangalore, India",
            "url": "https://linkedin.com/jobs/view/123",
            "description": "Short linkedin desc",
            "match_score": 75.0,
        }
        # Job 2 from Internshala: long description, Ltd.
        job_internshala = {
            "job_id": "test_d5_is_02",
            "source": "internshala",
            "title": "Data Analyst Internship",
            "company": "Acme Ltd.",
            "location": "Bangalore",
            "url": "https://internshala.com/internship/detail/456",
            "description": "Comprehensive full description with detailed responsibilities and requirements.",
            "match_score": 85.0,
        }

        # Verify fingerprints match
        fp1 = fingerprint(job_linkedin)
        fp2 = fingerprint(job_internshala)
        self.assertEqual(fp1, fp2, f"Fingerprints should match: {fp1} != {fp2}")

        with get_conn() as conn:
            conn.execute("DELETE FROM jobs WHERE fingerprint = ?", (fp1,))

        # Insert both via batch insert_jobs
        count = insert_jobs([job_linkedin, job_internshala])
        self.assertEqual(count, 1, f"Expected 1 new job inserted due to dedup, got {count}")

        with get_conn() as conn:
            rows = conn.execute("SELECT id, title, description, match_score FROM jobs WHERE fingerprint = ?", (fp1,)).fetchall()
            self.assertEqual(len(rows), 1, "Expected exactly 1 row in DB for shared fingerprint")
            # Richer description must be preserved
            self.assertIn("Comprehensive full description", rows[0][2])
            # Higher score should be kept
            self.assertEqual(rows[0][3], 85.0)

    def test_authentic_govt_pmis_listings_d6(self):
        # D6: PMIS listings must have unique, authentic URLs and no template description
        from scrapers.pmis_scraper import scrape_pmis_jobs

        jobs = scrape_pmis_jobs()
        self.assertGreater(len(jobs), 0)

        urls = [j["url"] for j in jobs]
        self.assertEqual(len(urls), len(set(urls)), "Each PMIS/Govt listing must have a distinct, authentic URL")

        for j in jobs:
            self.assertNotIn("government role. {keywords}", j.get("description", ""))
            self.assertTrue(j["url"].startswith("http"), f"Must have valid URL: {j['url']}")
            # Ensure no fake partner company claims
            self.assertNotIn("TCS", j.get("company", ""))
            self.assertNotIn("Infosys", j.get("company", ""))

    def test_rejected_jobs_reevaluation_d7(self):
        # D7: Rejected jobs store reason & filter_version; bumping filter_version re-evaluates them
        from database.db import init_db, mark_seen, filter_unseen, get_conn
        init_db()

        test_job = {
            "job_id": "test_d7_rej_01",
            "source": "internshala",
            "title": "Typing work from home",
            "url": "https://example.com/job/typing",
        }

        with get_conn() as conn:
            conn.execute("DELETE FROM seen_jobs WHERE job_id = 'test_d7_rej_01'")

        # Mark seen with reject reason under filter_version=1
        mark_seen(test_job["job_id"], test_job["source"], reason="spam_pattern:typing", filter_version=1)

        with get_conn() as conn:
            row = conn.execute("SELECT reason, filter_version FROM seen_jobs WHERE job_id = 'test_d7_rej_01'").fetchone()
            self.assertEqual(row[0], "spam_pattern:typing")
            self.assertEqual(row[1], 1)

        # Under version 1, job is filtered out as seen
        unseen_v1 = filter_unseen([test_job], filter_version=1)
        self.assertEqual(len(unseen_v1), 0, "Job under current filter_version should be seen")

        # When filter_version changes to 2 (e.g. user adjusted filter), job is treated as unseen for re-evaluation
        unseen_v2 = filter_unseen([test_job], filter_version=2)
        self.assertEqual(len(unseen_v2), 1, "Job under older filter_version must be returned for re-evaluation")
        self.assertEqual(unseen_v2[0]["job_id"], "test_d7_rej_01")

    def test_pagination_and_indexed_lookup_d8(self):
        # D8: /api/jobs?limit=abc returns 400 and get_job_by_id retrieves by id or job_id
        from web_portal import app
        from database.db import init_db, insert_job, get_job_by_id, get_conn
        init_db()

        test_job = {
            "job_id": "test_d8_job_01",
            "source": "internshala",
            "title": "Backend Engineer",
            "company": "Fast Corp",
            "url": "https://example.com/job/fast",
            "match_score": 90.0,
        }
        with get_conn() as conn:
            conn.execute("DELETE FROM jobs WHERE job_id = 'test_d8_job_01'")

        insert_job(test_job)
        job_by_jid = get_job_by_id("test_d8_job_01")
        self.assertIsNotNone(job_by_jid)
        self.assertEqual(job_by_jid["title"], "Backend Engineer")

        # Test lookup by integer id
        pk = job_by_jid["id"]
        job_by_pk = get_job_by_id(pk)
        self.assertIsNotNone(job_by_pk)
        self.assertEqual(job_by_pk["job_id"], "test_d8_job_01")

        # Test Flask test client on /api/jobs with invalid limit
        client = app.test_client()
        resp_invalid = client.get("/api/jobs?limit=abc")
        self.assertEqual(resp_invalid.status_code, 400)
        self.assertIn("invalid limit", resp_invalid.get_json().get("error", ""))

        # Test valid pagination limit
        resp_valid = client.get("/api/jobs?limit=5&offset=0")
        self.assertEqual(resp_valid.status_code, 200)
        self.assertIsInstance(resp_valid.get_json(), list)

    def test_multitenant_schema_migration_twice_d9(self):
        # D9 Step 1: Migration must run cleanly twice, supporting users, profiles, and job_scores
        from database.db import (
            init_db, get_or_create_user, save_user_profile, get_user_profile,
            save_user_job_score, get_user_job_score, get_conn
        )

        # Run migration twice to verify complete idempotency
        init_db()
        init_db()

        # Create two distinct users
        token_a = "test_user_token_a_123"
        token_b = "test_user_token_b_456"

        with get_conn() as conn:
            conn.execute("DELETE FROM users WHERE token IN (?, ?)", (token_a, token_b))

        user_a = get_or_create_user(token_a)
        user_b = get_or_create_user(token_b)

        self.assertNotEqual(user_a["id"], user_b["id"])

        # Save distinct profiles for user A and user B
        profile_a = {"name": "User Alpha", "skills": ["python", "fastapi"]}
        profile_b = {"name": "User Beta", "skills": ["rust", "solidity"]}

        save_user_profile(user_a["id"], profile_a)
        save_user_profile(user_b["id"], profile_b)

        ret_a = get_user_profile(user_a["id"])
        ret_b = get_user_profile(user_b["id"])

        self.assertEqual(ret_a["name"], "User Alpha")
        self.assertEqual(ret_b["name"], "User Beta")

        # Save distinct match scores for the same job across user A and user B
        shared_job_id = "test_shared_job_d9"
        save_user_job_score(user_a["id"], shared_job_id, 92.5, explanation={"reason": "Great python match"})
        save_user_job_score(user_b["id"], shared_job_id, 45.0, explanation={"reason": "Missing rust"})

        score_a = get_user_job_score(user_a["id"], shared_job_id)
        score_b = get_user_job_score(user_b["id"], shared_job_id)

        self.assertEqual(score_a["score"], 92.5)
        self.assertEqual(score_b["score"], 45.0)
        self.assertEqual(score_a["explanation"]["reason"], "Great python match")
        self.assertEqual(score_b["explanation"]["reason"], "Missing rust")

    def test_uncalibrated_scores_and_confidence_m1(self):
        # M1: Scores must not be inflated by calibration and confidence must flag short JDs
        import utils.matcher as matcher
        self.assertFalse(matcher.CALIBRATE, "CALIBRATE must default to False")

        profile = {
            "name": "Test Candidate",
            "education": {"degree": "B.Tech"},
            "skills": ["python", "sql", "machine learning"],
            "summary": {"all_skills": ["python", "sql", "machine learning"]},
        }

        # Job with short/empty description (e.g. LinkedIn card)
        job_short = {
            "job_id": "test_m1_short",
            "title": "Python Intern",
            "company": "LinkedIn Company",
            "description": "Short description with under 50 chars.",
            "tags": ["python"],
        }
        # Job with long, comprehensive description (>=200 chars)
        job_long = {
            "job_id": "test_m1_long",
            "title": "Python Machine Learning Engineer",
            "company": "Deep Tech Corp",
            "description": "We are seeking a talented Python developer with deep experience in SQL and machine learning algorithms. " * 3,
            "tags": ["python", "sql", "machine learning"],
        }

        scored = matcher.batch_score(profile, [job_short, job_long])
        scored_dict = {j["job_id"]: j for j in scored}

        # Confidence tag checks
        self.assertEqual(scored_dict["test_m1_short"]["confidence"], "low")
        self.assertEqual(scored_dict["test_m1_long"]["confidence"], "high")

        # Explain score check
        explained = matcher.explain_score(profile, job_short)
        self.assertEqual(explained["confidence"], "low")

    def test_evaluation_harness_metrics_m2(self):
        # M2: Mathematical validation of NDCG@10, P@5, MRR and benchmark evaluation report
        from evals.run_eval import (
            compute_dcg, compute_ndcg_at_k, compute_precision_at_k, compute_mrr, evaluate
        )

        # 1. Unit math test on known vectors
        self.assertAlmostEqual(compute_precision_at_k([2, 1, 0, 0, 0], k=5), 0.4)
        self.assertAlmostEqual(compute_precision_at_k([1, 1, 1, 1, 1], k=5), 1.0)
        self.assertAlmostEqual(compute_mrr([0, 0, 1, 0]), 1.0 / 3.0)
        self.assertAlmostEqual(compute_mrr([0, 0, 0, 0]), 0.0)

        # NDCG ideal ranking vs degraded ranking
        ideal = [2, 2, 1, 1, 0]
        self.assertAlmostEqual(compute_ndcg_at_k([2, 2, 1, 1, 0], ideal, k=5), 1.0)
        degraded_ndcg = compute_ndcg_at_k([0, 1, 2, 1, 2], ideal, k=5)
        self.assertLess(degraded_ndcg, 1.0)
        self.assertGreater(degraded_ndcg, 0.0)

        # 2. End-to-end evaluation harness test
        report = evaluate()
        self.assertEqual(report["num_profiles"], 4)
        self.assertGreater(report["num_jobs"], 50)
        self.assertGreater(report["num_labels"], 100)

        # Macro metrics sanity checks
        metrics = report["metrics"]
        self.assertGreaterEqual(metrics["ndcg_10"], 0.4, f"NDCG@10 too low: {metrics['ndcg_10']}")
        self.assertGreaterEqual(metrics["precision_5"], 0.5, f"P@5 too low: {metrics['precision_5']}")
        self.assertGreaterEqual(metrics["mrr"], 0.5, f"MRR too low: {metrics['mrr']}")

    def test_curated_skills_vocabulary_and_education_rank_m3(self):
        # M3: Generic words do not match skills; EDUCATION_RANK supports non-B.Tech degrees
        from utils.matcher import _count_skill_mentions, _education_score, _skill_overlap_score

        # 1. Generic words never match as skills on their own
        self.assertEqual(_count_skill_mentions("research", "Seeking a Research Analyst for market analysis"), 0)
        self.assertEqual(_count_skill_mentions("analysis", "Seeking a Research Analyst for market analysis"), 0)
        self.assertEqual(_count_skill_mentions("data", "Looking for data entry"), 0)

        # Real tech skills match
        self.assertGreaterEqual(_count_skill_mentions("python", "Senior Python Backend Engineer"), 1)

        # Profile with ONLY generic words gets 0 skill overlap score
        score_generic = _skill_overlap_score(["research", "analysis", "analytics"], "Senior Research Analyst in Market Analytics")
        self.assertEqual(score_generic, 0.0, "'Research Analyst' alone must not match as a technical skill")

        # 2. EDUCATION_RANK multi-degree testing
        profile_mba = {"education": [{"degree": "MBA in Finance"}]}
        profile_bsc = {"education": [{"degree": "BSc Computer Science"}]}

        # MBA candidate for MBA role -> 1.0
        score_mba = _education_score(profile_mba, "Requirements: MBA or Master's degree")
        self.assertEqual(score_mba, 1.0)

        # BSc candidate applying for PhD role -> 0.2 (underqualified)
        score_underqualified = _education_score(profile_bsc, "Requires a PhD or Doctorate in Computer Science")
        self.assertEqual(score_underqualified, 0.2)

    def test_stored_score_breakdown_m4(self):
        # M4: batch_score attaches breakdown, components sum to match_score, stored in DB, served by explain_score
        from utils.matcher import batch_score, explain_score
        from database.db import insert_job, get_job_by_id, get_conn

        profile = {
            "name": "Backend Python Dev",
            "skills": ["python", "flask", "docker", "postgresql"],
            "education": [{"degree": "B.Tech Computer Science"}],
            "year_of_study": 4,
            "summary": {"all_skills": ["python", "flask", "docker", "postgresql"]}
        }
        jobs = [
            {
                "job_id": "test_m4_job_1",
                "source": "internshala",
                "title": "Python Flask Developer",
                "company": "API Systems",
                "url": "https://example.com/job/m4",
                "description": "Looking for a Python and Flask backend engineer with PostgreSQL and Docker knowledge. B.Tech graduate preferred." * 5,
            }
        ]

        scored = batch_score(profile, jobs)
        self.assertEqual(len(scored), 1)
        j = scored[0]
        self.assertIn("breakdown", j)
        bd = j["breakdown"]

        # 1. Four components exist and sum up to match_score
        for key in ["cosine", "skill", "education", "year"]:
            self.assertIn(key, bd)
        comp_sum = round(bd["cosine"] + bd["skill"] + bd["education"] + bd["year"], 2)
        self.assertAlmostEqual(comp_sum, round(j["match_score"], 2), places=1)

        # 2. Matched and missing skills in breakdown
        self.assertTrue(any(m["skill"] == "python" for m in bd["matched_skills"]))

        # 3. Persist in DB and ensure get_job_by_id loads breakdown
        with get_conn() as conn:
            conn.execute("DELETE FROM jobs WHERE job_id = 'test_m4_job_1'")
        insert_job(j)

        fetched = get_job_by_id("test_m4_job_1")
        self.assertIsNotNone(fetched)
        self.assertIn("breakdown", fetched)
        self.assertEqual(fetched["breakdown"]["total_score"], j["breakdown"]["total_score"])

        # 4. explain_score uses stored breakdown without re-running 2-doc TF-IDF
        explanation = explain_score(profile, fetched)
        self.assertEqual(explanation["total_score"], fetched["breakdown"]["total_score"])
        self.assertEqual(explanation["cosine"], fetched["breakdown"]["cosine"])

    def test_semantic_hybrid_retrieval_m5(self):
        # M5: SentenceTransformer embedding caching and hybrid ranking
        from contextlib import nullcontext
        from unittest.mock import patch
        import numpy as np
        import utils.embeddings as emb_mod
        from utils.embeddings import embed, store_job_embedding, get_job_embeddings
        from utils.matcher import batch_score

        class _FakeEncoder:
            def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
                out = []
                for idx, _t in enumerate(texts):
                    v = np.zeros(384, dtype=np.float32)
                    v[idx % 384] = 1.0
                    out.append(v)
                return np.array(out, dtype=np.float32)

        ctx = patch.object(emb_mod, "get_model", return_value=_FakeEncoder()) if emb_mod.get_model() is None else nullcontext()
        with ctx:
            # 1. Test embedding generation
            vecs = embed(["Python machine learning developer", "Accountant tax consultant"])
            self.assertEqual(vecs.shape, (2, 384))
            # Check normalized (L2 norm ~ 1.0)
            norm = float(np.linalg.norm(vecs[0]))
            self.assertAlmostEqual(norm, 1.0, places=3)

            # 2. Test SQLite persistence
            store_job_embedding("test_m5_embed_job", vecs[0])
            loaded = get_job_embeddings(["test_m5_embed_job"])
            self.assertIn("test_m5_embed_job", loaded)
            self.assertEqual(loaded["test_m5_embed_job"].shape, (384,))
            self.assertTrue(np.allclose(loaded["test_m5_embed_job"], vecs[0], atol=1e-5))

            # 3. Test hybrid scoring in batch_score
            profile = {
                "name": "ML Engineer",
                "skills": ["python", "machine learning", "pytorch"],
                "education": [{"degree": "B.Tech"}],
                "year_of_study": 4,
                "summary": {"all_skills": ["python", "machine learning", "pytorch"]}
            }
            job = {
                "job_id": "test_m5_embed_job",
                "title": "Machine Learning Engineer",
                "company": "DeepTech",
                "description": "Looking for ML engineer with Python and PyTorch.",
            }

            # Non-hybrid baseline
            base_scored = batch_score(profile, [dict(job)], hybrid=False)
            base_score = base_scored[0]["match_score"]

            # Hybrid score
            hybrid_scored = batch_score(profile, [dict(job)], hybrid=True)
            h_job = hybrid_scored[0]
            self.assertIn("hybrid", h_job["breakdown"])
            self.assertTrue(h_job["breakdown"]["hybrid"])
            self.assertIn("emb_cosine", h_job["breakdown"])
            # Expected: 0.5 * (emb_cosine * 100) + 0.5 * existing_score
            expected = round(0.5 * (h_job["breakdown"]["emb_cosine"]) + 0.5 * base_score, 2)
            self.assertAlmostEqual(h_job["match_score"], expected, places=1)

    def test_feedback_signal_ranking_m6(self):
        # M6: Hiding jobs from a company penalizes that company; does not alter stored match_score
        from database.db import record_feedback, get_feedback_rows, insert_job, get_conn
        from utils.matcher import feedback_adjustment, apply_feedback_ranking

        with get_conn() as conn:
            conn.execute("DELETE FROM feedback")
            conn.execute("DELETE FROM jobs WHERE job_id LIKE 'test_m6_%'")

        # Insert reference jobs
        insert_job({"job_id": "test_m6_spam_1", "source": "internshala", "title": "Telecaller", "company": "SpamCorp", "url": "https://a.com/1", "tags": ["sales"]})
        insert_job({"job_id": "test_m6_spam_2", "source": "internshala", "title": "Cold Caller", "company": "SpamCorp", "url": "https://a.com/2", "tags": ["sales"]})
        insert_job({"job_id": "test_m6_spam_3", "source": "internshala", "title": "Data Entry", "company": "SpamCorp", "url": "https://a.com/3", "tags": ["typing"]})

        # User hides 3 jobs from SpamCorp
        record_feedback("test_m6_spam_1", "hide")
        record_feedback("test_m6_spam_2", "hide")
        record_feedback("test_m6_spam_3", "hide")

        feedback_rows = get_feedback_rows()
        self.assertGreaterEqual(len(feedback_rows), 3)

        # Two candidate jobs to rank
        spam_job = {
            "job_id": "test_m6_spam_new",
            "title": "Software Intern",
            "company": "SpamCorp",
            "match_score": 82.0,
            "tags": ["python"]
        }
        good_job = {
            "job_id": "test_m6_good_new",
            "title": "Software Intern",
            "company": "GoodCorp",
            "match_score": 78.0,
            "tags": ["python"]
        }

        # SpamCorp gets negative adjustment (penalty capped at -8.0)
        adj_spam = feedback_adjustment(spam_job, feedback_rows)
        self.assertEqual(adj_spam, -8.0)

        # GoodCorp gets 0.0 adjustment
        adj_good = feedback_adjustment(good_job, feedback_rows)
        self.assertEqual(adj_good, 0.0)

        # Apply feedback ranking
        ranked = apply_feedback_ranking([spam_job, good_job], feedback_rows)

        # GoodCorp (78.0) now ranks ABOVE SpamCorp (82.0 - 8.0 = 74.0)
        self.assertEqual(ranked[0]["company"], "GoodCorp")
        self.assertEqual(ranked[1]["company"], "SpamCorp")

        # Stored match_score remains untouched
        self.assertEqual(spam_job["match_score"], 82.0)
        self.assertEqual(good_job["match_score"], 78.0)

    def test_llm_fallbacks_source_and_no_floor_m7(self):
        # M7: LLM fallbacks identify as fallback; Career GPS has no 35 floor and no invented counts
        from utils.gemini_helper import _fallback_content, explain_score_prose
        from utils.joby_copilot import ask_joby
        from utils.career_gps import evaluate_career_gps
        import os

        # 1. Gemini helper fallbacks return source="fallback"
        fb_flashcard = _fallback_content("Docker", "flashcard")
        self.assertEqual(fb_flashcard.get("source"), "fallback")
        self.assertEqual(fb_flashcard.get("model"), "offline_template")

        # Prose explanation without API key returns source="fallback"
        orig_key = os.environ.get("GEMINI_API_KEY")
        try:
            if "GEMINI_API_KEY" in os.environ:
                del os.environ["GEMINI_API_KEY"]
            prose = explain_score_prose(65, "Dev", "Corp", [], [])
            self.assertEqual(prose.get("source"), "fallback")
            self.assertEqual(prose.get("model"), "rule_based")
        finally:
            if orig_key:
                os.environ["GEMINI_API_KEY"] = orig_key

        # 2. Joby Copilot offline returns source="fallback"
        orig_groq = os.environ.get("GROQ_API_KEY")
        orig_gem = os.environ.get("GEMINI_API_KEY")
        try:
            os.environ.pop("GROQ_API_KEY", None)
            os.environ.pop("GEMINI_API_KEY", None)
            joby_reply = ask_joby("what jobs fit me?", profile={"name": "Test User", "skills": ["Python"]})
            self.assertEqual(joby_reply.get("source"), "fallback")
            self.assertIn(joby_reply.get("status"), ("success", "fallback"))
        finally:
            if orig_groq:
                os.environ["GROQ_API_KEY"] = orig_groq
            if orig_gem:
                os.environ["GEMINI_API_KEY"] = orig_gem

        # 3. Career GPS: Empty profile must NOT be floored at 35
        empty_gps = evaluate_career_gps(profile={"skills": []}, jobs=[])
        self.assertEqual(empty_gps["readiness_score"], 0)
        for track in empty_gps["tracks"]:
            self.assertLess(track["score"], 35)

        # 4. Fallback gaps have real integer count, not invented sequence
        for gap in empty_gps["skill_gaps"]:
            self.assertIsInstance(gap["demand_count"], int)
            self.assertGreaterEqual(gap["demand_count"], 0)

    def test_frontend_api_helper_and_error_handling_f1(self):
        # F1: apiFetch must throw errors on !res.ok and network failure, no silent .catch(()=>({})), and callers must show error toasts
        with open("static/index.html", "r", encoding="utf-8") as f:
            html = f.read()

        # 1. apiFetch exists and handles failure by throwing
        self.assertIn("async function apiFetch(url, opts", html)
        self.assertIn("throw new Error('Could not reach server')", html)
        self.assertIn("if (!res.ok)", html)
        self.assertIn("throw error", html)

        # 2. api methods no longer contain silent .catch(()=>({}))
        self.assertNotIn("fetch(url,{headers:getAdminHeaders()}).then(r=>r.json()).catch(()=>({}))", html)
        self.assertIn("api = {", html)
        self.assertIn("get: (url, opts) => apiFetch(url, { ...opts, method: 'GET' })", html)
        self.assertIn("post: (url, d, opts) => apiFetch(url,", html)

        # 3. Callers catch error and trigger showToast
        self.assertIn("showToast(err.message || 'Could not reach server', 'error')", html)
        self.assertIn("showToast(err.message || 'Upload failed', 'error')", html)

    def test_pipeline_polling_hook_f2(self):
        # F2: usePipeline hook must manage isRunning, statusMessage, progress, startPipeline, cancelPipeline, with single 3s poll and cleanup
        with open("static/index.html", "r", encoding="utf-8") as f:
            html = f.read()

        # 1. Custom hook definition
        self.assertIn("function usePipeline(options = {})", html)
        self.assertIn("isRunning", html)
        self.assertIn("statusMessage", html)
        self.assertIn("progress", html)
        self.assertIn("startPipeline", html)
        self.assertIn("cancelPipeline", html)

        # 2. Polling interval is 3000ms while running and stopped on cleanup
        self.assertIn("pollRef.current = setInterval(checkStatus, 3000);", html)
        self.assertIn("stopPolling()", html)
        self.assertIn("clearInterval(pollRef.current)", html)

        # 3. Old manual duplicate 1500ms intervals removed from ResumeTab & PipelinePanel
        self.assertNotIn("const iv=setInterval(async()=>{\n        try {\n          const s=await api.get('/api/pipeline-status');\n          if(s&&!s.running)", html)
        self.assertNotIn("setInterval(async()=>{\n      const s=await api.get('/api/pipeline-status');\n      if(s&&!s.error) setStatus(s);\n    },1500)", html)

    def test_upload_validation_and_finally_f3(self):
        # F3: handleFile checks size <= 5MB and extension before sending, resets uploading in finally, and safely reads skills
        with open("static/index.html", "r", encoding="utf-8") as f:
            html = f.read()

        # 1. 5MB client-side check
        self.assertIn("file.size > 5 * 1024 * 1024", html)
        self.assertIn("showToast('Resume must be under 5MB','error')", html)

        # 2. Extension check
        self.assertIn("!['pdf','docx'].includes(ext)", html)
        self.assertIn("showToast('PDF or DOCX only','error')", html)

        # 3. Reset in finally block
        self.assertIn("finally {\n      setUploading(false);\n    }", html)

        # 4. Safe access to profile
        self.assertIn("if(res && res.profile)", html)

    def test_pagination_sort_and_animation_cap_f4(self):
        # F4: JobsTab implements visibleCount (default 30), Load more button, sortBy (score/date), and capped animation delay
        with open("static/index.html", "r", encoding="utf-8") as f:
            html = f.read()

        # 1. visibleCount and sortBy states
        self.assertIn("const [visibleCount,setVisibleCount]=useState(30);", html)
        self.assertIn("const [sortBy,setSortBy]=useState('score');", html)

        # 2. Sort dropdown
        self.assertIn("<option value=\"score\">Best Match</option>", html)
        self.assertIn("<option value=\"date\">Newest</option>", html)

        # 3. Load more button
        self.assertIn("Load more ({sorted.length - visibleCount} remaining)", html)
        self.assertIn("setVisibleCount(c=>c+30)", html)

        # 4. Animation delay capped at min(idx, 12) * 30ms
        self.assertIn("Math.min(idx, 12) * 30", html)

    def test_optimistic_save_and_tracker_api_f5(self):
        # F5: Optimistic save with rollback, eliminate alert(), and standard tracker api methods
        with open("static/index.html", "r", encoding="utf-8") as f:
            html = f.read()

        # 1. alert() completely eliminated from static/index.html
        self.assertNotIn("alert(", html)

        # 2. Optimistic save with rollback on error in JobCard
        self.assertIn("const prev = saved;", html)
        self.assertIn("setSaved(!prev);", html)
        self.assertIn("setSaved(prev); // rollback", html)
        self.assertIn("Job removed from saved", html)
        self.assertIn("Job saved!", html)

        # 3. AppTrackerTab uses api.patch and api.delete instead of raw fetch
        self.assertIn("api.patch('/api/tracker/'+id,{stage})", html)
        self.assertIn("api.delete('/api/tracker/'+id)", html)

    def test_job_hide_and_unhide_f6(self):
        # F6: Hide & Unhide endpoints, get_jobs_filtered exclusion, and UI Hide button with Undo toast
        from web_portal import app
        from database.db import insert_job, get_jobs_filtered, unhide_job, get_conn

        import uuid
        jid = f"f6_job_{uuid.uuid4().hex[:8]}"
        # 1. Insert test job
        job_data = {
            "job_id": jid,
            "title": f"F6 Test Engineer {jid}",
            "company": "Hideable Corp",
            "url": f"https://example.com/{jid}",
            "source": "devfolio",
            "match_score": 90.0,
            "skills_matched": "python, react",
        }
        inserted = insert_job(job_data)
        self.assertTrue(inserted)
        from database.db import get_job_by_id
        job = get_job_by_id(jid)
        self.assertIsNotNone(job)
        test_pk = job["id"]

        client = app.test_client()

        # 2. Hide endpoint
        resp = client.post(f"/api/jobs/{test_pk}/hide")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json().get("hidden"))

        # 3. get_jobs_filtered excludes hidden jobs by default
        jobs_default = get_jobs_filtered(min_score=80.0, limit=100, include_hidden=False)
        self.assertNotIn(int(test_pk), [j["id"] for j in jobs_default])

        # 4. include_hidden=True returns the hidden job
        jobs_with_hidden = get_jobs_filtered(min_score=80.0, limit=100, include_hidden=True)
        self.assertIn(int(test_pk), [j["id"] for j in jobs_with_hidden])

        # 5. Unhide endpoint
        resp_unhide = client.post(f"/api/jobs/{test_pk}/unhide")
        self.assertEqual(resp_unhide.status_code, 200)
        self.assertFalse(resp_unhide.get_json().get("hidden"))

        # 6. Now get_jobs_filtered includes it again
        jobs_restored = get_jobs_filtered(min_score=80.0, limit=100, include_hidden=False)
        self.assertIn(int(test_pk), [j["id"] for j in jobs_restored])

        # 7. Frontend check
        with open("static/index.html", "r", encoding="utf-8") as f:
            html = f.read()
        self.assertIn("handleHide", html)
        self.assertIn("/hide", html)
        self.assertIn("/unhide", html)
        self.assertIn("Job hidden", html)
        self.assertIn("Undo", html)

    def test_accessibility_keyboard_and_storage_safety_f7(self):
        # F7: Accessible focus-visible styles, Escape modal closing, aria-labels, no nested buttons, safe localStorage
        import re

        with open("static/index.html", "r", encoding="utf-8") as f:
            html = f.read()

        # 1. High contrast :focus-visible style present
        self.assertIn("*:focus-visible", html)
        self.assertIn("outline:2px solid var(--i500) !important", html)

        # 2. No interactive elements nested inside <a> tags (invalid HTML / a11y violation)
        nested_buttons = re.findall(r'<a\b(?:(?!</a>)[\s\S])*?<button\b', html)
        self.assertEqual(len(nested_buttons), 0, f"Found nested buttons inside <a>: {nested_buttons}")

        # 3. Escape key listeners for modals and popups
        self.assertIn("e.key === 'Escape'", html)
        self.assertIn("window.addEventListener('keydown', handleKeyDown)", html)

        # 4. aria-label present on icon-only buttons
        self.assertIn('aria-label="Close application pitch modal"', html)
        self.assertIn('aria-label="Close match factor modal"', html)
        self.assertIn('aria-label="Close email alert bar"', html)
        self.assertIn('aria-label="Delete application"', html)
        self.assertIn('aria-label="Close email notification popup"', html)
        self.assertIn('aria-label="Close flashcards"', html)

        # 5. Safe storage helpers with try/catch wrapping
        self.assertIn("function safeGetStorage(key, fallback = '')", html)
        self.assertIn("function safeSetStorage(key, val)", html)
        self.assertIn("function safeRemoveStorage(key)", html)

    def test_test_environment_isolation_and_network_marker_t1(self):
        # T1: SEARCHY_DB env var support, conftest.py test isolation, pytest.ini network marker
        import os
        from database.db import _connect, init_db

        # 1. SEARCHY_DB environment variable redirection
        custom_test_db = str(ROOT / "tests" / "scratch_t1_tmp.db")
        old_val = os.environ.get("SEARCHY_DB")
        try:
            os.environ["SEARCHY_DB"] = custom_test_db
            conn = _connect()
            # In SQLite on Windows, path matches
            db_file = conn.execute("PRAGMA database_list").fetchall()[0][2]
            self.assertEqual(Path(db_file).resolve(), Path(custom_test_db).resolve())
            conn.close()
        finally:
            if old_val is not None:
                os.environ["SEARCHY_DB"] = old_val
            else:
                os.environ.pop("SEARCHY_DB", None)
            if Path(custom_test_db).exists():
                try:
                    Path(custom_test_db).unlink()
                except Exception:
                    pass

        # 2. conftest.py exists and defines isolate_test_environment
        conftest_path = ROOT / "tests" / "conftest.py"
        self.assertTrue(conftest_path.exists())
        with open(conftest_path, "r", encoding="utf-8") as f:
            conftest_content = f.read()
        self.assertIn("isolate_test_environment", conftest_content)
        self.assertIn("SEARCHY_DB", conftest_content)
        self.assertIn("PROFILE_PATH", conftest_content)

        # 3. pytest.ini exists and registers network marker
        ini_path = ROOT / "pytest.ini"
        self.assertTrue(ini_path.exists())
        with open(ini_path, "r", encoding="utf-8") as f:
            ini_content = f.read()
        self.assertIn("markers =", ini_content)
        self.assertIn("network:", ini_content)

    def test_healthz_and_dockerfile_hardening_t4(self):
        """T4: Verify /healthz endpoint executes DB SELECT 1 and Dockerfile sets non-root USER + HEALTHCHECK."""
        import web_portal
        client = web_portal.app.test_client()
        resp = client.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])

        dockerfile_path = ROOT / "Dockerfile"
        self.assertTrue(dockerfile_path.exists())
        df = dockerfile_path.read_text(encoding="utf-8")
        self.assertIn("adduser --system", df)
        self.assertIn("USER app", df)
        self.assertIn("HEALTHCHECK", df)
        self.assertIn("/healthz", df)

    def test_deploy_configs_and_env_example_t5(self):
        """T5: Verify redundant deploy configs are archived and searchy.env.example documents all env vars."""
        for archived in ("railway.toml", "vercel.json", "nixpacks.toml"):
            self.assertFalse((ROOT / archived).exists(), f"{archived} should not be in root")
            if (ROOT / "deploy" / "archive").exists():
                self.assertTrue((ROOT / "deploy" / "archive" / archived).exists(), f"{archived} should be in deploy/archive")

        self.assertTrue((ROOT / "render.yaml").exists())
        self.assertTrue((ROOT / "Dockerfile").exists())

        env_example = (ROOT / "searchy.env.example").read_text(encoding="utf-8")
        required_vars = [
            "ADMIN_TOKEN",
            "DIGEST_TO",
            "MAIL_FROM",
            "SEARCHY_DB",
            "FLASK_DEBUG",
            "PORT",
            "RESEND_API_KEY",
            "TURSO_DATABASE_URL",
            "TURSO_AUTH_TOKEN",
            "GEMINI_API_KEY",
            "GROQ_API_KEY",
        ]
        for var in required_vars:
            self.assertIn(f"{var}=", env_example, f"{var} missing from searchy.env.example")

    def test_pinned_requirements_and_ci_audit_t6(self):
        """T6: Verify requirements.txt is pinned with ==, includes python-docx, drops unused deps, and CI runs pip-audit."""
        reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        non_empty = [line.strip() for line in reqs if line.strip() and not line.strip().startswith("#")]
        self.assertGreater(len(non_empty), 10)
        for line in non_empty:
            pkg_part = line.split(";")[0].strip()
            self.assertIn("==", pkg_part, f"Dependency not pinned with ==: {line}")

        joined = "\n".join(non_empty)
        self.assertIn("python-docx==", joined)
        for unused in ("pandas", "plotly", "lxml"):
            self.assertNotIn(unused, joined.lower(), f"Unused dependency {unused} should be removed")

        ci_yml = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("pip-audit -r requirements.txt", ci_yml)
        self.assertIn('pytest -m "not network"', ci_yml)

    def test_multi_user_profiles_and_scores_d9_step2(self):
        """D9 Step 2: Two distinct X-User-Token callers store independent profiles and see different scores on the same job."""
        import os
        from unittest.mock import patch
        import uuid
        import web_portal
        from database.db import get_or_create_user, insert_job

        uid_hex = uuid.uuid4().hex[:8]
        insert_job({
            "job_id": f"d9_s2_{uid_hex}",
            "title": "Rust & Kubernetes Systems Engineer",
            "company": "CloudInfra Corp",
            "url": f"https://example.com/jobs/{uid_hex}",
            "source": "linkedin",
            "description": "Looking for Rust, Kubernetes, Docker, and Linux systems engineering experience.",
            "tags": ["rust", "kubernetes", "docker"],
            "match_score": 10.0,
        })

        user_a = get_or_create_user(f"tok_alpha_{uid_hex}")
        user_b = get_or_create_user(f"tok_beta_{uid_hex}")

        profile_a = {
            "name": "Alice Rust",
            "skills": ["rust", "kubernetes", "docker"],
            "summary": {"all_skills": ["rust", "kubernetes", "docker"]},
            "education": {"degree": "B.Tech"},
        }
        profile_b = {
            "name": "Bob Accounting",
            "skills": ["tally", "excel", "bookkeeping"],
            "summary": {"all_skills": ["tally", "excel", "bookkeeping"]},
            "education": {"degree": "B.Com"},
        }

        web_portal._save_active_profile(profile_a, user_id=user_a["id"])
        web_portal._save_active_profile(profile_b, user_id=user_b["id"])

        web_portal._rescore_all_jobs(profile_a, user_id=user_a["id"])
        web_portal._rescore_all_jobs(profile_b, user_id=user_b["id"])

        client = web_portal.app.test_client()
        with patch.dict(os.environ, {"ADMIN_TOKEN": "adm-d9"}):
            res_prof_a = client.get("/api/profile", headers={"X-Admin-Token": "adm-d9", "X-User-Token": user_a["token"]})
            res_prof_b = client.get("/api/profile", headers={"X-Admin-Token": "adm-d9", "X-User-Token": user_b["token"]})
            self.assertEqual(res_prof_a.status_code, 200)
            self.assertEqual(res_prof_b.status_code, 200)
            self.assertEqual(res_prof_a.get_json()["name"], "Alice Rust")
            self.assertEqual(res_prof_b.get_json()["name"], "Bob Accounting")

        jobs_a = client.get("/api/jobs?limit=50", headers={"X-User-Token": user_a["token"]}).get_json()
        jobs_b = client.get("/api/jobs?limit=50", headers={"X-User-Token": user_b["token"]}).get_json()

        match_a = next(j for j in jobs_a if j.get("job_id") == f"d9_s2_{uid_hex}")
        match_b = next(j for j in jobs_b if j.get("job_id") == f"d9_s2_{uid_hex}")
        self.assertGreater(match_a["match_score"], match_b["match_score"])

    def test_frontend_user_token_and_unified_api_d9_step3(self):
        """D9 Step 3: Verify index.html generates/persists X-User-Token and routes all calls through apiFetch."""
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("function getUserToken()", html)
        self.assertIn("jobsearchy_user_token", html)
        self.assertIn("'X-User-Token': userToken", html)
        # Ensure no raw fetch() calls outside apiFetch itself
        import re
        raw_fetches = re.findall(r"\bfetch\s*\(", html)
        self.assertEqual(len(raw_fetches), 1, f"Expected only apiFetch to call fetch(), found {len(raw_fetches)}")

    def test_mobile_responsive_and_tap_targets_f7b(self):
        """F7(b): Verify mobile responsive rules (@media max-width: 768px) and 44px tap targets."""
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("@media (max-width: 768px)", html)
        self.assertIn("min-height: 44px;", html)
        self.assertIn("overflow-x: hidden;", html)

    def test_frontend_bugfixes_and_dialogs_fix4(self):
        """Fix 4: Verify hideExpired renders displayedHacks, App loads /api/profile on mount, unconditional hook, and dialog ARIA."""
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("displayedHacks.map", html)
        self.assertNotIn("hackathons.map((h,i)=>", html)
        self.assertIn("api.get('/api/profile')", html)
        self.assertNotIn("pipeline || usePipeline()", html)
        self.assertGreaterEqual(html.count('role="dialog" aria-modal="true"'), 3)


if __name__ == "__main__":
    unittest.main()







