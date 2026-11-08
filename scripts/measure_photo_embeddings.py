"""Which image model to compare listing photos with (RECOMMENDER.md, phase 5), measured on our own photos, the way
phase 0 chose the text model. Today each photo is compared through the text the vision model wrote about it
(`property_media.description`, embedded with the text model): that is the baseline an image model must beat.

Three tests:
1. Same house, other room: for each photo, is its nearest photo of a *different kind of room* from the same listing?
   Photos of one house share finishes, light and materials, so this asks for style, not for "a bedroom looks like a
   bedroom". Only listings with real photos (not the demo illustrations), so chance is 1 in the number of listings.
2. Same room, other house: is the nearest photo of another listing the same kind of room (kitchen, bedroom…)?
3. Words to photos: short tastes in Spanish and Portuguese ("cocina con mesada", "quarto amplo") against every photo:
   how many of the 5 nearest are that kind of room.

    PYTHONPATH=src uv run python scripts/measure_photo_embeddings.py --photos backups/<folder>/photos
    (DATABASE_URL pointing to a database with those listings and their photo descriptions; qwen3-vl also needs
    `uv pip install torchvision`)"""
import argparse
import asyncio
import re
import resource
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image
from sqlalchemy import select

from app.ai.embeddings import LocalEmbedder
from app.core.db import SessionLocal
from app.models import Property, PropertyMedia

QUERIES = [  # (room, Spanish, Portuguese)
    ("Dormitorio", "dormitorio amplio con cama matrimonial", "quarto amplo com cama de casal"),
    ("Living", "living con sillones y mucha luz", "sala de estar com sofás e muita luz"),
    ("Cocina", "cocina con mesada y muebles", "cozinha com bancada e armários"),
    ("Piscina", "piscina en el patio", "piscina no quintal"),
    ("Quincho", "quincho con parrilla", "área de churrasqueira coberta"),
    ("Fachada", "frente de la casa vista desde la calle", "fachada da casa vista da rua"),
    ("Baño", "baño con ducha y mampara", "banheiro com chuveiro e box"),
    ("Amenities", "gimnasio y espacios comunes del edificio", "academia e áreas comuns do prédio"),
]
QUERY_FOR_IMAGES = "Retrieve photos of homes and rooms that match what a real estate client describes."


@dataclass
class Photo:
    path: Path
    listing: str
    room: str
    description: str
    real: bool


async def load_photos(folder: Path) -> list[Photo]:
    async with SessionLocal() as session:
        rows = await session.execute(select(PropertyMedia, Property.reference_code)
                                     .join(Property, Property.id == PropertyMedia.property_id)
                                     .where(PropertyMedia.kind == "photo", PropertyMedia.description.is_not(None)))
        photos = []
        for media, code in rows:
            path = folder / Path(media.url).name
            if not path.exists():
                continue
            room = media.description.split(":", 1)[0].strip()
            fake = re.search(r"ilustraci|no es una foto", media.description, re.IGNORECASE)
            photos.append(Photo(path, code, room, media.description, not fake))
    return sorted(photos, key=lambda p: p.path.name)


class Siglip:
    """SigLIP 2 through transformers: its text side must be padded to 64 tokens, as it was trained (sentence-
    transformers pads to the longest text and gets other vectors)."""

    def __init__(self, name: str):
        import torch
        from transformers import AutoModel, AutoProcessor

        self.torch, self.name = torch, name
        self.model = AutoModel.from_pretrained(name).eval()
        self.processor = AutoProcessor.from_pretrained(name)

    def _unit(self, output):
        output = getattr(output, "pooler_output", output)
        return self.torch.nn.functional.normalize(output, dim=-1).numpy()

    def images(self, paths: list[Path]) -> np.ndarray:
        with self.torch.no_grad():
            out = []
            for start in range(0, len(paths), 16):
                batch = [Image.open(p).convert("RGB") for p in paths[start:start + 16]]
                out.append(self._unit(self.model.get_image_features(**self.processor(images=batch, return_tensors="pt"))))
            return np.concatenate(out)

    def texts(self, texts: list[str]) -> np.ndarray:
        with self.torch.no_grad():
            inputs = self.processor(text=[t.lower() for t in texts], padding="max_length", max_length=64,
                                    truncation=True, return_tensors="pt")
            return self._unit(self.model.get_text_features(**inputs))


class QwenVL:
    """Qwen3-VL-Embedding through sentence-transformers: photos and words in one space."""

    def __init__(self, name: str, dimensions: int):
        import torch
        from sentence_transformers import SentenceTransformer

        self.name, self.dimensions = name, dimensions
        self.model = SentenceTransformer(name, device="mps" if torch.backends.mps.is_available() else "cpu",
                                         model_kwargs={"torch_dtype": torch.bfloat16})

    def _cut(self, vectors: np.ndarray) -> np.ndarray:
        vectors = vectors[:, :self.dimensions].astype(np.float32)
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)

    def images(self, paths: list[Path]) -> np.ndarray:
        return self._cut(self.model.encode([{"image": str(p)} for p in paths], batch_size=4, convert_to_numpy=True))

    def texts(self, texts: list[str]) -> np.ndarray:
        return self._cut(self.model.encode(texts, prompt=QUERY_FOR_IMAGES, convert_to_numpy=True))


class Descriptions:
    """Today's way: the text the vision model wrote about each photo, embedded with the text model."""

    def __init__(self, photos: list[Photo], name: str):
        self.name, self.embedder = f"descripciones ({name.split('/')[-1]})", LocalEmbedder(name, 1024)
        self.by_path = {photo.path: photo.description for photo in photos}

    def images(self, paths: list[Path]) -> np.ndarray:
        return np.array(asyncio.run(self.embedder.embed([self.by_path[p] for p in paths], "document")))

    def texts(self, texts: list[str]) -> np.ndarray:
        return np.array(asyncio.run(self.embedder.embed(texts, "query")))


def same_house(photos: list[Photo], vectors: np.ndarray) -> tuple[int, int, float]:
    real = [i for i, p in enumerate(photos) if p.real]
    listings = {photos[i].listing for i in real}
    hits = total = 0
    for i in real:
        others = [j for j in real if j != i and photos[j].room != photos[i].room]
        if not any(photos[j].listing == photos[i].listing for j in others):
            continue
        best = max(others, key=lambda j: float(vectors[i] @ vectors[j]))
        hits += photos[best].listing == photos[i].listing
        total += 1
    return hits, total, 1 / max(len(listings), 1)


def same_room(photos: list[Photo], vectors: np.ndarray) -> tuple[int, int]:
    hits = total = 0
    for i, photo in enumerate(photos):
        if photo.room == "Otro":
            continue
        others = [j for j, p in enumerate(photos) if p.listing != photo.listing]
        if not any(photos[j].room == photo.room for j in others):
            continue
        best = max(others, key=lambda j: float(vectors[i] @ vectors[j]))
        hits += photos[best].room == photo.room
        total += 1
    return hits, total


def words(photos: list[Photo], vectors: np.ndarray, queries: np.ndarray, rooms: list[str]) -> float:
    found = []
    for query, room in zip(queries, rooms, strict=True):
        top = np.argsort(-(vectors @ query))[:5]
        found.append(sum(photos[j].room == room for j in top) / min(5, sum(p.room == room for p in photos)))
    return sum(found) / len(found)


def measure(model, photos: list[Photo]) -> dict:
    started = time.monotonic()
    vectors = model.images([p.path for p in photos])
    per_photo = (time.monotonic() - started) / len(photos)
    rooms = [room for room, _, _ in QUERIES]
    spanish = model.texts([es for _, es, _ in QUERIES])
    portuguese = model.texts([pt for _, _, pt in QUERIES])
    house = same_house(photos, vectors)
    room = same_room(photos, vectors)
    return {"modelo": model.name, "misma casa": f"{house[0]}/{house[1]} (azar {house[2]:.0%})",
            "misma habitación": f"{room[0]}/{room[1]}", "palabras ES": round(words(photos, vectors, spanish, rooms), 2),
            "palabras PT": round(words(photos, vectors, portuguese, rooms), 2), "seg/foto": round(per_photo, 2),
            "dims": vectors.shape[1]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--photos", default="src/app/web/photos")
    parser.add_argument("--text-model", default="Qwen/Qwen3-Embedding-0.6B")
    parser.add_argument("--models", default="descripciones,siglip2,qwen3-vl")
    args = parser.parse_args()
    photos = asyncio.run(load_photos(Path(args.photos)))
    real = [p for p in photos if p.real]
    print(f"{len(photos)} fotos con descripción ({len(real)} reales de {len({p.listing for p in real})} propiedades; "
          f"el resto son ilustraciones de prueba)")
    builders = {"descripciones": lambda: Descriptions(photos, args.text_model),
                "siglip2": lambda: Siglip("google/siglip2-base-patch16-256"),
                "qwen3-vl": lambda: QwenVL("Qwen/Qwen3-VL-Embedding-2B", 1024)}
    for name in args.models.split(","):
        started = time.monotonic()
        model = builders[name]()
        loaded = time.monotonic() - started
        result = measure(model, photos)
        result["carga (s)"] = round(loaded, 1)
        result["memoria máx. (GB)"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e9, 1)
        print("  ".join(f"{key}: {value}" for key, value in result.items()), flush=True)
        del model


if __name__ == "__main__":
    main()
