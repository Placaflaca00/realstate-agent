"""Listings as vectors for the recommender (RECOMMENDER.md, steps 2 and 3).

Each listing is split into pieces of text: its facts, its title and description, its amenities, and one piece per
photo description. Several pieces per listing, not one blurred vector: a taste like "vista al río" can then match the
one photo that shows the river. Each piece is embedded once per model, and again only when its text changes.

Prices are left out on purpose: whether a price fits is computed by code, never by text similarity."""
import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.embeddings import Embedder
from ..ai.vision import PhotoDescriber
from ..models import ListingEmbedding, Property, PropertyMedia
from .photos import local_file
from .usage import Backoff

logger = logging.getLogger(__name__)

FACTS, DESCRIPTION, AMENITIES, PHOTO = "datos", "descripcion", "comodidades", "foto:"
TYPE_NAMES = {"casa": "Casa", "departamento": "Departamento", "duplex": "Dúplex", "terreno": "Terreno",
              "local": "Local comercial", "oficina": "Oficina", "deposito": "Depósito", "quinta": "Quinta",
              "estancia": "Estancia"}
OPERATIONS = {"venta": "en venta", "alquiler": "en alquiler", "alquiler_temporal": "en alquiler temporario"}


def _number(value: float) -> str:
    return f"{value:,.0f}".replace(",", ".")


def facts_text(prop: Property) -> str:
    """ "Departamento en venta, en pozo (preventa), entrega 06/2028. En San José, Ciudad del Este: a 150 metros de la
    Av. San José. 2 dormitorios, 2 baños, 77 m² construidos." """
    head = f"{TYPE_NAMES.get(prop.property_type, prop.property_type.capitalize())} {OPERATIONS.get(prop.operation, '')}"
    if prop.stage == "en_pozo":
        head += ", en pozo (preventa)" + (f", entrega {prop.delivery_date:%m/%Y}" if prop.delivery_date else "")
    place = ", ".join(p for p in (prop.neighborhood, prop.city) if p)
    sentences = [head.strip() + ".", f"En {place}" + (f": {prop.location_reference}." if prop.location_reference else ".")]
    rooms = []
    if prop.bedrooms == 0:
        rooms.append("monoambiente")
    elif prop.bedrooms:
        rooms.append(f"{prop.bedrooms} dormitorio{'s' if prop.bedrooms > 1 else ''}")
    if prop.bathrooms:
        rooms.append(f"{prop.bathrooms} baño{'s' if prop.bathrooms > 1 else ''}")
    if prop.parking_spaces:
        rooms.append(f"{prop.parking_spaces} cochera{'s' if prop.parking_spaces > 1 else ''}")
    if prop.built_area_m2:
        rooms.append(f"{_number(prop.built_area_m2)} m² construidos")
    if prop.land_area_m2:
        rooms.append(f"terreno de {_number(prop.land_area_m2)} m²")
    if prop.furnished:
        rooms.append("amoblado")
    if prop.pets_allowed:
        rooms.append("acepta mascotas")
    if rooms:
        sentences.append(", ".join(rooms).capitalize() + ".")
    return " ".join(sentences)


def listing_chunks(prop: Property, photos: list[PropertyMedia] = ()) -> dict[str, str]:
    """The pieces of text of one listing, by name. Empty pieces are left out."""
    chunks = {FACTS: facts_text(prop)}
    parts = [part.strip().rstrip(".") for part in (prop.title, prop.description or "") if part and part.strip()]
    if parts:
        chunks[DESCRIPTION] = ". ".join(parts) + "."
    if prop.amenities:
        chunks[AMENITIES] = "Comodidades: " + ", ".join(prop.amenities) + "."
    for photo in photos:
        if photo.description:
            chunks[f"{PHOTO}{photo.id}"] = f"Foto. {photo.description}"
    return chunks


def digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


async def sync_listing(session: AsyncSession, embedder: Embedder, prop: Property,
                       photos: list[PropertyMedia] = ()) -> int:
    """Brings this listing's vectors up to date for `embedder`: embeds new or changed pieces, deletes pieces that no
    longer exist. Returns how many pieces were embedded (0 when nothing changed: no AI call)."""
    chunks = listing_chunks(prop, photos)
    rows = await session.scalars(select(ListingEmbedding).where(ListingEmbedding.property_id == prop.id,
                                                                ListingEmbedding.model == embedder.name))
    existing = {row.chunk: row for row in rows}
    changed = [(chunk, content) for chunk, content in chunks.items()
               if chunk not in existing or existing[chunk].content_hash != digest(content)]
    if changed:
        vectors = await embedder.embed([content for _, content in changed], "document")
        for (chunk, content), vector in zip(changed, vectors, strict=True):
            row = existing.get(chunk) or ListingEmbedding(tenant_id=prop.tenant_id, property_id=prop.id, chunk=chunk,
                                                          model=embedder.name)
            row.content, row.content_hash, row.vector = content, digest(content), vector
            session.add(row)
    stale = [row.id for chunk, row in existing.items() if chunk not in chunks]
    if stale:
        await session.execute(delete(ListingEmbedding).where(ListingEmbedding.id.in_(stale)))
    return len(changed)


async def sync_listings(session: AsyncSession, embedder: Embedder, tenant_id: UUID) -> int:
    """Every listing of the agency (drafts and sold ones too: what a client liked before still says what they like).
    Cheap when nothing changed: texts are compared by hash, and only changed pieces are sent to the embedder."""
    await ensure_index(session, embedder)
    props = list(await session.scalars(select(Property).where(Property.tenant_id == tenant_id)))
    described = await session.scalars(
        select(PropertyMedia).join(Property, Property.id == PropertyMedia.property_id)
        .where(Property.tenant_id == tenant_id, PropertyMedia.kind == "photo", PropertyMedia.description.is_not(None))
        .order_by(PropertyMedia.sort_order))
    photos: dict[UUID, list[PropertyMedia]] = {}
    for photo in described:
        photos.setdefault(photo.property_id, []).append(photo)
    embedded = 0
    for prop in props:
        embedded += await sync_listing(session, embedder, prop, photos.get(prop.id, []))
        await session.commit()  # one listing at a time: a failure later keeps what was already done
    return embedded


async def describe_photos(session: AsyncSession, describer: PhotoDescriber, tenant_id: UUID, limit: int = 20,
                          photos_dir: Path | None = None, backoff: Backoff | None = None) -> int:
    """Describes listing photos that have no description yet (at most `limit` per run: the vision model is paid per
    photo). A photo that cannot be read or described is tried again on a later run (with `backoff`, after a wait that
    grows each time it fails). `photos_dir`: read the files from another folder than the website's (a backup being
    measured)."""
    now = datetime.now(UTC)
    skip = backoff.waiting(now) if backoff else set()
    pending = await session.scalars(
        select(PropertyMedia).join(Property, Property.id == PropertyMedia.property_id)
        .where(Property.tenant_id == tenant_id, PropertyMedia.kind == "photo", PropertyMedia.description.is_(None))
        .where(PropertyMedia.id.not_in(skip) if skip else True)
        .order_by(PropertyMedia.created_at).limit(limit))
    done = 0
    for photo in pending:
        path = photos_dir / Path(photo.url).name if photos_dir else local_file(photo.url)
        if path is None or not path.is_file():
            continue
        described = await describer.describe_listing(path.read_bytes())
        if described is None:
            if backoff:
                backoff.failed(photo.id, now)
            continue
        photo.description, photo.description_model = described.text(), describer.model
        await session.commit()
        done += 1
    return done


SAFE_MODEL = re.compile(r"^[a-z0-9_.:-]+$")


VECTOR_TABLES = {"listing_embeddings", "lead_note_embeddings"}


def _index_name(table: str, model: str) -> str:
    return (f"ix_{table}_vec_" + re.sub(r"[^a-z0-9]+", "_", model))[:63]


async def ensure_index(session: AsyncSession, embedder: Embedder, table: str = "listing_embeddings") -> None:
    """One HNSW index per model, over that model's rows only (they all have its size): vector searches stay fast with
    thousands of listings or notes. Created once; a no-op afterwards."""
    if not SAFE_MODEL.match(embedder.name) or table not in VECTOR_TABLES:
        raise ValueError(f"unexpected embedding model or table: {embedder.name!r} {table!r}")
    await session.execute(text(
        f"CREATE INDEX IF NOT EXISTS {_index_name(table, embedder.name)} ON {table} "
        f"USING hnsw ((vector::vector({int(embedder.dimensions)})) vector_cosine_ops) "
        f"WHERE model = '{embedder.name}'"))


@dataclass
class ListingHit:
    property_id: UUID
    distance: float  # cosine distance of the closest piece: 0 = same meaning, 1 = unrelated
    chunk: str       # which piece matched best ("comodidades", "foto:<id>")


async def nearest_listings(session: AsyncSession, embedder: Embedder, tenant_id: UUID, query: str, limit: int = 10,
                           statuses: tuple[str, ...] = ("disponible",)) -> list[ListingHit]:
    """The listings whose closest piece is nearest to `query` (a client's taste). The index finds the nearest pieces
    first; each listing then counts once, with its best piece."""
    vector = (await embedder.embed([query], "query"))[0]
    literal = "[" + ",".join(f"{v:.7g}" for v in vector) + "]"
    dims = int(embedder.dimensions)
    await session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))  # filtered searches keep enough rows
    rows = await session.execute(text(f"""
        WITH pieces AS MATERIALIZED (
            SELECT e.property_id, e.chunk, (e.vector::vector({dims})) <=> CAST(:q AS vector({dims})) AS distance
            FROM listing_embeddings e
            WHERE e.tenant_id = :tenant AND e.model = :model
            ORDER BY (e.vector::vector({dims})) <=> CAST(:q AS vector({dims}))
            LIMIT :pieces)
        SELECT DISTINCT ON (p.property_id) p.property_id, p.chunk, p.distance
        FROM pieces p JOIN properties pr ON pr.id = p.property_id
        WHERE pr.status = ANY(:statuses)
        ORDER BY p.property_id, p.distance"""),
        {"q": literal, "tenant": tenant_id, "model": embedder.name, "pieces": min(limit * 20, 1000),
         "statuses": list(statuses)})
    hits = [ListingHit(row.property_id, float(row.distance), row.chunk) for row in rows]
    return sorted(hits, key=lambda hit: hit.distance)[:limit]
