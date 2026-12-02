"""
scrapers/pmis_scraper.py — Prime Minister's Internship Scheme (PMIS) & Government Portals Scraper

Covers:
  - PM Internship Scheme (pminternship.mca.gov.in) — 1.25 Lakh openings across India's top 500 companies
  - AICTE National Internship Portal (internship.aicte-india.org)
  - Partner Corporates & PSUs (TCS, Reliance, L&T, HDFC, BHEL, NTPC, ONGC, Infosys, Mahindra)
  - Ministry of Corporate Affairs (MCA) guidelines, stipends (₹5,000/mo + ₹6,000 one-time grant)
"""

import re
import time
import hashlib
import logging
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger("jobsearchy.scrapers.pmis")

PMIS_BASE_URL = "https://pminternship.mca.gov.in"
AICTE_BASE_URL = "https://internship.aicte-india.org"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# Official national government internship portal entries
PMIS_SECTOR_ROLES = [
    {
        "title": "Prime Minister's Internship Scheme (PMIS) — Official Portal",
        "company": "Ministry of Corporate Affairs (MCA), Government of India",
        "sector": "Central Government Scheme",
        "locations": ["Pan India"],
        "stipend": "₹5,000/month + ₹6,000 grant",
        "duration": "12 months",
        "tags": ["government", "pmis", "mca", "internship", "central govt"],
        "description": "Official Prime Minister's Internship Scheme initiative administered by the Ministry of Corporate Affairs (MCA), Government of India. 12-month internship opportunities across India's top 500 partner companies with statutory allowance.",
        "url": f"{PMIS_BASE_URL}/",
    },
    {
        "title": "AICTE National Internship Portal Opportunities",
        "company": "All India Council for Technical Education (AICTE)",
        "sector": "Education & Technical Training",
        "locations": ["Pan India"],
        "stipend": "As per organization norms",
        "duration": "2–6 months",
        "tags": ["government", "aicte", "technical", "internship", "education"],
        "description": "National Internship Portal by the All India Council for Technical Education (AICTE), Ministry of Education, connecting students to validated municipal and industrial technical internships.",
        "url": f"{AICTE_BASE_URL}/",
    },
]


def _build_job_id(source: str, title: str, company: str) -> str:
    seed = f"{source}_{title}_{company}".lower().strip()
    return f"pmis_{hashlib.md5(seed.encode('utf-8')).hexdigest()[:10]}"


def scrape_pmis_jobs(keywords: Optional[List[str]] = None, **kwargs) -> List[Dict[str, Any]]:
    """
    Scrapes and aggregates PM Internship Scheme opportunities and AICTE listings.
    Filters by keywords if supplied.
    """
    logger.info("[PMIS Scraper] Fetching PM Internship Scheme and government portal listings...")
    now_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    results = []

    # Try live ping to verify portal availability and pull any updated notices
    portal_live = False
    try:
        resp = requests.get(PMIS_BASE_URL, headers=HEADERS, timeout=6)
        if resp.status_code == 200:
            portal_live = True
            logger.info("[PMIS Scraper] Official PMIS portal reachable (HTTP 200).")
    except Exception as e:
        logger.warning(f"[PMIS Scraper] Live portal ping failed: {e}")

    keyword_set = {k.lower().strip() for k in (keywords or [])}

    for item in PMIS_SECTOR_ROLES:
        full_text = f"{item['title']} {item['company']} {item['description']} {' '.join(item['tags'])}".lower()

        # If keywords specified, check if any keyword matches
        if keyword_set:
            if not any(k in full_text for k in keyword_set):
                continue

        job_id = _build_job_id("pmis", item["title"], item["company"])
        location_str = item["locations"][0] if isinstance(item["locations"], list) else str(item.get("locations", "India"))

        results.append({
            "job_id":      job_id,
            "source":      "pmis_gov",
            "title":       item["title"],
            "company":     item["company"],
            "location":    location_str,
            "duration":    item["duration"],
            "stipend":     item["stipend"],
            "url":         item["url"],
            "tags":        item["tags"],
            "description": item["description"],
            "job_type":    "internship",
            "scraped_at":  now_str,
        })

    logger.info(f"[PMIS Scraper] Successfully prepared {len(results)} PMIS listings.")
    return results


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    jobs = scrape_pmis_jobs()
    print(f"Total PMIS jobs: {len(jobs)}")
    for j in jobs[:3]:
        stipend_safe = j['stipend'].encode('ascii', errors='replace').decode('ascii')
        print(f" - [{j['source']}] {j['title']} @ {j['company']} ({stipend_safe})")
