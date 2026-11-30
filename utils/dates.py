"""
utils/dates.py — Relative date parser for job posting timestamps.
Converts scraper date strings (e.g., '2 days ago', 'Just now', '1 week ago', '2026-11-28')
into standardized ISO 8601 formatted strings.
"""

import re
from datetime import datetime, timedelta
from typing import Optional


def parse_relative_date(text: Optional[str], now: Optional[datetime] = None) -> Optional[str]:
    """
    Parses a relative or absolute date string into an ISO 8601 string.
    Returns None if text cannot be parsed.
    """
    if not text:
        return None

    raw = text.strip()
    if not raw:
        return None

    ref = now or datetime.now()

    # Try ISO-like date string first (e.g. "2026-11-28", "2026-11-28T10:30:00")
    iso_match = re.search(r"(\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2})?)", raw)
    if iso_match:
        val = iso_match.group(1)
        if "T" not in val:
            val += "T00:00:00"
        return val

    lower = raw.lower()

    # "Just now", "moments ago", "few seconds ago", "today", "posted today"
    if any(k in lower for k in ("just now", "moments ago", "seconds ago", "today")):
        return ref.isoformat()

    # "yesterday", "posted yesterday"
    if "yesterday" in lower:
        return (ref - timedelta(days=1)).isoformat()

    # Minutes ago
    m_min = re.search(r"(\d+)\s*(?:m|min|minute|mins|minutes)\s*ago", lower)
    if m_min:
        mins = int(m_min.group(1))
        return (ref - timedelta(minutes=mins)).isoformat()

    # Hours ago
    m_hr = re.search(r"(\d+)\s*(?:h|hr|hrs|hour|hours)\s*ago", lower)
    if m_hr:
        hrs = int(m_hr.group(1))
        return (ref - timedelta(hours=hrs)).isoformat()

    # Days ago: "3 days ago", "1 day ago", "3d ago", "posted 3 days ago"
    m_day = re.search(r"(\d+)\s*(?:d|day|days)\s*ago", lower)
    if m_day:
        days = int(m_day.group(1))
        return (ref - timedelta(days=days)).isoformat()

    # Weeks ago: "2 weeks ago", "1 week ago", "2w ago"
    m_wk = re.search(r"(\d+)\s*(?:w|wk|wks|week|weeks)\s*ago", lower)
    if m_wk:
        weeks = int(m_wk.group(1))
        return (ref - timedelta(days=weeks * 7)).isoformat()

    # Months ago: "1 month ago", "2 months ago", "1mo ago"
    m_mo = re.search(r"(\d+)\s*(?:mo|month|months)\s*ago", lower)
    if m_mo:
        months = int(m_mo.group(1))
        return (ref - timedelta(days=months * 30)).isoformat()

    # Standard date formats (e.g., "15 Nov 2026", "Nov 15, 2026", "15 Nov '26")
    cleaned_date = re.sub(r"['\",]", "", raw)
    for fmt in ("%d %b %Y", "%b %d %Y", "%d %B %Y", "%B %d %Y", "%d %b %y"):
        try:
            dt = datetime.strptime(cleaned_date, fmt)
            return dt.isoformat()
        except ValueError:
            continue

    return None
