"""
resume_validator.py — JobSearchy Resume Gatekeeper & Quality Validator

Prevents invalid files, grocery lists, invoices, notes, code snippets,
and sparse documents from polluting candidate profiles and wasting LLM tokens.
Classifies student engineering domain (Civil, Mechanical, CS, Data, etc.)
and generates targeted guidance for non-tech applicants.
"""

import re
from typing import Dict, Any, List, Optional, Tuple


# ── Disqualification Patterns (Non-Resume Documents) ─────────────────────────
DISQUALIFYING_DOC_PATTERNS = [
    # Invoices, billing & receipts
    (r"\b(tax invoice|bill to|amount due|subtotal|payment terms|remit to|gstin|invoice number|invoice date|total due)\b", "Invoice / Bill"),
    # Grocery / Food / Cooking
    (r"\b(grocery list|ingredients|supermarket|tablespoon|cups of sugar|recipe instructions|fresh produce)\b", "Grocery / Recipe List"),
    # College assignments & syllabus
    (r"\b(homework assignment|syllabus for|question paper|midterm exam|assignment no\b|course schedule\b|lecture notes)\b", "Course Syllabus / Assignment"),
    # Pure code repositories / logs / stacktraces
    (r"\b(syntaxerror|traceback \(most recent call last\)|dockerfile\b|npm ERR!|git commit|fatal: not a git repository)\b", "Code Script / Log Dump"),
    # Financial statements
    (r"\b(account statement|balance sheet|profit and loss|cheque no|atm withdrawal|available balance)\b", "Bank Statement / Financial Sheet"),
]

# ── Core Resume Section Indicators ───────────────────────────────────────────
SECTION_PATTERNS = {
    "contact": [
        r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}",  # Email
        r"(?:\+91[\s\-]?)?(?:\(?[6-9]\d{4}\)?[\s\-]?\d{5}|\b\d{10}\b)",  # Phone
        r"\b(?:linkedin\.com/in|github\.com)/[\w\-]+",  # Profile links
    ],
    "education": [
        r"\b(education|academic background|qualifications|degree|bachelor|master|b\.?tech|btech|b\.?e\b|m\.?tech|bsc|msc|bca|mca|diploma|university|college|institute|cgpa|sgpa|gpa|higher secondary)\b"
    ],
    "experience": [
        r"\b(experience|work history|employment|internship|intern\b|responsibilities|work experience|professional experience|worked at|role & responsibilities|job description)\b"
    ],
    "projects": [
        r"\b(projects|academic projects|personal projects|key projects|capstone|developed|implemented|built a|system design|github repository)\b"
    ],
    "skills": [
        r"\b(skills|technical skills|technologies|tools & technologies|core competencies|programming languages|frameworks|libraries|expertise|areas of interest)\b"
    ],
}

# ── Domain Classification Taxonomy ───────────────────────────────────────────
# ── Academic Disciplines (Primary Degrees / Branches) ─────────────────────────
ACADEMIC_BRANCHES = {
    "civil": {
        "name": "Civil Engineering & Infrastructure",
        "patterns": [
            r"\bcivil engineering\b", r"\bstructural engineering\b", r"\bb\.?tech (?:in )?civil\b",
            r"\bb\.?e\.? (?:in )?civil\b", r"\bm\.?tech (?:in )?civil\b", r"\bconstruction technology\b"
        ],
        "core_keywords": [
            "civil engineering", "autocad", "revit", "staad pro", "surveying",
            "structural analysis", "concrete technology", "geotechnical", "hydraulics",
            "construction management", "transportation engineering", "estimation", "bim",
            "total station", "environmental engineering", "site engineer"
        ],
        "default_guidance": "We detected a Civil Engineering background. Note: Most private scraper listings currently focus on Software & Data. You are highly encouraged to explore the 'Govt' and 'PMIS' tabs for public infrastructure & engineering opportunities!",
        "is_tech": False,
    },
    "mechanical": {
        "name": "Mechanical & Automobile Engineering",
        "patterns": [
            r"\bmechanical engineering\b", r"\bautomobile engineering\b", r"\bb\.?tech (?:in )?mechanical\b",
            r"\bb\.?e\.? (?:in )?mechanical\b", r"\bm\.?tech (?:in )?mechanical\b", r"\bautomobile\b"
        ],
        "core_keywords": [
            "mechanical engineering", "solidworks", "catia", "ansys", "autocad",
            "thermodynamics", "fluid mechanics", "manufacturing", "cad/cam", "cnc",
            "automobile", "aerodynamics", "mechatronics", "heat transfer", "lathe"
        ],
        "default_guidance": "We detected a Mechanical Engineering background. To maximize placement, check the 'Govt' tab for PSUs, DRDO, and PMIS public-sector internships, or target Mechatronics/Robotics roles.",
        "is_tech": False,
    },
    "electrical": {
        "name": "Electrical & Electronics (ECE / EEE)",
        "patterns": [
            r"\belectrical engineering\b", r"\belectronics (?:and|&) communication\b", r"\bece\b", r"\beee\b",
            r"\bb\.?tech (?:in )?(?:electrical|ece|eee)\b", r"\bb\.?e\.? (?:in )?(?:electrical|ece|eee)\b"
        ],
        "core_keywords": [
            "electrical engineering", "electronics", "vlsi", "embedded systems",
            "verilog", "vhdl", "microcontroller", "arduino", "raspberry pi",
            "circuit design", "matlab", "simulink", "pcb design", "iot", "signal processing"
        ],
        "default_guidance": "We detected an Electrical/Electronics background. You are well-positioned for Embedded Systems, IoT, and Hardware-Software integration roles.",
        "is_tech": True,
    },
    "ai_data": {
        "name": "Data Science & Artificial Intelligence",
        "patterns": [
            r"\bb\.?tech (?:in )?(?:ai|ds|aiml|data science|artificial intelligence)\b",
            r"\bm\.?tech (?:in )?(?:ai|ds|aiml|data science)\b",
            r"\bmsc (?:in )?data science\b",
            r"\bbachelor of data science\b",
            r"\bdegree in (?:data science|artificial intelligence)\b"
        ],
        "core_keywords": [
            "machine learning", "deep learning", "data science", "nlp", "computer vision",
            "pytorch", "tensorflow", "pandas", "numpy", "scikit-learn", "data analysis",
            "generative ai", "llm", "rag", "sql", "tableau", "power bi"
        ],
        "default_guidance": "We detected an AI/Data Science background. High match coverage across data analytics, AI intern, and ML engineering roles.",
        "is_tech": True,
    },
    "cs_it": {
        "name": "Computer Science & Software Engineering",
        "patterns": [
            r"\bcomputer science\b", r"\binformation technology\b", r"\bcse\b", r"\bb\.?tech (?:in )?(?:cse|it|computer)\b",
            r"\bbca\b", r"\bmca\b", r"\bsoftware engineering\b"
        ],
        "core_keywords": [
            "computer science", "software engineering", "python", "java", "c++",
            "javascript", "typescript", "react", "node", "django", "flask", "fastapi",
            "web development", "full stack", "backend", "frontend", "git", "docker"
        ],
        "default_guidance": "We detected a Software Engineering background. Broadest match across all tech platforms.",
        "is_tech": True,
    },
    "commerce_business": {
        "name": "Commerce, Business & Management",
        "patterns": [
            r"\bb\.?com\b", r"\bbba\b", r"\bmba\b", r"\bcommerce\b", r"\bchartered accountant\b",
            r"\baccounting and finance\b", r"\bbachelor of commerce\b"
        ],
        "core_keywords": [
            "b.com", "bba", "mba", "accounting", "finance", "marketing", "tally",
            "gst", "financial analysis", "human resources", "sales", "business development",
            "operations", "market research"
        ],
        "default_guidance": "We detected a Business/Commerce background. Check Product, Operations, and Business Development internships, as well as PMIS Govt opportunities.",
        "is_tech": False,
    }
}

# ── Practical Skill Tracks (Courses, Certifications, Tools) ──────────────────
PRACTICAL_SKILL_TRACKS = {
    "data_analytics": {
        "label": "Data Analytics & BI",
        "keywords": ["data analyst", "data analytics", "power bi", "powerbi", "tableau", "sql", "excel", "pandas", "numpy", "business intelligence", "bi", "data visualization", "statsmodels"],
        "search_keywords": ["data analyst", "data analytics", "power bi", "sql", "python"]
    },
    "cloud_devops": {
        "label": "AWS & Cloud / DevOps",
        "keywords": ["aws", "cloud", "azure", "gcp", "docker", "kubernetes", "linux", "devops", "ci/cd", "terraform", "cloud practitioner", "cloud computing"],
        "search_keywords": ["aws", "cloud", "devops", "docker", "python"]
    },
    "cybersecurity": {
        "label": "Cybersecurity",
        "keywords": ["cybersecurity", "cyber security", "ethical hacking", "penetration testing", "network security", "soc", "siem", "wireshark", "kali linux", "firewall", "vulnerability assessment"],
        "search_keywords": ["cybersecurity", "network security", "ethical hacking", "soc analyst"]
    },
    "software_web": {
        "label": "Full-Stack & Web Dev",
        "keywords": ["python", "javascript", "typescript", "react", "node.js", "nodejs", "django", "flask", "fastapi", "full stack", "api", "git"],
        "search_keywords": ["python", "react", "web development", "backend", "full stack"]
    },
    "ai_ml": {
        "label": "AI & Machine Learning",
        "keywords": ["machine learning", "deep learning", "nlp", "computer vision", "tensorflow", "pytorch", "llm", "generative ai", "scikit-learn", "xgboost"],
        "search_keywords": ["machine learning", "ai intern", "data science", "deep learning"]
    }
}

# Backward compatibility mapping
DOMAIN_KEYWORDS = {k: {"name": v["name"], "is_tech_software": v["is_tech"], "keywords": v["core_keywords"], "guidance": v["default_guidance"]} for k, v in ACADEMIC_BRANCHES.items()}

# ── Non-Human Name Filters ────────────────────────────────────────────────────
ADVERB_SUFFIX = re.compile(r"\b\w+ly\b", re.IGNORECASE)
INVALID_NAME_WORDS = {
    "risk", "entirely", "tier", "tiers", "free", "usage", "database", "server",
    "project", "overview", "chapter", "exercise", "solution", "page", "table",
    "figure", "document", "file", "untitled", "assignment", "report", "curriculum",
    "vitae", "resume", "biodata", "profile", "headline", "summary", "objective",
    "education", "experience", "skill", "skills", "projects", "declaration",
    "below", "above", "notes", "status", "version", "production", "development",
    "test", "demo", "sample", "unknown", "candidate", "applicant"
}


def sanitize_candidate_name(raw_name: str, email: Optional[str] = None) -> str:
    """
    Cleans and validates candidate name.
    Rejects names containing adverbs, ending with periods (unless single-letter initial),
    or containing known non-name jargon.
    """
    if not raw_name or not isinstance(raw_name, str):
        return _fallback_name_from_email(email)

    clean = raw_name.strip().strip("-•*|#").strip()
    # Remove trailing period if it is not a single initial like 'B.'
    if clean.endswith("."):
        parts = clean.split()
        if parts and len(parts[-1].rstrip(".")) > 1:
            clean = clean.rstrip(".")

    words = clean.split()
    if not (2 <= len(words) <= 4):
        # 1 word or > 4 words usually isn't a clean person name
        return _fallback_name_from_email(email)

    for w in words:
        w_lower = w.lower().rstrip(".,;:")
        # Check against blacklist
        if w_lower in INVALID_NAME_WORDS:
            return _fallback_name_from_email(email)
        # Check against adverb (e.g., 'Entirely', 'Quickly')
        if ADVERB_SUFFIX.fullmatch(w_lower) and len(w_lower) > 4:
            return _fallback_name_from_email(email)
        # Check for numeric or special characters
        if re.search(r"[\d@#$%^&*()_+=\[\]{};:<>/?\\|]", w):
            return _fallback_name_from_email(email)

    # Format properly
    formatted = " ".join(
        w.upper() if len(w.rstrip(".")) == 1 else w.capitalize()
        for w in clean.split()
    )
    return formatted


def _fallback_name_from_email(email: Optional[str]) -> str:
    """If name parsing yields gibberish, extracts a human name from email address."""
    if not email:
        return "Candidate"
    username = email.split("@")[0]
    # Remove numbers
    clean_user = re.sub(r"\d+", "", username)
    parts = re.split(r"[._\-]", clean_user)
    valid_parts = [p.capitalize() for p in parts if len(p) >= 2 and p.lower() not in INVALID_NAME_WORDS]
    if len(valid_parts) >= 2:
        return " ".join(valid_parts[:3])
    elif len(valid_parts) == 1:
        return f"{valid_parts[0]} (Candidate)"
    return "Candidate"


def classify_resume_domain(text: str) -> Dict[str, Any]:
    """
    Identifies candidate's academic discipline (Civil, Mechanical, CS, etc.)
    and detects if a candidate from a non-CS stream has built skills/certifications
    in Data Analytics, Cloud & DevOps, Cybersecurity, or Web Development.
    
    If cross-disciplinary, dynamically routes and prioritizes technical roles
    without dismissing their core background.
    """
    text_lower = text.lower()

    # Step 1: Detect Primary Academic Discipline
    # Explicit degree patterns (e.g. B.Tech in Mechanical, Bachelor in Civil) have decisive authority
    degree_scores = {}
    for b_key, b_info in ACADEMIC_BRANCHES.items():
        score = 0
        for pat in b_info["patterns"]:
            matches = len(re.findall(pat, text_lower))
            score += matches * 10
        degree_scores[b_key] = score

    best_degree = max(degree_scores, key=degree_scores.get)
    if degree_scores[best_degree] > 0:
        best_branch = best_degree
        best_branch_score = degree_scores[best_branch]
        branch_scores = degree_scores
    else:
        # Fallback to general keyword presence if no explicit degree pattern was found
        kw_scores = {}
        for b_key, b_info in ACADEMIC_BRANCHES.items():
            score = 0
            for kw in b_info["core_keywords"]:
                matches = len(re.findall(r"\b" + re.escape(kw) + r"\b", text_lower))
                score += matches
            kw_scores[b_key] = score
        best_branch = max(kw_scores, key=kw_scores.get) if kw_scores else "cs_it"
        best_branch_score = kw_scores.get(best_branch, 0)
        if best_branch_score == 0:
            best_branch = "cs_it"
        branch_scores = kw_scores

    branch_info = ACADEMIC_BRANCHES[best_branch]

    # Step 2: Detect Practical Tech Skill Tracks (Courses, Certifications, Tools)
    detected_tracks = []
    track_keyword_matches = {}
    for t_key, t_info in PRACTICAL_SKILL_TRACKS.items():
        matched_kws = [kw for kw in t_info["keywords"] if re.search(r"\b" + re.escape(kw) + r"\b", text_lower)]
        if len(matched_kws) >= 2 or (len(matched_kws) >= 1 and any(kw in ("aws", "power bi", "cybersecurity", "docker") for kw in matched_kws)):
            detected_tracks.append((t_info["label"], matched_kws, t_info["search_keywords"]))
        track_keyword_matches[t_key] = matched_kws

    # Step 3: Check Cross-Disciplinary / Hybrid Profile
    # Candidate from a core / non-CS background who acquired modern tech / data / cloud / cyber skills
    is_core_discipline = best_branch in ("mechanical", "civil", "commerce_business", "electrical")
    is_cross_disciplinary = is_core_discipline and len(detected_tracks) > 0

    if is_cross_disciplinary:
        track_labels = [t[0] for t in detected_tracks]
        track_summary_str = " & ".join(track_labels[:2])
        headline = f"{branch_info['name']} ➔ {track_summary_str}"
        domain_display_name = f"{branch_info['name']} (Cross-Disciplinary: {track_summary_str})"

        # Gather target search keywords from detected tracks
        rec_kws = []
        for _, _, s_kws in detected_tracks:
            for sk in s_kws:
                if sk not in rec_kws:
                    rec_kws.append(sk)

        # Append primary discipline keyword
        if best_branch == "mechanical":
            rec_kws.append("mechanical engineer")
        elif best_branch == "civil":
            rec_kws.append("civil engineer")
        elif best_branch == "electrical":
            rec_kws.append("embedded systems")

        guidance = (
            f"Cross-Disciplinary Profile Detected: You combine a solid {branch_info['name']} foundation "
            f"with verified skills in {', '.join(track_labels)}. JobSearchy dynamically prioritizes "
            f"both entry-level {track_summary_str} roles and Techno-Engineering opportunities tailored to your projects!"
        )

        return {
            "domain_key": best_branch,
            "domain_name": domain_display_name,
            "is_tech_software": True,  # Eligible for software/data listings!
            "is_cross_disciplinary": True,
            "transition_headline": headline,
            "acquired_tracks": track_labels,
            "recommended_keywords": rec_kws,
            "guidance": guidance,
            "confidence_score": best_branch_score,
            "all_domain_scores": branch_scores,
        }

    # Step 4: Standard / Pure Domain Profile
    rec_kws = list(branch_info["core_keywords"][:5])
    return {
        "domain_key": best_branch,
        "domain_name": branch_info["name"],
        "is_tech_software": branch_info["is_tech"],
        "is_cross_disciplinary": False,
        "transition_headline": None,
        "acquired_tracks": [t[0] for t in detected_tracks],
        "recommended_keywords": rec_kws,
        "guidance": branch_info["default_guidance"],
        "confidence_score": best_branch_score,
        "all_domain_scores": branch_scores,
    }


def validate_resume_document(raw_text: str) -> Dict[str, Any]:
    """
    Main Gatekeeper Function.
    Evaluates whether raw text belongs to an authentic resume or an invalid file.

    Returns:
    {
        "is_valid": bool,
        "error_message": Optional[str],
        "completeness_score": int (0-100),
        "pillars_found": List[str],
        "missing_pillars": List[str],
        "domain": Dict[str, Any]
    }
    """
    if not raw_text or not isinstance(raw_text, str):
        return {
            "is_valid": False,
            "error_message": "Document is empty or unreadable (could be a scanned image without OCR text).",
            "completeness_score": 0,
            "pillars_found": [],
            "missing_pillars": ["contact", "education", "experience", "projects", "skills"],
            "domain": classify_resume_domain(""),
        }

    text = raw_text.strip()
    words = re.findall(r"\b[a-zA-Z0-9_\-]+\b", text)
    word_count = len(words)

    # 1. Word Count Check
    if word_count < 35:
        return {
            "is_valid": False,
            "error_message": f"Document is too short ({word_count} words). A valid resume must detail your contact info, education, and skills or projects.",
            "completeness_score": 5,
            "pillars_found": [],
            "missing_pillars": ["contact", "education", "experience", "projects", "skills"],
            "domain": classify_resume_domain(text),
        }

    if word_count > 6000:
        return {
            "is_valid": False,
            "error_message": f"Document is unusually long ({word_count} words). Resumes should typically be between 1 and 3 pages.",
            "completeness_score": 10,
            "pillars_found": [],
            "missing_pillars": [],
            "domain": classify_resume_domain(text),
        }

    text_lower = text.lower()

    # 2. Check for Disqualifying Non-Resume Documents (Invoices, Groceries, Assignments)
    for pattern, doc_type in DISQUALIFYING_DOC_PATTERNS:
        matches = re.findall(pattern, text_lower)
        # If document heavily features these patterns and lacks resume anchors
        if len(matches) >= 2:
            return {
                "is_valid": False,
                "error_message": f"Uploaded file appears to be a {doc_type} rather than a resume.",
                "completeness_score": 10,
                "pillars_found": [],
                "missing_pillars": ["contact", "education", "skills"],
                "domain": classify_resume_domain(text),
            }

    # 3. Detect Resume Pillars
    pillars_found = []
    missing_pillars = []

    for pillar, patterns in SECTION_PATTERNS.items():
        found = False
        for p in patterns:
            if re.search(p, text_lower):
                found = True
                break
        if found:
            pillars_found.append(pillar)
        else:
            missing_pillars.append(pillar)

    # 4. Enforce Minimum Structural Anchors
    # A real resume MUST have contact info (email/phone) OR education, PLUS at least one more pillar.
    has_contact = "contact" in pillars_found
    has_education = "education" in pillars_found
    has_skills_or_exp = ("skills" in pillars_found) or ("experience" in pillars_found) or ("projects" in pillars_found)

    # Calculate Completeness Score
    completeness = 0
    if has_contact:
        completeness += 25
    if has_education:
        completeness += 25
    if "skills" in pillars_found:
        completeness += 20
    if "experience" in pillars_found or "projects" in pillars_found:
        completeness += 20
    if re.search(r"\b(?:github|linkedin|portfolio)\b", text_lower):
        completeness += 10

    # Decision: Need at least 2 pillars and minimum completeness
    if len(pillars_found) < 2 or (not has_contact and not has_education):
        reasons = []
        if not has_contact:
            reasons.append("valid contact info (email/phone)")
        if not has_education:
            reasons.append("education background")
        if not has_skills_or_exp:
            reasons.append("skills or projects")
        missing_str = ", ".join(reasons) if reasons else "standard resume sections"
        return {
            "is_valid": False,
            "error_message": f"The uploaded file does not contain sufficient resume sections (missing: {missing_str}). Please upload an authentic resume.",
            "completeness_score": completeness,
            "pillars_found": pillars_found,
            "missing_pillars": missing_pillars,
            "domain": classify_resume_domain(text),
        }

    domain_info = classify_resume_domain(text)

    return {
        "is_valid": True,
        "error_message": None,
        "completeness_score": completeness,
        "pillars_found": pillars_found,
        "missing_pillars": missing_pillars,
        "domain": domain_info,
        "word_count": word_count,
    }
