"""
db.py — Searchy Database Layer
SQLite3 wrapper for jobs, seen_jobs, notifications, and scrape_logs.
All other modules interact with the DB through this interface only.
"""

import os
import sqlite3
import json
import base64
import logging
import threading
import urllib.request
import urllib.error
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional, Generator, Any, Union

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "searchy.db"
DB_PATH = Path(os.environ.get("SEARCHY_DB", str(DEFAULT_DB_PATH)))
logger = logging.getLogger(__name__)


DB_BACKEND = "sqlite"


def get_db_backend() -> str:
    global DB_BACKEND
    turso_url = os.getenv("TURSO_DATABASE_URL")
    if turso_url and DB_BACKEND == "turso":
        return "turso"
    return "sqlite"


class LibsqlRow:
    """A row wrapper that supports both column-name access (dict-like) and integer indexing (tuple-like),
    matching sqlite3.Row behavior for Turso/libSQL results."""
    __slots__ = ("_columns", "_col_names", "_values")

    def __init__(self, columns, values):
        self._columns = {col.lower(): idx for idx, col in enumerate(columns)}
        self._col_names = list(columns)
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        if isinstance(key, str):
            idx = self._columns.get(key.lower())
            if idx is not None:
                return self._values[idx]
            raise IndexError(f"No such column: {key}")
        raise TypeError(f"Row indices must be integers or strings, not {type(key)}")

    def keys(self):
        return self._col_names

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def get(self, key, default=None):
        try:
            return self[key]
        except (IndexError, KeyError):
            return default

    def __repr__(self):
        return f"<LibsqlRow {dict(zip(self._col_names, self._values))}>"


def _turso_arg(val: Any) -> dict:
    if val is None:
        return {"type": "null"}
    if isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        return {"type": "float", "value": val}
    if isinstance(val, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(val)).decode("ascii")}
    return {"type": "text", "value": str(val)}


def _turso_val(cell: Any) -> Any:
    if not isinstance(cell, dict):
        return cell
    t = cell.get("type")
    v = cell.get("value")
    if t == "null":
        return None
    if t == "integer":
        return int(v) if v is not None else None
    if t == "float":
        return float(v) if v is not None else None
    if t == "blob":
        return base64.b64decode(cell.get("base64", ""))
    return v


def _split_sql_script(script: str) -> list:
    """Split a SQL script into individual statements, respecting single-quoted strings and -- comments."""
    stmts = []
    buf = []
    in_str = False
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        if in_str:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and script[i + 1] == "'":
                    buf.append("'")
                    i += 1
                else:
                    in_str = False
        else:
            if ch == "-" and i + 1 < n and script[i + 1] == "-":
                while i < n and script[i] != "\n":
                    i += 1
                buf.append("\n")
            elif ch == "'":
                in_str = True
                buf.append(ch)
            elif ch == ";":
                stmt = "".join(buf).strip()
                if stmt:
                    stmts.append(stmt)
                buf = []
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


class TursoHttpCursor:
    """DB-API 2.0 compatible cursor backed by Turso's /v2/pipeline HTTP API."""

    def __init__(self, conn: "TursoHttpConnection"):
        self._conn = conn
        self._rows: list = []
        self._pos: int = 0
        self._cols: list = []
        self.description = None
        self.rowcount: int = -1
        self.lastrowid: Optional[int] = None

    def execute(self, sql: str, params=()):
        res = self._conn._execute_pipeline([{"sql": sql, "params": params or ()}])
        if not res:
            self._rows, self._cols, self.description = [], [], None
            self.rowcount, self.lastrowid = -1, None
            return self
        stmt_res = res[0]
        self._cols = stmt_res["cols"]
        self.description = [(c, None, None, None, None, None, None) for c in self._cols] if self._cols else None
        self._rows = stmt_res["rows"]
        self._pos = 0
        self.rowcount = stmt_res["affected_row_count"]
        lid = stmt_res.get("last_insert_rowid")
        self.lastrowid = int(lid) if lid is not None else None
        return self

    def executemany(self, sql: str, seq_of_params):
        params_list = list(seq_of_params)
        if not params_list:
            self._rows, self._cols, self.description = [], [], None
            self.rowcount, self.lastrowid = 0, None
            return self
        total_affected = 0
        last_lid = None
        chunk_size = 200
        for i in range(0, len(params_list), chunk_size):
            chunk = params_list[i:i + chunk_size]
            batch = [{"sql": sql, "params": p} for p in chunk]
            results = self._conn._execute_pipeline(batch)
            for r in results:
                total_affected += max(0, r.get("affected_row_count", 0))
                if r.get("last_insert_rowid") is not None:
                    last_lid = int(r["last_insert_rowid"])
        self._rows, self._cols, self.description = [], [], None
        self._pos = 0
        self.rowcount = total_affected
        self.lastrowid = last_lid
        return self

    def fetchone(self):
        if self._pos < len(self._rows):
            row = self._rows[self._pos]
            self._pos += 1
            return LibsqlRow(self._cols, row)
        return None

    def fetchall(self):
        if self._pos >= len(self._rows):
            return []
        rows = [LibsqlRow(self._cols, r) for r in self._rows[self._pos:]]
        self._pos = len(self._rows)
        return rows

    def fetchmany(self, size: Optional[int] = None):
        if self._pos >= len(self._rows):
            return []
        n = size if size is not None else 1
        end = min(len(self._rows), self._pos + n)
        rows = [LibsqlRow(self._cols, r) for r in self._rows[self._pos:end]]
        self._pos = end
        return rows

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    def __iter__(self):
        while self._pos < len(self._rows):
            yield self.fetchone()


_TURSO_SESSION_LOCAL = threading.local()
_TURSO_VERIFIED_URL: Optional[str] = None


def _get_turso_session():
    import requests
    from requests.adapters import HTTPAdapter
    sess = getattr(_TURSO_SESSION_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        _TURSO_SESSION_LOCAL.session = sess
    return sess


class TursoHttpConnection:
    """Pure-Python thread-safe Turso connection using HTTPS /v2/pipeline with HTTP Keep-Alive pooling."""

    def __init__(self, url: str, token: Optional[str] = None, timeout: int = 10):
        clean_url = url.strip()
        if clean_url.startswith("libsql://"):
            clean_url = "https://" + clean_url[len("libsql://"):]
        if not clean_url.endswith("/v2/pipeline"):
            clean_url = clean_url.rstrip("/") + "/v2/pipeline"
        self.endpoint = clean_url
        self.token = token or ""
        self.timeout = timeout
        self._row_factory = None

    @property
    def row_factory(self):
        return self._row_factory

    @row_factory.setter
    def row_factory(self, val):
        self._row_factory = val

    def _execute_pipeline(self, stmts: list) -> list:
        requests_list = []
        for s in stmts:
            stmt_obj: dict = {"sql": s["sql"]}
            params = s.get("params")
            if params:
                stmt_obj["args"] = [_turso_arg(p) for p in params]
            requests_list.append({"type": "execute", "stmt": stmt_obj})
        requests_list.append({"type": "close"})

        payload = json.dumps({"requests": requests_list}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        sess = _get_turso_session()
        resp = sess.post(self.endpoint, data=payload, headers=headers, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()

        parsed = []
        for item in data.get("results", []):
            item_type = item.get("type")
            if item_type == "ok":
                resp_obj = item.get("response", {})
                if resp_obj.get("type") == "execute":
                    res = resp_obj.get("result", {})
                    cols = [c["name"] for c in res.get("cols", [])]
                    raw_rows = res.get("rows", [])
                    decoded = [[_turso_val(c) for c in r] for r in raw_rows]
                    parsed.append({
                        "cols": cols,
                        "rows": decoded,
                        "affected_row_count": res.get("affected_row_count", 0),
                        "last_insert_rowid": res.get("last_insert_rowid"),
                    })
            elif item_type == "error":
                msg = item.get("error", {}).get("message", "Turso SQL error")
                raise sqlite3.OperationalError(msg)
        return parsed

    def cursor(self) -> TursoHttpCursor:
        return TursoHttpCursor(self)

    def execute(self, sql: str, params=()) -> TursoHttpCursor:
        return self.cursor().execute(sql, params)

    def executemany(self, sql: str, seq_of_params) -> TursoHttpCursor:
        return self.cursor().executemany(sql, seq_of_params)

    def executescript(self, sql_script: str) -> TursoHttpCursor:
        stmts = _split_sql_script(sql_script)
        if stmts:
            batch = [{"sql": s, "params": ()} for s in stmts]
            self._execute_pipeline(batch)
        return TursoHttpCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


def _connect(db_path: Optional[str] = None):
    """
    Creates and returns a connection. Tries Turso Cloud first if configured.
    If TURSO_DATABASE_URL is set and connection fails, raises RuntimeError
    unless ALLOW_SQLITE_FALLBACK='1'.
    """
    global DB_BACKEND, _TURSO_VERIFIED_URL
    turso_url = os.getenv("TURSO_DATABASE_URL")
    turso_token = os.getenv("TURSO_AUTH_TOKEN")
    allow_fallback = os.getenv("ALLOW_SQLITE_FALLBACK", "0").strip() == "1"

    if turso_url and not db_path:
        try:
            conn = TursoHttpConnection(turso_url, turso_token, timeout=10)
            if _TURSO_VERIFIED_URL != turso_url:
                conn.execute("SELECT 1").fetchone()
                _TURSO_VERIFIED_URL = turso_url
            DB_BACKEND = "turso"
            return conn
        except Exception as e:
            _TURSO_VERIFIED_URL = None
            if not allow_fallback:
                raise RuntimeError(
                    f"TURSO_DATABASE_URL is set but failed to connect to Turso cloud: {e}. "
                    "Set ALLOW_SQLITE_FALLBACK=1 to allow local SQLite fallback."
                ) from e
            logger.warning("[DB] Failed to connect to Turso cloud: %s. Falling back to local SQLite.", e)
            DB_BACKEND = "sqlite"
    else:
        DB_BACKEND = "sqlite"

    path = db_path or os.environ.get("SEARCHY_DB") or str(DB_PATH)
    conn = sqlite3.connect(path, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
    except Exception:
        pass
    return conn


@contextmanager
def get_conn(db_path: Optional[str] = None) -> Generator[Any, None, None]:
    """
    Thread-safe connection context manager.
    If TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are set, connects to Turso Cloud (LibSQL)
    so data survives container restarts on Render. Otherwise falls back to local searchy.db.
    """
    conn = _connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()



def _add_column_if_missing(conn, table: str, col: str, ddl: str) -> None:
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def init_db(db_path: Optional[str] = None) -> None:
    """Create all tables and indexes. Safe to call multiple times."""
    with get_conn(db_path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id          TEXT    NOT NULL,
                source          TEXT    NOT NULL,
                title           TEXT    NOT NULL,
                company         TEXT,
                location        TEXT,
                duration        TEXT,
                stipend         TEXT,
                url             TEXT    NOT NULL,
                tags            TEXT,       -- JSON array of skill tags
                description     TEXT,
                match_score     REAL    DEFAULT 0.0,
                is_notified     INTEGER DEFAULT 0,
                is_saved        INTEGER DEFAULT 0,
                is_applied      INTEGER DEFAULT 0,
                scraped_at      TEXT    NOT NULL,
                posted_at       TEXT,
                last_seen_at    TEXT,
                created_at      TEXT    DEFAULT (datetime('now')),
                UNIQUE (job_id, source)
            );

            CREATE TABLE IF NOT EXISTS seen_jobs (
                job_id  TEXT NOT NULL,
                source  TEXT NOT NULL,
                seen_at TEXT DEFAULT (datetime('now')),
                PRIMARY KEY (job_id, source)
            );

            CREATE TABLE IF NOT EXISTS notifications (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id      TEXT NOT NULL,
                source      TEXT NOT NULL,
                channel     TEXT NOT NULL,   -- 'telegram' | 'email'
                status      TEXT NOT NULL,   -- 'sent' | 'failed'
                sent_at     TEXT DEFAULT (datetime('now')),
                error_msg   TEXT
            );

            CREATE TABLE IF NOT EXISTS scrape_logs (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                source      TEXT NOT NULL,
                status      TEXT NOT NULL,   -- 'success' | 'error'
                jobs_found  INTEGER DEFAULT 0,
                jobs_new    INTEGER DEFAULT 0,
                message     TEXT,
                logged_at   TEXT DEFAULT (datetime('now'))
            );

            -- Performance indexes
            CREATE INDEX IF NOT EXISTS idx_jobs_score   ON jobs(match_score DESC);
            CREATE INDEX IF NOT EXISTS idx_jobs_source  ON jobs(source);
            CREATE INDEX IF NOT EXISTS idx_jobs_notify  ON jobs(is_notified);
            CREATE INDEX IF NOT EXISTS idx_jobs_saved   ON jobs(is_saved);
            CREATE INDEX IF NOT EXISTS idx_jobs_scraped_at ON jobs(scraped_at DESC);

            -- Application tracker table
            CREATE TABLE IF NOT EXISTS app_tracker (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                company     TEXT    NOT NULL,
                role        TEXT    NOT NULL,
                url         TEXT,
                stage       TEXT    NOT NULL DEFAULT 'Applied',
                note        TEXT,
                applied_at  TEXT    DEFAULT (date('now')),
                updated_at  TEXT    DEFAULT (datetime('now'))
            );
        """)
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN posted_at TEXT")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN last_seen_at TEXT")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN fingerprint TEXT")
        except Exception:
            pass
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_posted_at ON jobs(COALESCE(posted_at, scraped_at) DESC)")
        except Exception:
            pass
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_last_seen ON jobs(COALESCE(last_seen_at, scraped_at) DESC)")
        except Exception:
            pass
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint ON jobs(fingerprint)")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE seen_jobs ADD COLUMN reason TEXT")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE seen_jobs ADD COLUMN filter_version INTEGER DEFAULT 1")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN job_class TEXT")
        except Exception:
            pass
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_class ON jobs(job_class)")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN breakdown_json TEXT")
        except Exception:
            pass

        # Multi-tenant user, profile, and job score schema (D9)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                token       TEXT    UNIQUE NOT NULL,
                created_at  TEXT    DEFAULT (datetime('now'))
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS profiles (
                user_id     INTEGER PRIMARY KEY,
                data_json   TEXT    NOT NULL,
                updated_at  TEXT    DEFAULT (datetime('now')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS job_scores (
                user_id          INTEGER NOT NULL,
                job_id           TEXT    NOT NULL,
                score            REAL    DEFAULT 0.0,
                explanation_json TEXT,
                updated_at       TEXT    DEFAULT (datetime('now')),
                PRIMARY KEY (user_id, job_id),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
        """)
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_users_token ON users(token)")
        except Exception:
            pass
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_job_scores_user ON job_scores(user_id, score DESC)")
        except Exception:
            pass

        # Feedback signal table (M6)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS feedback (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id      TEXT NOT NULL,
                action      TEXT NOT NULL CHECK(action IN ('save','hide','apply')),
                created_at  TEXT DEFAULT (datetime('now'))
            );
        """)
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_feedback_job ON feedback(job_id)")
        except Exception:
            pass
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_feedback_action ON feedback(action)")
        except Exception:
            pass

        # P0-2a Multi-user per-user data migrations
        _add_column_if_missing(conn, "app_tracker", "user_id", "INTEGER")
        _add_column_if_missing(conn, "feedback", "user_id", "INTEGER")
        conn.execute("""CREATE TABLE IF NOT EXISTS user_interactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL,
            action TEXT NOT NULL, ts REAL NOT NULL, user_id INTEGER)""")
        _add_column_if_missing(conn, "user_interactions", "user_id", "INTEGER")
        conn.execute("""CREATE TABLE IF NOT EXISTS user_saved (
            user_id INTEGER NOT NULL, job_id INTEGER NOT NULL,
            saved_at TEXT DEFAULT (datetime('now')), PRIMARY KEY (user_id, job_id))""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_feedback_user ON feedback(user_id, action)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tracker_user ON app_tracker(user_id)")
        # legacy rows (user_id NULL) belong to the owner = the 'default' user
        conn.execute("INSERT OR IGNORE INTO users (token) VALUES ('default')")
        conn.execute("""UPDATE app_tracker SET user_id=(SELECT id FROM users WHERE token='default')
            WHERE user_id IS NULL""")
        conn.execute("""UPDATE feedback SET user_id=(SELECT id FROM users WHERE token='default')
            WHERE user_id IS NULL""")
        conn.execute("""INSERT OR IGNORE INTO user_saved (user_id, job_id)
            SELECT (SELECT id FROM users WHERE token='default'), id FROM jobs WHERE is_saved=1""")
    logger.info("Database initialized at %s", db_path or os.environ.get("SEARCHY_DB") or str(DB_PATH))


def safe_int(value: Any, default: int = 15, lo: Optional[int] = 1, hi: Optional[int] = 100) -> int:
    """
    Safely converts value to int bounded within [lo, hi].
    Raises ValueError if value is provided but cannot be converted to int.
    """
    if value is None or value == "":
        return default
    try:
        val = int(value)
        if lo is not None and val < lo:
            return lo
        if hi is not None and val > hi:
            return hi
        return val
    except (ValueError, TypeError):
        raise ValueError(f"Invalid integer: {value}")


def get_job_by_id(job_id_or_pk: Union[int, str], db_path: Optional[str] = None) -> Optional[dict]:
    """
    Indexed lookup of a single job by its integer primary key (id) or string job_id.
    Prevents full-table scans.
    """
    with get_conn(db_path) as conn:
        row = None
        if isinstance(job_id_or_pk, int) or (
            isinstance(job_id_or_pk, str) and job_id_or_pk.isascii() and job_id_or_pk.isdigit() and len(job_id_or_pk) <= 18
        ):
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (int(job_id_or_pk),)).fetchone()
        if not row:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ? LIMIT 1", (str(job_id_or_pk),)).fetchone()
        if row:
            res = dict(row)
            if res.get("tags"):
                try:
                    res["tags"] = json.loads(res["tags"])
                except Exception:
                    pass
            if res.get("breakdown_json"):
                try:
                    res["breakdown"] = json.loads(res["breakdown_json"])
                except Exception:
                    res["breakdown"] = {}
            return res
        return None


_USER_CACHE_LOCK = threading.Lock()
_USER_CACHE: dict[tuple, dict] = {}


def get_or_create_user(token: str, db_path: Optional[str] = None) -> dict:
    """Gets or creates a user account by token."""
    scope = db_path or os.environ.get("SEARCHY_DB") or os.getenv("TURSO_DATABASE_URL") or str(DB_PATH)
    cache_key = (scope, token)
    with _USER_CACHE_LOCK:
        cached = _USER_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)

    with get_conn(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO users (token) VALUES (?)", (token,))
        row = conn.execute("SELECT id, token, created_at FROM users WHERE token = ?", (token,)).fetchone()
        user_dict = dict(row)

    with _USER_CACHE_LOCK:
        if len(_USER_CACHE) > 2000:
            _USER_CACHE.clear()
        _USER_CACHE[cache_key] = dict(user_dict)
    return user_dict


def save_user_profile(user_id: int, profile_data: dict, db_path: Optional[str] = None) -> None:
    """Saves or updates a user's resume/profile JSON."""
    data_str = json.dumps(profile_data)
    with get_conn(db_path) as conn:
        conn.execute("""
            INSERT INTO profiles (user_id, data_json, updated_at)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(user_id) DO UPDATE SET
                data_json = excluded.data_json,
                updated_at = excluded.updated_at
        """, (user_id, data_str))


def get_user_profile(user_id: int, db_path: Optional[str] = None) -> Optional[dict]:
    """Retrieves a user's parsed profile JSON."""
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT data_json FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
        if row and row[0]:
            try:
                return json.loads(row[0])
            except Exception:
                return None
        return None


def get_all_user_profiles(limit: int = 50, db_path: Optional[str] = None) -> list[tuple[int, dict]]:
    """Retrieves all user profiles up to limit ordered by updated_at DESC."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT user_id, data_json FROM profiles ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        results = []
        for r in rows:
            uid, data_str = r[0], r[1]
            if data_str:
                try:
                    p = json.loads(data_str)
                    if isinstance(p, dict):
                        results.append((uid, p))
                except Exception:
                    pass
        return results


def save_user_job_score(
    user_id: int,
    job_id: str,
    score: float,
    explanation: Optional[dict] = None,
    db_path: Optional[str] = None,
) -> None:
    """Saves or updates a user-specific match score and explanation for a job."""
    exp_str = json.dumps(explanation) if explanation else None
    with get_conn(db_path) as conn:
        conn.execute("""
            INSERT INTO job_scores (user_id, job_id, score, explanation_json, updated_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            ON CONFLICT(user_id, job_id) DO UPDATE SET
                score = excluded.score,
                explanation_json = excluded.explanation_json,
                updated_at = excluded.updated_at
        """, (user_id, str(job_id), score, exp_str))


def get_user_job_score(user_id: int, job_id: str, db_path: Optional[str] = None) -> Optional[dict]:
    """Retrieves a user-specific match score for a job."""
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT user_id, job_id, score, explanation_json FROM job_scores WHERE user_id = ? AND job_id = ?",
            (user_id, str(job_id)),
        ).fetchone()
        if row:
            res = dict(row)
            if res.get("explanation_json"):
                try:
                    res["explanation"] = json.loads(res["explanation_json"])
                except Exception:
                    pass
            return res
        return None


def save_user_job_scores_batch(
    user_id: int,
    rows: list[tuple[str, float, Optional[dict]]],
    db_path: Optional[str] = None,
) -> None:
    """Batch upserts user-specific match scores and explanations in one transaction."""
    if not rows:
        return
    payload = [
        (user_id, str(job_id), score, json.dumps(exp) if exp else None)
        for job_id, score, exp in rows
    ]
    with get_conn(db_path) as conn:
        conn.executemany("""
            INSERT INTO job_scores (user_id, job_id, score, explanation_json, updated_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            ON CONFLICT(user_id, job_id) DO UPDATE SET
                score = excluded.score,
                explanation_json = excluded.explanation_json,
                updated_at = excluded.updated_at
        """, payload)


def get_user_job_scores_map(
    user_id: int,
    job_ids: list[str],
    db_path: Optional[str] = None,
) -> dict[str, dict]:
    """Fetches a mapping of job_id -> {score, explanation} for a user."""
    if not job_ids:
        return {}
    out: dict[str, dict] = {}
    str_ids = [str(jid) for jid in job_ids]
    with get_conn(db_path) as conn:
        for i in range(0, len(str_ids), 500):
            chunk = str_ids[i:i + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT job_id, score, explanation_json FROM job_scores WHERE user_id = ? AND job_id IN ({placeholders})",
                [user_id] + chunk,
            ).fetchall()
            for r in rows:
                entry = {"score": r[1], "explanation": None}
                if r[2]:
                    try:
                        entry["explanation"] = json.loads(r[2])
                    except Exception:
                        pass
                out[str(r[0])] = entry
    return out


FILTER_VERSION = 1


def is_seen(job_id: str, source: str, db_path: Optional[str] = None) -> bool:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM seen_jobs WHERE job_id=? AND source=?", (job_id, source)
        ).fetchone()
        return row is not None


def mark_seen(
    job_id: str,
    source: str,
    reason: Optional[str] = None,
    filter_version: int = FILTER_VERSION,
    db_path: Optional[str] = None,
) -> None:
    with get_conn(db_path) as conn:
        conn.execute("""
            INSERT INTO seen_jobs (job_id, source, reason, filter_version)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(job_id, source) DO UPDATE SET
                reason = excluded.reason,
                filter_version = excluded.filter_version,
                seen_at = datetime('now')
        """, (str(job_id), str(source), reason, int(filter_version)))


def mark_seen_many(
    pairs: list,
    db_path: Optional[str] = None,
    filter_version: int = FILTER_VERSION,
) -> None:
    """Batch-marks multiple items in seen_jobs with reason and filter_version in a single connection."""
    if not pairs:
        return
    rows = []
    for p in pairs:
        if not p:
            continue
        if isinstance(p, dict):
            jid = str(p.get("job_id") or p.get("id", ""))
            src = str(p.get("source", ""))
            reason = p.get("reject_reason") or p.get("reason")
            f_ver = p.get("filter_version", filter_version)
        elif len(p) >= 4:
            jid, src, reason, f_ver = p[0], p[1], p[2], p[3]
        elif len(p) == 3:
            jid, src, reason = p[0], p[1], p[2]
            f_ver = filter_version
        else:
            jid, src = p[0], p[1]
            reason, f_ver = None, filter_version
        if jid and src:
            rows.append((str(jid), str(src), reason, int(f_ver)))

    if not rows:
        return

    with get_conn(db_path) as conn:
        conn.executemany("""
            INSERT INTO seen_jobs (job_id, source, reason, filter_version)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(job_id, source) DO UPDATE SET
                reason = excluded.reason,
                filter_version = excluded.filter_version,
                seen_at = datetime('now')
        """, rows)


def filter_unseen(
    jobs: list[dict],
    filter_version: int = FILTER_VERSION,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    Filters a list of job dicts in batches, returning only those not yet in seen_jobs.
    Treats rows with an older filter_version (< filter_version) as unseen so they can be re-evaluated.
    Executes in a single database connection using chunked queries to avoid N+1 roundtrips.
    """
    if not jobs:
        return []

    pairs = [
        (str(j.get("job_id") or j.get("id", "")), str(j.get("source", "")))
        for j in jobs
        if (j.get("job_id") or j.get("id")) and j.get("source")
    ]
    if not pairs:
        return jobs

    seen_set = set()
    pair_set = set(pairs)
    with get_conn(db_path) as conn:
        chunk_size = 100
        for i in range(0, len(pairs), chunk_size):
            chunk = pairs[i:i + chunk_size]
            jids = list(dict.fromkeys(p[0] for p in chunk))
            placeholders = ",".join("?" * len(jids))
            rows = conn.execute(
                f"SELECT job_id, source FROM seen_jobs WHERE filter_version >= ? AND job_id IN ({placeholders})",
                [filter_version] + jids,
            ).fetchall()
            for r in rows:
                pair = (str(r[0]), str(r[1]))
                if pair in pair_set:
                    seen_set.add(pair)

    return [
        j for j in jobs
        if (str(j.get("job_id") or j.get("id", "")), str(j.get("source", ""))) not in seen_set
    ]


def insert_job(job: dict, db_path: Optional[str] = None) -> bool:
    """
    Insert a job dict. Returns True if inserted (new), False if duplicate/merged.
    Updates last_seen_at and keeps richest description on conflict or matching fingerprint.
    Expected keys: job_id, source, title, company, location, duration,
                   stipend, url, tags(list), description, match_score, scraped_at, posted_at, last_seen_at
    """
    from utils.dedup import fingerprint
    fp = job.get("fingerprint") or fingerprint(job)
    tags_json = json.dumps(job.get("tags", [])) if not isinstance(job.get("tags"), str) else job.get("tags")
    scraped_at = job.get("scraped_at", datetime.now().isoformat())
    posted_at = job.get("posted_at")
    last_seen_at = job.get("last_seen_at") or scraped_at
    desc = job.get("description") or ""
    score = float(job.get("match_score") or job.get("score") or 0.0)
    bd = job.get("breakdown")
    bd_json = json.dumps(bd) if isinstance(bd, dict) else (job.get("breakdown_json") or None)

    try:
        with get_conn(db_path) as conn:
            existing = conn.execute(
                "SELECT id, description, match_score FROM jobs WHERE fingerprint = ? LIMIT 1",
                (fp,)
            ).fetchone()

            if existing:
                exist_id, exist_desc, exist_score = existing
                exist_desc = exist_desc or ""
                new_desc = desc if len(desc) > len(exist_desc) else exist_desc
                new_score = max(score, float(exist_score or 0.0))
                conn.execute("""
                    UPDATE jobs
                    SET description = ?, last_seen_at = ?, match_score = ?,
                        breakdown_json = COALESCE(?, breakdown_json)
                    WHERE id = ?
                """, (new_desc, last_seen_at, new_score, bd_json, exist_id))
                return False

            conn.execute("""
                INSERT INTO jobs
                    (job_id, source, title, company, location, duration,
                     stipend, url, tags, description, match_score, breakdown_json, scraped_at, posted_at, last_seen_at, fingerprint)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id, source) DO UPDATE SET
                    last_seen_at = excluded.last_seen_at,
                    description = CASE WHEN length(excluded.description) > length(jobs.description) THEN excluded.description ELSE jobs.description END,
                    match_score = excluded.match_score,
                    breakdown_json = COALESCE(excluded.breakdown_json, jobs.breakdown_json),
                    fingerprint = excluded.fingerprint
            """, (
                job["job_id"], job["source"], job["title"],
                job.get("company"), job.get("location"), job.get("duration"),
                job.get("stipend"), job["url"], tags_json,
                desc, score, bd_json, scraped_at,
                posted_at, last_seen_at, fp
            ))
            return conn.execute(
                "SELECT changes()"
            ).fetchone()[0] > 0
    except sqlite3.IntegrityError:
        return False


def insert_jobs(jobs: list[dict], db_path: Optional[str] = None) -> int:
    """
    Batch inserts multiple job dicts in a single connection.
    Deduplicates cross-platform listings using fingerprints, keeping the richer description
    and updating last_seen_at.
    Returns the count of successfully inserted rows.
    """
    if not jobs:
        return 0

    from utils.dedup import fingerprint

    now_iso = datetime.now().isoformat()
    # Deduplicate intra-batch by fingerprint, keeping richest description and highest score
    merged_by_fp: dict[str, dict] = {}
    for job in jobs:
        jid = str(job.get("job_id") or job.get("id", ""))
        src = str(job.get("source", ""))
        title = str(job.get("title", ""))
        if not jid or not src or not title:
            continue
        fp = job.get("fingerprint") or fingerprint(job)
        tags_json = json.dumps(job.get("tags", [])) if not isinstance(job.get("tags"), str) else job.get("tags")
        scraped_at = job.get("scraped_at") or now_iso
        posted_at = job.get("posted_at")
        last_seen_at = job.get("last_seen_at") or now_iso
        desc = job.get("description") or ""
        score = float(job.get("match_score") or job.get("score") or 0.0)
        bd = job.get("breakdown")
        bd_json = json.dumps(bd) if isinstance(bd, dict) else (job.get("breakdown_json") or None)

        prev = merged_by_fp.get(fp)
        if prev is None:
            merged_by_fp[fp] = {
                "jid": jid, "src": src, "title": title,
                "company": job.get("company"), "location": job.get("location"),
                "duration": job.get("duration"), "stipend": job.get("stipend"),
                "url": str(job.get("url", "#")), "tags_json": tags_json,
                "desc": desc, "score": score, "bd_json": bd_json,
                "scraped_at": scraped_at, "posted_at": posted_at,
                "last_seen_at": last_seen_at, "fp": fp,
            }
        else:
            if len(desc) > len(prev["desc"]):
                prev["desc"] = desc
            if score > prev["score"]:
                prev["score"] = score
                if bd_json:
                    prev["bd_json"] = bd_json

    if not merged_by_fp:
        return 0

    fps = list(merged_by_fp.keys())
    existing_map: dict[str, tuple] = {}
    inserted_count = 0

    with get_conn(db_path) as conn:
        for i in range(0, len(fps), 100):
            chunk = fps[i:i + 100]
            placeholders = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT id, fingerprint, description, match_score FROM jobs WHERE fingerprint IN ({placeholders})",
                chunk,
            ).fetchall()
            for r in rows:
                existing_map[str(r[1])] = (r[0], r[2] or "", float(r[3] or 0.0))

        to_update = []
        to_insert = []
        for fp, item in merged_by_fp.items():
            if fp in existing_map:
                exist_id, exist_desc, exist_score = existing_map[fp]
                new_desc = item["desc"] if len(item["desc"]) > len(exist_desc) else exist_desc
                new_score = max(item["score"], exist_score)
                to_update.append((new_desc, item["last_seen_at"], new_score, item["bd_json"], exist_id))
            else:
                to_insert.append((
                    item["jid"], item["src"], item["title"],
                    item["company"], item["location"], item["duration"],
                    item["stipend"], item["url"], item["tags_json"],
                    item["desc"], item["score"], item["bd_json"],
                    item["scraped_at"], item["posted_at"], item["last_seen_at"], fp,
                ))
                inserted_count += 1

        if to_update:
            conn.executemany("""
                UPDATE jobs
                SET description = ?, last_seen_at = ?, match_score = ?,
                    breakdown_json = COALESCE(?, breakdown_json)
                WHERE id = ?
            """, to_update)

        if to_insert:
            conn.executemany("""
                INSERT INTO jobs
                    (job_id, source, title, company, location, duration,
                     stipend, url, tags, description, match_score, breakdown_json, scraped_at, posted_at, last_seen_at, fingerprint)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id, source) DO UPDATE SET
                    last_seen_at = excluded.last_seen_at,
                    description = CASE WHEN length(excluded.description) > length(jobs.description) THEN excluded.description ELSE jobs.description END,
                    match_score = excluded.match_score,
                    breakdown_json = COALESCE(excluded.breakdown_json, jobs.breakdown_json),
                    fingerprint = excluded.fingerprint
            """, to_insert)

    return inserted_count


def get_unnotified_jobs(
    min_score: float = 0.0,
    limit: int = 50,
    db_path: Optional[str] = None,
) -> list[dict]:
    with get_conn(db_path) as conn:
        rows = conn.execute("""
            SELECT * FROM jobs
            WHERE is_notified = 0 AND match_score >= ?
            ORDER BY match_score DESC, COALESCE(posted_at, scraped_at) DESC
            LIMIT ?
        """, (min_score, limit)).fetchall()
        return [dict(r) for r in rows]


def get_top_jobs(
    limit: int = 20,
    min_score: float = 0.0,
    source: Optional[str] = None,
    db_path: Optional[str] = None,
) -> list[dict]:
    query = "SELECT * FROM jobs WHERE match_score >= ?"
    params: list = [min_score]
    if source:
        query += " AND source = ?"
        params.append(source)
    query += " ORDER BY match_score DESC, COALESCE(posted_at, scraped_at) DESC LIMIT ?"
    params.append(limit)
    with get_conn(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def get_jobs_filtered(
    days: Optional[int] = None,
    min_score: float = 0.0,
    source: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    include_hidden: bool = False,
    user_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> list[dict]:
    """
    High-performance indexed query filtering by date cutoff and match score at SQL level.
    Portals (PMIS, official government) are always preserved.
    Excludes jobs unseen for >14 days unless saved in user_saved or source is portal/pmis/static.
    Excludes hidden jobs for the given user_id unless include_hidden is True.
    """
    from datetime import datetime, timedelta

    effective_sql_min = min_score if (user_id is None or user_id == 1) else 0.0
    cutoff_14d = (datetime.now() - timedelta(days=14)).isoformat()
    if user_id is not None:
        saved_clause = "id IN (SELECT job_id FROM user_saved WHERE user_id = ?)"
        params: list[Any] = [effective_sql_min, user_id, cutoff_14d]
    else:
        saved_clause = "id IN (SELECT job_id FROM user_saved)"
        params = [effective_sql_min, cutoff_14d]

    query = f"""
        SELECT * FROM jobs
        WHERE match_score >= ?
          AND (is_saved = 1
               OR {saved_clause}
               OR COALESCE(last_seen_at, scraped_at) >= ?
               OR source LIKE '%pmis%'
               OR source LIKE '%portal%'
               OR source LIKE '%static%')
    """

    if not include_hidden:
        if user_id is not None:
            query += """
              AND CAST(id AS TEXT) NOT IN (SELECT job_id FROM feedback WHERE action = 'hide' AND user_id = ?)
              AND (job_id IS NULL OR job_id NOT IN (SELECT job_id FROM feedback WHERE action = 'hide' AND user_id = ?))
            """
            params.extend([user_id, user_id])
        else:
            query += """
              AND CAST(id AS TEXT) NOT IN (SELECT job_id FROM feedback WHERE action = 'hide')
              AND (job_id IS NULL OR job_id NOT IN (SELECT job_id FROM feedback WHERE action = 'hide'))
            """

    if days is not None and days > 0:
        cutoff = (datetime.now() - timedelta(days=days)).isoformat()
        query += " AND (COALESCE(posted_at, scraped_at) >= ? OR source LIKE '%pmis%' OR source LIKE '%portal%' OR source LIKE '%static%')"
        params.append(cutoff)

    if source:
        query += " AND source LIKE ?"
        params.append(f"%{source}%")

    query += " ORDER BY match_score DESC, COALESCE(posted_at, scraped_at) DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    with get_conn(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def touch_last_seen(jobs: list, db_path: Optional[str] = None) -> int:
    """
    Updates last_seen_at = datetime.now().isoformat() for existing jobs matching
    (job_id, source) or fingerprint.
    Returns the number of rows touched.
    """
    if not jobs:
        return 0
    from utils.dedup import fingerprint
    from datetime import datetime

    now = datetime.now().isoformat()
    job_keys = []
    for j in jobs:
        jid = str(j.get("job_id") or j.get("id") or "")
        src = str(j.get("source") or "")
        fp = j.get("fingerprint") or ""
        if not fp and (j.get("title") or j.get("company")):
            try:
                fp = fingerprint(j)
            except Exception:
                fp = ""
        if jid or fp:
            job_keys.append((now, jid, src, fp))

    if not job_keys:
        return 0

    touched = 0
    with get_conn(db_path) as conn:
        for i in range(0, len(job_keys), 500):
            chunk = job_keys[i:i + 500]
            cur = conn.executemany(
                """UPDATE jobs
                   SET last_seen_at = ?
                   WHERE (job_id = ? AND source = ? AND job_id != '')
                      OR (fingerprint = ? AND fingerprint != '')""",
                chunk
            )
            if cur.rowcount and cur.rowcount > 0:
                touched += cur.rowcount
    return touched


def purge_old_jobs(retention_days: int = 60, db_path: Optional[str] = None) -> int:
    """
    Deletes unsaved jobs older than retention_days that haven't been seen recently.
    Returns the number of deleted rows.
    """
    from datetime import datetime, timedelta
    cutoff = (datetime.now() - timedelta(days=retention_days)).isoformat()
    with get_conn(db_path) as conn:
        cursor = conn.execute("""
            DELETE FROM jobs
            WHERE is_saved = 0
              AND id NOT IN (SELECT job_id FROM user_saved)
              AND COALESCE(last_seen_at, scraped_at) < ?
              AND source NOT LIKE '%pmis%'
              AND source NOT LIKE '%portal%'
              AND source NOT LIKE '%static%'
        """, (cutoff,))
        return cursor.rowcount if cursor.rowcount is not None else 0


def get_all_jobs(
    limit: int = 200,
    offset: int = 0,
    db_path: Optional[str] = None,
) -> list[dict]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY scraped_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [dict(r) for r in rows]


def get_saved_jobs(user_id: int = 1, db_path: Optional[str] = None) -> list[dict]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT j.* FROM jobs j JOIN user_saved s ON s.job_id=j.id WHERE s.user_id=? ORDER BY j.match_score DESC",
            (user_id,)
        ).fetchall()
        jobs = [dict(r) for r in rows]
    if jobs:
        qids = [str(j["id"]) for j in jobs if j.get("id") is not None]
        qids += [str(j["job_id"]) for j in jobs if j.get("job_id")]
        scores_map = get_user_job_scores_map(user_id, qids, db_path=db_path)
        for j in jobs:
            j["is_saved"] = 1
            us = scores_map.get(str(j.get("id"))) or scores_map.get(str(j.get("job_id")))
            if us is not None:
                j["score"] = us["score"]
                j["match_score"] = us["score"]
        jobs.sort(key=lambda x: float(x.get("score") or x.get("match_score") or 0.0), reverse=True)
    return jobs


def mark_notified(job_ids: list, db_path: Optional[str] = None) -> None:
    if not job_ids:
        return
    int_ids = [jid for jid in job_ids if isinstance(jid, int)]
    str_ids = [str(jid) for jid in job_ids if isinstance(jid, str)]
    with get_conn(db_path) as conn:
        if int_ids:
            placeholders = ",".join("?" * len(int_ids))
            conn.execute(f"UPDATE jobs SET is_notified=1 WHERE id IN ({placeholders})", int_ids)
        if str_ids:
            placeholders = ",".join("?" * len(str_ids))
            conn.execute(f"UPDATE jobs SET is_notified=1 WHERE job_id IN ({placeholders})", str_ids)



def toggle_saved(job_id: int, user_id: int = 1, db_path: Optional[str] = None) -> bool:
    """
    Toggle saved state in user_saved for the specific user_id.
    Returns True if now saved, False if removed.
    """
    with get_conn(db_path) as conn:
        exists = conn.execute(
            "SELECT 1 FROM user_saved WHERE user_id=? AND job_id=?",
            (user_id, job_id)
        ).fetchone()
        if exists:
            conn.execute("DELETE FROM user_saved WHERE user_id=? AND job_id=?", (user_id, job_id))
            return False
        else:
            conn.execute("INSERT OR IGNORE INTO user_saved (user_id, job_id) VALUES (?, ?)", (user_id, job_id))
            return True


def log_notification(
    job_id: str, source: str, channel: str, status: str,
    error_msg: Optional[str] = None, db_path: Optional[str] = None,
) -> None:
    with get_conn(db_path) as conn:
        conn.execute("""
            INSERT INTO notifications (job_id, source, channel, status, error_msg)
            VALUES (?,?,?,?,?)
        """, (job_id, source, channel, status, error_msg))


def log_scrape(
    source: str, status: str, jobs_found: int = 0,
    jobs_new: int = 0, message: Optional[str] = None,
    db_path: Optional[str] = None,
) -> None:
    with get_conn(db_path) as conn:
        conn.execute("""
            INSERT INTO scrape_logs (source, status, jobs_found, jobs_new, message)
            VALUES (?,?,?,?,?)
        """, (source, status, jobs_found, jobs_new, message))


def get_stats(user_id: Optional[int] = None, db_path: Optional[str] = None) -> dict:
    with get_conn(db_path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        new_today = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE DATE(scraped_at)=DATE('now')"
        ).fetchone()[0]
        if user_id is not None:
            user_sc_count = conn.execute(
                "SELECT COUNT(*) FROM job_scores WHERE user_id=?", (user_id,)
            ).fetchone()[0] or 0
            if user_sc_count > 0:
                top_score = conn.execute(
                    "SELECT MAX(score) FROM job_scores WHERE user_id=?", (user_id,)
                ).fetchone()[0] or 0
                avg_score = conn.execute(
                    "SELECT AVG(score) FROM job_scores WHERE user_id=? AND score > 0", (user_id,)
                ).fetchone()[0] or 0
            else:
                top_score = conn.execute(
                    "SELECT MAX(match_score) FROM jobs"
                ).fetchone()[0] or 0
                avg_score = conn.execute(
                    "SELECT AVG(match_score) FROM jobs WHERE match_score > 0"
                ).fetchone()[0] or 0
        else:
            top_score = conn.execute(
                "SELECT MAX(match_score) FROM jobs"
            ).fetchone()[0] or 0
            avg_score = conn.execute(
                "SELECT AVG(match_score) FROM jobs WHERE match_score > 0"
            ).fetchone()[0] or 0
        notified = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE is_notified=1"
        ).fetchone()[0]
        if user_id is not None:
            saved = conn.execute(
                "SELECT COUNT(*) FROM user_saved WHERE user_id=?", (user_id,)
            ).fetchone()[0]
        else:
            saved = conn.execute(
                "SELECT COUNT(*) FROM user_saved"
            ).fetchone()[0]
        return {
            "total_jobs":      total,
            "new_today":       new_today,
            "top_score":       round(top_score, 1),
            "top_match_score": round(top_score, 1),  # kept for backward compat
            "avg_score":       round(avg_score, 1),
            "notified":        notified,
            "saved":           saved,
            "saved_jobs":      saved,  # kept for backward compat
        }


# ── Application Tracker CRUD ──────────────────────────────────────────────────
def get_tracker_entries(user_id: int = 1, db_path: Optional[str] = None) -> list[dict]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM app_tracker WHERE user_id=? ORDER BY updated_at DESC",
            (user_id,)
        ).fetchall()
        return [dict(r) for r in rows]


def add_tracker_entry(company: str, role: str, url: str = "",
                      stage: str = "Applied", note: str = "",
                      user_id: int = 1,
                      db_path: Optional[str] = None) -> int:
    with get_conn(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO app_tracker (company, role, url, stage, note, user_id) VALUES (?,?,?,?,?,?)",
            (company, role, url, stage, note, user_id)
        )
        return cur.lastrowid


def update_tracker_stage(entry_id: int, stage: str, user_id: int = 1, db_path: Optional[str] = None) -> bool:
    with get_conn(db_path) as conn:
        cur = conn.execute(
            "UPDATE app_tracker SET stage=?, updated_at=datetime('now') WHERE id=? AND user_id=?",
            (stage, entry_id, user_id)
        )
        return (cur.rowcount or 0) > 0


def delete_tracker_entry(entry_id: int, user_id: int = 1, db_path: Optional[str] = None) -> bool:
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM app_tracker WHERE id=? AND user_id=?", (entry_id, user_id))
        return (cur.rowcount or 0) > 0


def update_match_scores(scores: dict[int, float], db_path: Optional[str] = None) -> None:
    """Batch update match scores: {job_db_id: score}"""
    with get_conn(db_path) as conn:
        conn.executemany(
            "UPDATE jobs SET match_score=? WHERE id=?",
            [(score, jid) for jid, score in scores.items()],
        )


def record_feedback(job_id: str, action: str, user_id: int = 1, db_path: Optional[str] = None) -> bool:
    """
    Record user feedback action ('save', 'hide', 'apply') for a job for a specific user.
    """
    action = action.lower().strip()
    if action not in ('save', 'hide', 'apply'):
        raise ValueError(f"Invalid feedback action: {action}. Must be one of ('save', 'hide', 'apply')")
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO feedback (job_id, action, user_id, created_at) VALUES (?, ?, ?, datetime('now'))",
            (str(job_id), action, user_id)
        )
        return True


def unhide_job(job_id_or_pk: Union[int, str], user_id: int = 1, db_path: Optional[str] = None) -> bool:
    """
    Remove hide feedback entries for a given job ID or primary key for a specific user.
    """
    jid = str(job_id_or_pk)
    with get_conn(db_path) as conn:
        conn.execute(
            "DELETE FROM feedback WHERE (job_id = ? OR job_id = CAST(? AS TEXT)) AND action = 'hide' AND user_id = ?",
            (jid, jid, user_id)
        )
        return True



def get_feedback_rows(user_id: int = 1, db_path: Optional[str] = None) -> list[dict]:
    """
    Retrieve all feedback rows for a specific user, enriched with job company, tags, and title.
    """
    with get_conn(db_path) as conn:
        rows = conn.execute("""
            SELECT f.id, f.job_id, f.action, f.created_at, j.company, j.tags, j.title
            FROM feedback f
            LEFT JOIN jobs j ON f.job_id = j.job_id OR f.job_id = CAST(j.id AS TEXT)
            WHERE f.user_id = ?
            ORDER BY f.id DESC
        """, (user_id,)).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            tags = d.get("tags")
            if tags and isinstance(tags, str):
                try:
                    d["tags"] = json.loads(tags)
                except Exception:
                    d["tags"] = []
            elif not tags:
                d["tags"] = []
            result.append(d)
        return result


if __name__ == "__main__":
    init_db()
    stats = get_stats()
    print("DB Stats:", json.dumps(stats, indent=2))
