"""
tests/test_dates.py — Comprehensive tests for parse_relative_date and scraper integration.
"""

from datetime import datetime, timedelta
import pytest
from bs4 import BeautifulSoup

from utils.dates import parse_relative_date
from scrapers.internshala_scraper import _parse_html_cards


def test_parse_relative_date_empty_and_invalid():
    assert parse_relative_date(None) is None
    assert parse_relative_date("") is None
    assert parse_relative_date("   ") is None
    assert parse_relative_date("invalid gibberish text") is None


def test_parse_relative_date_iso():
    iso_str = "2026-11-28"
    parsed = parse_relative_date(iso_str)
    assert parsed is not None
    assert parsed.startswith("2026-11-28")

    iso_full = "2026-11-28T14:30:00"
    assert parse_relative_date(iso_full) == iso_full


def test_parse_relative_date_keywords():
    ref = datetime(2026, 11, 30, 12, 0, 0)

    # Just now / today
    assert parse_relative_date("Just now", now=ref) == ref.isoformat()
    assert parse_relative_date("Posted today", now=ref) == ref.isoformat()
    assert parse_relative_date("Moments ago", now=ref) == ref.isoformat()

    # Yesterday
    yesterday = ref - timedelta(days=1)
    assert parse_relative_date("Yesterday", now=ref) == yesterday.isoformat()
    assert parse_relative_date("Posted yesterday", now=ref) == yesterday.isoformat()


def test_parse_relative_date_minutes_and_hours():
    ref = datetime(2026, 11, 30, 12, 0, 0)

    # 15 mins ago
    expected_min = (ref - timedelta(minutes=15)).isoformat()
    assert parse_relative_date("15 mins ago", now=ref) == expected_min
    assert parse_relative_date("15 minutes ago", now=ref) == expected_min

    # 3 hours ago
    expected_hr = (ref - timedelta(hours=3)).isoformat()
    assert parse_relative_date("3 hours ago", now=ref) == expected_hr
    assert parse_relative_date("3h ago", now=ref) == expected_hr


def test_parse_relative_date_days_weeks_months():
    ref = datetime(2026, 11, 30, 12, 0, 0)

    # 2 days ago
    expected_day = (ref - timedelta(days=2)).isoformat()
    assert parse_relative_date("2 days ago", now=ref) == expected_day
    assert parse_relative_date("2d ago", now=ref) == expected_day

    # 1 week ago
    expected_wk = (ref - timedelta(days=7)).isoformat()
    assert parse_relative_date("1 week ago", now=ref) == expected_wk
    assert parse_relative_date("1w ago", now=ref) == expected_wk

    # 1 month ago
    expected_mo = (ref - timedelta(days=30)).isoformat()
    assert parse_relative_date("1 month ago", now=ref) == expected_mo
    assert parse_relative_date("1mo ago", now=ref) == expected_mo


def test_parse_relative_date_formatted_dates():
    # "15 Nov 2026"
    res = parse_relative_date("15 Nov 2026")
    assert res is not None
    assert "2026-11-15" in res

    # "Nov 15, 2026"
    res2 = parse_relative_date("Nov 15, 2026")
    assert res2 is not None
    assert "2026-11-15" in res2


def test_internshala_scraper_parses_posted_at():
    sample_html = """
    <div class="internship_meta">
        <h3 class="job-internship-name"><a href="/internship/detail/python-intern-123">Python Intern</a></h3>
        <p class="company-name">Acme Corp</p>
        <div class="locations"><span>Remote</span></div>
        <div class="stipend">₹ 15,000 /month</div>
        <div class="status-container">Posted 2 days ago</div>
    </div>
    """
    jobs = _parse_html_cards(sample_html)
    assert len(jobs) == 1
    job = jobs[0]
    assert job["title"] == "Python Intern"
    assert job["company"] == "Acme Corp"
    assert job["posted_at"] is not None
    # Should be valid isoformat string
    dt = datetime.fromisoformat(job["posted_at"])
    assert dt < datetime.now()


def test_linkedin_card_parses_posted_at():
    card_html = """
    <div class="job-search-card">
        <h3 class="base-search-card__title">Software Engineer Intern</h3>
        <h4 class="base-search-card__subtitle"><a href="#">Tech Innovators</a></h4>
        <div class="job-search-card__location">Bengaluru, India</div>
        <a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/12345678">Link</a>
        <time class="job-search-card__listdate" datetime="2026-11-25">5 days ago</time>
    </div>
    """
    soup = BeautifulSoup(card_html, "html.parser")
    card = soup.select_one(".job-search-card")
    time_el = card.select_one("time") or card.select_one(".job-search-card__listdate")
    raw_date = time_el.get("datetime") or time_el.get_text(strip=True)
    posted = parse_relative_date(raw_date)
    assert posted is not None
    assert posted.startswith("2026-11-25")

