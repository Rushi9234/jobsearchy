"""
build_hardening_pdf.py — Generates JobSearchy Production Hardening & Architecture Master Guide PDF
"""

import sys
import os
from fpdf import FPDF


def safe_txt(text: str) -> str:
    if not text:
        return ""
    replacements = {
        "\u2014": "--",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "*",
        "\u00b7": "*",
        "\u2192": "->",
        "\u2264": "<=",
        "\u2265": ">=",
        "\u2026": "...",
        "\u00a0": " ",
        "₹": "Rs. ",
    }
    for orig, repl in replacements.items():
        text = text.replace(orig, repl)
    return text.encode("latin-1", "replace").decode("latin-1")


class HardeningReportPDF(FPDF):
    def __init__(self):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.set_auto_page_break(auto=True, margin=16)
        self.set_margins(16, 16, 16)

    def cell(self, *args, **kwargs):
        if "text" in kwargs and isinstance(kwargs["text"], str):
            kwargs["text"] = safe_txt(kwargs["text"])
        elif len(args) >= 3 and isinstance(args[2], str):
            args = list(args)
            args[2] = safe_txt(args[2])
            args = tuple(args)
        return super().cell(*args, **kwargs)

    def multi_cell(self, *args, **kwargs):
        if "text" in kwargs and isinstance(kwargs["text"], str):
            kwargs["text"] = safe_txt(kwargs["text"])
        elif len(args) >= 3 and isinstance(args[2], str):
            args = list(args)
            args[2] = safe_txt(args[2])
            args = tuple(args)
        return super().multi_cell(*args, **kwargs)

    def header(self):
        if self.page_no() > 1:
            self.set_font("helvetica", "B", 8)
            self.set_text_color(100, 116, 139) # slate-500
            self.cell(0, 6, "JobSearchy Enterprise Production Hardening & Architecture Guide", align="L")
            self.set_font("helvetica", "I", 8)
            self.cell(0, 6, f"Phase Execution Manual - Page {self.page_no()}", align="R", new_x="LMARGIN", new_y="NEXT")
            self.set_draw_color(226, 232, 240)
            self.set_line_width(0.3)
            self.line(16, 22, 194, 22)
            self.ln(3)

    def footer(self):
        self.set_y(-12)
        self.set_font("helvetica", "", 8)
        self.set_text_color(148, 163, 184)
        self.cell(0, 5, "Confidential & Proprietary * Master Technical Blueprint for JobSearchy * @rushi", align="C")

    def chapter_title(self, num_str, title_str, color=(15, 23, 42)):
        self.set_font("helvetica", "B", 13)
        self.set_text_color(*color)
        self.cell(0, 7, f"{num_str}  {title_str}", new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(79, 70, 229)
        self.set_line_width(0.7)
        self.line(self.get_x(), self.get_y(), self.get_x() + 45, self.get_y())
        self.ln(2.5)

    def item_card(self, item_id, title, file_target, problem, fix_desc, done_when):
        # Prevent page breaks inside cards
        if self.get_y() > 230:
            self.add_page()
            
        start_y = self.get_y()
        self.ln(1.5)
        
        # Color accent based on phase
        if item_id.startswith("S"):
            accent_col = (220, 38, 38) # Red
        elif item_id.startswith("B"):
            accent_col = (217, 119, 6) # Amber
        elif item_id.startswith("M"):
            accent_col = (79, 70, 229) # Indigo
        elif item_id.startswith("D"):
            accent_col = (13, 148, 136) # Teal
        elif item_id.startswith("F"):
            accent_col = (14, 165, 233) # Sky
        else:
            accent_col = (100, 116, 139) # Slate

        # Header line: ID + Title + Target
        self.set_x(20)
        self.set_font("helvetica", "B", 9.5)
        self.set_text_color(*accent_col)
        self.cell(14, 4.5, f"[{item_id}]", align="L")
        self.set_text_color(15, 23, 42)
        self.cell(110, 4.5, title[:65], align="L")
        self.set_font("helvetica", "I", 7.5)
        self.set_text_color(100, 116, 139)
        self.cell(48, 4.5, f"Target: {file_target[:28]}", align="R", new_x="LMARGIN", new_y="NEXT")
        self.ln(0.5)

        # Problem
        self.set_x(20)
        self.set_font("helvetica", "B", 7.5)
        self.set_text_color(185, 28, 28)
        self.cell(15, 3.8, "Problem:", align="L")
        self.set_font("helvetica", "", 7.5)
        self.set_text_color(51, 65, 85)
        self.multi_cell(157, 3.8, problem)

        # Enterprise Fix
        self.set_x(20)
        self.set_font("helvetica", "B", 7.5)
        self.set_text_color(16, 185, 129)
        self.cell(15, 3.8, "Fix:", align="L")
        self.set_font("helvetica", "", 7.5)
        self.set_text_color(51, 65, 85)
        self.multi_cell(157, 3.8, fix_desc)

        # Done When
        self.set_x(20)
        self.set_font("helvetica", "B", 7.5)
        self.set_text_color(79, 70, 229)
        self.cell(18, 3.8, "Done When:", align="L")
        self.set_font("helvetica", "I", 7.5)
        self.set_text_color(71, 85, 105)
        self.multi_cell(154, 3.8, done_when)

        end_y = self.get_y() + 1.5
        card_h = end_y - start_y

        # Draw card container
        self.set_draw_color(226, 232, 240)
        self.set_line_width(0.3)
        self.rect(16, start_y, 178, card_h, style="D")
        
        # Draw left accent bar
        self.set_fill_color(*accent_col)
        self.rect(16, start_y, 2.2, card_h, style="F")

        self.set_y(end_y)
        self.ln(1.5)


def generate_pdf():
    pdf = HardeningReportPDF()
    
    # ── PAGE 1: TITLE & EXECUTIVE AUDIT VERDICT ──────────────────────────────
    pdf.add_page()
    pdf.ln(4)
    
    # Badge
    pdf.set_fill_color(238, 242, 255)
    pdf.set_text_color(67, 56, 202)
    pdf.set_font("helvetica", "B", 8.5)
    pdf.cell(58, 6, "  ENTERPRISE ARCHITECTURE REPORT  ", fill=True, align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2.5)
    
    # Title
    pdf.set_font("helvetica", "B", 20)
    pdf.set_text_color(15, 23, 42)
    pdf.multi_cell(0, 8.5, "JobSearchy: Production Hardening, Security & Engineering Master Roadmap")
    pdf.ln(1.5)
    
    # Subtitle
    pdf.set_font("helvetica", "", 9.5)
    pdf.set_text_color(71, 85, 105)
    pdf.multi_cell(0, 4.8, "A 49-item step-by-step technical hardening blueprint auditing security, ingestion, multi-tenancy, ranking metrics, and anti-abuse protocols against LinkedIn, Indeed & Naukri standards.")
    pdf.ln(3)
    
    # Meta box
    pdf.set_draw_color(203, 213, 225)
    pdf.set_fill_color(241, 245, 249)
    pdf.rect(16, pdf.get_y(), 178, 17, style="FD")
    pdf.set_xy(20, pdf.get_y() + 2.5)
    pdf.set_font("helvetica", "B", 8)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(42, 4, "Author: Senior Staff AI Architect")
    pdf.cell(56, 4, "Codebase: d:\\searchy (Flask + React)")
    pdf.cell(50, 4, "Target Branch: main", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(20)
    pdf.cell(42, 4, "Audit Scope: 49 Verified Fixes")
    pdf.cell(56, 4, "Cloud Engine: Render + Turso LibSQL")
    pdf.cell(50, 4, "Test Suite: 72/72 Passing Baseline", new_x="LMARGIN", new_y="NEXT")
    pdf.set_y(pdf.get_y() + 5.5)
    pdf.ln(3)

    # Executive Verdict
    pdf.chapter_title("1.", "Executive Audit Verdict on Claude's 49-Item Checklist")
    pdf.set_font("helvetica", "", 8.5)
    pdf.set_text_color(51, 65, 85)
    verdict_text = (
        "We executed an exhaustive, line-by-line verification across all files in d:\\searchy. "
        "Verdict: Claude's 49-item checklist is 100% genuine, remarkably accurate, and pinpoints real, verifiable bugs.\n\n"
        "Key highlights confirmed in code:\n"
        "1. Open Email Relay (S1): /api/send-digest takes any 'email' in request body and sends mail via your Resend/SMTP account.\n"
        "2. Public PII & State Overwrite (S2/D9): profile.json is a single file on disk; every upload overwrites the previous candidate's personal data.\n"
        "3. Debug Console on 0.0.0.0 (S4): web_portal.py explicitly boots app.run(debug=True, host='0.0.0.0') opening arbitrary code execution.\n"
        "4. Unbounded Uploads (S6): No MAX_CONTENT_LENGTH, allowing 1GB uploads to trigger instant 512MB RAM OOM crashes on Render.\n"
        "5. Broken Turso Exception Handling (B1): db.py:35 yield conn inside try/except swallows caller exceptions and triggers generator crashes.\n"
        "6. Non-Deterministic Devfolio Hashes (B4): scrapers/devfolio_scraper.py uses hash(title) which changes across Python processes, preventing deduplication.\n"
        "7. Scraper Watchdog Race Condition (B5): 600s timer kills new runs because it lacks a unique run_id."
    )
    pdf.multi_cell(0, 4.3, verdict_text)

    # ── PAGE 2: COMPARATIVE MATRIX ───────────────────────────────────────────
    pdf.add_page()
    pdf.chapter_title("2.", "Architectural Comparison: JobSearchy vs. The Giants")
    pdf.set_font("helvetica", "", 8.5)
    pdf.set_text_color(51, 65, 85)
    comp_text = (
        "Big-tech platforms like Indeed, LinkedIn, and Naukri operate on hardened, multi-tier architectures. "
        "Here is where JobSearchy currently stands and what each phase will transform:"
    )
    pdf.multi_cell(0, 4.5, comp_text)
    pdf.ln(3)

    # Table Header
    pdf.set_fill_color(30, 41, 59)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("helvetica", "B", 8)
    pdf.cell(38, 6.5, " Architectural Dimension", fill=True)
    pdf.cell(56, 6.5, " LinkedIn / Indeed / Naukri Standard", fill=True)
    pdf.cell(46, 6.5, " JobSearchy (Current State)", fill=True)
    pdf.cell(38, 6.5, " Required Transformation", fill=True, new_x="LMARGIN", new_y="NEXT")

    rows = [
        ("Multi-Tenancy & Privacy", "Strict JWT/OAuth, Tenant DB, RLS, Encrypted PII", "Single shared profile.json & SQLite", "Phase 1 (S2) & Phase 3 (D9)"),
        ("Upload Security Layer", "Magic bytes (%PDF-), 10MB limit, ClamAV", "Extension-only check, unbounded memory", "Phase 1 (S6: 5MB + %PDF-)"),
        ("Scraping Resilience", "Residential rotating proxies, TLS fingerprinting", "Plain requests.Session, static User-Agent", "Phase 2 (B6, B7) & Phase 3 (D1)"),
        ("Entity Deduplication", "Canonical company+title+location clustering", "URL MD5 hash (different URLs duplicate)", "Phase 3 (D5: Fingerprint hash)"),
        ("Ranking & Evaluation", "Two-stage retrieval, NDCG@10, Precision@k", "Heuristic weights, inflated score curves", "Phase 4 (M1: Real score, M2: Evals)"),
        ("Job Freshness Policy", "Real posted_at dates, automated 14-day expiry", "scraped_at timestamp only, dead rows stay", "Phase 3 (D3, D4: posted_at + purge)"),
        ("API Abuse & DoS Guard", "WAF, Token bucket rate limiting (15 req/min)", "0 rate limiting on LLM/pipeline endpoints", "Phase 1 (S1, S7: 20 req/min cap)"),
    ]

    pdf.set_font("helvetica", "", 7.5)
    for i, (dim, bigtech, current, target) in enumerate(rows):
        bg = (248, 250, 252) if i % 2 == 0 else (255, 255, 255)
        pdf.set_fill_color(*bg)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(38, 6, f" {dim}", fill=True, border=1)
        pdf.set_text_color(51, 65, 85)
        pdf.cell(56, 6, f" {bigtech}", fill=True, border=1)
        pdf.set_text_color(185, 28, 28)
        pdf.cell(46, 6, f" {current}", fill=True, border=1)
        pdf.set_text_color(16, 185, 129)
        pdf.cell(38, 6, f" {target}", fill=True, border=1, new_x="LMARGIN", new_y="NEXT")

    pdf.ln(5)
    pdf.set_font("helvetica", "B", 9)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 5, "Key Architecture Realities to Master for Interviews:", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("helvetica", "", 8)
    pdf.set_text_color(51, 65, 85)
    pdf.multi_cell(0, 4, 
        "- Concurrency on Render: Render free tier uses a single 512MB RAM container that sleeps after 15 minutes of inactivity. "
        "Any in-app time.sleep() scheduler dies when the container idles. Enterprise solution: trigger runs via external GitHub Actions cron webhooks.\n"
        "- The Database as Truth: Storing candidate profiles on local disk (profile.json) causes data wipes on every git push or redeploy. "
        "Moving state into Turso Cloud LibSQL guarantees persistence and enables true multi-tenant data isolation.\n"
        "- Scientific Matching: In big tech, scoring weights are NEVER hand-tuned by intuition. They are optimized against an automated "
        "NDCG evaluation harness with labeled test sets. Phase 4 (M2) introduces this exact industry standard to JobSearchy."
    )

    # ── PHASE 1: SECURITY (S1 - S8) ───────────────────────────────────────────
    pdf.add_page()
    pdf.chapter_title("3.", "Phase 1: Security Hardening (P0 -- Fix First)", color=(220, 38, 38))
    pdf.set_font("helvetica", "I", 8.5)
    pdf.set_text_color(100, 116, 139)
    pdf.multi_cell(0, 4, "These 8 vulnerabilities allow anonymous internet users to abuse email quotas, overwrite candidate profiles, execute remote code, or exhaust LLM credits.")
    pdf.ln(1)

    s_items = [
        ("S1", "Open Email Relay on /api/send-digest", "web_portal.py",
         "Takes recipient email from POST body with no auth. Anyone can spam third parties through your Resend/SMTP account.",
         "Ignore body email. Send only to env DIGEST_TO. Require X-Admin-Token header (hmac.compare_digest). Add 3/hour in-memory cap.",
         "curl -X POST /api/send-digest without token returns 401. With token, never emails arbitrary addresses."),

        ("S2", "Public Profile Exposure & State Overwrite", "web_portal.py, utils/resume_parser.py",
         "/api/profile returns full candidate PII to anyone. Any upload mutates global profile.json, exposing previous user's resume.",
         "Gate /api/profile, upload, and Joby behind X-Admin-Token. Add single-user notice. Store token in localStorage via UI settings.",
         "Anonymous GET /api/profile returns 401 JSON. Authorized requests succeed."),

        ("S3", "Unauthenticated /api/pipeline-reset", "web_portal.py",
         "Any visitor can reset the running scraper pipeline state in the middle of active execution.",
         "Protect /api/pipeline-reset with shared require_admin() guard checking X-Admin-Token.",
         "Anonymous POST returns 401."),

        ("S4", "Werkzeug Debugger Active on 0.0.0.0", "web_portal.py",
         "app.run(debug=True, host='0.0.0.0') exposes interactive debugger PIN console allowing remote shell code execution.",
         "Bind to 127.0.0.1 locally. Read debug flag from FLASK_DEBUG env var (default False). Production uses gunicorn.",
         "grep -n 'debug=True' web_portal.py returns nothing."),

        ("S5", "Catch-All Route Serves Unrestricted Files", "web_portal.py",
         "/<path:filename> serves any file in static/ and returns index.html with HTTP 200 for unknown /api/* endpoints.",
         "Return 404 JSON for any path starting with 'api/'. Serve only index.html and static/assets/ allowlist.",
         "GET /api/nope returns 404 JSON. GET /preview_x.html returns 404."),

        ("S6", "Unbounded File Uploads & Spoofed Extensions", "web_portal.py",
         "No MAX_CONTENT_LENGTH (allows 1GB uploads). Filename collision in uploads/. No magic byte validation.",
         "app.config['MAX_CONTENT_LENGTH'] = 5MB (413 handler). Save as uploads/<uuid4>.<ext>. Verify b'%PDF'. Delete in finally block.",
         "A 6MB upload returns HTTP 413. uploads/ directory remains clean after upload."),

        ("S7", "Unprotected LLM Ingestion Endpoints", "web_portal.py, utils/gemini_helper.py, utils/joby_copilot.py",
         "/api/skill-content & Joby chat accept infinite characters without rate limits. A bot can burn your API quota in 5 minutes.",
         "Cap skills to 200 chars and chat messages to 1000 chars. Add 20 req/min IP rate-limiter. Pass timeout=20 to Groq & Gemini.",
         "10,000-char input returns 400. 30 rapid calls return HTTP 429."),

        ("S8", "JavaScript Pseudo-Protocol Injection in Job URLs", "static/index.html, database/db.py",
         "<a href={job.url}> renders raw scraper strings. A malicious or malformed job with javascript:alert(1) runs script on click.",
         "insert_job only keeps URLs starting with http:// or https://. UI safeUrl() helper falls back to #. Add rel='noopener noreferrer'.",
         "Job with url 'javascript:alert(1)' is sanitized to empty string and shows no clickable link.")
    ]

    for itm in s_items:
        pdf.item_card(*itm)

    # ── PHASE 2: BROKEN OR LYING BEHAVIOR (B1 - B12) ──────────────────────────
    pdf.add_page()
    pdf.chapter_title("4.", "Phase 2: Broken or Lying System Behavior (B1 -- B12)", color=(217, 119, 6))
    pdf.set_font("helvetica", "I", 8.5)
    pdf.set_text_color(100, 116, 139)
    pdf.multi_cell(0, 4, "These 12 bugs produce incorrect scores, swallow errors, duplicate jobs, or cause scheduler and notification failures.")
    pdf.ln(1)

    b_items = [
        ("B1", "Turso get_conn Swallows Caller Exceptions", "database/db.py",
         "yield conn sits inside try/except Turso connect. Any exception in caller's block is caught and causes generator crash.",
         "Connect inside _connect() helper. Yield outside fallback try/except. Caller exceptions propagate cleanly.",
         "Test raising ValueError inside with get_conn() verifies ValueError propagates without RuntimeError."),

        ("B2", "mark_notified Matches Wrong Rows", "database/db.py, main.py",
         "UPDATE jobs SET is_notified=1 WHERE id=? OR job_id=? accidentally updates row ID 5 when numeric job_id is '5'.",
         "Match strictly on integer primary key 'id IN (...)'. Only mark notified if telegram/email notifier returned success.",
         "Test with job_id '5' on row id 9 leaves row id 5 un-notified."),

        ("B3", "Govt & Hackathon Keyword False Positives", "web_portal.py",
         "Substring matching on 'hal', 'sail', 'nic' tags 'Shalimar Tech' as Govt. 'Sprint' in title misclassifies jobs as Hackathons.",
         "Use whole-word regex \\b(hal|sail|isro)\\b against GOVT_ORGS. Check .gov.in/.nic.in domain first. Require hackathon title keyword.",
         "Tests pass for 'Bluebex Pvt Ltd' (private), 'Shalimar Tech' (private), and 'Product Sprint Lead' (job)."),

        ("B4", "Devfolio IDs Change on Every Python Run", "scrapers/devfolio_scraper.py",
         "hash(title) is randomized with PYTHONHASHSEED on each process boot. Job IDs change every run, breaking deduplication.",
         "Use slug from event URL, or stable hashlib.sha1(title.strip().lower().encode()).hexdigest()[:12].",
         "Two separate Python runs produce the exact same job ID for the same hackathon title."),

        ("B5", "Stale 600s Watchdog Kills Healthy Pipeline Runs", "web_portal.py",
         "Watchdog thread sleeps 600s and sets pipeline_status['running']=False. An old run's watchdog can kill a new run.",
         "Assign unique run_id (uuid4) per run. Watchdog only acts if pipeline_status['run_id'] matches its own and run is active.",
         "Starting Run B within 600s of Run A completing is never killed by Run A's watchdog."),

        ("B6", "Scraper Timeouts Called After Futures Complete", "web_portal.py, main.py",
         "future.result(timeout=60) is executed after as_completed(), so hung scrapers already block the entire loop.",
         "Use as_completed(futures, timeout=90), catch TimeoutError, record hung scrapers as 'timeout', and continue.",
         "A mock scraper sleeping 300s is abandoned at 90s while all other scrapers finish successfully."),

        ("B7", "Disabled Scrapers Logged as Successful", "scrapers/naukri_scraper.py, main.py",
         "Naukri and Wellfound scrapers have ENABLED=False, yet log_scrape records 'success, 0'. README claims 9 active platforms.",
         "Skip disabled scrapers in orchestrator, log them as 'disabled', and update README to reflect true active count.",
         "Scrape log shows 'disabled' for inactive scrapers, and 0 results log as 'empty' not 'success'."),

        ("B8", "'Email Sent!' Toast Shown When 0 Jobs Exist", "notifiers/email_notifier.py, static/index.html",
         "send_daily_digest returns True even when 0 jobs are matched. UI toast unconditionally celebrates 'Email sent!'.",
         "Return {'ok': bool, 'sent': int, 'reason': str}. If 0 jobs, return ok=False with reason='no jobs'. UI displays real reason.",
         "Triggering digest with 0 jobs displays 'No jobs to send' error toast."),

        ("B9", "DOCX Upload Fails in Production", "requirements.txt, web_portal.py",
         "python-docx is imported in resume_parser.py but missing from requirements.txt. Error message misleadingly claims 'PDF files only'.",
         "Add python-docx to requirements.txt. Accept .pdf and .docx explicitly, rejecting legacy .doc with informative message.",
         "Fresh pip install environment parses DOCX resume without missing module errors."),

        ("B10", "In-App 4x Daily Scheduler Sleeps During Render Inactivity", "web_portal.py, render.yaml",
         "time.sleep(21600) loop runs inside container, but Render free tier sleeps after 15 min idle. Scheduler never triggers.",
         "Remove in-app sleep thread. Add GitHub Actions cron workflow triggering protected /api/run endpoint at fixed IST intervals.",
         "Scheduled scan triggers reliably via webhook even with zero browser windows open."),

        ("B11", "Resend Sandbox Fails for External Recipients", "notifiers/email_notifier.py",
         "From address defaults to onboarding@resend.dev, which only delivers to the verified account owner. Hardcoded personal name.",
         "Require verified domain in MAIL_FROM. Fail loudly if missing. Wrap interpolated values in html.escape(). Fix UTF-8 characters.",
         "Clear error logged if MAIL_FROM is unverified; HTML injection via candidate name is neutralized."),

        ("B12", "TypeError Fallback Masked Real Scraper Exceptions", "main.py, web_portal.py",
         "except TypeError: jobs = fn(keywords=kw[:3]) was intended for signature fallback but catches real bugs inside scrapers.",
         "Standardize every scraper signature to scrape(keywords=None). Remove blind TypeError fallback to expose real errors.",
         "grep -n 'except TypeError' main.py web_portal.py returns 0 matches.")
    ]

    for itm in b_items:
        pdf.item_card(*itm)

    # ── PHASE 3: DATA & PIPELINE (D1 - D9) ────────────────────────────────────
    pdf.add_page()
    pdf.chapter_title("5.", "Phase 3: Data Integrity, Pipeline & Persistence (D1 -- D9)", color=(13, 148, 136))
    pdf.set_font("helvetica", "I", 8.5)
    pdf.set_text_color(100, 116, 139)
    pdf.multi_cell(0, 4, "These 9 items ensure database efficiency on Turso, eliminate cross-source duplicates, handle job expiry, and build per-user state.")
    pdf.ln(1)

    d_items = [
        ("D1", "N+1 Database Roundtrips on Remote Turso", "main.py, database/db.py",
         "Pipeline calls is_seen, insert_job, and mark_seen individually per listing, making 1,500 remote HTTPS network calls per run.",
         "Add filter_unseen(jobs), insert_jobs(jobs), and mark_seen_many(pairs) using single executemany batch queries in chunks of 500.",
         "A 500-job pipeline run executes in <= 5 database connections instead of 1,500."),

        ("D2", "Hardcoded Developer Skills in Scraper Keywords", "main.py, notifiers/email_notifier.py",
         "SCRAPE_KEYWORDS hardcoded 'econometrics, quantitative research, Rushikesh's profile'. Another user's resume scraped your personal field.",
         "Add utils/keywords.py build_keywords(profile) deriving top 15 skills dynamically from profile.json. Remove hardcoded names.",
         "Profile with Rust/Kubernetes generates Rust/Kubernetes scraper queries. grep -ri 'rushikesh' returns 0 in code."),

        ("D3", "Missing Real Job Posting Date (Posted_At)", "all scrapers, database/db.py",
         "Filtering by 'last 7 days' used scraped_at (when our bot saw it), meaning a 45-day-old reposted listing appeared as fresh.",
         "Add posted_at column via safe ALTER TABLE. Parse ISO date from Internshala/LinkedIn. Filter by COALESCE(posted_at, scraped_at).",
         "Job posted 20 days ago is excluded when user selects 'Last 7 Days' filter."),

        ("D4", "Dead & Filled Listings Accumulate Permanently", "database/db.py",
         "Jobs inserted with INSERT OR IGNORE never update. Filled positions remain on dashboard indefinitely. No data retention policy.",
         "Add last_seen_at column. Update timestamp when seen again. Exclude jobs unseen for >14 days. Purge jobs older than 60 days.",
         "A listing removed from employer sites stops appearing in /api/jobs after 14 days."),

        ("D5", "Cross-Platform Listing Duplication", "database/db.py, main.py",
         "An internship listed on both LinkedIn and Internshala has different URLs, producing 2 duplicate cards on the candidate's board.",
         "Add utils/dedup.py fingerprint(job) hashing clean company + title + location. Merge duplicate rows, keeping richest description.",
         "Identical role from 2 sources collapses into 1 card with dual apply links."),

        ("D6", "Boilerplate & Template Government Listings", "scrapers/govt_scraper.py, scrapers/pmis_scraper.py",
         "Govt scraper generated f'{title} government role. {keywords}.' boilerplate. PMIS had invented mock company rows without URLs.",
         "Remove invented rows. Require authentic official URLs. Use real page text for descriptions or leave empty. Remove unverified stipends.",
         "Every govt/PMIS row links to an authentic notice; zero fake template descriptions."),

        ("D7", "Rejected Jobs Permanently Blacklisted", "main.py, utils/filters.py",
         "Filtered-out jobs were marked seen_jobs forever. If candidate updated their profile or lowered threshold, good jobs never returned.",
         "Add seen_jobs.filter_version and reject_reason. If filter version updates, allow jobs to be re-evaluated.",
         "Updating candidate filters and clicking re-evaluate surfaces previously filtered listings."),

        ("D8", "Slow Full-Table Scans & Missing Pagination", "web_portal.py, database/db.py",
         "/save, /coverage, and /api/jobs scanned up to 100,000 rows in Python memory on every click. flashcards route crashed on bad limit.",
         "Add indexed get_job_by_id(id). Add limit (max 100), offset, and sort to /api/jobs. Use safe_int() validator helper.",
         "Saving a job executes an indexed O(1) query. /api/jobs?limit=abc returns 400 JSON instead of crashing with 500."),

        ("D9", "Single Shared Profile to Multi-Tenant Architecture", "web_portal.py, database/db.py",
         "profile.json is a single flat file. Multiple visitors overwrite each other's resumes, and job scores are global.",
         "Create users, profiles, and job_scores tables. User ID scopes scores and profile data. Turso persists data across deploys.",
         "Two different browsers upload different resumes and see their own independent scores and profiles.")
    ]

    for itm in d_items:
        pdf.item_card(*itm)

    # ── PHASE 4: MATCHER, EVALS & LLM LAYER (M1 - M7) ─────────────────────────
    pdf.add_page()
    pdf.chapter_title("6.", "Phase 4: Matcher Quality, Evals & Retrieval (M1 -- M7)", color=(79, 70, 229))
    pdf.set_font("helvetica", "I", 8.5)
    pdf.set_text_color(100, 116, 139)
    pdf.multi_cell(0, 4, "This phase elevates the matching engine from heuristic guessing to scientific information retrieval with an automated benchmark harness.")
    pdf.ln(1)

    m_items = [
        ("M1", "Score Calibration Artificially Inflating Matches", "utils/matcher.py",
         "_calibrate_score artificially bent mid scores (raw 50 -> 58, 70 -> 82). Misleads students and makes evaluation metrics useless.",
         "Remove artificial calibration curve (keep behind CALIBRATE=False). Add confidence: 'low' if description < 200 chars.",
         "Raw score equals displayed score. Short LinkedIn listings show 'Limited Info' badge."),

        ("M2", "Missing Scientific Evaluation Harness (Highest Value Item)", "evals/run_eval.py, evals/labels.csv",
         "Scoring weights (0.45 skill, 0.30 cosine, 0.15 edu, 0.10 yr) were guessed. No ground-truth test exists to prove if ranking improved.",
         "Build evals/ with 150 hand-labeled (profile, job) pairs (0=bad, 1=okay, 2=great). run_eval.py computes NDCG@10, Precision@5, and MRR.",
         "python evals/run_eval.py outputs scientific IR metrics. CI fails if NDCG@10 drops by >0.03."),

        ("M3", "Weak Skill Tokens & B.Tech-Only Educational Logic", "utils/matcher.py, data/skills.json",
         "Generic words ('research', 'analysis') counted as tech skills. Scoring logic assumed B.Tech, mis-scoring M.Tech, MBA, and BSc graduates.",
         "Curated data/skills.json vocabulary (~300 skills). Strip generic words. Configurable EDUCATION_RANK hierarchy.",
         "evals/run_eval.py proves NDCG@10 improves or remains stable. 'Research Analyst' title no longer triggers false skill matches."),

        ("M4", "explain_score Discrepancy with Displayed Score", "utils/matcher.py, web_portal.py",
         "_cosine_score fitted TF-IDF on only 2 documents, rendering IDF meaningless. Modal breakdown did not add up to job card score.",
         "batch_score generates full breakdown (cosine, skills, education, year, missing skills) at scoring time and persists JSON in jobs table.",
         "The sum of breakdown components in the UI modal matches the displayed match score exactly."),

        ("M5", "Semantic Dense Embeddings & Hybrid Retrieval", "utils/embeddings.py, utils/matcher.py",
         "TF-IDF is lexical; synonym variations ('K8s' vs 'Kubernetes') fail to match. Candidates miss relevant roles with different wording.",
         "Add all-MiniLM-L6-v2 embeddings. Combine dense cosine similarity with lexical score: hybrid_score = 0.5*dense + 0.5*lexical.",
         "evals/run_eval.py --compare proves hybrid retrieval outperforms lexical TF-IDF on NDCG@10."),

        ("M6", "Lack of User Feedback Loop (Save / Hide Signals)", "database/db.py, utils/matcher.py",
         "Saved, hidden, and applied jobs were discarded. The ranking engine had zero memory of candidate preferences.",
         "Create feedback(user_id, job_id, action) table. feedback_adjustment() applies +/-10 point boost/penalty based on similarity to saved/hidden jobs.",
         "Hiding 3 jobs from a specific employer lowers subsequent listings from that employer in the ranking."),

        ("M7", "LLM Fallback Masking Failures & Invented Metrics", "utils/gemini_helper.py, utils/career_gps.py",
         "When LLM failed, fallback text was returned labeled as AI. Career GPS invented fabricated demand_count numbers.",
         "Return source: 'llm' | 'fallback' and show UI badge. Compute demand_count from real SQL COUNT(*). Move model names to env.",
         "With API keys removed, UI shows 'Offline fallback active'; zero fabricated statistics appear.")
    ]

    for itm in m_items:
        pdf.item_card(*itm)

    # ── PHASE 5: FRONTEND (F1 - F7) ───────────────────────────────────────────
    pdf.add_page()
    pdf.chapter_title("7.", "Phase 5: Frontend Stability & Accessibility (F1 -- F7)", color=(14, 165, 233))
    pdf.set_font("helvetica", "I", 8.5)
    pdf.set_text_color(100, 116, 139)
    pdf.multi_cell(0, 4, "These 7 fixes resolve network error swallowing, duplicate polling leaks, file upload UI crashes, and mobile accessibility.")
    pdf.ln(1)

    f_items = [
        ("F1", "api() Helper Swallows Failures Silently", "static/index.html",
         "api() caught errors and returned {}. Pollers treated s && !s.running as 'done', celebrating success on 500 server crashes.",
         "Make api() throw on non-2xx and invalid JSON with status & message. Callers catch errors and render real error toasts.",
         "Stopping backend server and clicking scan displays 'Could not reach server' and never false success."),

        ("F2", "Duplicate Polling Intervals Leaking Requests", "static/index.html",
         "Three separate paths triggered scans. setInterval pollers were never cleared, firing 1.3 requests/sec indefinitely when idle.",
         "Consolidate into single usePipeline() hook. Poll every 3s only while running=True. Clear interval on completion or unmount.",
         "Browser Network tab verifies 0 polling requests while pipeline is idle."),

        ("F3", "Upload Handler Crashes on Non-JSON Errors", "static/index.html",
         "Upload callback accessed res.profile.skills without checking res.ok. A 413 payload error or 502 HTML page caused white-screen crash.",
         "Validate file.size <= 5MB and extension in browser before sending. Check res.ok and res.profile before accessing attributes.",
         "Uploading a 6MB file displays clean 'File is larger than 5MB' error toast without UI crash."),

        ("F4", "Missing Pagination & Staggered 20s Render Lag", "static/index.html",
         "Renders 500 jobs at once with idx*40ms animation delay, forcing the user to wait up to 20 seconds to see bottom cards.",
         "Implement /api/jobs?limit=30&offset=N with 'Load More' button. Add Sort dropdown (Best Match, Newest). Cap entrance delay to min(idx,12)*30ms.",
         "Initial dashboard screen renders in < 1 second; sort selector toggles order instantaneously."),

        ("F5", "Save Toggle Lacks Rollback & Uses Alert()", "static/index.html",
         "Star toggle made unhandled POST calls. Network failure left star in wrong state. Errors used browser alert() dialogs.",
         "Optimistic UI update that rolls back state on network failure. Replace alert() with clean, non-blocking Toast component.",
         "Disconnecting network and clicking star flips star back immediately and displays error toast."),

        ("F6", "Missing 'Hide / Not Interested' Control", "static/index.html, web_portal.py",
         "Candidates had no way to remove irrelevant jobs, cluttering their board and wasting the best ranking feedback signal.",
         "Add Hide button on job cards with Undo toast. Route /api/jobs/<id>/hide records feedback row and filters out job.",
         "Clicking Hide removes card immediately; Undo toast restores it seamlessly."),

        ("F7", "Accessibility & Mobile Touch Target Defects", "static/index.html",
         "outline:none removed keyboard focus rings. Popups lacked Escape key listeners and focus traps. <a><button> invalid nesting.",
         "Visible :focus-visible rings, aria-label on icon buttons, Escape closes modals, minimum 44px mobile tap targets.",
         "Lighthouse accessibility score achieves 90+; layout fully operable on 375px mobile viewports.")
    ]

    for itm in f_items:
        pdf.item_card(*itm)

    # ── PHASE 6: TESTS, CI & DEPLOYMENT (T1 - T6) ─────────────────────────────
    pdf.add_page()
    pdf.chapter_title("8.", "Phase 6: Tests, CI & Deployment Hygiene (T1 -- T6)", color=(100, 116, 139))
    pdf.set_font("helvetica", "I", 8.5)
    pdf.set_text_color(100, 116, 139)
    pdf.multi_cell(0, 4, "These 6 items decouple automated tests from live production data, secure the Docker container, and clean up conflicting deploy configs.")
    pdf.ln(1)

    t_items = [
        ("T1", "Tests Mutating Production searchy.db & Network Flakiness", "tests/conftest.py, database/db.py",
         "Running pytest called init_db() against the live searchy.db and profile.json, mutating real user data. Scraper tests hit live internet.",
         "Read DB_PATH from SEARCHY_DB env var. Add conftest.py autouse fixture using tmp_path/test.db. Mark network tests @pytest.mark.network.",
         "pytest runs with network disabled, executes in <15 seconds, and leaves production searchy.db untouched."),

        ("T2", "Missing Test Coverage for High-Risk Modules", "tests/test_security.py",
         "Zero automated tests existed for auth tokens, upload gatekeeping, regex classifications, or watchdog race conditions.",
         "Create tests/test_security.py testing: 401 on missing token, 404 on /api/nope, 413 on oversized files, and URL sanitization.",
         "Every security guard and parser edge case is verified by automated regression tests."),

        ("T3", "Missing MIT License & Incorrect README Metrics", "LICENSE, README.md",
         "README claimed MIT license but repo lacked LICENSE file. README advertised 9 platforms while 2 were disabled.",
         "Add official MIT LICENSE (Copyright 2026 Rushikesh). Update README to state accurate active scraper counts.",
         "GitHub repository displays valid MIT license badge and accurate platform counts."),

        ("T4", "Dockerfile Running as Root Without Healthcheck", "Dockerfile, web_portal.py",
         "Container executes as root user, presenting container breakout vulnerabilities. Lacked HEALTHCHECK instruction.",
         "Create non-root system user 'app'. Set USER app. Add GET /healthz endpoint. Add Docker HEALTHCHECK CMD probing /healthz.",
         "docker run executes as non-root user; docker ps reports 'healthy' status."),

        ("T5", "Multiple Conflicting Deployment Manifests", "render.yaml, railway.toml, vercel.json",
         "Repository contained conflicting manifests for Railway, Vercel, and Nixpacks. Vercel serverless model conflicts with background threads.",
         "Retain render.yaml and Dockerfile. Archive unused manifests to deploy/archive/. Document all env vars in searchy.env.example.",
         "Clean, single-target Render deployment with documented environment variables."),

        ("T6", "Unpinned & Heavy Dependency Footprint", "requirements.txt",
         "Missing python-docx (B9). Packages like plotly, python-telegram-bot, and schedule increase attack surface without version pins.",
         "Audit unused packages. Pin exact versions with ==. Add python-docx. Integrate pip-audit vulnerability scanner in CI.",
         "Fresh virtual environment installs reproducibly with 0 vulnerability alerts from pip-audit.")
    ]

    for itm in t_items:
        pdf.item_card(*itm)

    # ── EXECUTION PROTOCOL & DISCIPLINE ──────────────────────────────────────
    pdf.add_page()
    pdf.chapter_title("9.", "Standard Operating Procedure: Strict Execution Protocol")
    pdf.set_font("helvetica", "", 8.5)
    pdf.set_text_color(51, 65, 85)
    sop_text = (
        "To ensure zero regressions and maintain rock-solid stability, every single item in this checklist "
        "will be executed following this strict, professional engineering protocol:\n\n"
        "1. Phase Priority Order: Phase 1 (Security) & Phase 2 (Broken Behavior) are completed first.\n"
        "2. Scope Discipline: Fix ONLY the specified item. Maximum 1-3 files touched per item. No sprawling refactors.\n"
        "3. Test-Driven Verification: Every item must have an automated test that fails before the change and passes after.\n"
        "4. Exact Verification Command: Run the item's 'Done When' check before moving to the next item.\n"
        "5. Clean Git Commit Convention: Commit each item individually as:\n"
        "   git commit -m \"fix(S1): gate send-digest behind admin token and add 3/hr rate limit\"\n"
        "   git commit -m \"fix(B1): prevent get_conn from swallowing caller exceptions in db.py\"\n"
        "6. Final Full-Suite Gate: At the end of every phase, execute the entire pytest suite across all phases "
        "to guarantee 100% pass rate."
    )
    pdf.multi_cell(0, 4.5, sop_text)
    pdf.ln(5)

    # Sign-off box
    pdf.set_draw_color(79, 70, 229)
    pdf.set_fill_color(238, 242, 255)
    pdf.rect(16, pdf.get_y(), 178, 20, style="FD")
    pdf.set_xy(20, pdf.get_y() + 3)
    pdf.set_font("helvetica", "B", 9.5)
    pdf.set_text_color(67, 56, 202)
    pdf.cell(0, 4.5, "JobSearchy Engineering Master Blueprint -- Ready for Execution", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(20)
    pdf.set_font("helvetica", "", 8)
    pdf.set_text_color(79, 70, 229)
    pdf.cell(0, 4.5, "This document serves as the permanent reference manual for interview readiness, technical mastery, and code excellence.")

    # Output file
    output_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "JobSearchy_Production_Hardening_Master_Roadmap.pdf")
    pdf.output(output_path)
    print(f"[PDF] Master Hardening Roadmap successfully written to: {output_path}")


if __name__ == "__main__":
    generate_pdf()
