"""
tests/test_phase4_scrapers.py — Unit tests for Phase 4 Scraper Fleet Modernization
Covers:
  - PMIS Government Scraper structure, stipends, and scheme roles
  - Open Jobs Developer API Scraper (Jobicy + Arbeitnow)
  - Inactive scraper preservation (Wellfound & Naukri return empty lists cleanly)
  - Scheduler dynamic path resolution
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scrapers.pmis_scraper import scrape_pmis_jobs
from scrapers.open_jobs_scraper import scrape_open_jobs, scrape_jobicy, scrape_arbeitnow
import pytest
import scrapers.wellfound_scraper as wellfound
import scrapers.naukri_scraper as naukri
from scheduler import get_searchy_root


class TestPhase4Scrapers(unittest.TestCase):

    def test_pmis_scraper_structure(self):
        jobs = scrape_pmis_jobs()
        self.assertGreaterEqual(len(jobs), 2)
        for j in jobs:
            self.assertTrue(len(j["stipend"]) > 0)
            self.assertIn("government", j["tags"])
        self.assertTrue(any("5,000" in j["stipend"] for j in jobs))

    @pytest.mark.network
    def test_open_jobs_scraper_schema(self):
        try:
            jobs = scrape_open_jobs(keywords=["python", "data"], limit=6)
        except Exception as e:
            self.skipTest(f"Network unavailable: {e}")
            return
        self.assertIsInstance(jobs, list)
        for j in jobs:
            self.assertIn("job_id", j)
            self.assertIn("title", j)
            self.assertIn("company", j)
            self.assertIn("url", j)
            self.assertIn("scraped_at", j)

    def test_inactive_scrapers_safe(self):
        self.assertEqual(wellfound.scrape(), [])
        self.assertEqual(naukri.scrape(), [])
        self.assertFalse(wellfound.ENABLED)
        self.assertFalse(naukri.ENABLED)

    def test_scheduler_path_resolution(self):
        root = get_searchy_root()
        self.assertTrue(Path(root).exists())
        self.assertTrue((Path(root) / "web_portal.py").exists())

    def test_devfolio_id_deterministic_across_process_seeds(self):
        # B4: Devfolio IDs must be deterministic across different Python processes/PYTHONHASHSEED
        import subprocess
        import os
        import hashlib
        code = "from scrapers.devfolio_scraper import _generate_devfolio_id; print(_generate_devfolio_id('Web3 Hackathon', 'https://devfolio.co/hackathons/web3-hackathon'))"
        env1 = dict(os.environ, PYTHONHASHSEED="42")
        env2 = dict(os.environ, PYTHONHASHSEED="9999")
        out1 = subprocess.check_output([sys.executable, "-c", code], env=env1).decode().strip()
        out2 = subprocess.check_output([sys.executable, "-c", code], env=env2).decode().strip()
        self.assertEqual(out1, out2)
        self.assertTrue(out1.startswith("devfolio_"))

        # Also test title-only fallback without URL slug
        code2 = "from scrapers.devfolio_scraper import _generate_devfolio_id; print(_generate_devfolio_id('Web3 Hackathon'))"
        out3 = subprocess.check_output([sys.executable, "-c", code2], env=env1).decode().strip()
        out4 = subprocess.check_output([sys.executable, "-c", code2], env=env2).decode().strip()
        self.assertEqual(out3, out4)
        expected_hash = "devfolio_" + hashlib.sha1("web3 hackathon".encode()).hexdigest()[:12]
        self.assertEqual(out3, expected_hash)

    def test_scraper_pool_timeout_abandons_hung_scraper_b6(self):
        # B6: A mock scraper sleeping 300s is abandoned at timeout while other scrapers finish successfully
        from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError
        import time

        def fast_scraper():
            return [{"title": "Fast Job", "source": "fast"}]

        def hung_scraper():
            time.sleep(30)
            return [{"title": "Hung Job", "source": "hung"}]

        t0 = time.time()
        jobs = []
        timed_out = []
        executor = ThreadPoolExecutor(max_workers=2)
        try:
            futures = {
                executor.submit(fast_scraper): "fast",
                executor.submit(hung_scraper): "hung"
            }
            try:
                for f in as_completed(futures, timeout=0.2):
                    jobs.extend(f.result())
            except TimeoutError:
                for f, name in futures.items():
                    if not f.done():
                        f.cancel()
                        timed_out.append(name)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        elapsed = time.time() - t0
        self.assertLess(elapsed, 2.0)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "Fast Job")
        self.assertIn("hung", timed_out)

    def test_pipeline_files_use_as_completed_with_timeout(self):
        # B6: Verify web_portal.py and main.py pass timeout to as_completed and shutdown with wait=False
        for filename in ["web_portal.py", "main.py"]:
            with open(ROOT / filename, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("as_completed(", content)
            self.assertIn("timeout=90", content)
            self.assertIn("cancel_futures=True", content)

    def test_disabled_scraper_logged_as_disabled_and_empty_as_empty_b7(self):
        # B7: Scrape log shows 'disabled' for inactive scrapers, and 0 results log as 'empty' not 'success'
        from database.db import init_db, get_conn
        import main
        init_db()

        # Test disabled scraper runner
        jobs_naukri = main._run_scraper_task("Naukri", naukri.scrape, [], "job")
        self.assertEqual(jobs_naukri, [])

        # Test active scraper returning 0 jobs
        dummy_empty_fn = lambda keywords=None: []
        jobs_empty = main._run_scraper_task("DummyEmpty", dummy_empty_fn, [], "job")
        self.assertEqual(jobs_empty, [])

        with get_conn() as conn:
            row_disabled = conn.execute("SELECT status FROM scrape_logs WHERE source='naukri' ORDER BY id DESC LIMIT 1").fetchone()
            row_empty = conn.execute("SELECT status FROM scrape_logs WHERE source='dummyempty' ORDER BY id DESC LIMIT 1").fetchone()

        self.assertIsNotNone(row_disabled)
        self.assertEqual(row_disabled["status"], "disabled")
        self.assertIsNotNone(row_empty)
        self.assertEqual(row_empty["status"], "empty")

    def test_internal_typeerror_not_masked_or_retried_b12(self):
        # B12: Scraper with an internal TypeError must NOT trigger fallback retries
        import main
        import web_portal
        from database.db import get_conn

        call_counts = {"main": 0, "web": 0}

        def buggy_main_scraper(keywords=None):
            call_counts["main"] += 1
            raise TypeError("internal scraper type bug in main")

        def buggy_web_scraper(keywords=None, days=None):
            call_counts["web"] += 1
            raise TypeError("internal scraper type bug in web")

        res_main = main._run_scraper_task("BuggyMain", buggy_main_scraper, ["python"], "job")
        self.assertEqual(res_main, [])
        self.assertEqual(call_counts["main"], 1, "Internal TypeError caused retry fallback in main!")

        res_web = web_portal._run_scraper("BuggyWeb", buggy_web_scraper, ["python"], "job")
        self.assertEqual(res_web, [])
        self.assertEqual(call_counts["web"], 1, "Internal TypeError caused retry fallback in web_portal!")

        with get_conn() as conn:
            row = conn.execute("SELECT message FROM scrape_logs WHERE source='buggymain' ORDER BY id DESC LIMIT 1").fetchone()
            self.assertIsNotNone(row)
            self.assertIn("internal scraper type bug in main", row["message"])


if __name__ == "__main__":
    unittest.main()



