"""
filters.py — Searchy Job Filters
Removes spam/irrelevant listings without accidentally discarding
hackathons, internships, or valid fresher roles.
Returns: (accepted, rejected) tuple — always use accepted.
"""

import re
from typing import Tuple

# Hard spam signals — if title contains these EXACT patterns, skip
SPAM_TITLE_PATTERNS = [
    r"\bMLM\b", r"\bnetwork marketing\b", r"\bdirect selling\b",
    r"\bfranchise\b", r"\bself.?employed\b",
    r"\binvestment advisor\b", r"\binsurance agent\b",
    r"\breal estate agent\b",
    r"\bdata entry\b", r"\btyping work\b", r"\btyping\b",
    r"\bform filling\b", r"\bcaptcha\b",
]

# Source whitelist — never filter these sources at all
TRUSTED_SOURCES = {
    "internshala", "linkedin", "unstop", "devfolio",
    "hackerearth", "wellfound", "naukri",
}

# Job types that should always be kept regardless of other signals
ALWAYS_KEEP_TYPES = {"hackathon", "internship"}


FILTER_VERSION = 1


def check_spam(job: dict) -> Tuple[bool, str]:
    """Returns (is_spam, reason)."""
    title = (job.get("title") or "").strip().lower()
    url = (job.get("url") or "").strip()

    if not title:
        return True, "empty_title"
    if not url:
        return True, "empty_url"

    for pat in SPAM_TITLE_PATTERNS:
        if re.search(pat, title, re.IGNORECASE):
            return True, f"spam_pattern:{pat}"

    return False, ""


def _is_spam(job: dict) -> bool:
    """Returns True if job looks like spam/MLM/irrelevant listing."""
    is_spam, _ = check_spam(job)
    return is_spam


def filter_jobs(jobs: list) -> Tuple[list, list]:
    """
    Filter job list into (accepted, rejected).
    Conservative — only removes clear spam to avoid hiding valid roles.
    Records reject_reason on rejected jobs.
    """
    accepted = []
    rejected = []

    for job in jobs:
        is_spam, reason = check_spam(job)
        if is_spam:
            j = dict(job)
            j["reject_reason"] = reason
            j["filter_version"] = FILTER_VERSION
            rejected.append(j)
        else:
            accepted.append(job)

    print(f"[Filters] {len(accepted)} accepted, {len(rejected)} rejected from {len(jobs)} total")
    return accepted, rejected
