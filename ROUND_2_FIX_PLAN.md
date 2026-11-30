# JobSearchy — Round 2 Fix Plan

Written for Antigravity (Gemini/Claude). One task at a time. Follow literally.

Repo state this plan was written against: commit `31e3f11` / current branch `hardening/production-fixes`.

---

## Why the Pipeline Failed & Showed "Done" in 1 Second (Root Cause)

1. **The Round 1 security fix locked all endpoints behind `ADMIN_TOKEN` (P0-1):**
   - Normal visitors don't have the owner's `ADMIN_TOKEN`, so resume upload and profile fetch returned 401.
2. **The Pipeline ran with no user profile (P0-3):**
   - `run_pipeline_thread` runs in a background thread without an HTTP request context.
   - It called `_get_active_profile()`, which resolved to the `default` user who had no uploaded resume.
   - It logged: `"No user profile found. Please upload a resume first."` and exited in 1 second without scraping or scoring any jobs.
   - That's why the UI said "Done" immediately, 0 jobs were shown, and the downloaded PDF had 0 jobs.
3. **Multi-user isolation was incomplete (P0-2):**
   - Application tracker, saved jobs, and hidden jobs were still global rather than partitioned per-user token.

---

## Rules for Execution — Read Before EVERY Task

1. **Do ONE task ID at a time** (`P0-1`, then `P0-2a`, `P0-2b`, etc.). Do not start the next one until approved.
2. **Touch ONLY the files listed under FILES TO TOUCH.** If another file must change, STOP and explain why.
3. **Do not rename functions, move code, reformat files, upgrade packages, or add new dependencies** unless explicitly instructed.
4. **Never delete or weaken an existing test to make it pass.** If behavior intentionally changed, update that test and document why.
5. **Search by function name** (`grep -n "def name" file`) — never by line number alone.
6. **Before editing a function, read the whole function first.**
7. **After the edit run the VERIFY commands** and show real terminal output.
8. **If any instruction is unclear or a name does not exist, STOP and ask.**
9. **Do not print or commit secrets** (`ADMIN_TOKEN`, `TURSO_AUTH_TOKEN`, API keys).
10. **When finished, show `git diff --stat` and `git diff`** for the changed files.

---

## Execution Order

```
P0-1 -> P0-2a -> P0-2b -> P0-3 -> P0-4 -> P0-5 -> P0-6 -> P0-8 -> P0-9 -> P0-7 (destructive, do last in P0)
Then: M1 -> M2 -> M3 -> M4 -> M5 -> M6 -> M7 -> M8
```

Run after every task:
```bash
pytest -m "not network" -q
```

---

## Section A — Top Priority (P0)

### P0-1: Fix the Auth Model (Round 1 Locked Everyone Out)
* **Files to Touch:** `web_portal.py` (functions `guard_protected_routes`, `_get_current_user`, constant block), `tests/conftest.py`, `tests/test_security.py`.
* **Problem:** Normal visitors get 401 on `/api/upload-resume`, `/api/profile`, and `/api/joby-chat`. Mutating routes are open if `ADMIN_TOKEN` is unset.
* **Fix:**
  - Define `ADMIN_ONLY_PATHS = {"/api/run-pipeline", "/api/send-digest", "/api/pipeline-reset", "/api/download-handbook"}`.
  - Define `PUBLIC_API_PATHS = {"/api/pipeline-status"}`.
  - Define `USER_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")`.
  - In `guard_protected_routes`:
    - Admin-only paths require `require_admin()`.
    - Any other `/api/*` path (not in `PUBLIC_API_PATHS`) requires a valid `X-User-Token` matching `USER_TOKEN_RE`.
  - Delete old admin-gating on `/api/profile`, `/api/upload-resume`, `/api/joby-chat`, `/api/tracker*`, `/api/jobs/<id>/(save|hide|unhide)`.
  - In `tests/conftest.py`, add autouse fixture setting `HTTP_X_USER_TOKEN = "test-user-token-0001"`.

---

### P0-2a: Per-User Data — Database Layer (`database/db.py` ONLY)
* **Files to Touch:** `database/db.py` ONLY.
* **Problem:** `app_tracker`, `feedback`, `user_interactions`, and `jobs.is_saved` have no `user_id`. Every user shares one tracker and one saved/hidden list.
* **Fix:**
  - Add `_add_column_if_missing(conn, table, col, ddl)` helper.
  - In `init_db()`, add migrations:
    - Add `user_id INTEGER` to `app_tracker`, `feedback`, `user_interactions`.
    - Create `user_saved (user_id INTEGER, job_id INTEGER, saved_at TEXT, PRIMARY KEY (user_id, job_id))`.
    - Create indexes on `feedback(user_id, action)` and `app_tracker(user_id)`.
    - Backfill legacy rows with `user_id = (SELECT id FROM users WHERE token='default')`.
  - Update function signatures to require `user_id: int`:
    - `get_saved_jobs(user_id: int, db_path=None)`
    - `toggle_saved(job_id: int, user_id: int, db_path=None) -> bool`
    - `get_tracker_entries(user_id: int, db_path=None)`
    - `add_tracker_entry(company, role, user_id: int, ...)`
    - `update_tracker_stage(entry_id: int, stage: str, user_id: int, ...) -> bool`
    - `delete_tracker_entry(entry_id: int, user_id: int, ...) -> bool`
    - `record_feedback(job_id: str, action: str, user_id: int, ...)`
    - `unhide_job(job_id_or_pk, user_id: int, ...)`
    - `get_feedback_rows(user_id: int, db_path=None)`
    - `get_jobs_filtered(..., user_id: int | None = None, ...)`

---

### P0-2b: Per-User Data — Routes (`web_portal.py`)
* **Files to Touch:** `web_portal.py`, tests calling these routes.
* **Fix:**
  - Resolve `uid = _get_current_user()["id"]` and pass to all DB calls:
    - `save_job`, `hide_job`, `unhide_job_route`, `/api/jobs/saved`, `/api/tracker`, `/api/jobs`, `/api/export-jobs-csv`, `/api/stats`.
  - In `/api/jobs` and `/api/jobs/top`, mark `is_saved` using `user_saved` for the current user.
  - Write `user_id` in `user_interactions`.

---

### P0-3: Make Scans Actually Work (Pipeline Used Wrong User's Profile)
* **Files to Touch:** `database/db.py`, `web_portal.py`, `main.py`.
* **Problem:** `run_pipeline_thread` loads profile of `default` user (empty), aborts with `"Upload resume first!"`.
* **Fix:**
  - In `database/db.py`, add `get_all_user_profiles(limit=50) -> list[tuple[int, dict]]`.
  - In `run_pipeline_thread`, load `profiles = get_all_user_profiles()`.
  - Build keywords from the union of all user profiles.
  - Score newly scraped jobs for each user profile and save to `job_scores` table (`save_user_job_scores_batch(uid, rows)`).

---

### P0-4: Stop Jobs Disappearing After 14 Days (Refresh `last_seen_at`)
* **Files to Touch:** `database/db.py`, `web_portal.py`, `main.py`.
* **Problem:** Seen jobs are skipped, so `last_seen_at` is never refreshed, and 14-day feed filter drops them.
* **Fix:**
  - In `db.py`, add `touch_last_seen(jobs: list, db_path=None) -> int`.
  - In `run_pipeline_thread`, call `touch_last_seen(all_jobs)` right after scraping.
  - In `main.py`, call `touch_last_seen(all_raw_jobs)` before `filter_unseen`.

---

### P0-5: UI Pipeline Fast Batch DB Path & Dedupe Key
* **Files to Touch:** `web_portal.py` (`run_pipeline_thread`).
* **Fix:**
  - Call `accepted = filter_unseen(accepted)` before scoring.
  - Deduplicate by `(str(jid), src)` tuple instead of `job_id` alone.
  - Batch insert with `insert_jobs(to_insert)` and `mark_seen_many(...)`.

---

### P0-6: Stop Silent Data Loss & Make Persistence Visible
* **Files to Touch:** `database/db.py`, `web_portal.py` (`/healthz`), `render.yaml`, `searchy.env.example`.
* **Fix:**
  - Define `DB_BACKEND = "sqlite"` / `"turso"`.
  - If `TURSO_DATABASE_URL` is set and Turso connection fails: raise `RuntimeError` unless `ALLOW_SQLITE_FALLBACK="1"`.
  - In `/healthz`: return `{"ok": True, "db_backend": DB_BACKEND}`. Return 503 if Turso configured but not active.
  - Document required environment variables in `render.yaml` and `searchy.env.example`.

---

### P0-8: Scrapers Never Set `posted_at`
* **Files to Touch:** `utils/dates.py`, `tests/test_dates.py`, `scrapers/internshala_scraper.py`, `scrapers/company_scraper.py`.
* **Fix:**
  - Create `utils/dates.py` with `parse_relative_date(text, now=None)`.
  - Parse real posted dates in Internshala and LinkedIn card parsers.

---

### P0-9: Rate Limiter Spoofing & Cleanup
* **Files to Touch:** `web_portal.py`.
* **Fix:**
  - Add `ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)`.
  - Use `request.remote_addr` directly instead of raw `X-Forwarded-For`.
  - Prune `_llm_requests_by_ip` when length exceeds 5000.

---

### P0-7: Public Repo Hygiene (Do Last in P0)
* **Files to Touch:** Git index (`git rm --cached`), `web_portal.py` (remove `/api/download-handbook`), `.gitignore`.
* **Fix:**
  - Untrack personal screenshots, `JobSearchy_Senior_Engineering_Handbook.pdf`, `build_hardening_pdf.py`, `static/preview_*.html`, `deploy/archive/*`.
  - Delete `/api/download-handbook` route.
  - Sanitize any hardcoded Turso URLs.

---

## Section B — Medium Priority (M)

* **M1:** Wire `apply_feedback_ranking` in `/api/jobs` when `sort == "match"` and user has >= 5 feedback rows.
* **M2:** Honest evaluations: rename synthetic labels, create `evals/make_label_sheet.py`, add random baseline.
* **M3:** Align README claims with reality (100% verified, semantic matching, scan intervals).
* **M4:** Fix UI scan-time contradiction (replace 8/12/6/11 PM with 08:00, 14:00, 20:00, 02:00 IST).
* **M5:** Frontend owner-only controls: hide "Run scan" for normal visitors (`isOwner()`), explain errors.
* **M6:** Stop `classify_job` from tagging normal jobs as hackathons.
* **M7:** Put LinkedIn and OpenJobs scrapers behind feature flags (`ENABLE_LINKEDIN=0`, `ENABLE_OPENJOBS=0`).
* **M8:** Remove in-app sleep-loop background scheduler (rely exclusively on GitHub Actions cron).

---

## Ready to Execute
Starting with **Task P0-1: Fix the auth model**.
