import faulthandler
faulthandler.enable()
import os
import sys
import json
import logging
import threading
import time
import hmac
import sqlite3
import re
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from typing import Optional
from flask import Flask, request, jsonify, send_from_directory, send_file
from werkzeug.utils import secure_filename
from werkzeug.middleware.proxy_fix import ProxyFix

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from dotenv import load_dotenv
    _env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "searchy.env")
    if os.path.exists(_env_path):
        load_dotenv(_env_path)
    else:
        load_dotenv()
except Exception:
    pass

from utils.resume_parser import parse_resume
try:
    from utils.resume_llm_parser import parse_resume_hybrid
except ImportError:
    parse_resume_hybrid = parse_resume
from utils.matcher import batch_score, batch_score_and_coverage, coverage_score, explain_score as matcher_explain, apply_feedback_ranking
from utils.filters import filter_jobs
from utils.dates import parse_relative_date
from utils.career_gps import evaluate_career_gps
from utils.joby_copilot import generate_joby_reply
from database.db import (
    get_conn, init_db, get_all_jobs, get_jobs_filtered, get_top_jobs, get_saved_jobs,
    toggle_saved, get_stats, insert_job, insert_jobs, is_seen, mark_seen, mark_seen_many, filter_unseen, log_scrape,
    get_tracker_entries, add_tracker_entry, update_tracker_stage, delete_tracker_entry,
    get_job_by_id, safe_int, record_feedback, unhide_job, get_feedback_rows,
    get_or_create_user, save_user_profile, get_user_profile, get_all_user_profiles,
    save_user_job_score, get_user_job_score, save_user_job_scores_batch, get_user_job_scores_map,
    touch_last_seen
)
from scrapers.internshala_scraper import scrape as scrape_internshala
from scrapers.company_scraper import scrape_linkedin

# Gemini AI helper (optional — system works without it, just uses fallbacks)
try:
    from utils.gemini_helper import get_skill_content, explain_score_prose, _init_cache_table
    _init_cache_table()
    GEMINI_ENABLED = True
except Exception as e:
    print(f"[Gemini] Helper not available: {e}")
    GEMINI_ENABLED = False

logger = logging.getLogger("jobsearchy")
logging.basicConfig(level=logging.INFO)


def _safe_import(fn_name, module):
    try:
        import importlib
        mod = importlib.import_module(module)
        fn = getattr(mod, fn_name)
        print(f"[Scraper] Loaded {module}.{fn_name}")
        return fn
    except Exception as e:
        print(f"[Scraper] {module}.{fn_name} not available: {e}")
        return lambda **kwargs: []

scrape_unstop      = _safe_import('scrape_unstop',      'scrapers.unstop_scraper')
scrape_devfolio    = _safe_import('scrape_devfolio',    'scrapers.devfolio_scraper')
scrape_hackerearth = _safe_import('scrape_hackerearth', 'scrapers.hackerearth_scraper')
scrape_wellfound   = _safe_import('scrape_wellfound',   'scrapers.wellfound_scraper')
scrape_naukri      = _safe_import('scrape_naukri',      'scrapers.naukri_scraper')
scrape_govt        = _safe_import('scrape_govt_jobs',   'scrapers.govt_scraper')
scrape_pmis        = _safe_import('scrape_pmis_jobs',   'scrapers.pmis_scraper')
scrape_open_jobs   = _safe_import('scrape_open_jobs',   'scrapers.open_jobs_scraper')
from notifiers.email_notifier import send_daily_digest

app = Flask(__name__, static_folder="static", template_folder="static")
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # S6: 5MB maximum file upload


@app.errorhandler(413)
def request_entity_too_large(error):
    return jsonify({"ok": False, "error": "file too large (max 5MB)"}), 413


UPLOAD_FOLDER = "uploads"
ALLOWED_EXTENSIONS = {"pdf", "docx", "doc"}
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

init_db()

pipeline_status = {"running": False, "message": "Idle", "progress": 0}
_pipeline_lock = threading.Lock()

# Tracks background rescoring per user so the frontend can poll if it wants
rescore_status = {"running": False, "done": 0, "total": 0, "message": "Idle"}
_user_rescore_status = {}
_rescore_lock = threading.Lock()


def _get_current_user() -> dict:
    """Resolve current user from X-User-Token header or user_token cookie, else 'default'."""
    token = ""
    try:
        token = (request.headers.get("X-User-Token") or request.cookies.get("user_token") or "").strip()
    except RuntimeError:
        token = ""
    if not token:
        token = "default"
    return get_or_create_user(token)


def _get_user_rescore_status(user_id: int) -> dict:
    with _rescore_lock:
        return dict(_user_rescore_status.get(user_id, {"running": False, "done": 0, "total": 0, "message": "Idle"}))


def _set_user_rescore_status(user_id: int, status: dict) -> None:
    global rescore_status
    with _rescore_lock:
        _user_rescore_status[user_id] = status
        rescore_status = status

# Rate limiting for sensitive operations
_digest_call_timestamps = {}
_digest_lock = threading.Lock()

_llm_rate_limit_lock = threading.Lock()
_llm_requests_by_ip = {}  # ip -> list of float timestamps

_upload_rate_limit_lock = threading.Lock()
_upload_requests_by_ip = {}  # ip -> list of float timestamps


def check_upload_rate_limit():
    """Enforce 10 resume uploads/minute per IP for non-admin callers."""
    if _is_admin_request():
        return None
    ip = request.remote_addr or "unknown"
    now = time.time()
    with _upload_rate_limit_lock:
        if len(_upload_requests_by_ip) > 5000:
            stale_ips = [k for k, ts in _upload_requests_by_ip.items() if not ts or (now - ts[-1] >= 60)]
            for k in stale_ips:
                del _upload_requests_by_ip[k]
        timestamps = _upload_requests_by_ip.setdefault(ip, [])
        _upload_requests_by_ip[ip] = [t for t in timestamps if now - t < 60]
        if len(_upload_requests_by_ip[ip]) >= 10:
            return jsonify({"ok": False, "error": "rate limit exceeded: max 10 uploads per minute"}), 429
        _upload_requests_by_ip[ip].append(now)
    return None


def check_llm_rate_limit():
    """
    S7/P0-9 Helper: Enforce 10 requests/minute per IP across all LLM endpoints.
    Uses request.remote_addr directly (trusted via ProxyFix) to prevent header spoofing.
    Prunes inactive IPs when registry exceeds 5000 entries to prevent memory exhaustion.
    Returns 429 response if exceeded, else None.
    """
    ip = request.remote_addr or "unknown"
    now = time.time()
    with _llm_rate_limit_lock:
        if len(_llm_requests_by_ip) > 5000:
            stale_ips = [k for k, ts in _llm_requests_by_ip.items() if not ts or (now - ts[-1] >= 60)]
            for k in stale_ips:
                del _llm_requests_by_ip[k]

        timestamps = _llm_requests_by_ip.setdefault(ip, [])
        _llm_requests_by_ip[ip] = [t for t in timestamps if now - t < 60]
        if len(_llm_requests_by_ip[ip]) >= 10:
            return jsonify({"ok": False, "error": "rate limit exceeded: max 10 requests per minute"}), 429
        _llm_requests_by_ip[ip].append(now)
    return None


def _is_admin_request() -> bool:
    admin_token = os.environ.get("ADMIN_TOKEN", "")
    req_token = request.headers.get("X-Admin-Token", "")
    if not admin_token or not req_token:
        return False
    try:
        return hmac.compare_digest(req_token.encode("utf-8"), admin_token.encode("utf-8"))
    except Exception:
        return False


def require_admin():
    """
    S2/S3 Helper: Authenticates admin via X-Admin-Token header.
    Returns 401 response on failure, or None on success.
    """
    if not _is_admin_request():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return None


_pipeline_rate_lock = threading.Lock()
_pipeline_requests_by_ip = {}


def check_pipeline_rate_limit():
    """Allow up to 3 manual pipeline runs per 15 minutes per IP for non-admin users."""
    if _is_admin_request():
        return None
    ip = request.remote_addr or "unknown"
    now = time.time()
    with _pipeline_rate_lock:
        if len(_pipeline_requests_by_ip) > 5000:
            stale = [k for k, ts in _pipeline_requests_by_ip.items() if not ts or (now - ts[-1] >= 900)]
            for k in stale:
                del _pipeline_requests_by_ip[k]
        timestamps = _pipeline_requests_by_ip.setdefault(ip, [])
        _pipeline_requests_by_ip[ip] = [t for t in timestamps if now - t < 900]
        if len(_pipeline_requests_by_ip[ip]) >= 3:
            return jsonify({"ok": False, "error": "Please wait a few minutes before starting another scan."}), 429
        _pipeline_requests_by_ip[ip].append(now)
    return None


ADMIN_ONLY_PATHS = {
    "/api/pipeline-reset",
}
PUBLIC_API_PATHS = {"/api/pipeline-status"}
USER_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


@app.before_request
def guard_protected_routes():
    if request.method == "OPTIONS":
        return None
    path = request.path
    if path in ADMIN_ONLY_PATHS:
        return require_admin()
    if path.startswith("/api/") and path not in PUBLIC_API_PATHS:
        if _is_admin_request():
            return None
        header_token = request.headers.get("X-User-Token") or ""
        cookie_token = request.cookies.get("user_token") or ""
        if not header_token and cookie_token and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
            if origin:
                from urllib.parse import urlparse
                if urlparse(origin).netloc != request.host:
                    return jsonify({"error": "csrf_origin_mismatch"}), 403
        token = header_token or cookie_token
        if not USER_TOKEN_RE.match(token):
            return jsonify({"error": "missing_or_invalid_user_token"}), 401
    return None


@app.after_request
def add_security_headers(response):
    """Attach standard HTTP security headers to every response."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if request.is_secure or request.headers.get("X-Forwarded-Proto") == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response



def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def flatten_skills(skills):
    """Handle skills as list OR dict {technical:[...], soft:[...]}"""
    if not skills:
        return []
    if isinstance(skills, list):
        return skills
    if isinstance(skills, dict):
        return [s for v in skills.values() for s in (v if isinstance(v, list) else [v])]
    return []


def _rescore_all_jobs(profile: dict, user_id: int = None):
    """
    Rescore every job in DB against a user's profile.
    Stores per-user scores in job_scores, and updates shared jobs.match_score for the default user.
    """
    uid = user_id if user_id is not None else get_or_create_user("default")["id"]
    is_default = (user_id is None) or (get_or_create_user("default")["id"] == uid)

    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM jobs")
            total = cur.fetchone()[0] or 0

            _set_user_rescore_status(uid, {"running": True, "done": 0, "total": total, "message": "Starting rescore..."})

            if total == 0:
                _set_user_rescore_status(uid, {"running": False, "done": 0, "total": 0, "message": "No jobs to rescore"})
                return 0

            last_id = 0
            rescored_count = 0
            while True:
                cur.execute(
                    "SELECT id, title, company, description, tags FROM jobs WHERE id > ? ORDER BY id ASC LIMIT 200",
                    (last_id,),
                )
                rows = cur.fetchall()
                if not rows:
                    break

                last_id = rows[-1][0]
                job_list = []
                for jid, title, company, desc, tags in rows:
                    try:
                        tag_list = json.loads(tags) if tags else []
                    except Exception:
                        tag_list = []
                    job_list.append({
                        "id":          jid,
                        "title":       title   or "",
                        "company":     company or "",
                        "description": desc    or "",
                        "tags":        tag_list,
                    })

                scored = batch_score(profile, job_list)
                user_score_rows = [
                    (str(job["id"]), float(job.get("match_score", 0)), job.get("breakdown"))
                    for job in scored
                ]
                save_user_job_scores_batch(uid, user_score_rows)

                if is_default:
                    update_rows = [(job.get("match_score", 0), job["id"]) for job in scored]
                    cur.executemany("UPDATE jobs SET match_score=? WHERE id=?", update_rows)
                    conn.commit()

                rescored_count += len(scored)
                _set_user_rescore_status(uid, {
                    "running": True,
                    "done": rescored_count,
                    "total": total,
                    "message": f"Rescored {rescored_count}/{total}...",
                })

        print(f"[Upload] Rescored {rescored_count} jobs for {profile.get('name')} (user_id={uid})")
        _set_user_rescore_status(uid, {
            "running": False,
            "done": rescored_count,
            "total": total,
            "message": f"Done — rescored {rescored_count} jobs.",
        })
        return rescored_count

    except Exception as e:
        logger.exception("[Upload] Rescore error: %s", e)
        _set_user_rescore_status(uid, {"running": False, "done": 0, "total": 0, "message": "Error: rescore failed"})
        return 0


# ── Serve frontend ────────────────────────────────────────────────────────────
@app.route("/healthz", methods=["GET"])
def healthz():
    try:
        from database.db import get_conn, get_db_backend
        with get_conn() as conn:
            conn.execute("SELECT 1").fetchone()

        backend = get_db_backend()
        turso_configured = bool(os.getenv("TURSO_DATABASE_URL"))
        if turso_configured and backend != "turso":
            return jsonify({"ok": False, "error": "turso_configured_but_inactive", "db_backend": backend}), 503

        return jsonify({"ok": True, "db_backend": backend}), 200
    except Exception as e:
        logger.error(f"[Healthz] DB check failed: {e}")
        return jsonify({"ok": False, "error": "unhealthy"}), 500


@app.route("/")
def index():
    return send_from_directory("static", "index.html")


STATIC_ALLOWLIST = {"index.html", "favicon.ico", "robots.txt", "manifest.json"}


@app.route("/<path:filename>")
def serve_static(filename):
    if filename.startswith("api/"):
        return jsonify({"error": "not found"}), 404
    base = os.path.basename(filename)
    if base in STATIC_ALLOWLIST and os.path.exists(os.path.join("static", filename)):
        return send_from_directory("static", filename)
    return jsonify({"error": "not found"}), 404


# ── Upload resume ─────────────────────────────────────────────────────────────
@app.route("/api/upload-resume", methods=["POST"])
def upload_resume():
    """
    Parses the resume and saves profile.json synchronously (fast — under 5s).
    Rescoring is kicked off in a BACKGROUND THREAD so we return immediately
    and don't get killed by gunicorn's 30s timeout or Render's 512MB RAM cap.
    """
    err = check_upload_rate_limit()
    if err:
        return err
    if "resume" not in request.files:
        return jsonify({"ok": False, "error": "No file provided"}), 400
    file = request.files["resume"]
    if not file or not file.filename:
        return jsonify({"ok": False, "error": "No file provided"}), 400

    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext == "doc":
        return jsonify({"ok": False, "error": "Legacy .doc format is not supported. Please convert your resume to PDF or DOCX."}), 400
    if ext not in ("pdf", "docx"):
        return jsonify({"ok": False, "error": "Supported formats are PDF and DOCX only"}), 400

    # S6 & B9: Inspect magic bytes — reject invalid file formats
    header = file.read(4)
    file.seek(0)
    if ext == "pdf" and header != b"%PDF":
        return jsonify({"ok": False, "error": "not a valid PDF"}), 400
    elif ext == "docx" and header != b"PK\x03\x04":
        return jsonify({"ok": False, "error": "not a valid DOCX"}), 400

    import uuid as _uuid
    filename = f"{_uuid.uuid4().hex}.{ext}"
    filepath = os.path.join(UPLOAD_FOLDER, filename)
    file.save(filepath)

    try:
        profile = parse_resume_hybrid(filepath)

        # Flatten skills to list if parser returned dict
        skills = profile.get("skills", [])
        if isinstance(skills, dict):
            flat = skills.get("technical", []) + skills.get("soft", [])
            profile["skills"] = flat
            profile.setdefault("summary", {})["all_skills"] = flat

        user = _get_current_user()
        _save_active_profile(profile, user_id=user["id"])

        # ── Kick off rescoring in the BACKGROUND (don't block the response) ──
        if not _get_user_rescore_status(user["id"]).get("running"):
            threading.Thread(
                target=_rescore_all_jobs,
                args=(profile, user["id"]),
                daemon=True,
            ).start()

        return jsonify({
            "success":          True,
            "profile":          profile,
            "rescoring_started": True,
            "message":          "Resume parsed. Rescoring old jobs in background.",
        })
    except ValueError as ve:
        logger.warning(f"[upload-resume] Validation rejected: {ve}")
        return jsonify({"error": str(ve), "code": "INVALID_RESUME"}), 400
    except Exception:
        logger.exception("[upload-resume] failed")
        return jsonify({"error": "Failed to parse resume"}), 500
    finally:
        try:
            if os.path.exists(filepath):
                os.remove(filepath)
        except Exception:
            pass


@app.route("/api/rescore-status", methods=["GET"])
def get_rescore_status():
    """Frontend can poll this if it wants to show a 'rescoring X/Y' indicator."""
    user = _get_current_user()
    return jsonify(_get_user_rescore_status(user["id"]))


def _get_active_profile(user_id: int = None) -> dict:
    user = {"id": user_id, "token": None} if user_id is not None else _get_current_user()
    profile = get_user_profile(user["id"])
    if profile:
        return profile
    # One-time migration fallback ONLY for the legacy default single-user token
    if user.get("token") == "default" and os.path.exists("profile.json"):
        try:
            with open("profile.json", "r", encoding="utf-8") as f:
                legacy = json.load(f)
            if isinstance(legacy, dict) and legacy:
                save_user_profile(user["id"], legacy)
                return legacy
        except Exception as e:
            logger.warning(f"Failed to read legacy profile.json: {e}")
    return {}


def _save_active_profile(profile: dict, user_id: int = None) -> None:
    uid = user_id if user_id is not None else _get_current_user()["id"]
    save_user_profile(uid, profile)


def _overlay_user_scores(uid: int, jobs: list) -> list:
    if not jobs:
        return jobs
    qids = [str(j.get("id")) for j in jobs if j.get("id") is not None]
    qids += [str(j.get("job_id")) for j in jobs if j.get("job_id")]
    if qids:
        try:
            scores_map = get_user_job_scores_map(uid, qids)
            for j in jobs:
                us = scores_map.get(str(j.get("id"))) or scores_map.get(str(j.get("job_id")))
                if us is not None:
                    j["score"] = us["score"]
                    j["match_score"] = us["score"]
        except Exception as e:
            logger.warning("[user_scores] overlay failed: %s", e)
    return jobs


# ── Get / Clear / Demo profile ──────────────────────────────────────────────
@app.route("/api/profile", methods=["GET", "DELETE"])
def get_profile():
    uid = _get_current_user()["id"]
    if request.method == "DELETE":
        _save_active_profile({}, uid)
        return jsonify({"ok": True, "cleared": True})
    profile = _get_active_profile(uid)
    if not profile:
        return jsonify({"error": "No profile found"}), 404
    return jsonify(profile)


@app.route("/api/profile/demo", methods=["POST"])
def load_demo_profile():
    """Persist a demo profile for the current visitor so server AI/matching endpoints work."""
    uid = _get_current_user()["id"]
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not body.get("skills"):
        return jsonify({"error": "Invalid demo profile payload"}), 400
    flat_skills = [str(s)[:60] for s in flatten_skills(body.get("skills")) if s][:100]
    allowed = {
        "name": str(body.get("name") or "Demo Candidate")[:120],
        "email": str(body.get("email") or "")[:120],
        "college": str(body.get("college") or "")[:160],
        "current_course": str(body.get("current_course") or "")[:120],
        "year_of_study": str(body.get("year_of_study") or "")[:60],
        "skills": flat_skills,
        "projects": body.get("projects")[:25] if isinstance(body.get("projects"), list) else [],
        "experience": body.get("experience")[:25] if isinstance(body.get("experience"), list) else [],
        "summary": {"all_skills": flat_skills},
        "is_demo": True,
    }
    _save_active_profile(allowed, uid)
    try:
        if not _get_user_rescore_status(uid).get("running"):
            threading.Thread(target=_rescore_all_jobs, args=(allowed, uid), daemon=True).start()
    except Exception:
        pass
    return jsonify({"ok": True, "profile": allowed})


# ── Dynamic Career GPS ────────────────────────────────────────────────────────
@app.route("/api/career-gps", methods=["GET"])
def get_career_gps():
    """
    Returns dynamic, personalized career trajectory data, role paths,
    skill gaps from active jobs in DB, and a 7-day action plan.
    """
    uid = _get_current_user()["id"]
    profile = _get_active_profile(uid)
    try:
        jobs = _overlay_user_scores(uid, get_all_jobs(limit=300))
    except Exception as e:
        logger.warning(f"[CareerGPS] Failed to load jobs from DB: {e}")
        jobs = []

    data = evaluate_career_gps(profile=profile, jobs=jobs)
    return jsonify(data)


# ── Joby AI Career Copilot ───────────────────────────────────────────────────
@app.route("/api/joby-chat", methods=["POST"])
def joby_chat():
    """
    Joby AI Career Copilot endpoint.
    Accepts: { message: str, history?: list }
    Returns: { reply: str, model: str, status: 'success' }
    """
    # S7: Rate limiting
    err = check_llm_rate_limit()
    if err:
        return err

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = {}
    raw_msg = body.get("message", "")
    message = raw_msg.strip() if isinstance(raw_msg, str) else ""
    raw_history = body.get("history", [])
    history = [h for h in raw_history if isinstance(h, dict)] if isinstance(raw_history, list) else []

    if len(message) > 500:
        return jsonify({"ok": False, "error": "input too long (max 500)"}), 400

    if not message:
        return jsonify({"error": "Empty message", "status": "error"}), 400

    uid = _get_current_user()["id"]
    profile = _get_active_profile(uid)
    try:
        top_jobs = _overlay_user_scores(uid, get_top_jobs(limit=20, min_score=0.0))
        top_jobs.sort(key=lambda x: float(x.get("score") or x.get("match_score") or 0.0), reverse=True)
        top_jobs = top_jobs[:5]
    except Exception:
        top_jobs = []

    try:
        jobs = _overlay_user_scores(uid, get_all_jobs(limit=100))
    except Exception:
        jobs = []

    career_gps = evaluate_career_gps(profile=profile, jobs=jobs)
    response = generate_joby_reply(
        message=message,
        history=history,
        profile=profile,
        top_jobs=top_jobs,
        career_gps=career_gps
    )
    return jsonify(response)



# ── Smart keyword builder for personalized scraping ──────────────────────────
DOMAIN_BOOSTERS = {
    "aiml":        ["machine learning", "deep learning", "ai intern", "ml engineer"],
    "datascience": ["data science", "data analyst", "python data", "analytics intern"],
    "webdev":      ["full stack", "frontend developer", "backend developer", "react intern"],
    "devops":      ["devops", "cloud engineer", "sre intern", "kubernetes"],
    "research":    ["research intern", "quantitative research", "data research"],
    "entc":        ["embedded", "electronics intern", "iot intern", "vlsi"],
}


def _build_personalized_keywords(profile: dict, max_keywords: int = 6) -> list:
    """
    Build scraping keywords tailored to this user's resume.

    Strategy:
      1. Start with top-confidence weighted skills (if v2 parser was used)
      2. Fall back to flat skills list
      3. Add domain-specific booster terms
      4. Deduplicate and cap
    """
    keywords = []

    # 1. Weighted skills (v2) — take the highest-confidence non-generic ones
    weighted = profile.get("weighted_skills") or []
    if weighted:
        # Skip very short/generic skills that make bad search terms
        BAD_QUERY_SKILLS = {"c", "r", "go", "ai", "ml", "nlp", "cv", "git", "api", "rest", "sql", "html", "css", "ui"}
        high_conf = [
            w["skill"] for w in weighted
            if w.get("confidence", 0) >= 0.75 and w["skill"].lower() not in BAD_QUERY_SKILLS
        ]
        keywords.extend(high_conf[:4])

    # 2. Fall back to flat skills list
    if not keywords:
        flat = flatten_skills(profile.get("skills", []))
        BAD = {"c", "r", "go", "git", "api"}
        keywords = [s for s in flat if s.lower() not in BAD and len(s) >= 3][:4]

    # 3. Add domain boosters
    domain = profile.get("domain", "datascience")
    boosters = DOMAIN_BOOSTERS.get(domain, DOMAIN_BOOSTERS["datascience"])
    for b in boosters[:2]:
        if b not in keywords:
            keywords.append(b)

    # 4. Hard fallback if still empty
    if not keywords:
        keywords = ["python", "data science", "machine learning"]

    # Dedup preserving order
    seen = set()
    out = []
    for k in keywords:
        kl = k.lower()
        if kl not in seen:
            seen.add(kl)
            out.append(k)
    return out[:max_keywords]


def _pipeline_watchdog(this_run_id: str, timeout_sec: float = 600.0):
    """Watchdog thread that safely times out a specific pipeline run without killing subsequent runs."""
    time.sleep(timeout_sec)
    global pipeline_status
    if pipeline_status.get("run_id") == this_run_id and pipeline_status.get("running"):
        pipeline_status["running"]  = False
        pipeline_status["message"]  = "Pipeline timed out after 10 min — partial results saved."
        pipeline_status["progress"] = 100
        print(f"[Pipeline] Watchdog triggered for run {this_run_id} — forced completion after {timeout_sec}s")


def run_pipeline_thread(days=7):
    """
    The actual background pipeline. Scrapes all sources in parallel,
    filters, scores (match + coverage), and saves new jobs.
    Personalizes search keywords based on the user's profile.
    """
    global pipeline_status
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import time as _time
    import uuid

    run_id = str(uuid.uuid4())
    threading.Thread(target=_pipeline_watchdog, args=(run_id, 600.0), daemon=True).start()

    pipeline_status = {
        "run_id": run_id,
        "running": True,
        "stage": "loading",
        "message": "Loading profiles...",
        "progress": 5,
        "raw_found": 0,
        "accepted_count": 0,
        "new_saved": 0,
        "sources_done": 0,
        "sources_total": 0,
        "per_source": {},
        "scraper_results": {},
        "events": ["Loading candidate profiles..."],
    }
    try:
        profiles = get_all_user_profiles()
        if not profiles:
            legacy = _get_active_profile()
            profiles = [(_get_current_user()["id"], legacy)] if legacy else []
        if not profiles:
            pipeline_status = {"run_id": run_id, "running": False, "stage": "error", "message": "Upload resume first!", "progress": 0}
            return

        # Union keywords across all uploaded profiles (cap at 12)
        keywords = []
        for _uid, _p in profiles:
            for k in _build_personalized_keywords(_p, max_keywords=4):
                if k not in keywords:
                    keywords.append(k)
        keywords = keywords[:12]
        if not keywords:
            keywords = ["software engineer", "developer", "intern"]
        print(f"[Pipeline] Using personalized keywords for {len(profiles)} user(s): {keywords}")

        enable_linkedin = os.getenv("ENABLE_LINKEDIN", "1").strip().lower() not in ("0", "false", "no")
        enable_openjobs = os.getenv("ENABLE_OPENJOBS", "1").strip().lower() not in ("0", "false", "no")

        scraper_configs = [
            ("Internshala", scrape_internshala, keywords,  "internship"),
        ]
        if enable_linkedin:
            scraper_configs.append(("LinkedIn", scrape_linkedin, keywords, "job"))
        else:
            logger.info("[Pipeline] LinkedIn scraper disabled via ENABLE_LINKEDIN=0")

        scraper_configs.extend([
            ("Wellfound",   scrape_wellfound,   keywords,  "job"),
            ("Unstop",      scrape_unstop,      keywords,  "hackathon"),
            ("Devfolio",    scrape_devfolio,    keywords,  "hackathon"),
            ("HackerEarth", scrape_hackerearth, keywords,  "hackathon"),
            ("Naukri",      scrape_naukri,      keywords,  "job"),
            ("Govt",        lambda **kw: scrape_govt(), None, "internship"),
            ("PMIS",        lambda **kw: scrape_pmis(keywords=kw.get("keywords")), keywords, "internship"),
        ])
        if enable_openjobs:
            scraper_configs.append(("OpenJobs", lambda **kw: scrape_open_jobs(keywords=kw.get("keywords")), keywords, "job"))
        else:
            logger.info("[Pipeline] OpenJobs scraper disabled via ENABLE_OPENJOBS=0")

        total_sources = len(scraper_configs)
        per_source = {name: {"status": "running", "count": 0} for name, _, _, _ in scraper_configs}
        events = [f"Scraping {total_sources} platforms for: {', '.join(keywords[:3])}..."]
        pipeline_status.update({
            "stage": "scraping",
            "message": f"Scraping {total_sources} sources with: {', '.join(keywords[:3])}...",
            "progress": 15,
            "sources_total": total_sources,
            "per_source": dict(per_source),
            "events": list(events),
        })

        all_jobs = []
        scraper_results = {}
        progress_step = 40 / max(1, total_sources)

        executor = ThreadPoolExecutor(max_workers=8)
        try:
            future_to_name = {
                executor.submit(_run_scraper, name, fn, kw, jtype, days): name
                for name, fn, kw, jtype in scraper_configs
            }
            completed = 0
            try:
                for future in as_completed(future_to_name, timeout=90):
                    name = future_to_name[future]
                    try:
                        jobs = future.result()
                        cnt = len(jobs)
                        scraper_results[name] = cnt
                        per_source[name] = {"status": "done", "count": cnt}
                        all_jobs.extend(jobs)
                        events.append(f"✓ {name}: {cnt} listings")
                        print(f"[Pipeline] {name}: {cnt} jobs")
                    except Exception as e:
                        scraper_results[name] = 0
                        per_source[name] = {"status": "error", "count": 0}
                        events.append(f"✕ {name}: failed")
                        print(f"[Pipeline] {name} failed: {e}")
                    completed += 1
                    pipeline_status.update({
                        "message": f"Scraped {name} ({completed}/{total_sources}) — {len(all_jobs)} jobs found...",
                        "progress": int(15 + completed * progress_step),
                        "raw_found": len(all_jobs),
                        "sources_done": completed,
                        "per_source": dict(per_source),
                        "scraper_results": dict(scraper_results),
                        "events": events[-8:],
                    })
            except TimeoutError:
                for future, name in future_to_name.items():
                    if not future.done():
                        future.cancel()
                        scraper_results[name] = 0
                        per_source[name] = {"status": "timeout", "count": 0}
                        events.append(f"⏱ {name}: timed out")
                        print(f"[Pipeline] {name} timed out after 90s")
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        summary = " | ".join(f"{k}:{v}" for k, v in scraper_results.items())
        print(f"[Pipeline] Totals — {summary}")
        events.append(f"Filtering {len(all_jobs)} raw listings...")
        pipeline_status.update({
            "stage": "filtering",
            "message": f"Filtering {len(all_jobs)} raw jobs...",
            "progress": 62,
            "raw_found": len(all_jobs),
            "per_source": dict(per_source),
            "scraper_results": dict(scraper_results),
            "events": events[-8:],
        })
        try:
            touch_last_seen(all_jobs)
        except Exception as e:
            logger.warning("[Pipeline] touch_last_seen failed: %s", e)

        accepted, rejected = filter_jobs(all_jobs)

        # Fast deduplication by (jid, src) tuple
        seen_keys = set()
        deduped_accepted = []
        for j in accepted:
            jid = str(j.get("job_id") or j.get("id") or "")
            src = str(j.get("source") or "")
            if not jid or not src:
                continue
            key = (jid, src)
            if key not in seen_keys:
                seen_keys.add(key)
                deduped_accepted.append(j)

        unseen_accepted = filter_unseen(deduped_accepted)

        events.append(f"Scoring {len(unseen_accepted)} new matches...")
        pipeline_status.update({
            "stage": "scoring",
            "message": f"AI scoring + coverage for {len(unseen_accepted)} jobs...",
            "progress": 75,
            "accepted_count": len(deduped_accepted),
            "events": events[-8:],
        })
        primary_profile = profiles[0][1]
        result = batch_score_and_coverage(dict(primary_profile), unseen_accepted)
        scored_jobs = result if (result and isinstance(result[0], dict)) else [
            {**job, "score": round(float(s), 2)} for job, s in zip(unseen_accepted, result)
        ]

        for job in scored_jobs:
            if "score" in job and "match_score" not in job:
                job["match_score"] = job["score"]

        events.append(f"Saving {len(scored_jobs)} jobs to database...")
        pipeline_status.update({
            "stage": "saving",
            "message": "Saving to database...",
            "progress": 90,
            "events": events[-8:],
        })
        new_count = insert_jobs(scored_jobs)

        all_seen = [(str(j.get("job_id") or j.get("id")), str(j.get("source")), None) for j in scored_jobs if (j.get("job_id") or j.get("id"))]
        all_seen += [(str(j.get("job_id") or j.get("id")), str(j.get("source")), j.get("reject_reason", "filtered")) for j in rejected if (j.get("job_id") or j.get("id"))]
        mark_seen_many(all_seen)

        # Per-user scores saved to job_scores for each user profile (new jobs + recent DB jobs)
        recent_for_scoring = list(scored_jobs)
        try:
            recent_db_jobs = get_jobs_filtered(days=max(days, 14), limit=200)
            existing_jids = {str(j.get("job_id") or j.get("id")) for j in recent_for_scoring if (j.get("job_id") or j.get("id"))}
            for rj in recent_db_jobs:
                rjid = str(rj.get("job_id") or rj.get("id") or "")
                if rjid and rjid not in existing_jids:
                    existing_jids.add(rjid)
                    recent_for_scoring.append(rj)
        except Exception as e:
            logger.warning(f"[Pipeline] Failed to load recent DB jobs for user scoring: {e}")

        for uid, u_profile in profiles:
            try:
                u_scored = batch_score(u_profile, recent_for_scoring)
                score_rows = [
                    (
                        str(j.get("job_id") or j.get("id")),
                        float(j.get("match_score", j.get("score", 0))),
                        j.get("breakdown")
                    )
                    for j in u_scored
                    if (j.get("job_id") or j.get("id"))
                ]
                save_user_job_scores_batch(uid, score_rows)
            except Exception as e:
                logger.warning(f"[Pipeline] Failed to score/save for user {uid}: {e}")

        sources_with_hits = len([v for v in scraper_results.values() if v > 0])
        events.append(f"Done! {new_count} new jobs saved ({len(all_jobs)} scraped).")
        pipeline_status = {
            "run_id":          run_id,
            "running":         False,
            "stage":           "done",
            "message":         f"Done! {new_count} new jobs added from {sources_with_hits}/{total_sources} sources.",
            "progress":        100,
            "raw_found":       len(all_jobs),
            "accepted_count":  len(deduped_accepted),
            "new_saved":       new_count,
            "sources_done":    total_sources,
            "sources_total":   total_sources,
            "per_source":      per_source,
            "scraper_results": scraper_results,
            "keywords_used":   keywords,
            "events":          events[-8:],
        }
    except Exception:
        logger.exception("[Pipeline] run failed")
        pipeline_status = {"run_id": run_id, "running": False, "stage": "error", "message": "Error: pipeline failed", "progress": 0}



def _call_scraper_with_signature(fn, keywords=None, days=None):
    """Invokes scraper by inspecting its parameters beforehand to avoid masking internal TypeError bugs."""
    import inspect
    sig = inspect.signature(fn)
    params = sig.parameters
    has_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs = {}
    if "keywords" in params or has_kwargs:
        kwargs["keywords"] = keywords
    if ("days" in params or has_kwargs) and days is not None:
        kwargs["days"] = days
    return fn(**kwargs)


def _run_scraper(source_name, scraper_fn, keywords, default_job_type, days=7):
    mod = getattr(scraper_fn, "__module__", None)
    is_enabled = getattr(scraper_fn, "ENABLED", True)
    if mod and sys.modules.get(mod):
        is_enabled = getattr(sys.modules[mod], "ENABLED", is_enabled)
    if not is_enabled:
        log_scrape(source_name.lower(), "disabled", jobs_found=0, message="Scraper is disabled")
        return []

    try:
        jobs = _call_scraper_with_signature(scraper_fn, keywords=keywords, days=days)
        for j in jobs:
            j.setdefault("job_type", default_job_type)
        status = "success" if len(jobs) > 0 else "empty"
        log_scrape(source_name.lower(), status, len(jobs))
        return jobs
    except Exception as e:
        print(f"[{source_name}] scraper error: {e}")
        log_scrape(source_name.lower(), "error", message=str(e))
        return []



@app.route("/api/run-pipeline", methods=["POST"])
def run_pipeline():
    rate_err = check_pipeline_rate_limit()
    if rate_err:
        return rate_err
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return jsonify({"error": "invalid json body"}), 400
    try:
        days = safe_int(data.get("days"), default=7, lo=1, hi=90)
    except ValueError:
        return jsonify({"error": "invalid days"}), 400
    with _pipeline_lock:
        if pipeline_status.get("running"):
            return jsonify({"error": "Pipeline already running"}), 409
        pipeline_status["running"] = True
        pipeline_status["message"] = "Starting pipeline..."
        pipeline_status["progress"] = 1
    thread = threading.Thread(target=run_pipeline_thread, args=(days,), daemon=True)
    thread.start()
    return jsonify({"success": True, "message": "Pipeline started"})


@app.route("/api/pipeline-status", methods=["GET"])
def get_pipeline_status():
    with _pipeline_lock:
        safe_status = dict(pipeline_status)
    # Avoid leaking cross-tenant resume keywords to unauthenticated callers
    if not _is_admin_request() and not USER_TOKEN_RE.match(request.headers.get("X-User-Token") or ""):
        safe_status.pop("keywords_used", None)
    return jsonify(safe_status)


def is_listing_expired(j: dict) -> bool:
    """Returns True if the hackathon or internship is closed / past deadline."""
    title = (j.get("title") or "").lower()
    desc = (j.get("description") or "").lower()
    combined = f"{title} {desc}"

    closed_signals = [
        "registration closed", "registrations closed", "applications closed",
        "no longer accepting applications", "application deadline passed",
        "competition ended", "hackathon ended", "event concluded", "submission closed"
    ]
    if any(sig in combined for sig in closed_signals):
        return True

    patterns = [
        r"(?:last date|deadline|closing date|apply by|register by|ends?)[:\s]+(\d{1,2}[\s\-\/](?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-\/,]*\d{2,4})",
        r"(?:last date|deadline)[:\s]+(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{2,4})",
    ]
    for pat in patterns:
        m = re.search(pat, j.get("description") or "", re.IGNORECASE)
        if m:
            date_str = m.group(1).strip()
            for fmt in ("%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y"):
                try:
                    dt = datetime.strptime(date_str, fmt)
                    if dt.year < 2000:
                        dt = dt.replace(year=dt.year + 2000)
                    if dt < datetime.now():
                        return True
                except Exception:
                    pass
    return False


def _parse_date_to_days_ago(date_str: str) -> Optional[int]:
    if not date_str:
        return None
    s = str(date_str).strip()
    if not s:
        return None

    dt = None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        dt = None

    if dt is None:
        try:
            dt = parsedate_to_datetime(s)
        except Exception:
            dt = None

    if dt is None:
        try:
            iso_rel = parse_relative_date(s)
            if iso_rel:
                dt = datetime.fromisoformat(iso_rel.replace("Z", "+00:00"))
        except Exception:
            dt = None

    if dt is None:
        return None

    now = datetime.now(timezone.utc) if dt.tzinfo else datetime.now()
    return max(0, (now - dt).days)


def _calc_days_ago(scraped_at_str: str, fallback_str: str = "") -> int:
    parsed = _parse_date_to_days_ago(scraped_at_str)
    if parsed is not None:
        return parsed
    if fallback_str:
        parsed_fb = _parse_date_to_days_ago(fallback_str)
        if parsed_fb is not None:
            return parsed_fb
    return 0


def classify_job(j: dict) -> str:
    """
    Deterministically classifies a listing into 'hackathon', 'govt', 'internship', or 'job'.
    Eliminates false positives where private companies were tagged as govt, and full-time roles as internship.
    """
    src = (j.get("source") or "").lower()
    title = (j.get("title") or "").lower()
    company = (j.get("company") or "").lower()
    url = (j.get("url") or "").lower()
    stipend = (j.get("stipend") or "").lower()
    duration = (j.get("duration") or "").lower()
    tags = " ".join(j.get("tags", []) if isinstance(j.get("tags"), list) else []).lower()

    # 1. HACKATHONS & COMPETITIONS
    # Only classify as hackathon if title/tags contain explicit hackathon/competition terms,
    # or if sourced from Devfolio (pure hackathon platform).
    # Normal jobs and internships from Unstop/HackerEarth are routed to internship/job below.
    hackathon_keywords = [
        "hackathon", "challenge", "competition", "datathon", "ideathon",
        "buildathon", "code sprint", "ctf", "coding contest", "hiring challenge"
    ]
    has_hackathon_term = any(k in title for k in hackathon_keywords) or any(k in tags for k in hackathon_keywords)
    is_pure_hackathon_platform = "devfolio" in src

    if has_hackathon_term or is_pure_hackathon_platform:
        return "hackathon"

    # 2. REAL GOVERNMENT / PMIS
    # First priority: check official government domain in URL (.gov.in or .nic.in)
    is_govt_domain = any(d in url for d in [
        ".gov.in", ".nic.in", "pminternship.mca.gov.in", "aicte-india.org",
        "niti.gov.in", "isro.gov.in", "drdo.gov.in", "csir.res.in",
        "surge.iitk.ac.in", "spark.iitr.ac.in", "sebi.gov.in", "rbi.org.in",
        "nabard.org", "icar.org.in"
    ])

    govt_multi_word = [
        "pm internship scheme", "pminternship", "ministry of", "government of india",
        "govt of", "national career service", "dst-inspire", "niti aayog",
        "all india council for technical education", "iit kanpur", "iit roorkee",
        "iit bombay", "iit delhi", "iit madras", "iit kharagpur"
    ]
    # Short acronyms MUST match whole words with word boundaries (\b) so 'hal' doesn't match 'shalimar'
    govt_short_acronyms_pattern = r"\b(isro|drdo|aicte|csir|nabard|meity|rbi|sebi|bhel|ongc|iocl|ntpc|sail|hal|upsc|ssc|nielit|dst|c-dac|pmis)\b"

    is_govt_source = any(s in src for s in ["pmis", "niti_aayog", "mygov", "aicte", "govt_portal", "linkedin_govt"])

    comp_title = f"{company} {title}"
    has_govt_multi = any(k in comp_title for k in govt_multi_word)
    has_govt_regex = bool(re.search(govt_short_acronyms_pattern, comp_title, re.IGNORECASE))

    private_signals = [
        "pvt ltd", "pvt. ltd", "private limited", "ltd.", "llp", "inc.",
        "technologies", "consultancy", "solutions", "wedding", "elevate labs",
        "corporation private", "services pvt"
    ]
    is_private_co = any(p in company for p in private_signals)
    is_official_override = is_govt_domain or any(g in comp_title for g in [
        "government of india", "ministry of", "isro", "drdo", "aicte",
        "niti aayog", "pm internship", "pminternship", "iit kanpur", "iit roorkee"
    ])

    if (is_govt_domain or is_govt_source or has_govt_multi or has_govt_regex) and (not is_private_co or is_official_override):
        return "govt"


    # 3. INTERNSHIP vs FULL-TIME JOB
    intern_keywords = ["intern", "internship", "trainee", "apprentice", "fellow", "fellowship"]
    full_time_keywords = ["full time", "full-time", "lead", "senior", "principal", "staff engineer", "head of", "director"]

    has_intern_title = any(k in title for k in intern_keywords)
    has_full_time = any(k in title for k in full_time_keywords) or any(k in duration for k in ["full time", "full-time", "permanent"])
    has_monthly_stipend = "/month" in stipend or "/mo" in stipend or "stipend" in stipend or "unpaid" in stipend
    has_annual_lpa = "lpa" in stipend or "per annum" in stipend or "yr" in stipend

    if has_full_time and not has_intern_title:
        return "job"
    if has_intern_title:
        return "internship"
    if has_monthly_stipend and not has_annual_lpa:
        return "internship"
    if has_annual_lpa:
        return "job"
    if "month" in duration:
        return "internship"

    return "job"


# ── Jobs API ──────────────────────────────────────────────────────────────────
@app.route("/api/jobs", methods=["GET"])
def get_jobs():
    limit_param = request.args.get("limit")
    if limit_param is not None:
        try:
            limit = safe_int(limit_param, default=50, lo=1, hi=300)
        except ValueError:
            return jsonify({"error": "invalid limit"}), 400
    else:
        limit = 50

    offset_param = request.args.get("offset")
    if offset_param is not None:
        try:
            offset = safe_int(offset_param, default=0, lo=0, hi=100000)
        except ValueError:
            return jsonify({"error": "invalid offset"}), 400
    else:
        offset = 0

    sort_param = request.args.get("sort", "score")
    if sort_param not in ("score", "match", "date"):
        return jsonify({"error": "invalid sort"}), 400

    try:
        min_score = safe_int(request.args.get("min_score"), default=0, lo=0, hi=100)
    except ValueError:
        return jsonify({"error": "invalid min_score"}), 400
    source       = request.args.get("source",       "")
    search       = request.args.get("search",       "")
    hide_expired = request.args.get("hide_expired", "1") == "1"
    include_hidden = request.args.get("include_hidden", "0") == "1"
    days         = request.args.get("days",         None, type=int)
    job_type     = request.args.get("job_type",     "")

    uid = _get_current_user()["id"]

    # High-performance SQL-indexed date & score pre-filtering (bypasses heavy Python memory loops)
    fetch_limit = 1000 if (job_type or search) else max(limit or 100, 100)
    jobs = get_jobs_filtered(
        days=days,
        min_score=float(min_score or 0.0),
        source=source if source else None,
        limit=fetch_limit,
        include_hidden=include_hidden,
        user_id=uid,
    )

    saved_ids = {r["id"] for r in get_saved_jobs(uid)}
    classified_jobs = []
    for j in jobs:
        j["is_saved"] = 1 if j.get("id") in saved_ids else 0
        if "match_score" in j and "score" not in j:
            j["score"] = j["match_score"]
        j["job_type"] = classify_job(j)
        j["is_expired"] = is_listing_expired(j)
        if hide_expired and j["is_expired"]:
            continue

        # Calculate freshness
        src = (j.get("source") or "").lower()
        if "portal" in src or "static" in src or "pmis" in src:
            j["days_ago"] = 0
        else:
            j["days_ago"] = _calc_days_ago(j.get("posted_at") or "", j.get("scraped_at") or "")

        if days is not None and j["days_ago"] > days:
            continue

        classified_jobs.append(j)

    jobs = classified_jobs

    user = _get_current_user()
    profile = _get_active_profile(user["id"])
    try:
        query_ids = [str(j.get("id")) for j in jobs if j.get("id") is not None]
        query_ids += [str(j.get("job_id")) for j in jobs if j.get("job_id")]
        user_scores = get_user_job_scores_map(user["id"], query_ids)
        for j in jobs:
            us = user_scores.get(str(j.get("id"))) or user_scores.get(str(j.get("job_id")))
            if us is not None:
                j["score"] = us["score"]
                j["match_score"] = us["score"]
    except Exception as e:
        logger.warning("[api/jobs] per-user score overlay failed: %s", e)

    if job_type and job_type != "all":
        jobs = [j for j in jobs if j.get("job_type", "") == job_type]

    if min_score > 0:
        jobs = [j for j in jobs if j.get("score", 0) >= min_score]
    if source:
        jobs = [j for j in jobs if source.lower() in (j.get("source", "") or "").lower()]
    if search:
        s = search.lower()
        jobs = [j for j in jobs if s in (j.get("title",   "") or "").lower()
                                or s in (j.get("company", "") or "").lower()]

    # ── Coverage score — computed on-the-fly for active user's profile ─────
    try:
        if profile:
            profile_skills = (
                profile.get("summary", {}).get("all_skills")
                or flatten_skills(profile.get("skills", []))
            )
            if profile_skills:
                for j in jobs[:200]:
                    cov = coverage_score(profile_skills, j)
                    j["coverage_pct"]   = cov["coverage_pct"]
                    j["coverage_level"] = cov["level"]
                    j["coverage_matched"] = cov["matched"]
                    j["coverage_missing"] = cov["missing"]
    except Exception as e:
        logger.warning("[api/jobs] coverage computation failed: %s", e)

    # Coverage filter
    try:
        min_cov = safe_int(request.args.get("min_coverage"), default=0, lo=0, hi=100)
    except ValueError:
        return jsonify({"error": "invalid min_coverage"}), 400
    if min_cov > 0:
        jobs = [j for j in jobs if j.get("coverage_pct", 0) >= min_cov]

    if sort_param == "date":
        jobs.sort(key=lambda x: str(x.get("posted_at") or x.get("scraped_at", "")), reverse=True)
    else:
        feedback_rows = []
        try:
            feedback_rows = get_feedback_rows(user_id=uid)
        except Exception as e:
            logger.warning("[api/jobs] failed to load feedback rows: %s", e)

        if len(feedback_rows) >= 5:
            jobs = apply_feedback_ranking(jobs, feedback_rows)
        else:
            jobs.sort(key=lambda x: float(x.get("score") or x.get("match_score") or 0.0), reverse=True)

    if offset > 0:
        jobs = jobs[offset:]
    if limit and len(jobs) > limit:
        jobs = jobs[:limit]

    return jsonify(jobs)


@app.route("/api/jobs/<int:job_id>/coverage", methods=["GET"])
def get_job_coverage(job_id):
    """Get coverage score for a single job."""
    uid = _get_current_user()["id"]
    profile = _get_active_profile(uid)
    if not profile:
        return jsonify({"error": "No profile"}), 400
    profile_skills = (
        profile.get("summary", {}).get("all_skills")
        or flatten_skills(profile.get("skills", []))
    )
    job = get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    return jsonify(coverage_score(profile_skills, job))


@app.route("/api/job-fit-breakdown/<job_id>", methods=["GET"])
def job_fit_breakdown(job_id):
    """Returns detailed skill fit breakdown (matched vs gaps) for a single job."""
    user = _get_current_user()
    profile = _get_active_profile(user["id"])
    profile_skills = (
        profile.get("summary", {}).get("all_skills")
        or flatten_skills(profile.get("skills", []))
    )
    job = get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404

    cov = coverage_score(profile_skills, job)
    explanation = matcher_explain(profile, job)
    qids = [str(job.get("id"))] + ([str(job.get("job_id"))] if job.get("job_id") else [])
    smap = get_user_job_scores_map(user["id"], qids)
    user_sc = smap.get(str(job.get("id"))) or smap.get(str(job.get("job_id")))
    display_score = round(user_sc["score"]) if user_sc else round(job.get("match_score") or 0)
    return jsonify({
        "job_id": job.get("id"),
        "title": job.get("title"),
        "company": job.get("company"),
        "score": display_score,
        "coverage_pct": cov.get("coverage_pct", 0),
        "level": cov.get("level", "Moderate"),
        "fit_tier": cov.get("level", "Moderate Match"),
        "matched_skills": cov.get("matched", []),
        "missing_skills": cov.get("missing", []),
        "top_gap": cov.get("missing", ["None"])[0] if cov.get("missing") else None,
        "explanation": explanation
    })


@app.route("/api/generate-pitch", methods=["POST"])
def generate_pitch():
    """
    Generates a tailored 3-bullet pitch and a cold LinkedIn/email message
    matching the user's resume skills to this specific job.
    Uses fast Groq (Qwen 3.8 / GPT-OSS 20B) in ~1.2s with smart offline fallback.
    """
    # S7: Rate limiting
    err = check_llm_rate_limit()
    if err:
        return err

    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "invalid json body"}), 400
    for f in ("title", "company", "custom_role", "custom_company", "notes"):
        val = data.get(f)
        if val and isinstance(val, str) and len(val) > 500:
            return jsonify({"ok": False, "error": "input too long (max 500)"}), 400

    raw_job_id = data.get("job_id")
    job_id = raw_job_id if isinstance(raw_job_id, (int, str)) else None
    title = str(data.get("title") or data.get("custom_role") or "")
    company = str(data.get("company") or data.get("custom_company") or "")
    raw_desc = data.get("description")
    desc = raw_desc[:4000] if isinstance(raw_desc, str) else ""
    raw_tags = data.get("tags")
    tags = [str(t) for t in raw_tags[:30]] if isinstance(raw_tags, list) else []

    if job_id:
        with get_conn() as conn:
            row = conn.execute("SELECT title, company, description, tags, match_score FROM jobs WHERE id=? OR job_id=?", (job_id, str(job_id))).fetchone()
            if row:
                title = row["title"] or title
                company = row["company"] or company
                desc = row["description"] or desc
                try:
                    tags = json.loads(row["tags"]) if row["tags"] else tags
                except Exception:
                    pass

    uid = _get_current_user()["id"]
    profile = _get_active_profile(uid)
    name = profile.get("name") or "Candidate"
    skills = profile.get("skills") or []
    if isinstance(skills, dict):
        skills = skills.get("technical", []) + skills.get("soft", [])
    skills_str = ", ".join(skills[:15]) if skills else "Python, Web Development, Problem Solving"

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if groq_key:
        import requests
        prompt = f"""You are an elite tech career coach.
Candidate: {name}
Candidate Skills: {skills_str}

Target Job: {title} at {company}
Job Description: {desc[:1500]}
Required/Tagged Skills: {', '.join(tags) if isinstance(tags, list) else str(tags)}

Generate a tailored application pitch in STRICT JSON format:
{{
  "pitch_bullets": [
    "Highlight connecting candidate skill directly to job requirement",
    "Specific technical capability or project relevance",
    "Enthusiastic closing value proposition"
  ],
  "cold_message": "Under 60 words: Polite, high-impact LinkedIn connection or cold email note to the hiring manager.",
  "talking_points": ["Key topic 1", "Key topic 2"]
}}
"""
        models = ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
        headers = {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"}
        for m in models:
            try:
                res = requests.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers=headers,
                    json={
                        "model": m,
                        "messages": [
                            {"role": "system", "content": "You are a professional JSON career assistant. Output only JSON."},
                            {"role": "user", "content": prompt}
                        ],
                        "response_format": {"type": "json_object"},
                        "temperature": 0.2,
                        "max_tokens": 600
                    },
                    timeout=5
                )
                if res.status_code == 200:
                    payload = json.loads(res.json()["choices"][0]["message"]["content"])
                    return jsonify({
                        "success": True,
                        "pitch_bullets": payload.get("pitch_bullets", []),
                        "cold_message": payload.get("cold_message", ""),
                        "talking_points": payload.get("talking_points", []),
                        "model_used": m,
                        "data": payload
                    })
            except Exception:
                continue

    # Fallback if offline
    overlapping = [s for s in skills if any(s.lower() in str(t).lower() for t in tags)] or skills[:3]
    skills_mention = ", ".join(overlapping[:3]) if overlapping else "my technical background"
    fallback_data = {
        "pitch_bullets": [
            f"Strong foundation in {skills_mention} directly aligned with {title} requirements.",
            f"Demonstrated hands-on project experience solving real-world challenges at speed.",
            f"Eager to contribute immediately to {company}'s engineering objectives."
        ],
        "cold_message": f"Hi! I recently came across the {title} opening at {company}. With hands-on experience in {skills_mention}, I am confident I can add immediate value to your team. I'd love to connect and share my work!",
        "talking_points": overlapping[:2] or ["Core Software Engineering", "Problem Solving"]
    }
    return jsonify({
        "success": True,
        "pitch_bullets": fallback_data["pitch_bullets"],
        "cold_message": fallback_data["cold_message"],
        "talking_points": fallback_data["talking_points"],
        "model_used": "offline-template",
        "data": fallback_data
    })


def _csv_safe(val) -> str:
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


@app.route("/api/export-jobs-csv", methods=["GET"])
def export_jobs_csv():
    """
    Exports saved jobs or applications as a downloadable CSV spreadsheet.
    """
    import csv
    import io
    from flask import Response

    export_type = request.args.get("type", "saved")  # 'saved' | 'tracker' | 'all'
    if export_type not in ("saved", "tracker", "all"):
        return jsonify({"error": "invalid export type"}), 400
    output = io.StringIO()
    writer = csv.writer(output)
    uid = _get_current_user()["id"]

    if export_type == "tracker":
        writer.writerow(["ID", "Company", "Role", "Stage", "Applied Date", "Notes", "Job URL"])
        with get_conn() as conn:
            rows = conn.execute("SELECT id, company, role, stage, applied_at, note, url FROM app_tracker WHERE user_id=? ORDER BY id DESC", (uid,)).fetchall()
            for r in rows:
                writer.writerow([r["id"], _csv_safe(r["company"]), _csv_safe(r["role"]), _csv_safe(r["stage"]), _csv_safe(r["applied_at"]), _csv_safe(r["note"] or ""), _csv_safe(r["url"] or "")])
        filename = "JobSearchy_Applications_Tracker.csv"
    else:
        writer.writerow(["Title", "Company", "Location", "Match Score (%)", "Source", "Duration", "Stipend", "URL", "Date Scraped"])
        if export_type == "saved":
            rows = get_saved_jobs(user_id=uid)
        else:
            rows = _overlay_user_scores(uid, get_jobs_filtered(user_id=uid, limit=500))
        for r in rows:
            writer.writerow([_csv_safe(r["title"]), _csv_safe(r["company"] or ""), _csv_safe(r["location"] or ""), round(r.get("score") or r.get("match_score") or 0), _csv_safe(r["source"]), _csv_safe(r["duration"] or ""), _csv_safe(r["stipend"] or ""), _csv_safe(r["url"]), _csv_safe(r["scraped_at"] or "")])
        filename = f"JobSearchy_{export_type.capitalize()}_Jobs.csv"

    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@app.route("/api/jobs/top", methods=["GET"])
def get_top():
    try:
        limit = safe_int(request.args.get("limit"), default=20, lo=1, hi=100)
    except ValueError:
        return jsonify({"error": "invalid limit"}), 400
    uid = _get_current_user()["id"]
    jobs = get_top_jobs(limit=limit)
    saved_ids = {r["id"] for r in get_saved_jobs(uid)}
    query_ids = [str(j.get("id")) for j in jobs if j.get("id") is not None]
    query_ids += [str(j.get("job_id")) for j in jobs if j.get("job_id")]
    try:
        user_scores = get_user_job_scores_map(uid, query_ids)
        for j in jobs:
            us = user_scores.get(str(j.get("id"))) or user_scores.get(str(j.get("job_id")))
            if us is not None:
                j["score"] = us["score"]
                j["match_score"] = us["score"]
    except Exception as e:
        logger.warning("[api/jobs/top] per-user score overlay failed: %s", e)
    for j in jobs:
        j["is_saved"] = 1 if j.get("id") in saved_ids else 0
    jobs.sort(key=lambda x: float(x.get("score") or x.get("match_score") or 0.0), reverse=True)
    return jsonify(jobs)


@app.route("/api/jobs/saved", methods=["GET"])
def get_saved():
    uid = _get_current_user()["id"]
    return jsonify(get_saved_jobs(uid))


@app.route("/api/jobs/<int:job_id>/save", methods=["POST"])
def save_job(job_id):
    job = get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    uid = _get_current_user()["id"]
    new = toggle_saved(job_id, uid)
    return jsonify({"success": True, "saved": new})


@app.route("/api/jobs/<job_id>/hide", methods=["POST"])
def hide_job(job_id):
    job = get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    uid = _get_current_user()["id"]
    record_feedback(str(job["id"]), "hide", uid)
    return jsonify({"success": True, "hidden": True, "job_id": job["id"]})


@app.route("/api/jobs/<job_id>/unhide", methods=["POST"])
def unhide_job_route(job_id):
    job = get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    uid = _get_current_user()["id"]
    unhide_job(str(job["id"]), uid)
    if job.get("job_id"):
        unhide_job(str(job["job_id"]), uid)
    return jsonify({"success": True, "hidden": False, "job_id": job["id"]})



# ── Stats API ─────────────────────────────────────────────────────────────────
@app.route("/api/stats", methods=["GET"])
def get_statistics():
    uid = _get_current_user()["id"]
    return jsonify(get_stats(user_id=uid))


def _get_digest_jobs(uid: int, days: Optional[int] = None, limit: int = 25) -> list:
    """Fetch fresh, high-signal, per-user scored jobs for email digest and PDF export."""
    days_val = int(days) if days is not None else None

    def _filter_fresh(raw_jobs: list, max_days: Optional[int]) -> list:
        out = []
        for j in raw_jobs:
            if is_listing_expired(j):
                continue
            src = (j.get("source") or "").lower()
            if "portal" in src or "static" in src or "pmis" in src:
                j["days_ago"] = 0
            else:
                j["days_ago"] = _calc_days_ago(j.get("posted_at") or "", j.get("scraped_at") or "")
            if max_days is not None and j["days_ago"] > max_days:
                continue
            out.append(j)
        return out

    jobs = _filter_fresh(get_jobs_filtered(days=days_val, limit=300, user_id=uid), days_val)
    if not jobs and days_val is not None:
        jobs = _filter_fresh(get_jobs_filtered(days=30, limit=150, user_id=uid), 30)
    if not jobs:
        jobs = _filter_fresh(get_top_jobs(limit=50), None)

    query_ids = [str(j.get("id")) for j in jobs if j.get("id") is not None]
    query_ids += [str(j.get("job_id")) for j in jobs if j.get("job_id")]
    if query_ids:
        try:
            user_scores = get_user_job_scores_map(uid, query_ids)
            for j in jobs:
                us = user_scores.get(str(j.get("id"))) or user_scores.get(str(j.get("job_id")))
                if us is not None:
                    j["score"] = us["score"]
                    j["match_score"] = us["score"]
        except Exception as e:
            logger.warning("[digest] per-user score overlay failed: %s", e)

    strong = [j for j in jobs if float(j.get("score") or j.get("match_score") or 0.0) >= 35.0]
    if len(strong) >= 8:
        jobs = strong
    else:
        moderate = [j for j in jobs if float(j.get("score") or j.get("match_score") or 0.0) >= 25.0]
        if len(moderate) >= 5:
            jobs = moderate

    jobs.sort(
        key=lambda x: (float(x.get("score") or x.get("match_score") or 0.0), -int(x.get("days_ago", 0))),
        reverse=True,
    )
    jobs = jobs[:limit]

    try:
        profile = _get_active_profile(uid)
        if profile:
            profile_skills = (
                profile.get("summary", {}).get("all_skills")
                or flatten_skills(profile.get("skills", []))
            )
            if profile_skills:
                for j in jobs:
                    cov = coverage_score(profile_skills, j)
                    j["coverage_matched"] = cov.get("matched", [])
    except Exception as e:
        logger.warning("[digest] coverage enrichment failed: %s", e)

    return jobs


# ── Send email digest ─────────────────────────────────────────────────────────
@app.route("/api/send-digest", methods=["POST"])
def send_digest():
    # S1 Rate Limit: Maximum 3 calls per hour per IP (prevents token-rotation bypass)
    uid = _get_current_user()["id"]
    rate_key = request.remote_addr or "unknown"
    now = time.time()
    with _digest_lock:
        if len(_digest_call_timestamps) > 2000:
            stale = [k for k, ts in _digest_call_timestamps.items() if not ts or (now - ts[-1] >= 3600)]
            for k in stale:
                del _digest_call_timestamps[k]
        bucket = [t for t in _digest_call_timestamps.get(rate_key, []) if now - t < 3600]
        if len(bucket) >= 3:
            _digest_call_timestamps[rate_key] = bucket
            return jsonify({"ok": False, "error": "rate limit exceeded: max 3 calls per hour"}), 429
        bucket.append(now)
        _digest_call_timestamps[rate_key] = bucket

    try:
        data = request.get_json(silent=True) or {}
        if not isinstance(data, dict):
            data = {}
        days = data.get("days", None)
        days_val = None
        if days is not None and str(days).strip() != "":
            try:
                days_val = int(days)
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Invalid days parameter"}), 400
        jobs = _get_digest_jobs(uid, days=days_val, limit=25)

        profile_data = _get_active_profile(uid)

        user_name  = profile_data.get("name", "there")
        all_skills = profile_data.get("summary", {}).get("all_skills", []) or \
                     flatten_skills(profile_data.get("skills", []))

        # Admin requests with DIGEST_TO configured use DIGEST_TO; normal visitors send to their entered/resume email.
        env_digest_to = os.environ.get("DIGEST_TO") or os.environ.get("MAIL_TO", "")
        if _is_admin_request() and env_digest_to:
            to_email = env_digest_to
        else:
            body_email = str(data.get("email", "")).strip()
            profile_email = str(profile_data.get("email", "")).strip()
            to_email = (body_email if "@" in body_email else "") or (profile_email if "@" in profile_email else "") or env_digest_to

        if not to_email or "@" not in to_email:
            return jsonify({"ok": False, "error": "Please enter a valid email address"}), 400

        # Basic email format validation
        if "\r" in to_email or "\n" in to_email or " " in to_email:
            return jsonify({"ok": False, "error": "Invalid email address"}), 400

        result = send_daily_digest(
            jobs,
            recipient_email=to_email,
            user_name=user_name,
            all_skills=all_skills,
        )
        if isinstance(result, dict):
            if result.get("ok"):
                return jsonify({"ok": True, "success": True, "sent": result.get("sent", len(jobs)), "message": f"Email digest sent to {to_email}!"})
            else:
                reason = result.get("reason", "no jobs to send")
                err_msg = "No jobs to send" if reason == "no jobs" else "send failed"
                status_code = 400 if reason == "no jobs" else 500
                logger.error("[send-digest] Delivery failed from send_daily_digest: %s", reason)
                return jsonify({"ok": False, "error": err_msg, "reason": reason}), status_code
        elif result:
            return jsonify({"ok": True, "success": True, "message": f"Email digest sent to {to_email}!"})
        else:
            logger.error("[send-digest] Delivery failed from send_daily_digest")
            return jsonify({"ok": False, "error": "send failed"}), 500
    except Exception as e:
        logger.exception("[send-digest] failed: %s", e)
        return jsonify({"ok": False, "error": "send failed"}), 500


# ── PDF Digest Export ─────────────────────────────────────────────────────────
@app.route("/api/export-digest-pdf", methods=["GET"])
def export_digest_pdf():
    """Generate a professional PDF digest of top job matches."""
    try:
        from utils.pdf_generator import generate_digest_pdf

        uid = _get_current_user()["id"]
        days_param = request.args.get("days")
        days_val = None
        if days_param is not None:
            try:
                days_val = int(days_param)
            except ValueError:
                days_val = None
        jobs = _get_digest_jobs(uid, days=days_val, limit=25)

        profile_data = _get_active_profile(uid) or {}
        user_name = profile_data.get("name", "there")
        all_skills = profile_data.get("summary", {}).get("all_skills", []) or \
                     flatten_skills(profile_data.get("skills", []))

        pdf_bytes = generate_digest_pdf(
            jobs=jobs,
            user_name=user_name,
            all_skills=all_skills,
        )

        import io
        name_parts = str(user_name or "").strip().split()
        first_name = re.sub(r"[^A-Za-z0-9_-]", "", name_parts[0]) if name_parts and str(user_name).strip() != "there" else "JobSearchy"
        first_name = first_name or "JobSearchy"
        filename = f"JobSearchy_{first_name}_Digest.pdf"

        return send_file(
            io.BytesIO(pdf_bytes),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=filename,
        )
    except Exception as e:
        logger.exception("[export-digest-pdf] failed: %s", e)
        return jsonify({"ok": False, "error": "PDF generation failed"}), 500


# ── Application Tracker API ───────────────────────────────────────────────────
@app.route("/api/tracker", methods=["GET"])
def get_tracker():
    uid = _get_current_user()["id"]
    return jsonify(get_tracker_entries(uid))

@app.route("/api/tracker", methods=["POST"])
def create_tracker():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "invalid json body"}), 400
    company = data.get("company")
    role = data.get("role")
    if not isinstance(company, str) or not company.strip() or not isinstance(role, str) or not role.strip():
        return jsonify({"error": "company and role required"}), 400
    raw_url = data.get("url")
    raw_url = raw_url.strip() if isinstance(raw_url, str) else ""
    safe_tracker_url = raw_url if raw_url.lower().startswith(("http://", "https://")) else ""
    stage = data.get("stage") if isinstance(data.get("stage"), str) and data.get("stage").strip() else "Applied"
    note = data.get("note") if isinstance(data.get("note"), str) else ""
    uid = _get_current_user()["id"]
    entry_id = add_tracker_entry(
        company=company.strip()[:200], role=role.strip()[:200],
        user_id=uid,
        url=safe_tracker_url, stage=stage.strip()[:50],
        note=note[:1000]
    )
    return jsonify({"success": True, "id": entry_id})

@app.route("/api/tracker/<int:entry_id>", methods=["PATCH"])
def update_tracker(entry_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "invalid json body"}), 400
    stage = data.get("stage")
    if not isinstance(stage, str) or not stage.strip():
        return jsonify({"error": "stage required"}), 400
    uid = _get_current_user()["id"]
    ok = update_tracker_stage(entry_id, stage.strip()[:50], uid)
    if not ok:
        return jsonify({"error": "not found"}), 404
    return jsonify({"success": True})

@app.route("/api/tracker/<int:entry_id>", methods=["DELETE"])
def delete_tracker(entry_id):
    uid = _get_current_user()["id"]
    ok = delete_tracker_entry(entry_id, uid)
    if not ok:
        return jsonify({"error": "not found"}), 404
    return jsonify({"success": True})


# ── WhatsApp share ────────────────────────────────────────────────────────────
@app.route("/api/whatsapp-share", methods=["POST"])
def whatsapp_share():
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return jsonify({"error": "invalid json body"}), 400
    raw_phone = data.get("phone")
    phone = str(raw_phone).strip().replace(" ", "").replace("-", "") if raw_phone is not None else ""
    if phone and not re.match(r"^\+?\d{7,15}$", phone):
        return jsonify({"error": "invalid phone number"}), 400
    uid = _get_current_user()["id"]
    jobs = _get_digest_jobs(uid, days=7, limit=5)
    if not jobs:
        return jsonify({"error": "No top jobs to share"}), 400

    lines = ["🔍 *JobSearchy — Your Top Job Matches*\n"]
    for i, j in enumerate(jobs, 1):
        score = float(j.get("score") or j.get("match_score") or 0)
        lines.append(
            f"*{i}. {j.get('title','?')}*\n"
            f"🏢 {j.get('company','?')} | 📍 {j.get('location','?')}\n"
            f"💯 Match: {score:.0f}/100\n"
            f"🔗 {j.get('url','')}\n"
        )
    lines.append("_Sent by JobSearchy — AI Job Discovery_")
    text = "\n".join(lines)

    import urllib.parse
    encoded = urllib.parse.quote(text)
    wa_url  = f"https://wa.me/{phone}?text={encoded}" if phone else f"https://wa.me/?text={encoded}"
    return jsonify({"success": True, "url": wa_url})


# ── Pipeline reset ────────────────────────────────────────────────────────────
@app.route("/api/pipeline-reset", methods=["POST"])
def pipeline_reset():
    # S3 Security Guard: Require admin token
    err = require_admin()
    if err:
        return err
    global pipeline_status
    with _pipeline_lock:
        pipeline_status = {"running": False, "message": "Reset by user.", "progress": 0}
    return jsonify({"success": True})


# ── AI Skill Content API (Gemini-powered) ─────────────────────────────────────
@app.route("/api/skill-content", methods=["GET"])
def skill_content():
    """
    Get AI-generated content for a skill.
    Query params:
      skill        — the skill name (required)
      content_type — 'flashcard' | 'deep_dive' | 'gap_reason' (default: flashcard)
    Response is cached in SQLite — same skill only costs 1 API call globally.
    """
    # S7: Rate limiting
    err = check_llm_rate_limit()
    if err:
        return err

    skill = (request.args.get("skill") or "").strip()
    content_type = request.args.get("content_type", "flashcard")
    if len(skill) > 500:
        return jsonify({"ok": False, "error": "input too long (max 500)"}), 400
    if not skill:
        return jsonify({"error": "skill query param required"}), 400
    if not GEMINI_ENABLED:
        return jsonify({"error": "Gemini helper not available"}), 503

    content = get_skill_content(skill, content_type)
    if content is None:
        return jsonify({"error": "Could not generate content"}), 500
    return jsonify({"skill": skill, "content_type": content_type, "content": content})


@app.route("/api/flashcards-for-profile", methods=["GET"])
def flashcards_for_profile():
    """
    Returns flashcards for every skill in the user's profile.
    Each flashcard is cached, so repeat calls are instant and free.
    """
    err = check_llm_rate_limit()
    if err:
        return err
    uid = _get_current_user()["id"]
    profile = _get_active_profile(uid)
    if not profile:
        return jsonify({"error": "No profile. Upload resume first."}), 400
    if not GEMINI_ENABLED:
        return jsonify({"error": "Gemini helper not available"}), 503

    skills = flatten_skills(profile.get("skills", []))
    try:
        limit = safe_int(request.args.get("limit"), default=15, lo=1, hi=20)
    except ValueError:
        limit = 15
    skills = skills[:limit]

    cards = []
    for s in skills:
        content = get_skill_content(s, "flashcard")
        if content:
            cards.append({"skill": s, "card": content})
    return jsonify({"cards": cards, "total": len(cards)})


# ── Score explainer ──────────────────────────────────────────────────────────
@app.route("/api/explain-score/<int:job_id>", methods=["GET"])
def explain_job_score(job_id):
    """
    Returns a detailed breakdown of why a specific job got its match score,
    plus an AI-generated plain-English explanation.
    """
    err = check_llm_rate_limit()
    if err:
        return err
    user = _get_current_user()
    profile = _get_active_profile(user["id"])
    if not profile:
        return jsonify({"error": "No profile"}), 400

    job = get_job_by_id(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404

    details = matcher_explain(profile, job)
    qids = [str(job.get("id"))] + ([str(job.get("job_id"))] if job.get("job_id") else [])
    smap = get_user_job_scores_map(user["id"], qids)
    user_sc = smap.get(str(job.get("id"))) or smap.get(str(job.get("job_id")))
    if user_sc:
        details["total_score"] = round(user_sc["score"])

    prose = None
    if GEMINI_ENABLED:
        prose = explain_score_prose(
            details["total_score"],
            job.get("title", ""),
            job.get("company", ""),
            details["matched_skills"],
            details["missing_skills"],
        )
    details["ai_explanation"] = prose or ""
    details["job"] = {
        "id": job.get("id"),
        "title": job.get("title"),
        "company": job.get("company"),
        "url": job.get("url"),
        "source": job.get("source"),
    }
    return jsonify(details)


# ── Manual profile editing ───────────────────────────────────────────────────
@app.route("/api/profile/update", methods=["POST"])
def update_profile():
    """
    Update fields of the user's DB profile (add/remove skills, edit name, college, etc.).
    Body: {field: value, field2: value2}. Only whitelisted fields can be changed.
    Triggers a background rescore on skill changes.
    """
    user = _get_current_user()
    profile = _get_active_profile(user["id"])
    if not profile:
        return jsonify({"error": "No profile to edit. Upload a resume first."}), 400

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON object"}), 400
    ALLOWED_FIELDS = {"name", "email", "phone", "college", "current_course",
                      "year_of_study", "skills", "projects", "experience",
                      "certifications", "education"}
    updates = {k: v for k, v in data.items() if k in ALLOWED_FIELDS}
    if not updates:
        return jsonify({"error": "No valid fields to update."}), 400

    profile.update(updates)

    # Keep summary.all_skills in sync if skills changed
    if "skills" in updates:
        skills_list = [str(s)[:60] for s in flatten_skills(updates["skills"]) if s][:100]
        profile["skills"] = skills_list
        profile.setdefault("summary", {})["all_skills"] = skills_list

    _save_active_profile(profile, user_id=user["id"])

    # Kick off background rescore if skills changed
    if "skills" in updates and not _get_user_rescore_status(user["id"]).get("running"):
        threading.Thread(target=_rescore_all_jobs, args=(profile, user["id"]), daemon=True).start()

    return jsonify({"success": True, "profile": profile, "rescoring": "skills" in updates})


@app.route("/api/profile/add-skill", methods=["POST"])
def add_skill():
    """Adds a single skill to the user's profile."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON object"}), 400
    raw_skill = data.get("skill")
    new_skill = raw_skill.strip().lower()[:60] if isinstance(raw_skill, str) else ""
    if not new_skill:
        return jsonify({"error": "skill required"}), 400

    user = _get_current_user()
    profile = _get_active_profile(user["id"])
    if not profile:
        return jsonify({"error": "No profile"}), 400

    skills = flatten_skills(profile.get("skills", []))
    if new_skill in [s.lower() for s in skills]:
        return jsonify({"error": "Skill already exists", "skills": skills}), 400

    skills.append(new_skill)
    profile["skills"] = skills
    profile.setdefault("summary", {})["all_skills"] = skills

    _save_active_profile(profile, user_id=user["id"])

    if not _get_user_rescore_status(user["id"]).get("running"):
        threading.Thread(target=_rescore_all_jobs, args=(profile, user["id"]), daemon=True).start()

    return jsonify({"success": True, "skills": skills, "rescoring": True})


@app.route("/api/profile/remove-skill", methods=["POST"])
def remove_skill():
    """Removes a single skill from the user's profile."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON object"}), 400
    raw_skill = data.get("skill")
    skill_to_remove = raw_skill.strip().lower() if isinstance(raw_skill, str) else ""
    if not skill_to_remove:
        return jsonify({"error": "skill required"}), 400

    user = _get_current_user()
    profile = _get_active_profile(user["id"])
    if not profile:
        return jsonify({"error": "No profile"}), 400

    skills = flatten_skills(profile.get("skills", []))
    filtered = [s for s in skills if s.lower() != skill_to_remove]
    if len(filtered) == len(skills):
        return jsonify({"error": "Skill not found", "skills": skills}), 404

    profile["skills"] = filtered
    profile.setdefault("summary", {})["all_skills"] = filtered

    _save_active_profile(profile, user_id=user["id"])

    if not _get_user_rescore_status(user["id"]).get("running"):
        threading.Thread(target=_rescore_all_jobs, args=(profile, user["id"]), daemon=True).start()

    return jsonify({"success": True, "skills": filtered, "rescoring": True})


# ── User interaction tracking (for preference learning) ──────────────────────
def _init_interactions_table():
    """Table is now created in init_db(). Kept as no-op pass for compatibility."""
    pass


# Init on import (safe — idempotent)
try:
    _init_interactions_table()
except Exception as e:
    logger.warning(f"[init] Could not create interactions table: {e}")


@app.route("/api/track-interaction", methods=["POST"])
def track_interaction():
    """
    Record a user action on a job. Used later to learn preferences.
    Body: {job_id: int, action: 'view'|'click'|'save'|'apply'|'hide'}
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON object"}), 400
    raw_job_id = data.get("job_id")
    raw_action = data.get("action")
    action = raw_action.strip().lower() if isinstance(raw_action, str) else ""
    try:
        job_id_int = int(raw_job_id)
    except (TypeError, ValueError):
        return jsonify({"error": "valid numeric job_id and action required"}), 400
    if job_id_int <= 0 or action not in {"view", "click", "save", "apply", "hide"}:
        return jsonify({"error": "job_id and valid action required"}), 400

    uid = _get_current_user()["id"]
    try:
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user_interactions (job_id, action, ts, user_id) VALUES (?, ?, ?, ?)",
                (job_id_int, action, time.time(), uid),
            )
        return jsonify({"success": True})
    except Exception:
        logger.exception("[track-interaction] failed")
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/interaction-stats", methods=["GET"])
def interaction_stats():
    """Returns counts of each interaction type for current user."""
    uid = _get_current_user()["id"]
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT action, COUNT(*) FROM user_interactions WHERE user_id=? GROUP BY action",
                (uid,)
            ).fetchall()
            return jsonify({row[0]: row[1] for row in rows})
    except Exception:
        logger.exception("[interaction-stats] failed")
        return jsonify({"error": "Internal server error"}), 500


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    port = int(os.environ.get("PORT", 5000))
    debug_mode = os.environ.get("FLASK_DEBUG") == "1"
    print(f"[JobSearchy] Server starting at http://127.0.0.1:{port} (debug={debug_mode})")
    print("[JobSearchy] Supported Resume Formats: PDF, DOCX, DOC")
    app.run(debug=debug_mode, host="127.0.0.1", port=port)
