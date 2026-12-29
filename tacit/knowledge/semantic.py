"""Optional sqlite-vec + multi-provider semantic retrieval with graceful FTS-only degradation."""

from __future__ import annotations

import importlib
import importlib.util
import math
import os
import sqlite3
import struct
from datetime import datetime, timezone
from typing import Any

from tacit.core.config import (
    EmbeddingConfig,
    TacitConfig,
    is_local_keyless_url,
    load_config,
    resolve_runtime_api_key,
)
from tacit.core.db import TacitDB

_VEC_META_KEY = "knowledge_vec_meta"
_DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
_DEFAULT_OLLAMA_MODEL = "nomic-embed-text"
_DEFAULT_OPENAI_URL = "https://api.openai.com/v1"
_DEFAULT_OPENAI_MODEL = "text-embedding-3-small"
_DEFAULT_GEMINI_MODEL = "text-embedding-004"
_DEFAULT_FASTEMBED_MODEL = "BAAI/bge-small-zh-v1.5"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _sqlite_vec_importable() -> bool:
    try:
        importlib.import_module("sqlite_vec")
        return True
    except Exception:
        return False


def _extract_configs(cfg: EmbeddingConfig | TacitConfig | None) -> tuple[EmbeddingConfig, TacitConfig | None]:
    if isinstance(cfg, EmbeddingConfig):
        return cfg, None
    if isinstance(cfg, TacitConfig):
        return cfg.embedding, cfg
    try:
        loaded = load_config()
        return loaded.embedding, loaded
    except Exception:
        return EmbeddingConfig(), None


def _resolve_provider(emb: EmbeddingConfig, tacit_cfg: TacitConfig | None) -> tuple[str, str]:
    """Resolve effective embedding provider without issuing network requests."""
    raw = (emb.provider or "auto").strip().lower()
    if raw == "off":
        return "off", "disabled by config"

    if raw == "auto":
        if _module_available("fastembed"):
            return "fastembed", ""
        if emb.base_url and is_local_keyless_url(emb.base_url):
            return "openai_compatible", ""
        if (os.environ.get("GEMINI_API_KEY") or "").strip():
            return "gemini", ""
        if (os.environ.get("OPENAI_API_KEY") or "").strip() or (
            os.environ.get("TACIT_API_KEY") or ""
        ).strip():
            return "openai_compatible", ""
        if tacit_cfg is not None:
            api_key, _ = resolve_runtime_api_key(tacit_cfg)
            if api_key and tacit_cfg.gateway.provider == "gemini_native":
                return "gemini", ""
            if api_key and tacit_cfg.gateway.provider == "openai_compatible":
                return "openai_compatible", ""
        return "off", "no embedding provider configured"

    if raw == "fastembed":
        if not _module_available("fastembed"):
            return "fastembed", "fastembed not installed"
        return "fastembed", ""

    if raw == "ollama":
        return "ollama", ""

    if raw == "openai_compatible":
        base_url = (emb.base_url or (tacit_cfg.gateway.base_url if tacit_cfg else "") or _DEFAULT_OPENAI_URL).strip()
        if is_local_keyless_url(base_url):
            return "openai_compatible", ""
        if (os.environ.get("OPENAI_API_KEY") or "").strip() or (
            os.environ.get("TACIT_API_KEY") or ""
        ).strip():
            return "openai_compatible", ""
        if tacit_cfg is not None and resolve_runtime_api_key(tacit_cfg)[0]:
            return "openai_compatible", ""
        return "openai_compatible", "no API key for openai_compatible embeddings"

    if raw == "gemini":
        if (os.environ.get("GEMINI_API_KEY") or "").strip():
            return "gemini", ""
        if tacit_cfg is not None and tacit_cfg.gateway.provider == "gemini_native":
            if resolve_runtime_api_key(tacit_cfg)[0]:
                return "gemini", ""
        return "gemini", "GEMINI_API_KEY not configured"

    return raw, f"unsupported embedding provider: {raw}"


def is_local_embedding_provider(cfg: EmbeddingConfig | TacitConfig | None = None) -> bool:
    """Return True iff the resolved embedding provider keeps all text on the local machine."""
    emb, tacit_cfg = _extract_configs(cfg)
    provider, _ = _resolve_provider(emb, tacit_cfg)
    if provider == "fastembed":
        return True
    if provider == "ollama":
        return is_local_keyless_url(emb.base_url or _DEFAULT_OLLAMA_URL)
    if provider == "openai_compatible":
        base_url = emb.base_url or (tacit_cfg.gateway.base_url if tacit_cfg else "") or _DEFAULT_OPENAI_URL
        return is_local_keyless_url(base_url)
    return False


def is_semantic_available(cfg: EmbeddingConfig | TacitConfig | None = None) -> dict[str, Any]:
    """Report semantic retrieval readiness without raising if optional dependencies are missing."""
    try:
        emb, tacit_cfg = _extract_configs(cfg)
        vec_ok = _sqlite_vec_importable()
        provider, provider_reason = _resolve_provider(emb, tacit_cfg)
        if provider == "off":
            return {
                "enabled": False,
                "sqlite_vec": vec_ok,
                "provider": "off",
                "reason": provider_reason or "disabled",
            }
        if not vec_ok:
            return {
                "enabled": False,
                "sqlite_vec": False,
                "provider": provider,
                "reason": "sqlite-vec not installed",
            }
        if provider_reason:
            return {
                "enabled": False,
                "sqlite_vec": True,
                "provider": provider,
                "reason": provider_reason,
            }
        return {
            "enabled": True,
            "sqlite_vec": True,
            "provider": provider,
            "reason": "ok",
        }
    except Exception as exc:
        return {
            "enabled": False,
            "sqlite_vec": False,
            "provider": "off",
            "reason": str(exc),
        }


def rrf_fuse(
    fts_ids: list[str],
    vec_ids: list[str],
    k: int = 60,
) -> list[tuple[str, float]]:
    """Fuse ranked FTS and vector ID lists using deterministic Reciprocal Rank Fusion."""
    rank_k = max(1, int(k))
    scores: dict[str, float] = {}

    for ranked in (fts_ids, vec_ids):
        seen: set[str] = set()
        rank = 0
        for raw_id in ranked:
            item_id = str(raw_id or "").strip()
            if not item_id or item_id in seen:
                continue
            seen.add(item_id)
            scores[item_id] = scores.get(item_id, 0.0) + 1.0 / float(rank_k + rank + 1)
            rank += 1

    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length float vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        norm_a += fx * fx
        norm_b += fy * fy
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def find_duplicate_candidates(
    embeddings: dict[str, list[float]],
    threshold: float = 0.92,
) -> list[tuple[str, str, float]]:
    """Return sorted (id_a, id_b, similarity) pairs whose cosine similarity meets threshold."""
    keys = sorted(embeddings.keys())
    matches: list[tuple[str, str, float]] = []
    for i, id_a in enumerate(keys):
        vec_a = embeddings[id_a]
        for id_b in keys[i + 1 :]:
            sim = cosine_similarity(vec_a, embeddings[id_b])
            if sim >= threshold:
                matches.append((id_a, id_b, round(sim, 6)))
    matches.sort(key=lambda entry: (-entry[2], entry[0], entry[1]))
    return matches


def _pack_f32(vector: list[float]) -> bytes:
    return struct.pack(f"{len(vector)}f", *(float(v) for v in vector))


def _item_text(item: dict[str, Any]) -> str:
    parts = [
        str(item.get("title") or "").strip(),
        str(item.get("body") or "").strip(),
        str(item.get("trigger_terms") or "").strip(),
    ]
    return "\n".join(p for p in parts if p)


def _load_sqlite_vec(conn: sqlite3.Connection) -> bool:
    try:
        sqlite_vec = importlib.import_module("sqlite_vec")
        conn.enable_load_extension(True)
        try:
            sqlite_vec.load(conn)
        finally:
            conn.enable_load_extension(False)
        return True
    except Exception:
        return False


class SemanticIndex:
    """Optional sqlite-vec knowledge index with automatic rebuild on model/dim changes."""

    def __init__(self, db: TacitDB, cfg: EmbeddingConfig | TacitConfig | None = None) -> None:
        self._db = db
        self._cfg_input = cfg
        self._emb, self._tacit_cfg = _extract_configs(cfg)
        self._fastembed_model: Any = None

    def is_available(self) -> dict[str, Any]:
        """Return availability metadata for this index's configuration."""
        return is_semantic_available(self._cfg_input if self._cfg_input is not None else self._emb)

    def _effective_model(self, provider: str) -> str:
        explicit = (self._emb.model or "").strip()
        if explicit:
            return explicit
        if provider == "fastembed":
            return _DEFAULT_FASTEMBED_MODEL
        if provider == "ollama":
            return _DEFAULT_OLLAMA_MODEL
        if provider == "gemini":
            return _DEFAULT_GEMINI_MODEL
        return _DEFAULT_OPENAI_MODEL

    def _resolve_api_key(self, env_keys: tuple[str, ...]) -> str:
        for env_key in env_keys:
            val = (os.environ.get(env_key) or "").strip()
            if val:
                return val
        if self._tacit_cfg is not None:
            val, _ = resolve_runtime_api_key(self._tacit_cfg)
            if val:
                return val
        return ""

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of texts using the configured provider, returning [] on unavailability/error."""
        clean_texts = [str(t or "").strip() for t in texts]
        if not clean_texts:
            return []
        status = self.is_available()
        if not status["enabled"]:
            return []
        provider = str(status["provider"])
        model = self._effective_model(provider)

        try:
            if provider == "fastembed":
                if self._fastembed_model is None:
                    fastembed_mod = importlib.import_module("fastembed")
                    self._fastembed_model = fastembed_mod.TextEmbedding(model_name=model)
                vectors = list(self._fastembed_model.embed(clean_texts))
                return [[float(x) for x in vec] for vec in vectors]

            import httpx

            if provider == "ollama":
                base_url = (self._emb.base_url or _DEFAULT_OLLAMA_URL).rstrip("/")
                with httpx.Client(timeout=30.0) as client:
                    resp = client.post(
                        f"{base_url}/api/embed",
                        json={"model": model, "input": clean_texts},
                    )
                    if resp.status_code == 404:
                        out: list[list[float]] = []
                        for txt in clean_texts:
                            single = client.post(
                                f"{base_url}/api/embeddings",
                                json={"model": model, "prompt": txt},
                            )
                            single.raise_for_status()
                            emb_vec = single.json().get("embedding") or []
                            out.append([float(v) for v in emb_vec])
                        return out
                    resp.raise_for_status()
                    data = resp.json()
                    raw_embs = data.get("embeddings") or []
                    return [[float(v) for v in vec] for vec in raw_embs]

            if provider == "openai_compatible":
                base_url = (
                    self._emb.base_url
                    or (self._tacit_cfg.gateway.base_url if self._tacit_cfg else "")
                    or _DEFAULT_OPENAI_URL
                ).rstrip("/")
                headers: dict[str, str] = {}
                api_key = self._resolve_api_key(("OPENAI_API_KEY", "TACIT_API_KEY"))
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                with httpx.Client(timeout=30.0) as client:
                    resp = client.post(
                        f"{base_url}/embeddings",
                        headers=headers,
                        json={"model": model, "input": clean_texts},
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    entries = sorted(payload.get("data") or [], key=lambda d: int(d.get("index", 0)))
                    return [[float(v) for v in e.get("embedding", [])] for e in entries]

            if provider == "gemini":
                api_key = self._resolve_api_key(("GEMINI_API_KEY",))
                if not api_key:
                    return []
                model_path = model if model.startswith("models/") else f"models/{model}"
                url = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:batchEmbedContents"
                requests_payload = [
                    {
                        "model": model_path,
                        "content": {"parts": [{"text": txt}]},
                    }
                    for txt in clean_texts
                ]
                with httpx.Client(timeout=30.0) as client:
                    resp = client.post(
                        url,
                        headers={"x-goog-api-key": api_key},
                        json={"requests": requests_payload},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    return [
                        [float(v) for v in e.get("values", [])]
                        for e in (data.get("embeddings") or [])
                    ]
        except Exception:
            return []
        return []

    def _ensure_vec_table(
        self,
        conn: sqlite3.Connection,
        *,
        provider: str,
        model: str,
        dim: int,
        force_rebuild: bool = False,
    ) -> bool:
        """Create or rebuild knowledge_vec if missing or if (provider, model, dim) changed."""
        if dim <= 0:
            return False
        row = conn.execute(
            "SELECT value_json FROM kv_meta WHERE key = ?", (_VEC_META_KEY,)
        ).fetchone()
        existing_meta: Any = None
        if row and row[0]:
            import json

            try:
                existing_meta = json.loads(row[0])
            except Exception:
                existing_meta = None
        table_exists = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_vec'"
            ).fetchone()
            is not None
        )
        expected = {"provider": provider, "model": model, "dim": int(dim)}
        meta_matches = isinstance(existing_meta, dict) and all(
            existing_meta.get(k) == v for k, v in expected.items()
        )
        rebuilt = False
        if force_rebuild or not table_exists or not meta_matches:
            conn.execute("DROP TABLE IF EXISTS knowledge_vec")
            conn.execute(
                f"CREATE VIRTUAL TABLE knowledge_vec USING vec0("
                f"item_id TEXT PRIMARY KEY, embedding FLOAT[{int(dim)}])"
            )
            rebuilt = True
        return rebuilt

    def _load_indexable_items(self) -> list[dict[str, Any]]:
        from tacit.knowledge.store import KnowledgeStore

        store = KnowledgeStore(self._db)
        collected: list[dict[str, Any]] = []
        for st in ("candidate", "active"):
            cursor = ""
            while True:
                page = store.list_items(status=st, cursor=cursor, limit=200)
                collected.extend(page["items"])
                cursor = page["next_cursor"]
                if not cursor:
                    break
        return collected

    def rebuild_index(self, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Rebuild the sqlite-vec index for all active/candidate knowledge items."""
        status = self.is_available()
        if not status["enabled"]:
            return {
                "indexed": 0,
                "provider": status["provider"],
                "model": "",
                "dim": 0,
                "rebuilt": False,
                "reason": status["reason"],
            }

        provider = str(status["provider"])
        model = self._effective_model(provider)
        target_items = items if items is not None else self._load_indexable_items()
        if not target_items:
            return {
                "indexed": 0,
                "provider": provider,
                "model": model,
                "dim": 0,
                "rebuilt": False,
                "reason": "no items",
            }

        texts = [_item_text(it) for it in target_items]
        vectors = self.embed_texts(texts)
        if not vectors or len(vectors) != len(target_items):
            return {
                "indexed": 0,
                "provider": provider,
                "model": model,
                "dim": 0,
                "rebuilt": False,
                "reason": "embedding failed",
            }

        dim = len(vectors[0])
        if dim <= 0 or any(len(v) != dim for v in vectors):
            return {
                "indexed": 0,
                "provider": provider,
                "model": model,
                "dim": 0,
                "rebuilt": False,
                "reason": "inconsistent embedding dimensions",
            }

        with self._db._lock, self._db._conn() as conn:
            if not _load_sqlite_vec(conn):
                return {
                    "indexed": 0,
                    "provider": provider,
                    "model": model,
                    "dim": dim,
                    "rebuilt": False,
                    "reason": "failed to load sqlite-vec extension",
                }
            self._ensure_vec_table(
                conn, provider=provider, model=model, dim=dim, force_rebuild=True
            )
            conn.executemany(
                "INSERT OR REPLACE INTO knowledge_vec (item_id, embedding) VALUES (?, ?)",
                [(str(it["item_id"]), _pack_f32(vec)) for it, vec in zip(target_items, vectors)],
            )

        self._db.set_meta(
            _VEC_META_KEY,
            {"provider": provider, "model": model, "dim": int(dim)},
            _utc_now_iso(),
        )
        return {
            "indexed": len(target_items),
            "provider": provider,
            "model": model,
            "dim": dim,
            "rebuilt": True,
            "reason": "ok",
        }

    def upsert_item(self, item: dict[str, Any]) -> bool:
        """Embed and upsert a single item into knowledge_vec, rebuilding if model/dim changed."""
        status = self.is_available()
        if not status["enabled"]:
            return False
        text = _item_text(item)
        item_id = str(item.get("item_id") or "").strip()
        if not item_id or not text:
            return False

        vectors = self.embed_texts([text])
        if not vectors or not vectors[0]:
            return False
        vec = vectors[0]
        provider = str(status["provider"])
        model = self._effective_model(provider)
        dim = len(vec)

        existing_meta = self._db.get_meta(_VEC_META_KEY, None)
        expected = {"provider": provider, "model": model, "dim": int(dim)}
        if not (
            isinstance(existing_meta, dict)
            and all(existing_meta.get(k) == v for k, v in expected.items())
        ):
            res = self.rebuild_index()
            return bool(res.get("indexed", 0) > 0)

        with self._db._lock, self._db._conn() as conn:
            if not _load_sqlite_vec(conn):
                return False
            table_exists = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_vec'"
                ).fetchone()
                is not None
            )
            if not table_exists:
                self._ensure_vec_table(
                    conn, provider=provider, model=model, dim=dim, force_rebuild=True
                )
            conn.execute(
                "INSERT OR REPLACE INTO knowledge_vec (item_id, embedding) VALUES (?, ?)",
                (item_id, _pack_f32(vec)),
            )
        return True

    def delete_item(self, item_id: str) -> bool:
        """Remove an item ID from knowledge_vec if sqlite-vec is installed and the table exists."""
        clean_id = (item_id or "").strip()
        if not clean_id or not _sqlite_vec_importable():
            return False
        with self._db._lock, self._db._conn() as conn:
            if not _load_sqlite_vec(conn):
                return False
            table_exists = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_vec'"
                ).fetchone()
                is not None
            )
            if not table_exists:
                return False
            conn.execute("DELETE FROM knowledge_vec WHERE item_id = ?", (clean_id,))
        return True

    def search(self, query: str, *, limit: int = 20) -> list[str]:
        """Return nearest knowledge item IDs using sqlite-vec KNN, or [] when unavailable."""
        clean_q = (query or "").strip()
        if not clean_q:
            return []
        status = self.is_available()
        if not status["enabled"]:
            return []
        provider = str(status["provider"])
        model = self._effective_model(provider)
        meta = self._db.get_meta(_VEC_META_KEY, None)
        if not isinstance(meta, dict):
            return []
        if meta.get("provider") != provider or meta.get("model") != model:
            return []

        vectors = self.embed_texts([clean_q])
        if not vectors or not vectors[0]:
            return []
        q_vec = vectors[0]
        if int(meta.get("dim") or 0) != len(q_vec):
            return []

        cap = max(1, min(200, int(limit or 20)))
        with self._db._lock, self._db._conn() as conn:
            if not _load_sqlite_vec(conn):
                return []
            table_exists = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_vec'"
                ).fetchone()
                is not None
            )
            if not table_exists:
                return []
            try:
                rows = conn.execute(
                    """
                    SELECT item_id, distance
                    FROM knowledge_vec
                    WHERE embedding MATCH ? AND k = ?
                    ORDER BY distance
                    """,
                    (_pack_f32(q_vec), cap),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        return [str(r["item_id"]) for r in rows]

    def hybrid_search(
        self,
        query: str,
        fts_ids: list[str],
        *,
        limit: int = 20,
        k: int = 60,
    ) -> list[tuple[str, float]]:
        """Combine FTS results with vector results via RRF, falling back cleanly to FTS-only."""
        vec_ids = self.search(query, limit=limit)
        fused = rrf_fuse(fts_ids, vec_ids, k=k)
        return fused[: max(1, int(limit or 20))]

    def find_duplicates(
        self,
        threshold: float = 0.92,
        items: list[dict[str, Any]] | None = None,
    ) -> list[tuple[str, str, float]]:
        """Embed items and detect near-duplicate pairs above cosine similarity threshold."""
        status = self.is_available()
        if not status["enabled"]:
            return []
        target_items = items if items is not None else self._load_indexable_items()
        if len(target_items) < 2:
            return []
        vectors = self.embed_texts([_item_text(it) for it in target_items])
        if not vectors or len(vectors) != len(target_items):
            return []
        mapping = {str(it["item_id"]): vec for it, vec in zip(target_items, vectors)}
        return find_duplicate_candidates(mapping, threshold=threshold)
