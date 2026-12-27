import hashlib
import json
import math
import os
import urllib.request
from typing import Protocol

from voice_agent.domain import KnowledgeHit
from voice_agent.knowledge import tokenize


class EmbeddingProvider(Protocol):
    dim: int

    def embed(self, text: str) -> list[float]:
        ...


class HashEmbeddingProvider:
    """Zero-dependency multilingual L2-normalized embedding (character n-grams + canonical tokens)."""

    def __init__(self, dim: int = 64) -> None:
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = tokenize(text)
        for token in tokens:
            self._add_feature(vec, f"tok:{token}", 2.0)
            if len(token) >= 3:
                for idx in range(len(token) - 2):
                    self._add_feature(vec, f"tri:{token[idx:idx+3]}", 0.5)
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [round(v / norm, 6) for v in vec]
        return vec

    def _add_feature(self, vec: list[float], feature: str, weight: float) -> None:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % self.dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight


class OllamaEmbeddingProvider:
    """Calls local Ollama /api/embeddings (e.g. nomic-embed-text)."""

    def __init__(self, base_url: str | None = None, model: str | None = None, dim: int = 768) -> None:
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")).rstrip("/")
        self.model = model or os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        req = urllib.request.Request(
            f"{self.base_url}/api/embeddings",
            data=json.dumps({"model": self.model, "prompt": text}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return [float(x) for x in body["embedding"]]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def create_embedding_provider(provider: str | None = None) -> EmbeddingProvider:
    selected = (provider or os.getenv("EMBEDDING_PROVIDER", "hash")).lower()
    if selected == "ollama":
        return OllamaEmbeddingProvider()
    if selected == "hash":
        return HashEmbeddingProvider()
    raise ValueError(f"Unsupported embedding provider: {selected}")


class ChromaVectorStore:
    """Lightweight REST client for ChromaDB v1/v2 HTTP API."""

    def __init__(self, base_url: str | None = None, collection_name: str = "voxdesk_knowledge") -> None:
        self.base_url = (base_url or os.getenv("CHROMA_URL", "http://127.0.0.1:8000")).rstrip("/")
        self.collection_name = collection_name
        self._collection_id: str | None = None

    def _ensure_collection(self) -> str:
        if self._collection_id:
            return self._collection_id
        req = urllib.request.Request(
            f"{self.base_url}/api/v1/collections",
            data=json.dumps({"name": self.collection_name, "get_or_create": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self._collection_id = str(data["id"])
        return self._collection_id

    def upsert(
        self,
        *,
        document_id: str,
        organization_id: str,
        text: str,
        embedding: list[float],
        title: str | None = None,
        category: str = "general",
    ) -> None:
        cid = self._ensure_collection()
        payload = {
            "ids": [document_id],
            "embeddings": [embedding],
            "documents": [text],
            "metadatas": [{"organization_id": organization_id, "title": title or "", "category": category}],
        }
        req = urllib.request.Request(
            f"{self.base_url}/api/v1/collections/{cid}/upsert",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15):
            return

    def delete(self, document_id: str) -> None:
        cid = self._ensure_collection()
        req = urllib.request.Request(
            f"{self.base_url}/api/v1/collections/{cid}/delete",
            data=json.dumps({"ids": [document_id]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15):
            return

    def query(self, *, organization_id: str, embedding: list[float], limit: int = 3) -> list[KnowledgeHit]:
        cid = self._ensure_collection()
        payload = {
            "query_embeddings": [embedding],
            "n_results": limit,
            "where": {"organization_id": organization_id},
        }
        req = urllib.request.Request(
            f"{self.base_url}/api/v1/collections/{cid}/query",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ids = (data.get("ids") or [[]])[0]
        docs = (data.get("documents") or [[]])[0]
        metas = (data.get("metadatas") or [[]])[0]
        dists = (data.get("distances") or [[]])[0]
        hits: list[KnowledgeHit] = []
        for idx, doc_id in enumerate(ids):
            dist = float(dists[idx]) if idx < len(dists) else 1.0
            score = round(max(0.0, min(1.0, 1.0 / (1.0 + dist))), 4)
            meta = metas[idx] if idx < len(metas) and metas[idx] else {}
            hits.append(
                KnowledgeHit(
                    document_id=str(doc_id),
                    text=str(docs[idx]) if idx < len(docs) else "",
                    score=score,
                    title=meta.get("title") or None,
                    category=meta.get("category") or "general",
                )
            )
        return hits


def format_pgvector_literal(embedding: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in embedding) + "]"
