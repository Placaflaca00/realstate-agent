"""Photos to vectors (RECOMMENDER.md, phase 5), so listings can be compared by how they look and not only by what the
vision model wrote about them: finishes, light, materials, the style of a house.

Chosen by measurement on our photos (scripts/measure_photo_embeddings.py, 28/10/2026): SigLIP 2 base found the other
rooms of the same house 55 times in 64 (the photo descriptions 34, Qwen3-VL-Embedding-2B 41; chance 1 in 6), and short
tastes in Spanish and Portuguese found the right kind of room (0.94 / 0.92 of the 5 nearest), at 0.05 s per photo on
a laptop. Words and photos share one space, so a client's note can also be compared with the photos themselves.

Every vector is stored with the model's name (`name`), like the text vectors, and never compared with another
model's."""
import asyncio
import gc
import logging
import time
from pathlib import Path
from typing import Protocol

from ..core.config import settings
from .embeddings import Kind

logger = logging.getLogger(__name__)


class ImageEmbedder(Protocol):
    name: str
    dimensions: int

    async def embed_images(self, paths: list[Path]) -> list[list[float] | None]: ...

    async def embed(self, texts: list[str], kind: Kind = "query") -> list[list[float]]: ...


class SiglipEmbedder:
    """SigLIP 2 on our own server, through transformers (extra "embeddings-local"). Its words must be lowercase and
    padded to 64 tokens, as it was trained: sentence-transformers pads them otherwise and gets other vectors (0.63
    similar to the right ones, measured). Loaded when there is work and released after a while without it."""

    BATCH = 16
    MAX_TOKENS = 64

    def __init__(self, model: str = "google/siglip2-base-patch16-256"):
        self.model_name = model
        self.name = model.split("/")[-1].lower()
        self.dimensions = 0
        self._model = self._processor = self._torch = None
        self._last_used = 0.0
        self._load_dimensions()

    def _load_dimensions(self) -> None:
        from transformers import AutoConfig  # optional dependency: only when photos are embedded

        config = AutoConfig.from_pretrained(self.model_name)
        self.dimensions = int(getattr(config, "projection_dim", None) or config.vision_config.hidden_size)
        self.name = f"{self.model_name.split('/')[-1].lower()}:{self.dimensions}"

    def _load(self) -> None:
        if self._model is None:
            import torch
            from transformers import AutoModel, AutoProcessor

            self._torch = torch
            self._model = AutoModel.from_pretrained(self.model_name).eval()
            self._processor = AutoProcessor.from_pretrained(self.model_name)
        self._last_used = time.monotonic()

    def _unit(self, output) -> list[list[float]]:
        output = getattr(output, "pooler_output", output)
        return self._torch.nn.functional.normalize(output.float(), dim=-1).tolist()

    def _images(self, paths: list[Path]) -> list[list[float] | None]:
        from PIL import Image, UnidentifiedImageError

        self._load()
        vectors: list[list[float] | None] = []
        with self._torch.no_grad():
            for start in range(0, len(paths), self.BATCH):
                opened, where = [], []
                for number, path in enumerate(paths[start:start + self.BATCH]):
                    try:
                        with Image.open(path) as image:
                            opened.append(image.convert("RGB"))
                        where.append(number)
                    except (OSError, UnidentifiedImageError):
                        logger.warning("photo %s could not be read: not embedded", path)
                batch: list[list[float] | None] = [None] * len(paths[start:start + self.BATCH])
                if opened:
                    inputs = self._processor(images=opened, return_tensors="pt")
                    for number, vector in zip(where, self._unit(self._model.get_image_features(**inputs)), strict=True):
                        batch[number] = vector
                vectors.extend(batch)
        self._last_used = time.monotonic()
        return vectors

    def _texts(self, texts: list[str]) -> list[list[float]]:
        self._load()
        with self._torch.no_grad():
            inputs = self._processor(text=[t.lower() for t in texts], padding="max_length", max_length=self.MAX_TOKENS,
                                     truncation=True, return_tensors="pt")
            vectors = self._unit(self._model.get_text_features(**inputs))
        self._last_used = time.monotonic()
        return vectors

    async def embed_images(self, paths: list[Path]) -> list[list[float] | None]:
        """One vector per photo; None for a file that cannot be read."""
        return await asyncio.to_thread(self._images, paths)

    async def embed(self, texts: list[str], kind: Kind = "query") -> list[list[float]]:
        """Words in the photos' space (a client's note), so they can be compared with the photos."""
        return await asyncio.to_thread(self._texts, texts)

    def release_if_idle(self, seconds: float) -> bool:
        if self._model is None or time.monotonic() - self._last_used < seconds:
            return False
        self._model = self._processor = None
        gc.collect()
        return True


def build_image_embedder() -> ImageEmbedder | None:
    """The image model set in .env, or None when photos are not embedded (IMAGE_EMBEDDING_PROVIDER empty)."""
    if settings.image_embedding_provider.lower() != "local":
        return None
    try:
        return SiglipEmbedder(settings.image_embedding_model or "google/siglip2-base-patch16-256")
    except (ImportError, OSError):
        logger.exception("image model not available: photos are not embedded")
        return None
