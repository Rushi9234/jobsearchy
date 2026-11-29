"""
utils/dedup.py — Job deduplication and fingerprinting.
Normalizes company name, job title, and location to produce a deterministic
fingerprint for cross-platform deduplication.
"""

import hashlib
import re

_NOISE_COMPANY = re.compile(
    r"\b(pvt|private|ltd|limited|inc|corp|corporation|technologies|technology|tech|solutions|services|llp|llc|co)\b",
    re.IGNORECASE,
)
_NOISE_TITLE = re.compile(
    r"\b(intern|internship|trainee|fresher|hiring|urgent|role|position|opening|job)\b",
    re.IGNORECASE,
)
_PUNCTUATION = re.compile(r"[^a-z0-9\s]")
_WHITESPACE = re.compile(r"\s+")


def _clean(text: str, noise_re: re.Pattern | None = None) -> str:
    if not text:
        return ""
    t = text.lower()
    t = _PUNCTUATION.sub(" ", t)
    if noise_re:
        t = noise_re.sub(" ", t)
    t = _WHITESPACE.sub(" ", t).strip()
    return t


def fingerprint(job: dict) -> str:
    """
    Computes a deterministic 16-character SHA1 hash of normalized (company | title | location).
    Strips noise words (pvt, ltd, intern, internship) and punctuation so identical listings
    across multiple platforms (e.g. LinkedIn, Internshala, Devfolio) produce identical fingerprints.
    """
    company = _clean(job.get("company") or "", _NOISE_COMPANY)
    title = _clean(job.get("title") or "", _NOISE_TITLE)

    loc_raw = job.get("location") or ""
    loc_lower = loc_raw.lower()
    if "remote" in loc_lower or "work from home" in loc_lower:
        loc = "remote"
    else:
        # First word/token before comma (e.g. 'Bangalore, India' -> 'bangalore')
        first_city = loc_raw.split(",")[0] if loc_raw else ""
        loc = _clean(first_city)

    key = f"{company}|{title}|{loc}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
