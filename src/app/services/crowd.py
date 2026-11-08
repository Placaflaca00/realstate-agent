"""Clients like you (RECOMMENDER.md, phase 5): what clients with a similar taste did with a listing.

Two signals, computed once per matching run for the whole agency:
- similar clients: each client's taste is the average vector of their positive notes, minus the agency's average
  taste; their nearest clients by that taste are their neighbours. A listing's crowd score for a client is what the neighbours who reacted to it did
  (asked for a visit +1 … discarded −1), weighted by how alike they are. It needs no shared history: two clients who
  never saw the same listing are still neighbours if they want the same things.
- also liked: among the clients who liked a listing the client liked, how many also liked this one (the classic "who
  liked X also liked Y"). It needs shared history, so it shows up later, with more clients.

Both count only with at least `crowd_min_support` clients behind them: one client is an anecdote. Only agents see
them, as counts ("3 clientes con gustos parecidos pidieron visita"); no other client's name or chat is shown, and the
judge does not see them (it judges the listing against this client's notes)."""
import math
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.embeddings import Embedder
from ..core.config import settings
from .taste_profile import HALF_LIFE, SIGNAL_WEIGHTS

FULL = SIGNAL_WEIGHTS["visita"]  # a reaction this strong (a visit, or photos and details) counts as a full "yes"
LIKED = 1.0                      # a reaction at least this strong counts as liking the listing (a detail and more)
MIN_CLIENTS = 10  # fewer clients with notes: no neighbours yet (the average taste would be mostly each one of them)
POSITIVE_CATEGORIES = ("imprescindible", "importante", "le_gusta")


@dataclass
class CrowdScore:
    crowd: float = 0.0       # −1 … 1: what similar clients did with it (0 below the support)
    support: int = 0         # how many similar clients reacted to it
    also_liked: float = 0.0  # 0 … 1: how often the clients who liked what this client liked also liked it
    also_support: int = 0    # how many clients liked both
    example: UUID | None = None  # the listing this client liked that the "also liked" comes from

    def explain(self) -> dict:
        return {"crowd": round(self.crowd, 3), "support": self.support, "also_liked": round(self.also_liked, 3),
                "also_support": self.also_support, "example": str(self.example) if self.example else None}


@dataclass
class Crowd:
    neighbours: dict[UUID, list[tuple[UUID, float]]] = field(default_factory=dict)  # client → [(client, similarity)]
    reactions: dict[UUID, dict[UUID, float]] = field(default_factory=dict)  # client → listing → −1 … 1
    likers: dict[UUID, set[UUID]] = field(default_factory=dict)              # listing → clients who liked it

    def score(self, lead_id: UUID, property_id: UUID) -> CrowdScore:
        result = CrowdScore()
        weighted = [(similarity, self.reactions[other][property_id]) for other, similarity in
                    self.neighbours.get(lead_id, []) if property_id in self.reactions.get(other, {})]
        if len(weighted) >= settings.crowd_min_support:
            total = sum(similarity for similarity, _ in weighted)
            result.crowd = sum(similarity * reaction for similarity, reaction in weighted) / total if total else 0.0
            result.support = len(weighted)
        here = self.likers.get(property_id, set()) - {lead_id}
        for liked, reaction in self.reactions.get(lead_id, {}).items():
            if reaction < LIKED / FULL or liked == property_id:
                continue
            there = self.likers.get(liked, set()) - {lead_id}
            both = len(here & there)
            if both < settings.crowd_min_support:
                continue
            overlap = both / math.sqrt(len(here) * len(there))
            if overlap > result.also_liked:
                result.also_liked, result.also_support, result.example = overlap, both, liked
        return result


async def reactions(session: AsyncSession, tenant_id: UUID, now: datetime) -> dict[UUID, dict[UUID, float]]:
    """What each client did with each listing, from their signals (the same weights and fading as their profile):
    −1 (discarded) … 1 (a visit, or photos and details). Only being shown a listing in a list says nothing."""
    weights = " ".join(f"WHEN '{kind}' THEN {weight}" for kind, weight in SIGNAL_WEIGHTS.items())
    rows = await session.execute(text(f"""
        SELECT s.lead_id, s.property_id,
               sum((CASE s.kind {weights} ELSE 0 END)
                   * power(0.5, greatest(extract(epoch FROM (:now - s.created_at)), 0) / :half_life)) AS weight
        FROM lead_signals s JOIN leads l ON l.id = s.lead_id
        WHERE l.tenant_id = :tenant AND s.property_id IS NOT NULL
        GROUP BY s.lead_id, s.property_id"""),
        {"now": now, "half_life": HALF_LIFE.total_seconds(), "tenant": tenant_id})
    found: dict[UUID, dict[UUID, float]] = {}
    for row in rows:
        if abs(row.weight) >= 1e-6:
            found.setdefault(row.lead_id, {})[row.property_id] = max(-1.0, min(1.0, float(row.weight) / FULL))
    return found


async def tastes(session: AsyncSession, embedder: Embedder, tenant_id: UUID) -> tuple[list[UUID], np.ndarray]:
    """Each client's taste as one vector: the average of their positive notes' vectors."""
    dims = int(embedder.dimensions)
    rows = list(await session.execute(text(f"""
        SELECT n.lead_id, avg(n.vector::vector({dims}))::text AS taste
        FROM lead_note_embeddings n JOIN lead_notes ln ON ln.id = n.note_id
        WHERE n.tenant_id = :tenant AND n.model = :model AND ln.status = 'activa' AND ln.category = ANY(:categories)
        GROUP BY n.lead_id"""), {"tenant": tenant_id, "model": embedder.name, "categories": list(POSITIVE_CATEGORIES)}))
    if not rows:
        return [], np.zeros((0, dims), dtype=np.float32)
    matrix = np.array([[float(v) for v in row.taste.strip("[]").split(",")] for row in rows], dtype=np.float32)
    matrix /= np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
    return [row.lead_id for row in rows], matrix


def centered(matrix: np.ndarray) -> np.ndarray:
    """Each taste minus the agency's average taste. Averages of many notes all point to "a real estate client": four
    very different test clients scored 0.76–0.88 with each other; without the common part they scored −0.60 … 0.05
    (Qwen3-Embedding-0.6B, 28/10/2026). What is left is what sets each client apart."""
    rest = matrix - matrix.mean(axis=0, keepdims=True)
    norms = np.linalg.norm(rest, axis=1, keepdims=True)
    return np.where(norms > 1e-6, rest / np.maximum(norms, 1e-12), 0.0).astype(np.float32)


def nearest(ids: list[UUID], matrix: np.ndarray, count: int, floor: float) -> dict[UUID, list[tuple[UUID, float]]]:
    """Each client's `count` most similar clients at or above `floor`, most similar first. In blocks, so thousands of
    clients never need the whole table of similarities in memory at once."""
    found: dict[UUID, list[tuple[UUID, float]]] = {}
    block = 512
    for start in range(0, len(ids), block):
        similarities = matrix[start:start + block] @ matrix.T
        for offset, row in enumerate(similarities):
            me = start + offset
            row[me] = -1.0
            top = np.argsort(-row)[:count]
            found[ids[me]] = [(ids[other], float(row[other])) for other in top if row[other] >= floor]
    return found


async def build(session: AsyncSession, embedder: Embedder, tenant_id: UUID, now: datetime) -> Crowd:
    ids, matrix = await tastes(session, embedder, tenant_id)
    found = await reactions(session, tenant_id, now)
    likers: dict[UUID, set[UUID]] = {}
    for lead_id, listings in found.items():
        for property_id, reaction in listings.items():
            if reaction >= LIKED / FULL:
                likers.setdefault(property_id, set()).add(lead_id)
    neighbours = nearest(ids, centered(matrix), settings.crowd_neighbours, settings.crowd_min_similarity) \
        if len(ids) >= MIN_CLIENTS else {}
    return Crowd(neighbours, found, likers)
