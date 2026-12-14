"""Cache SQLite persistente per embedding e risposte LLM con invalidazione, LRU e recovery."""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from ..memory import data_dir

logger = logging.getLogger(__name__)

NORMALIZATION_RULES_VERSION = "2.4.3-norm-1"

_FINGERPRINT_FILES = (
    "openvino_model.xml",
    "openvino_model.bin",
    "openvino_tokenizer.xml",
    "tokenizer.json",
    "model_quint8_avx2.onnx",
    "config.json",
)


def compute_model_fingerprint(model_dir: str | Path | None, backend: str = "") -> str:
    """Calcola un fingerprint rapido ma sensibile a pesi, XML e tokenizer locali."""
    if not model_dir:
        return "unspecified"
    d = Path(model_dir)
    if not d.exists() or not d.is_dir():
        return f"missing:{backend}"

    h = hashlib.sha256()
    h.update(f"backend={backend}".encode())
    found_any = False
    for fname in _FINGERPRINT_FILES:
        fpath = d / fname
        if not fpath.is_file():
            continue
        found_any = True
        try:
            st = fpath.stat()
            h.update(f"{fname}:{st.st_size}:{st.st_mtime_ns}".encode())
            with fpath.open("rb") as fh:
                head = fh.read(65536)
                h.update(head)
                if st.st_size > 65536:
                    fh.seek(max(0, st.st_size - 65536))
                    h.update(fh.read(65536))
        except OSError:
            h.update(f"{fname}:unreadable".encode())
    if not found_any:
        return f"empty:{backend}"
    return h.hexdigest()[:24]


class AICacheManager:
    """Gestisce cache persistente SQLite su disco locale utente (separata dalla memoria associazioni)."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        enabled: bool = True,
        max_mb: float = 512.0,
    ) -> None:
        self.enabled = enabled
        self.path = Path(db_path).expanduser() if db_path else (data_dir() / "ai_cache.sqlite3")
        self.max_mb = max(0.001, float(max_mb)) if max_mb else 512.0
        self.embedding_hits = 0
        self.embedding_misses = 0
        self.llm_hits = 0
        self.llm_misses = 0
        self.cache_errors = 0
        if self.enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._ensure_ready()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=10.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            with conn:
                yield conn
        finally:
            conn.close()

    def _reset_corrupted_db(self, exc: Exception) -> None:
        self.cache_errors += 1
        logger.warning("Cache AI corrotta (%s): ripristino automatico di %s", exc, self.path)
        for suffix in ("", "-wal", "-shm"):
            target = Path(f"{self.path}{suffix}")
            try:
                if target.exists():
                    target.unlink()
            except OSError:
                pass
        self._init_schema()

    def _ensure_ready(self) -> None:
        try:
            self._init_schema()
        except sqlite3.DatabaseError as exc:
            self._reset_corrupted_db(exc)

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS embeddings_cache (
                    cache_key TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    vector BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    last_accessed_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS llm_cache (
                    cache_key TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    last_accessed_at TEXT NOT NULL DEFAULT ''
                );
                """
            )
            for table in ("embeddings_cache", "llm_cache"):
                cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "last_accessed_at" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN last_accessed_at TEXT NOT NULL DEFAULT ''")
                    conn.execute(f"UPDATE {table} SET last_accessed_at = created_at WHERE last_accessed_at = ''")

    def db_size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.path}{suffix}")
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total

    @staticmethod
    def make_embedding_key(
        text: str,
        *,
        model_id: str,
        dictionary_sha256: str,
        is_query: bool = False,
        model_fingerprint: str = "",
        inference_params: dict[str, Any] | None = None,
        normalization_version: str = NORMALIZATION_RULES_VERSION,
    ) -> str:
        raw = json.dumps(
            {
                "v": 2,
                "norm_v": normalization_version,
                "model": model_id,
                "fp": model_fingerprint,
                "inf": inference_params or {},
                "dict": dictionary_sha256,
                "q": is_query,
                "text": text,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def make_llm_key(
        task_type: str,
        payload: Any,
        *,
        model_id: str,
        dictionary_sha256: str,
        prompt_version: str,
        model_fingerprint: str = "",
        inference_params: dict[str, Any] | None = None,
        normalization_version: str = NORMALIZATION_RULES_VERSION,
    ) -> str:
        raw = json.dumps(
            {
                "v": prompt_version,
                "norm_v": normalization_version,
                "task": task_type,
                "model": model_id,
                "fp": model_fingerprint,
                "inf": inference_params or {},
                "dict": dictionary_sha256,
                "payload": payload,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get_embeddings_batch(self, keys: list[str], *, expected_dim: int) -> dict[str, np.ndarray]:
        if not self.enabled or not keys:
            self.embedding_misses += len(keys)
            return {}
        found: dict[str, np.ndarray] = {}
        now = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            with self._connect() as conn:
                hit_keys: list[str] = []
                for start in range(0, len(keys), 400):
                    chunk = keys[start : start + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT cache_key, dim, vector FROM embeddings_cache WHERE cache_key IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    for ckey, dim, blob in rows:
                        if int(dim) != expected_dim:
                            continue
                        arr = np.frombuffer(blob, dtype=np.float32)
                        if arr.size == expected_dim:
                            found[ckey] = arr.copy()
                            hit_keys.append(ckey)
                if hit_keys:
                    for start in range(0, len(hit_keys), 400):
                        chunk = hit_keys[start : start + 400]
                        placeholders = ",".join("?" for _ in chunk)
                        conn.execute(
                            f"UPDATE embeddings_cache SET last_accessed_at = ? WHERE cache_key IN ({placeholders})",
                            [now, *chunk],
                        )
        except sqlite3.DatabaseError as exc:
            self._reset_corrupted_db(exc)
            self.embedding_misses += len(keys)
            return {}

        self.embedding_hits += len(found)
        self.embedding_misses += len(keys) - len(found)
        return found

    def put_embeddings_batch(
        self,
        items: list[tuple[str, str, np.ndarray]],
    ) -> None:
        if not self.enabled or not items:
            return
        now = datetime.now(UTC).isoformat(timespec="seconds")
        rows = [
            (ckey, model_id, int(vec.shape[0]), np.asarray(vec, dtype=np.float32).tobytes(), now, now)
            for ckey, model_id, vec in items
        ]
        try:
            with self._connect() as conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO embeddings_cache
                        (cache_key, model_id, dim, vector, created_at, last_accessed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
        except sqlite3.DatabaseError as exc:
            self._reset_corrupted_db(exc)
            with self._connect() as conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO embeddings_cache
                        (cache_key, model_id, dim, vector, created_at, last_accessed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
        self.enforce_size_limit()

    def get_llm(self, cache_key: str) -> dict[str, Any] | None:
        if not self.enabled:
            self.llm_misses += 1
            return None
        try:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT payload_json FROM llm_cache WHERE cache_key = ?",
                    (cache_key,),
                ).fetchone()
                if row is not None:
                    now = datetime.now(UTC).isoformat(timespec="seconds")
                    conn.execute(
                        "UPDATE llm_cache SET last_accessed_at = ? WHERE cache_key = ?",
                        (now, cache_key),
                    )
        except sqlite3.DatabaseError as exc:
            self._reset_corrupted_db(exc)
            self.llm_misses += 1
            return None

        if row is None:
            self.llm_misses += 1
            return None
        try:
            data = json.loads(row[0])
            if isinstance(data, dict):
                self.llm_hits += 1
                return data
        except Exception:
            pass
        self.llm_misses += 1
        return None

    def put_llm(
        self,
        cache_key: str,
        *,
        model_id: str,
        task_type: str,
        payload: dict[str, Any],
    ) -> None:
        if not self.enabled:
            return
        now = datetime.now(UTC).isoformat(timespec="seconds")
        encoded = json.dumps(payload, ensure_ascii=False)
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO llm_cache
                        (cache_key, model_id, task_type, payload_json, created_at, last_accessed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (cache_key, model_id, task_type, encoded, now, now),
                )
        except sqlite3.DatabaseError as exc:
            self._reset_corrupted_db(exc)
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO llm_cache
                        (cache_key, model_id, task_type, payload_json, created_at, last_accessed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (cache_key, model_id, task_type, encoded, now, now),
                )
        self.enforce_size_limit()

    def _vacuum_and_checkpoint(self) -> None:
        conn = sqlite3.connect(str(self.path), timeout=10.0, isolation_level=None)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()

    def enforce_size_limit(self, max_mb: float | None = None) -> int:
        """Applica evizione LRU se il file cache supera il limite configurato in MB."""
        if not self.enabled or not self.path.is_file():
            return 0
        limit_mb = self.max_mb if max_mb is None else max(0.001, float(max_mb))
        limit_bytes = int(limit_mb * 1024 * 1024)
        if self.db_size_bytes() <= limit_bytes:
            return 0

        evicted = 0
        try:
            for _ in range(25):
                with self._connect() as conn:
                    emb_n = int(conn.execute("SELECT COUNT(*) FROM embeddings_cache").fetchone()[0])
                    llm_n = int(conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0])
                    total_n = emb_n + llm_n
                    if total_n == 0:
                        break
                    batch_n = max(1, total_n // 5)
                    candidates = conn.execute(
                        """
                        SELECT tbl, cache_key, ts FROM (
                            SELECT 'embeddings_cache' AS tbl, cache_key,
                                   COALESCE(NULLIF(last_accessed_at, ''), created_at) AS ts
                            FROM embeddings_cache
                            UNION ALL
                            SELECT 'llm_cache' AS tbl, cache_key,
                                   COALESCE(NULLIF(last_accessed_at, ''), created_at) AS ts
                            FROM llm_cache
                        )
                        ORDER BY ts ASC
                        LIMIT ?
                        """,
                        (batch_n,),
                    ).fetchall()
                    if not candidates:
                        break
                    emb_del = [k for tbl, k, _ in candidates if tbl == "embeddings_cache"]
                    llm_del = [k for tbl, k, _ in candidates if tbl == "llm_cache"]
                    if emb_del:
                        ph = ",".join("?" for _ in emb_del)
                        conn.execute(f"DELETE FROM embeddings_cache WHERE cache_key IN ({ph})", emb_del)
                        evicted += len(emb_del)
                    if llm_del:
                        ph = ",".join("?" for _ in llm_del)
                        conn.execute(f"DELETE FROM llm_cache WHERE cache_key IN ({ph})", llm_del)
                        evicted += len(llm_del)
                self._vacuum_and_checkpoint()
                if self.db_size_bytes() <= limit_bytes:
                    break
        except sqlite3.DatabaseError as exc:
            self._reset_corrupted_db(exc)
        return evicted

    def clear(
        self,
        *,
        scope: str = "all",
        model_id: str = "",
        older_than_days: int | None = None,
    ) -> int:
        """Svuota la cache selettivamente senza mai toccare associations.sqlite3."""
        if not self.enabled or not self.path.is_file():
            return 0
        normalized_scope = (scope or "all").strip().lower()
        if normalized_scope not in {"all", "embeddings", "llm"}:
            raise ValueError(f"Scope cache non valido: {scope}")

        tables: list[str] = []
        if normalized_scope in {"all", "embeddings"}:
            tables.append("embeddings_cache")
        if normalized_scope in {"all", "llm"}:
            tables.append("llm_cache")

        clauses: list[str] = []
        params: list[Any] = []
        if model_id.strip():
            clauses.append("model_id = ?")
            params.append(model_id.strip())
        if older_than_days is not None and older_than_days >= 0:
            cutoff = (datetime.now(UTC) - timedelta(days=int(older_than_days))).isoformat(timespec="seconds")
            clauses.append("created_at < ?")
            params.append(cutoff)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""

        deleted = 0
        try:
            with self._connect() as conn:
                for table in tables:
                    cur = conn.execute(f"DELETE FROM {table}{where_sql}", params)
                    deleted += max(0, cur.rowcount)
            self._vacuum_and_checkpoint()
        except sqlite3.DatabaseError as exc:
            self._reset_corrupted_db(exc)
        return deleted

    def stats(self) -> dict[str, Any]:
        emb_rows = llm_rows = 0
        if self.enabled and self.path.is_file():
            try:
                with self._connect() as conn:
                    emb_rows = int(conn.execute("SELECT COUNT(*) FROM embeddings_cache").fetchone()[0])
                    llm_rows = int(conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0])
            except sqlite3.DatabaseError as exc:
                self._reset_corrupted_db(exc)
        size_bytes = self.db_size_bytes() if self.enabled else 0
        return {
            "embedding_hits": self.embedding_hits,
            "embedding_misses": self.embedding_misses,
            "llm_hits": self.llm_hits,
            "llm_misses": self.llm_misses,
            "cached_embeddings": emb_rows,
            "cached_llm": llm_rows,
            "db_size_bytes": size_bytes,
            "db_size_mb": round(size_bytes / (1024 * 1024), 3),
            "max_mb": round(self.max_mb, 2),
            "cache_errors": self.cache_errors,
        }
