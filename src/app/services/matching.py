"""Pairs of clients and listings (RECOMMENDER.md, phase 2, steps 3 and 4).

Each client's active notes are vectors (embedded as queries). For a client, the candidate listings are the available
ones that pass the hard rules of their search, the same SQL the bot searches with: operation and the en pozo rule,
type, excluded zones and types, the budget plus a margin, never a listing they discarded. Listings they already
engaged with are left out: they know them. Each candidate gets a score in code, with its parts kept:

    score = taste − dislike + behaviour + price fit + place fit + crowd + style   (weights in settings.match_weight_*)

- taste: how close each positive note is to the listing's closest piece (facts, description, amenities, a photo),
  averaged by importance (must 3, important 2, likes 1, context ½). Budget, operation, timing and financing notes are
  left out: code checks those exactly.
- dislike: the closest dislike or dealbreaker note.
- behaviour: how much the listing resembles the ones they engaged with (visits, photos…), minus the discarded ones.
- price and place fit: computed exactly from their saved search.
- crowd (phase 5): what clients with a similar taste did with the listing (services/crowd.py).
- style (phase 5): how much its photos look like those of the listings they engaged with (services/listing_images.py).

Every candidate also keeps the inputs of the trained ranker (services/ranker.py), which scores it too: in the shadow
until it proves it orders better than these hand weights, then instead of them.

The same code runs both ways: a client whose notes changed is matched against every listing, and a listing that
changed is matched against every client. The AI judge (services/judge.py) then looks at the best few."""
import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.embeddings import Embedder, cosine, normalize
from ..ai.image_embeddings import ImageEmbedder
from ..ai.schemas import SearchFilters
from ..core.config import settings
from ..dialogue.facts import filters_from_criteria
from ..models import (
    Lead,
    LeadNote,
    LeadNoteEmbedding,
    LeadProfile,
    LeadSearchCriteria,
    ListingEmbedding,
    ListingMatchState,
    Match,
    Property,
    PropertyInterest,
    PropertyMedia,
)
from . import crowd as crowd_module
from .crowd import Crowd, CrowdScore
from .listing_images import look_fit, photo_vectors, style_fit
from .listing_vectors import digest, ensure_index
from .photo_sets import of_listing
from .property_search import filter_conditions, in_currency, zone_matches
from .ranker import Loaded
from .ranker import serving as ranker_serving
from .taste_profile import ENGAGED, behaviour

logger = logging.getLogger(__name__)

POSITIVE = {"imprescindible": 3.0, "importante": 2.0, "le_gusta": 1.0, "contexto": 0.5}
NEGATIVE = {"excluyente": 1.0, "no_le_gusta": 0.7}
CODE_TOPICS = {"presupuesto", "operacion", "plazos", "financiacion"}  # checked exactly by code, not by similarity
ACTIVE = {"candidate", "suggested", "weak", "rejected"}  # recomputed; dismissed and sent stay as decided
# Two listings' overall texts are always alike: with Qwen3-0.6B the median pair scores 0.73, and truly similar ones
# 0.83-0.89 (two country-club houses, two apartment towers en pozo). Measured on the test data, 28/10/2026.
LISTING_FLOOR, LISTING_CEILING = 0.72, 0.90
ANN_LISTINGS = 400  # more candidates than this: the nearest ones to the notes first (index search)
ANN_LEADS = 300
OVER_BUDGET_TO_ZERO = 0.20  # price fit falls from 1 at the budget to 0 at 20% over it


def scaled(similarity: float, floor: float | None = None, ceiling: float | None = None) -> float:
    """A cosine similarity on a 0–1 scale: what unrelated texts score counts 0, a clear match counts 1."""
    floor = settings.match_sim_floor if floor is None else floor
    ceiling = settings.match_sim_ceiling if ceiling is None else ceiling
    return min(max((similarity - floor) / (ceiling - floor), 0.0), 1.0)


# ---------- notes as vectors ----------

async def sync_note_vectors(session: AsyncSession, embedder: Embedder, tenant_id: UUID) -> int:
    """Active notes get a vector (once, and again if the text changes); notes no longer active lose theirs."""
    await ensure_index(session, embedder, "lead_note_embeddings")
    notes = list(await session.scalars(select(LeadNote).join(Lead, Lead.id == LeadNote.lead_id)
                                       .where(Lead.tenant_id == tenant_id, LeadNote.status == "activa")))
    rows = await session.scalars(select(LeadNoteEmbedding).where(LeadNoteEmbedding.tenant_id == tenant_id,
                                                                 LeadNoteEmbedding.model == embedder.name))
    existing = {row.note_id: row for row in rows}
    changed = [note for note in notes if note.id not in existing or existing[note.id].content_hash != digest(note.text)]
    if changed:
        vectors = await embedder.embed([note.text for note in changed], "query")
        for note, vector in zip(changed, vectors, strict=True):
            row = existing.get(note.id) or LeadNoteEmbedding(tenant_id=tenant_id, lead_id=note.lead_id, note_id=note.id,
                                                            model=embedder.name)
            row.content_hash, row.vector = digest(note.text), vector
            session.add(row)
    active = {note.id for note in notes}
    gone = [row.id for note_id, row in existing.items() if note_id not in active]
    if gone:
        await session.execute(delete(LeadNoteEmbedding).where(LeadNoteEmbedding.id.in_(gone)))
    await session.commit()
    return len(changed)


# ---------- the score ----------

@dataclass
class Score:
    taste: float
    dislike: float
    behaviour: float
    price: float
    place: float
    total: float
    notes: list[dict] = field(default_factory=list)  # the closest notes, for the panel's first "why"
    crowd: float = 0.0
    style: float = 0.0


def combine(similarities: dict[UUID, tuple[float, str]], notes: dict[UUID, LeadNote], behaviour_fit: float,
            price: float, place: float, crowd: float = 0.0, style: float = 0.0) -> Score:
    """`similarities`: each note's best similarity to this listing, and the piece it was found in."""
    weighted = [(POSITIVE[note.category], scaled(similarities[note_id][0])) for note_id, note in notes.items()
                if note.category in POSITIVE and note.topic not in CODE_TOPICS and note_id in similarities]
    taste = sum(w * s for w, s in weighted) / sum(w for w, _ in weighted) if weighted else 0.0
    dislike = max((NEGATIVE[note.category] * scaled(similarities[note_id][0]) for note_id, note in notes.items()
                   if note.category in NEGATIVE and note_id in similarities), default=0.0)
    total = (settings.match_weight_taste * taste - settings.match_weight_dislike * dislike
             + settings.match_weight_behaviour * behaviour_fit + settings.match_weight_price * price
             + settings.match_weight_place * place + settings.match_weight_crowd * crowd
             + settings.match_weight_style * style)
    closest = sorted(((scaled(similarities[note_id][0]), note_id) for note_id in notes if note_id in similarities),
                     reverse=True)[:6]
    shown = [{"note_id": str(note_id), "text": notes[note_id].text, "category": notes[note_id].category,
              "similarity": round(similarity, 2), "piece": similarities[note_id][1]} for similarity, note_id in closest]
    return Score(round(taste, 3), round(dislike, 3), round(behaviour_fit, 3), round(price, 3), round(place, 3),
                 round(total, 3), shown, round(crowd, 3), round(style, 3))


def price_fit(prop: Property, filters: SearchFilters | None) -> float:
    """1 within their budget, down to 0 at 20% over it; 1 when they gave none; ½ when it is in the other currency and
    there is no exchange rate to compare."""
    if filters is None or not filters.max_price:
        return 1.0
    if prop.currency != filters.currency and settings.usd_to_pyg <= 0:
        return 0.5
    budget = in_currency(filters.max_price, filters.currency, prop.currency)
    if prop.price <= budget:
        return 1.0
    return max(0.0, 1 - (prop.price / budget - 1) / OVER_BUDGET_TO_ZERO)


def place_fit(prop: Property, filters: SearchFilters | None) -> float:
    """1 in one of the zones they search (same rule as the search), or when they named none; 0 elsewhere."""
    zones = [*filters.cities, *filters.neighborhoods] if filters else []
    if not zones:
        return 1.0
    return 1.0 if any(zone_matches(zone, prop.city) or zone_matches(zone, prop.neighborhood) for zone in zones) else 0.0


def behaviour_fit(centroid: list[float] | None, engaged: dict[UUID, float], centroids: dict[UUID, list[float]]) -> float:
    """How much a listing resembles the ones the client engaged with, weighted by what they did (negative for the
    ones they discarded). 0 when they engaged with none."""
    pairs = [(weight, scaled(cosine(centroid, centroids[pid]), LISTING_FLOOR, LISTING_CEILING))
             for pid, weight in engaged.items() if weight and pid in centroids] if centroid else []
    total = sum(abs(weight) for weight, _ in pairs)
    return sum(weight * similarity for weight, similarity in pairs) / total if total else 0.0


def hard_filters(filters: SearchFilters | None) -> SearchFilters:
    """What from their saved search a listing must meet to be offered at all: operation (and the en pozo rule), type,
    the zones and types they ruled out, and the budget plus a margin. Zones they want weigh in the score instead."""
    if filters is None:
        return SearchFilters()
    budget = round(filters.max_price * (1 + settings.match_budget_margin)) if filters.max_price else None
    return SearchFilters(operation=filters.operation, stage=filters.stage, property_types=filters.property_types,
                         exclude_property_types=filters.exclude_property_types, exclude_zones=filters.exclude_zones,
                         max_price=budget, currency=filters.currency)


# ---------- what is read from the database ----------

@dataclass
class Taste:
    lead_id: UUID
    tenant_id: UUID
    version: int
    filters: SearchFilters | None
    notes: dict[UUID, LeadNote]
    engaged: dict[UUID, float]  # listing → weight of what they did with it
    known: set[UUID]            # listings they already engaged with: not offered as new


async def load_taste(session: AsyncSession, lead_id: UUID, now: datetime) -> Taste | None:
    lead = await session.get(Lead, lead_id)
    profile = await session.get(LeadProfile, lead_id)
    if lead is None or profile is None or lead.stage == "ganado":
        return None
    notes = {note.id: note for note in await session.scalars(
        select(LeadNote).where(LeadNote.lead_id == lead_id, LeadNote.status == "activa"))}
    criteria = await session.scalar(select(LeadSearchCriteria).where(LeadSearchCriteria.lead_id == lead_id,
                                                                     LeadSearchCriteria.is_active.is_(True)))
    listings = await behaviour(session, lead_id, now, limit=1000)
    engaged = {item.property_id: item.weight for item in listings if item.property_id}
    known = {item.property_id for item in listings if any(kind in ENGAGED or kind == "visita" for kind in item.counts)}
    # Also what the chat recorded as seen before signals existed (details, a listing opened from the website or a photo).
    known |= set(await session.scalars(select(PropertyInterest.property_id).where(
        PropertyInterest.lead_id == lead_id, PropertyInterest.status.in_(("vista", "favorita")))))
    return Taste(lead_id, lead.tenant_id, profile.version, filters_from_criteria(criteria), notes, engaged, known)


def _vector_sql(embedder: Embedder) -> int:
    return int(embedder.dimensions)


async def note_similarities(session: AsyncSession, embedder: Embedder, lead_id: UUID,
                            property_ids: list[UUID]) -> dict[UUID, dict[UUID, tuple[float, str]]]:
    """listing → note → (best similarity of the note to any of the listing's pieces, that piece)."""
    if not property_ids:
        return {}
    dims = _vector_sql(embedder)
    rows = await session.execute(text(f"""
        SELECT DISTINCT ON (n.note_id, e.property_id) e.property_id, n.note_id, e.chunk,
               1 - ((n.vector::vector({dims})) <=> (e.vector::vector({dims}))) AS similarity
        FROM lead_note_embeddings n
        JOIN listing_embeddings e ON e.model = n.model
        WHERE n.lead_id = :lead AND n.model = :model AND e.property_id = ANY(:ids)
        ORDER BY n.note_id, e.property_id, similarity DESC"""),
        {"lead": lead_id, "model": embedder.name, "ids": property_ids})
    found: dict[UUID, dict[UUID, tuple[float, str]]] = {}
    for row in rows:
        found.setdefault(row.property_id, {})[row.note_id] = (float(row.similarity), row.chunk)
    return found


async def centroids(session: AsyncSession, embedder: Embedder, property_ids: list[UUID]) -> dict[UUID, list[float]]:
    """Each listing's average vector: what it is about as a whole, to compare listings with each other."""
    if not property_ids:
        return {}
    rows = await session.execute(text(f"""
        SELECT property_id, avg(vector::vector({_vector_sql(embedder)}))::text AS centroid
        FROM listing_embeddings WHERE model = :model AND property_id = ANY(:ids) GROUP BY property_id"""),
        {"model": embedder.name, "ids": list(set(property_ids))})
    return {row.property_id: normalize([float(v) for v in row.centroid.strip("[]").split(",")]) for row in rows}


async def fingerprints(session: AsyncSession, embedder: Embedder, props: list[Property]) -> dict[UUID, str]:
    """A short hash of what matching depends on in each listing: status, price, the main facts and the hash of every
    embedded piece. Listings without vectors yet have none (they are matched once embedded)."""
    if not props:
        return {}
    pieces: dict[UUID, list[str]] = {}
    for property_id, chunk, content_hash in await session.execute(
            select(ListingEmbedding.property_id, ListingEmbedding.chunk, ListingEmbedding.content_hash)
            .where(ListingEmbedding.model == embedder.name, ListingEmbedding.property_id.in_([p.id for p in props]))
            .order_by(ListingEmbedding.property_id, ListingEmbedding.chunk)):
        pieces.setdefault(property_id, []).append(f"{chunk}:{content_hash}")
    return {prop.id: hashlib.sha256("|".join([
        prop.status, str(prop.price), prop.currency, prop.operation, prop.stage, prop.property_type, prop.city,
        prop.neighborhood or "", *pieces[prop.id]]).encode()).hexdigest()[:16] for prop in props if prop.id in pieces}


async def _nearest_listings(session: AsyncSession, embedder: Embedder, taste: Taste, limit: int) -> set[UUID]:
    """For many candidates: the listings nearest to the client's positive notes, found through the vector index."""
    dims = _vector_sql(embedder)
    await session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    found: set[UUID] = set()
    for note_id, note in taste.notes.items():
        if note.category not in POSITIVE:
            continue
        rows = await session.execute(text(f"""
            SELECT e.property_id FROM listing_embeddings e, lead_note_embeddings n
            WHERE n.note_id = :note AND n.model = :model AND e.model = :model AND e.tenant_id = :tenant
            ORDER BY (e.vector::vector({dims})) <=> (n.vector::vector({dims})) LIMIT :limit"""),
            {"note": note_id, "model": embedder.name, "tenant": taste.tenant_id, "limit": limit})
        found.update(row.property_id for row in rows)
    return found


async def _nearest_leads(session: AsyncSession, embedder: Embedder, prop: Property, limit: int) -> set[UUID]:
    """For many clients: the ones whose notes are nearest to the listing's pieces, through the vector index."""
    dims = _vector_sql(embedder)
    await session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    found: set[UUID] = set()
    for (chunk_id,) in await session.execute(select(ListingEmbedding.id).where(
            ListingEmbedding.property_id == prop.id, ListingEmbedding.model == embedder.name)):
        rows = await session.execute(text(f"""
            SELECT n.lead_id FROM lead_note_embeddings n, listing_embeddings e
            WHERE e.id = :chunk AND n.model = :model AND n.tenant_id = :tenant
            ORDER BY (n.vector::vector({dims})) <=> (e.vector::vector({dims})) LIMIT :limit"""),
            {"chunk": chunk_id, "model": embedder.name, "tenant": prop.tenant_id, "limit": limit})
        found.update(row.lead_id for row in rows)
    return found


# ---------- phase 5: what else is known of a pair ----------

@dataclass
class Extras:
    """What phase 5 adds to a matching run, built once per run: the similar clients, the photo model, the trained
    ranker. Each one is optional: without it, its part of the score is 0 and the ranker sees it as unknown."""

    crowd: Crowd | None = None
    images: ImageEmbedder | None = None
    ranker: Loaded | None = None


def budget_ratio(prop: Property, filters: SearchFilters | None) -> float | None:
    """Price over budget (1.1 = 10% over), in the listing's currency; None without a budget or an exchange rate."""
    if filters is None or not filters.max_price:
        return None
    if prop.currency != filters.currency and settings.usd_to_pyg <= 0:
        return None
    return round(prop.price / in_currency(filters.max_price, filters.currency, prop.currency), 3)


def features(score: Score, crowd: CrowdScore, style: float | None, look: float | None, taste: Taste, prop: Property,
             photos: int, now: datetime) -> dict:
    """The trained ranker's inputs for this pair (services/ranker.FEATURES), kept on the match and in the decision
    log. Unknown is None, not 0: no similar client saw it is not the same as similar clients disliking it."""
    categories = [note.category for note in taste.notes.values()]
    return {"taste": score.taste, "dislike": score.dislike, "behaviour": score.behaviour, "price": score.price,
            "place": score.place, "crowd": round(crowd.crowd, 3) if crowd.support else None,
            "crowd_support": crowd.support, "also_liked": round(crowd.also_liked, 3) if crowd.also_support else None,
            "style": None if style is None else round(style, 3), "look": None if look is None else round(look, 3),
            "notes": len(categories), "musts": categories.count("imprescindible"),
            "dealbreakers": categories.count("excluyente"),
            "engaged": len([weight for weight in taste.engaged.values() if weight > 0]),
            "budget_ratio": budget_ratio(prop, taste.filters), "photos": photos,
            "amenities": len(prop.amenities or []), "bedrooms": prop.bedrooms,
            "listing_days": max((now - prop.created_at).days, 0) if prop.created_at else None}


async def look_notes(session: AsyncSession, images: ImageEmbedder, taste: Taste) -> list[tuple[float, list[float]]]:
    """The client's positive notes in the photos' space, with their importance."""
    rows = await session.scalars(select(LeadNoteEmbedding).where(LeadNoteEmbedding.lead_id == taste.lead_id,
                                                                 LeadNoteEmbedding.model == images.name))
    return [(POSITIVE[taste.notes[row.note_id].category], row.vector) for row in rows
            if row.note_id in taste.notes and taste.notes[row.note_id].category in POSITIVE
            and taste.notes[row.note_id].topic not in CODE_TOPICS]


async def photo_counts(session: AsyncSession, property_ids: list[UUID]) -> dict[UUID, int]:
    rows = await session.execute(select(Property.id, func.count()).select_from(Property)
                                 .join(PropertyMedia, of_listing())
                                 .where(Property.id.in_(property_ids), PropertyMedia.kind == "photo",
                                        PropertyMedia.hidden.is_(False)).group_by(Property.id))
    return dict(rows.all())


# ---------- matching ----------

async def match_lead(session: AsyncSession, embedder: Embedder, lead_id: UUID, now: datetime,
                     only: list[UUID] | None = None, extras: Extras | None = None) -> int:
    """Scores this client against the candidate listings (or only `only`) and saves the matches. A match that no
    longer qualifies expires. Returns how many matches were written."""
    extras = extras or Extras()
    taste = await load_taste(session, lead_id, now)
    existing_query = select(Match).where(Match.lead_id == lead_id)
    if only is not None:
        existing_query = existing_query.where(Match.property_id.in_(only))
    existing = {match.property_id: match for match in await session.scalars(existing_query)}
    candidates: list[Property] = []
    if taste and taste.notes:
        query = select(Property).where(*filter_conditions(taste.tenant_id, hard_filters(taste.filters), lead_id))
        if only is not None:
            query = query.where(Property.id.in_(only))
        candidates = [prop for prop in await session.scalars(query) if prop.id not in taste.known]
        if only is None and len(candidates) > ANN_LISTINGS:
            nearest = await _nearest_listings(session, embedder, taste, ANN_LISTINGS // 4)
            candidates = [prop for prop in candidates if prop.id in nearest]
    versions = await fingerprints(session, embedder, candidates)
    candidates = [prop for prop in candidates if prop.id in versions]
    if candidates:
        ids = [prop.id for prop in candidates]
        similarities = await note_similarities(session, embedder, lead_id, ids)
        vectors = await centroids(session, embedder, ids + list(taste.engaged))
        photos = await photo_vectors(session, extras.images, ids + list(taste.engaged)) if extras.images else {}
        looks = await look_notes(session, extras.images, taste) if extras.images else []
        counts = await photo_counts(session, ids)
        scored = []
        for prop in candidates:
            crowd = extras.crowd.score(lead_id, prop.id) if extras.crowd else CrowdScore()
            style, like = style_fit(photos, prop.id, taste.engaged, settings.style_sim_floor,
                                    settings.style_sim_ceiling) if photos else (None, None)
            score = combine(similarities.get(prop.id, {}), taste.notes,
                            behaviour_fit(vectors.get(prop.id), taste.engaged, vectors),
                            price_fit(prop, taste.filters), place_fit(prop, taste.filters), crowd.crowd, style or 0.0)
            row = features(score, crowd, style, look_fit(photos.get(prop.id), looks), taste, prop,
                           counts.get(prop.id, 0), now)
            scored.append((prop, score, row, crowd, like))
        ranks = extras.ranker.score([row for _, _, row, _, _ in scored]) if extras.ranker else [None] * len(scored)
        for (prop, score, row, crowd, like), rank in zip(scored, ranks, strict=True):
            match = _store(session, existing.get(prop.id), taste, prop, score, versions[prop.id], now)
            match.details = match.details | {
                "features": row, "crowd": crowd.explain() if crowd.support or crowd.also_support else None,
                "style_like": str(like) if like else None}
            match.rank_score = None if rank is None else round(rank, 4)
            match.rank_model = extras.ranker.row.version if extras.ranker else None
    kept = {prop.id for prop in candidates}
    for property_id, match in existing.items():
        if property_id not in kept and match.status in ACTIVE:
            match.status = "expired"
    return len(candidates)


def _store(session: AsyncSession, match: Match | None, taste: Taste, prop: Property, score: Score, version: str,
           now: datetime) -> Match:
    if match is None:
        match = Match(tenant_id=taste.tenant_id, lead_id=taste.lead_id, property_id=prop.id, status="candidate",
                      profile_version=taste.version, listing_version=version)
        session.add(match)
    changed = (match.profile_version, match.listing_version) != (taste.version, version)
    match.taste, match.code_score, match.computed_at = score.taste, score.total, now
    match.details = {"parts": {"taste": score.taste, "dislike": score.dislike, "behaviour": score.behaviour,
                               "price": score.price, "place": score.place, "crowd": score.crowd,
                               "style": score.style}, "notes": score.notes}
    if match.status in ("dismissed", "sent"):
        return match  # an agent's decision, or already offered: kept
    if changed or match.status == "expired":
        # Something the judgment depended on changed: judged again (or first) by the AI.
        match.profile_version, match.listing_version, match.status = taste.version, version, "candidate"
        match.judge_version = match.judge_score = match.verdicts = match.for_client = match.for_agent = None
        match.judged_at = None
    return match


async def match_listing(session: AsyncSession, embedder: Embedder, prop: Property, now: datetime,
                        skip: set[UUID] = frozenset(), extras: Extras | None = None) -> int:
    """Every client against this listing (it is new or changed). A listing no longer available expires its matches."""
    if prop.status != "disponible":
        for match in await session.scalars(select(Match).where(Match.property_id == prop.id, Match.status.in_(ACTIVE))):
            match.status = "expired"
        return 0
    lead_ids = set(await session.scalars(select(LeadNoteEmbedding.lead_id).distinct().where(
        LeadNoteEmbedding.tenant_id == prop.tenant_id, LeadNoteEmbedding.model == embedder.name)))
    lead_ids |= set(await session.scalars(select(Match.lead_id).where(Match.property_id == prop.id)))
    if len(lead_ids) > ANN_LEADS:
        lead_ids = await _nearest_leads(session, embedder, prop, ANN_LEADS // 4) | set(
            await session.scalars(select(Match.lead_id).where(Match.property_id == prop.id)))
    written = 0
    for lead_id in lead_ids - skip:
        written += await match_lead(session, embedder, lead_id, now, only=[prop.id], extras=extras)
    return written


@dataclass
class MatchRun:
    clients: int = 0
    listings: int = 0
    matches: int = 0


async def run_matching(session: AsyncSession, embedder: Embedder, tenant_id: UUID, now: datetime,
                       images: ImageEmbedder | None = None, everyone: bool = False) -> MatchRun:
    """Clients whose notes changed are matched against every listing; then listings that changed (new, edited,
    price, status, photos) against every client not just matched. Each one is committed on its own. `everyone`:
    every client again (once a day), because what similar clients did and the trained ranker change without the
    client's own notes changing; a judgment is kept while the client's profile and the listing stay the same."""
    run = MatchRun()
    query = select(LeadProfile).join(Lead, Lead.id == LeadProfile.lead_id).where(Lead.tenant_id == tenant_id)
    if not everyone:
        query = query.where(LeadProfile.version != func.coalesce(LeadProfile.matched_version, -1))
    profiles = list(await session.scalars(query))
    props = list(await session.scalars(select(Property).where(Property.tenant_id == tenant_id)))
    states = {state.property_id: state for state in await session.scalars(
        select(ListingMatchState).where(ListingMatchState.property_id.in_([p.id for p in props])))}
    versions = await fingerprints(session, embedder, props)
    changed = [prop for prop in props if versions.get(prop.id) is not None
               and not (states.get(prop.id) and states[prop.id].fingerprint == versions[prop.id])]
    if not profiles and not changed:
        return run
    extras = Extras(await crowd_module.build(session, embedder, tenant_id, now), images,
                    await ranker_serving(session, tenant_id))
    done: set[UUID] = set()
    for profile in profiles:
        run.matches += await match_lead(session, embedder, profile.lead_id, now, extras=extras)
        profile.matched_version = profile.version
        done.add(profile.lead_id)
        run.clients += 1
        await session.commit()
    for prop in changed:
        run.matches += await match_listing(session, embedder, prop, now, skip=done, extras=extras)
        state = states.get(prop.id)
        if state is None:
            state = ListingMatchState(property_id=prop.id)
            session.add(state)
        state.fingerprint, state.matched_at = versions[prop.id], now
        run.listings += 1
        await session.commit()
    return run
