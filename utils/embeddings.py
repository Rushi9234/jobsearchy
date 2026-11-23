"""
utils/embeddings.py — Semantic Retrieval with SentenceTransformers (M5)
Embeds text queries and job descriptions using all-MiniLM-L6-v2.
Caches job embeddings in SQLite as float32 binary blobs.
"""

import os
import sqlite3
import logging
from typing import Optional, Union, List, Dict
import numpy as np

logger = logging.getLogger(__name__)

_MODEL = None
EMBEDDING_DIM = 384


def get_model():
    """Lazy-load the sentence-transformers model singleton."""
    global _MODEL
    if _MODEL is None:
        try:
            from sentence_transformers import SentenceTransformer
            _MODEL = SentenceTransformer("all-MiniLM-L6-v2")
            logger.info("Loaded SentenceTransformer all-MiniLM-L6-v2")
        except Exception as e:
            logger.warning("Failed to load SentenceTransformer: %s", e)
            _MODEL = False
    return _MODEL if _MODEL is not False else None


def embed(texts: Union[str, List[str]]) -> np.ndarray:
    """
    Generate normalized float32 embeddings for a string or list of strings.
    Returns 2D np.ndarray of shape (N, 384).
    """
    if isinstance(texts, str):
        texts = [texts]
    if not texts:
        return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)

    model = get_model()
    if model is None:
        return np.zeros((len(texts), EMBEDDING_DIM), dtype=np.float32)

    try:
        vecs = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        return np.array(vecs, dtype=np.float32)
    except Exception as e:
        logger.warning("Encoding failed: %s", e)
        return np.zeros((len(texts), EMBEDDING_DIM), dtype=np.float32)


def init_embeddings_table(db_path: Optional[str] = None):
    """Ensure job_embeddings table exists."""
    from database.db import get_conn
    with get_conn(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS job_embeddings (
                job_id      TEXT PRIMARY KEY,
                vector      BLOB NOT NULL,
                dim         INTEGER DEFAULT 384,
                updated_at  TEXT DEFAULT (datetime('now'))
            )
        """)


def store_job_embedding(job_id: str, vector: np.ndarray, db_path: Optional[str] = None):
    """Store single job vector as float32 bytes."""
    from database.db import get_conn
    init_embeddings_table(db_path)
    blob = vector.astype(np.float32).tobytes()
    with get_conn(db_path) as conn:
        conn.execute("""
            INSERT INTO job_embeddings (job_id, vector, dim, updated_at)
            VALUES (?, ?, ?, datetime('now'))
            ON CONFLICT(job_id) DO UPDATE SET
                vector = excluded.vector,
                updated_at = excluded.updated_at
        """, (str(job_id), blob, len(vector)))


def get_job_embeddings(job_ids: List[str], db_path: Optional[str] = None) -> Dict[str, np.ndarray]:
    """Retrieve cached job embeddings for a list of job IDs."""
    if not job_ids:
        return {}
    from database.db import get_conn
    init_embeddings_table(db_path)
    result = {}
    with get_conn(db_path) as conn:
        chunk_size = 500
        for i in range(0, len(job_ids), chunk_size):
            chunk = job_ids[i:i + chunk_size]
            placeholders = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT job_id, vector, dim FROM job_embeddings WHERE job_id IN ({placeholders})",
                [str(x) for x in chunk]
            ).fetchall()
            for r in rows:
                jid = r[0]
                blob = r[1]
                dim = r[2] or EMBEDDING_DIM
                vec = np.frombuffer(blob, dtype=np.float32)
                if len(vec) == dim:
                    result[jid] = vec
    return result


def compute_job_embeddings(jobs: List[dict], db_path: Optional[str] = None) -> Dict[str, np.ndarray]:
    """
    Ensure all given jobs have embeddings. Reads cached ones, encodes missing ones,
    persists new ones, and returns dict mapping job_id -> vector.
    """
    from database.db import get_conn
    init_embeddings_table(db_path)
    job_ids = [str(j.get("job_id") or j.get("id")) for j in jobs if (j.get("job_id") or j.get("id"))]
    cached = get_job_embeddings(job_ids, db_path)

    missing_jobs = [j for j in jobs if str(j.get("job_id") or j.get("id")) not in cached]
    if not missing_jobs:
        return cached

    from utils.matcher import _build_job_text
    missing_texts = [_build_job_text(j) for j in missing_jobs]
    encoded = embed(missing_texts)

    to_insert = []
    for j, vec in zip(missing_jobs, encoded):
        jid = str(j.get("job_id") or j.get("id"))
        cached[jid] = vec
        to_insert.append((jid, vec.astype(np.float32).tobytes(), len(vec)))

    if to_insert:
        with get_conn(db_path) as conn:
            conn.executemany("""
                INSERT INTO job_embeddings (job_id, vector, dim, updated_at)
                VALUES (?, ?, ?, datetime('now'))
                ON CONFLICT(job_id) DO UPDATE SET
                    vector = excluded.vector,
                    updated_at = excluded.updated_at
            """, to_insert)

    return cached
