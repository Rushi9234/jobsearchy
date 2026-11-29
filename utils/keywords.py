"""
utils/keywords.py — Dynamic Scraper Keyword Generation
Derives personalized, domain-aware search keywords from candidate profile
instead of relying on hardcoded personal developer skills.
"""

from typing import Optional

DEFAULT_BASE_KEYWORDS = [
    "software engineer", "developer", "intern", "python", "javascript",
    "data analyst", "frontend", "backend", "machine learning", "cloud"
]


def build_keywords(profile: Optional[dict] = None, max_keywords: int = 15) -> list[str]:
    """
    Derives top search keywords dynamically from candidate profile:
    1. Recommended domain keywords (e.g. from cross-disciplinary transition tracks)
    2. Candidate's own technical and soft skills
    3. Summary skills
    Falls back to generic neutral defaults if profile has no skills.
    """
    if not profile or not isinstance(profile, dict):
        return DEFAULT_BASE_KEYWORDS[:max_keywords]

    seen = set()
    keywords = []

    def _add(kw: str):
        if not kw or not isinstance(kw, str):
            return
        cleaned = kw.strip().lower()
        if len(cleaned) >= 2 and cleaned not in seen:
            seen.add(cleaned)
            keywords.append(cleaned)

    # 1. Recommended domain keywords from validator
    domain_data = profile.get("domain") or {}
    if isinstance(domain_data, dict):
        for rk in domain_data.get("recommended_keywords", []):
            _add(rk)
    for rk in profile.get("recommended_keywords", []):
        _add(rk)

    # 2. Candidate's explicit skills (technical + soft)
    skills = profile.get("skills", [])
    if isinstance(skills, dict):
        skills = skills.get("technical", []) + skills.get("soft", [])
    elif isinstance(skills, str):
        skills = [skills]
    for s in skills:
        _add(s)

    # 3. All skills in summary if present
    summary_skills = profile.get("summary", {}).get("all_skills", [])
    for s in summary_skills:
        _add(s)

    # 4. If fewer than max_keywords, supplement with generic base keywords
    if len(keywords) < max_keywords:
        for bk in DEFAULT_BASE_KEYWORDS:
            _add(bk)

    return keywords[:max_keywords]
