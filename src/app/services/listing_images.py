"""Listing photos as vectors (RECOMMENDER.md, phase 5): what a listing looks like, compared with what the client liked.

Each photo becomes a vector once (piece "imagen:<photo id>" of `listing_embeddings`, under the image model's name),
and again only if the photo file changes. Two things are measured with them for a client and a listing:
- style: how much the listing's photos look like the photos of the listings the client engaged with (and unlike the
  ones they discarded), weighted like their behaviour. Each of its photos is compared with the closest photo of the
  other listing (a kitchen with a kitchen), and those are averaged: the same finishes, light and materials score high.
- look: how close the client's positive notes are to the listing's photos themselves, in the image model's own words
  space (the text model already compares them with what the vision model wrote about the photos). Only the trained
  ranker uses it: many notes are not about looks ("cerca del colegio"), so it needs learning when it counts.

Photos only add to the text: the descriptions are still better at telling what room a photo shows (59/62 against
48/62, measured)."""
import hashlib
from pathlib import Path
from uuid import UUID

import numpy as np
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.image_embeddings import ImageEmbedder
from ..models import ListingEmbedding, Property, PropertyMedia
from .listing_vectors import ensure_index
from .photos import local_file

IMAGE = "imagen:"
BATCH = 64  # photos per run and per call: a big upload is embedded over a few runs
LOOKS_LIKE = 0.5  # "por las fotos se parece a…" only from halfway between two different houses and the same house


def photo_key(photo: PropertyMedia) -> str:
    """Changes when the photo file does (new upload, new crop), without reading the file."""
    return hashlib.sha256(f"{photo.url}|{photo.object_key}|{photo.size_bytes}|{photo.phash}".encode()).hexdigest()


async def sync_images(session: AsyncSession, embedder: ImageEmbedder, tenant_id: UUID, limit: int = BATCH,
                      photos_dir: Path | None = None) -> int:
    """Embeds new or changed listing photos (at most `limit` per run) and deletes the vectors of removed ones. Returns
    how many were embedded. `photos_dir`: read the files from another folder than the website's (a backup)."""
    await ensure_index(session, embedder)
    photos = list(await session.scalars(
        select(PropertyMedia).join(Property, Property.id == PropertyMedia.property_id)
        .where(Property.tenant_id == tenant_id, PropertyMedia.kind == "photo")))
    rows = await session.scalars(select(ListingEmbedding).where(ListingEmbedding.tenant_id == tenant_id,
                                                                ListingEmbedding.model == embedder.name))
    existing = {row.chunk: row for row in rows}
    pending = []
    for photo in photos:
        row = existing.get(f"{IMAGE}{photo.id}")
        if row is None or row.content_hash != photo_key(photo):
            path = photos_dir / Path(photo.url).name if photos_dir else local_file(photo.url)
            if path is not None and path.is_file():
                pending.append((photo, path))
    pending = pending[:limit]
    embedded = 0
    if pending:
        vectors = await embedder.embed_images([path for _, path in pending])
        for (photo, _), vector in zip(pending, vectors, strict=True):
            if vector is None:
                continue
            chunk = f"{IMAGE}{photo.id}"
            row = existing.get(chunk) or ListingEmbedding(tenant_id=tenant_id, property_id=photo.property_id,
                                                          chunk=chunk, model=embedder.name)
            row.content, row.content_hash, row.vector = photo.url, photo_key(photo), vector
            session.add(row)
            embedded += 1
    kept = {f"{IMAGE}{photo.id}" for photo in photos}
    stale = [row.id for chunk, row in existing.items() if chunk not in kept]
    if stale:
        await session.execute(delete(ListingEmbedding).where(ListingEmbedding.id.in_(stale)))
    await session.commit()
    return embedded


async def photo_vectors(session: AsyncSession, embedder: ImageEmbedder, property_ids: list[UUID]) -> dict[UUID, np.ndarray]:
    """Each listing's photo vectors, one row per photo."""
    if not property_ids:
        return {}
    dims = int(embedder.dimensions)
    rows = await session.execute(text(f"""
        SELECT property_id, (vector::vector({dims}))::text AS vector FROM listing_embeddings
        WHERE model = :model AND property_id = ANY(:ids) AND chunk LIKE :prefix"""),
        {"model": embedder.name, "ids": list(set(property_ids)), "prefix": f"{IMAGE}%"})
    found: dict[UUID, list[list[float]]] = {}
    for row in rows:
        found.setdefault(row.property_id, []).append([float(v) for v in row.vector.strip("[]").split(",")])
    return {property_id: np.array(vectors, dtype=np.float32) for property_id, vectors in found.items()}


def resemblance(listing: np.ndarray, other: np.ndarray) -> float:
    """How much `listing` looks like `other`: each of its photos against the closest photo of the other, averaged."""
    return float((listing @ other.T).max(axis=1).mean())


def scaled(similarity: float, floor: float, ceiling: float) -> float:
    return min(max((similarity - floor) / (ceiling - floor), 0.0), 1.0) if ceiling > floor else similarity


def style_fit(photos: dict[UUID, np.ndarray], property_id: UUID, engaged: dict[UUID, float], floor: float,
              ceiling: float) -> tuple[float | None, UUID | None]:
    """−1 … 1 like behaviour: resemblance to the listings the client engaged with, weighted by what they did (negative
    for discarded ones). None when there are no photos to compare. Also the liked listing it clearly looks like, if
    any."""
    mine = photos.get(property_id)
    pairs = [(weight, scaled(resemblance(mine, photos[other]), floor, ceiling), other)
             for other, weight in engaged.items() if weight and other in photos and other != property_id] \
        if mine is not None and len(mine) else []
    total = sum(abs(weight) for weight, _, _ in pairs)
    if not total:
        return None, None
    closest = max(((similarity, other) for weight, similarity, other in pairs
                   if weight > 0 and similarity >= LOOKS_LIKE), default=(0, None))[1]
    return sum(weight * similarity for weight, similarity, _ in pairs) / total, closest


def look_fit(photos: np.ndarray | None, notes: list[tuple[float, list[float]]]) -> float | None:
    """The client's positive notes (importance, vector in the photos' space) against the listing's photos: each note's
    closest photo, averaged by importance. Raw similarity: only the trained ranker reads it."""
    if photos is None or not len(photos) or not notes:
        return None
    weights = np.array([weight for weight, _ in notes], dtype=np.float32)
    vectors = np.array([vector for _, vector in notes], dtype=np.float32)
    best = (vectors @ photos.T).max(axis=1)
    return float((weights * best).sum() / weights.sum())
