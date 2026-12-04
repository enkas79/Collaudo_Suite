"""Cache SQLite persistente per embedding e risposte LLM con invalidazione automatica."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from ..memory import data_dir


class AICacheManager:
    """Gestisce cache persistente SQLite su disco locale utente."""

    def __init__(self, db_path: str | Path | None = None, *, enabled: bool = True) -> None:
        self.enabled = enabled
        self.path = Path(db_path).expanduser() if db_path else (data_dir() / "ai_cache.sqlite3")
        self.embedding_hits = 0
        self.embedding_misses = 0
        self.llm_hits = 0
        self.llm_misses = 0
        if self.enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS embeddings_cache (
                    cache_key TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    vector BLOB NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS llm_cache (
                    cache_key TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def make_embedding_key(
        text: str,
        *,
        model_id: str,
        dictionary_sha256: str,
        is_query: bool = False,
    ) -> str:
        raw = json.dumps(
            {
                "v": 1,
                "model": model_id,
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
    ) -> str:
        raw = json.dumps(
            {
                "v": prompt_version,
                "task": task_type,
                "model": model_id,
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
        with self._connect() as conn:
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
            (ckey, model_id, int(vec.shape[0]), np.asarray(vec, dtype=np.float32).tobytes(), now)
            for ckey, model_id, vec in items
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO embeddings_cache (cache_key, model_id, dim, vector, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                rows,
            )

    def get_llm(self, cache_key: str) -> dict[str, Any] | None:
        if not self.enabled:
            self.llm_misses += 1
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM llm_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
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
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO llm_cache (cache_key, model_id, task_type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (cache_key, model_id, task_type, encoded, now),
            )

    def clear(self) -> None:
        if not self.enabled or not self.path.is_file():
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM embeddings_cache")
            conn.execute("DELETE FROM llm_cache")

    def stats(self) -> dict[str, int]:
        emb_rows = llm_rows = 0
        if self.enabled and self.path.is_file():
            with self._connect() as conn:
                emb_rows = int(conn.execute("SELECT COUNT(*) FROM embeddings_cache").fetchone()[0])
                llm_rows = int(conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0])
        return {
            "embedding_hits": self.embedding_hits,
            "embedding_misses": self.embedding_misses,
            "llm_hits": self.llm_hits,
            "llm_misses": self.llm_misses,
            "cached_embeddings": emb_rows,
            "cached_llm": llm_rows,
        }
