"""Texts to vectors (embeddings) for the recommender, so a taste ("quiero ver el río desde la sacada") finds the
listings that match it even when they use other words or another language ("balcón con vista al río").

The provider is chosen in .env and can change: every vector is stored with the name of the model that made it
(`Embedder.name`), and vectors of different models are never compared. The vectors only rank candidates; what is
offered is still decided by code (RECOMMENDER.md)."""
import asyncio
import gc
import hashlib
import logging
import math
import re
import time
from typing import Literal, Protocol

import httpx

from ..core.config import settings
from ..services.property_search import fold

logger = logging.getLogger(__name__)

Kind = Literal["document", "query"]  # a listing text, or a client's taste being searched for


class EmbeddingError(Exception):
    pass


class Embedder(Protocol):
    name: str  # stored next to each vector, e.g. "voyage-4:1024"
    dimensions: int

    async def embed(self, texts: list[str], kind: Kind = "document") -> list[list[float]]: ...


def normalize(vector: list[float]) -> list[float]:
    length = math.sqrt(sum(v * v for v in vector))
    return [v / length for v in vector] if length else vector


def cosine(a: list[float], b: list[float]) -> float:
    """Both vectors normalized (every embedder here returns them so): the dot product is the cosine."""
    return sum(x * y for x, y in zip(a, b, strict=True))


WORD = re.compile(r"[a-z0-9ñ]+")
STOPWORDS = {"con", "para", "que", "una", "uno", "los", "las", "del", "por", "muy", "mas", "como", "algo", "tenga",
             "com", "uma", "um", "dos", "das", "pra", "mais", "este", "esta", "esse", "essa", "sin", "sem", "cerca",
             "perto", "the", "and"}


class HashingEmbedder:
    """Counts words (accents and case ignored) into a fixed number of slots: no AI, no download, no cost. For tests,
    offline runs, and as the "same words only" baseline when measuring the real models."""

    def __init__(self, dimensions: int = 512):
        self.dimensions = dimensions
        self.name = f"hashing:{dimensions}"

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for word in WORD.findall(fold(text)):
            if len(word) < 3 or word in STOPWORDS:
                continue
            stem = word[:6]  # "piscinas" / "piscina", "luminosa" / "luminoso"
            slot = int.from_bytes(hashlib.blake2b(stem.encode(), digest_size=4).digest(), "big") % self.dimensions
            vector[slot] += 1.0
        return normalize(vector)

    async def embed(self, texts: list[str], kind: Kind = "document") -> list[list[float]]:
        return [self._vector(text) for text in texts]


class VoyageEmbedder:
    """Voyage AI's hosted models (https://docs.voyageai.com): multilingual, priced per token, nothing to run here."""

    BATCH = 128

    def __init__(self, api_key: str, model: str = "voyage-4", dimensions: int = 1024,
                 base_url: str = "https://api.voyageai.com/v1", http: httpx.AsyncClient | None = None):
        self.api_key, self.model, self.dimensions = api_key, model, dimensions
        self.base_url = base_url.rstrip("/")
        self.http = http or httpx.AsyncClient(timeout=60)
        self.name = f"{model}:{dimensions}"

    async def embed(self, texts: list[str], kind: Kind = "document") -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.BATCH):
            vectors.extend(await self._batch(texts[start:start + self.BATCH], kind))
        return vectors

    async def _batch(self, texts: list[str], kind: Kind) -> list[list[float]]:
        payload = {"input": texts, "model": self.model, "input_type": kind, "output_dimension": self.dimensions}
        for attempt in (1, 2, 3):
            try:
                response = await self.http.post(f"{self.base_url}/embeddings", json=payload,
                                                 headers={"Authorization": f"Bearer {self.api_key}"})
            except (httpx.HTTPError, OSError) as error:  # OSError: a broken TLS read is not wrapped by httpx
                logger.warning("voyage request failed (attempt %s): %s", attempt, error)
            else:
                if response.status_code == 200:
                    data = sorted(response.json()["data"], key=lambda item: item["index"])
                    return [normalize(item["embedding"]) for item in data]
                if response.status_code not in (429, 500, 502, 503, 504):
                    raise EmbeddingError(f"voyage rejected the request: {response.status_code} {response.text[:200]}")
                logger.warning("voyage answered %s (attempt %s)", response.status_code, attempt)
            await asyncio.sleep(2 ** attempt)
        raise EmbeddingError("voyage did not answer")


class LocalEmbedder:
    """A sentence-transformers model on our own server (pip extra "embeddings-local"). Nothing leaves the machine;
    the model is downloaded once from Hugging Face, loaded when there is text to embed, and released from memory after
    a while without work (`release_if_idle`)."""

    # Qwen3-Embedding is told what the query is for; instructions in English work best, whatever the text language.
    QWEN_QUERY = ("Instruct: Given what a real estate client likes or wants, retrieve listing texts that match it\n"
                  "Query:")

    def __init__(self, model: str, dimensions: int = 1024):
        self.model_name, self.dimensions = model, dimensions
        self.name = f"{model.split('/')[-1].lower()}:{dimensions}"
        self._model = None
        self._last_used = 0.0

    def _prompts(self, kind: Kind) -> str | None:
        lowered = self.model_name.lower()
        if "qwen3-embedding" in lowered:
            return self.QWEN_QUERY if kind == "query" else None
        if "e5" in lowered:
            return "query: " if kind == "query" else "passage: "
        return None  # bge-m3 and most others: no prefix

    def _encode(self, texts: list[str], kind: Kind) -> list[list[float]]:
        if self._model is None:
            from sentence_transformers import SentenceTransformer  # optional dependency, heavy: loaded only here

            self._model = SentenceTransformer(self.model_name, device="cpu")
            size = getattr(self._model, "get_embedding_dimension", None) or self._model.get_sentence_embedding_dimension
            native = size()  # renamed in sentence-transformers 5
            if native and native < self.dimensions:
                raise EmbeddingError(f"{self.model_name} makes {native}-number vectors, not {self.dimensions}")
        vectors = self._model.encode(texts, prompt=self._prompts(kind), batch_size=16, convert_to_numpy=True,
                                     normalize_embeddings=True)
        self._last_used = time.monotonic()
        return [normalize(list(map(float, v[:self.dimensions]))) for v in vectors]

    async def embed(self, texts: list[str], kind: Kind = "document") -> list[list[float]]:
        return await asyncio.to_thread(self._encode, texts, kind)

    def release_if_idle(self, seconds: float) -> bool:
        """Frees the model's memory (about 1.6 GB for Qwen3-0.6B) when it has not worked for `seconds`; the next text
        loads it again in a few seconds. True when it was released now."""
        if self._model is None or time.monotonic() - self._last_used < seconds:
            return False
        self._model = None
        gc.collect()
        return True


def build_embedder() -> Embedder | None:
    """The embedder set in .env, or None when embeddings are off (EMBEDDING_PROVIDER empty or missing a key)."""
    provider, dimensions = settings.embedding_provider.lower(), settings.embedding_dimensions
    if provider == "voyage":
        if not settings.voyage_api_key:
            logger.warning("EMBEDDING_PROVIDER=voyage but VOYAGE_API_KEY is empty: embeddings are off")
            return None
        return VoyageEmbedder(settings.voyage_api_key, settings.embedding_model or "voyage-4", dimensions,
                              settings.voyage_base_url)
    if provider == "local":
        return LocalEmbedder(settings.embedding_model or "Qwen/Qwen3-Embedding-0.6B", dimensions)
    if provider == "hashing":
        return HashingEmbedder(dimensions)
    return None
