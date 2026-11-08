"""Recommender phase 0 (RECOMMENDER.md): listing pieces as vectors in pgvector, listing photo descriptions, and the
embedding providers."""
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from sqlalchemy import select, text

from app.ai import embeddings as embeddings_module
from app.ai.embeddings import HashingEmbedder, VoyageEmbedder, build_embedder, cosine
from app.ai.vision import ListingPhotoDescription
from app.models import ListingEmbedding, Property, PropertyMedia
from app.services.listing_vectors import (
    describe_photos,
    ensure_index,
    listing_chunks,
    nearest_listings,
    sync_listing,
    sync_listings,
)
from app.services.usage import Backoff


class CountingEmbedder(HashingEmbedder):
    """The word-count embedder, remembering what it was asked to embed."""

    def __init__(self):
        super().__init__(64)
        self.calls: list[list[str]] = []

    async def embed(self, texts, kind="document"):
        self.calls.append(list(texts))
        return await super().embed(texts, kind)


def listing(tenant, code="DEMO-001", **fields) -> Property:
    data = {"tenant_id": tenant.id, "reference_code": code, "slug": code.lower(), "title": "Casa con vista al lago",
            "operation": "venta", "status": "disponible", "property_type": "casa", "price": 180_000,
            "currency": "USD", "city": "San Bernardino", "bedrooms": 3, "bathrooms": 2, "built_area_m2": 210,
            "description": "Casa luminosa de una planta, con galería y quincho con parrilla.",
            "amenities": ["piscina", "quincho"]}
    data.update(fields)
    return Property(**data)


async def test_hashing_vectors_are_normalized_and_ignore_accents_and_case():
    embedder = HashingEmbedder(64)
    a, b, c = await embedder.embed(["Balcón con VISTA al río", "balcon con vista al rio", "cochera para dos autos"])
    assert abs(cosine(a, a) - 1) < 1e-9
    assert abs(cosine(a, b) - 1) < 1e-9  # same words once accents and case are folded
    assert cosine(a, c) < 0.2
    assert embedder.name == "hashing:64"


async def test_listing_pieces_have_facts_description_amenities_and_photos_but_no_price(session, tenant):
    prop = listing(tenant, stage="en_pozo", operation="venta", property_type="departamento", bedrooms=0,
                   neighborhood="San José", city="Ciudad del Este", location_reference="cerca de la Av. San José")
    session.add(prop)
    await session.flush()
    photo = PropertyMedia(property_id=prop.id, url="/photos/x.jpg", description="Balcón: vista al río (mucha luz)")
    blank = PropertyMedia(property_id=prop.id, url="/photos/y.jpg")

    chunks = listing_chunks(prop, [photo, blank])

    assert chunks["datos"].startswith("Departamento en venta, en pozo (preventa).")
    assert "San José, Ciudad del Este: cerca de la Av. San José" in chunks["datos"]
    assert "Monoambiente" in chunks["datos"]
    assert chunks["descripcion"].startswith("Casa con vista al lago. Casa luminosa")
    assert chunks["comodidades"] == "Comodidades: piscina, quincho."
    assert chunks[f"foto:{photo.id}"] == "Foto. Balcón: vista al río (mucha luz)"
    assert len(chunks) == 4  # the photo without a description adds nothing
    assert not any("180" in content for content in chunks.values())  # price fit is the code's job


async def test_sync_embeds_only_new_or_changed_pieces_and_drops_removed_ones(session, tenant):
    prop = listing(tenant)
    session.add(prop)
    await session.commit()
    embedder = CountingEmbedder()

    first = await sync_listing(session, embedder, prop)
    await session.commit()
    again = await sync_listing(session, embedder, prop)
    prop.description = "Casa renovada con piscina climatizada."
    prop.amenities = []
    changed = await sync_listing(session, embedder, prop)
    await session.commit()

    assert (first, again, changed) == (3, 0, 1)  # facts, description, amenities; then nothing; then the description
    assert embedder.calls[-1] == ["Casa con vista al lago. Casa renovada con piscina climatizada."]
    rows = list(await session.scalars(select(ListingEmbedding).order_by(ListingEmbedding.chunk)))
    assert [row.chunk for row in rows] == ["datos", "descripcion"]  # no amenities anymore: its vector is gone
    assert all(row.model == "hashing:64" and row.tenant_id == tenant.id for row in rows)
    assert len(rows[0].vector) == 64 and isinstance(rows[0].vector[0], float)  # read back from pgvector


async def test_a_taste_finds_the_listing_whose_photo_shows_it(session, tenant):
    lake = listing(tenant, "DEMO-001", description="Casa de una planta.", amenities=[])
    city = listing(tenant, "DEMO-002", title="Departamento céntrico", property_type="departamento",
                   description="Cerca de shoppings y oficinas.", amenities=["gimnasio"])
    sold = listing(tenant, "DEMO-003", title="Casa con balcón al río", status="vendida", description="Vista al río.")
    session.add_all([lake, city, sold])
    await session.flush()
    session.add(PropertyMedia(property_id=lake.id, url="/photos/a.jpg",
                              description="Balcón: vista abierta al río desde el balcón"))
    await session.commit()
    embedder = HashingEmbedder(256)

    await sync_listings(session, embedder, tenant.id)
    hits = await nearest_listings(session, embedder, tenant.id, "quiero ver el río desde el balcón", limit=2)

    assert hits[0].property_id == lake.id and hits[0].chunk.startswith("foto:")  # found by its photo
    assert sold.id not in {hit.property_id for hit in hits}  # sold listings are not offered
    with_sold = await nearest_listings(session, embedder, tenant.id, "balcón al río", statuses=("vendida",))
    assert [hit.property_id for hit in with_sold] == [sold.id]


async def test_each_model_gets_its_own_vector_index_once(session, tenant):
    embedder = HashingEmbedder(32)
    await ensure_index(session, embedder)
    await ensure_index(session, embedder)
    definition = await session.scalar(text(
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_listing_embeddings_vec_hashing_32'"))
    assert "hnsw" in definition and "vector(32)" in definition and "'hashing:32'" in definition


class FakeDescriber:
    model = "claude-sonnet-test"

    def __init__(self):
        self.seen: list[bytes] = []

    async def describe_listing(self, data):
        self.seen.append(data)
        return None if data == b"broken" else ListingPhotoDescription(
            ambiente="cocina", descripcion="Cocina moderna integrada al living.", caracteristicas=["mucha luz"])


async def test_listing_photos_are_described_once_and_failures_retried_later(session, tenant, tmp_path):
    prop = listing(tenant)
    session.add(prop)
    await session.flush()
    good = PropertyMedia(property_id=prop.id, url="/photos/DEMO-001-1.jpg")
    broken = PropertyMedia(property_id=prop.id, url="/photos/DEMO-001-2.jpg")
    missing = PropertyMedia(property_id=prop.id, url="/photos/DEMO-001-3.jpg")
    session.add_all([good, broken, missing])
    await session.commit()
    (tmp_path / "DEMO-001-1.jpg").write_bytes(b"photo")
    (tmp_path / "DEMO-001-2.jpg").write_bytes(b"broken")
    describer = FakeDescriber()

    first = await describe_photos(session, describer, tenant.id, photos_dir=tmp_path)
    second = await describe_photos(session, describer, tenant.id, photos_dir=tmp_path)

    assert (first, second) == (1, 0)
    assert describer.seen == [b"photo", b"broken", b"broken"]  # the broken one is tried again; the missing file not sent
    await session.refresh(good)
    assert good.description == "Cocina: Cocina moderna integrada al living. (mucha luz)"
    assert good.description_model == "claude-sonnet-test"


async def test_a_photo_that_keeps_failing_waits_instead_of_being_paid_for_every_minute(session, tenant, tmp_path):
    prop = listing(tenant)
    session.add(prop)
    await session.flush()
    broken = PropertyMedia(property_id=prop.id, url="/photos/DEMO-001-2.jpg")
    session.add(broken)
    await session.commit()
    (tmp_path / "DEMO-001-2.jpg").write_bytes(b"broken")
    describer, backoff = FakeDescriber(), Backoff()

    await describe_photos(session, describer, tenant.id, photos_dir=tmp_path, backoff=backoff)
    await describe_photos(session, describer, tenant.id, photos_dir=tmp_path, backoff=backoff)  # the next run

    assert describer.seen == [b"broken"]
    assert broken.id in backoff.waiting(datetime.now(UTC))


def test_work_that_keeps_failing_waits_longer_each_time_and_a_success_forgets_it():
    backoff, key, now = Backoff(), uuid4(), datetime(2026, 11, 10, 15, 0, tzinfo=UTC)

    waits = [backoff.failed(key, now) for _ in range(5)]

    assert waits == [timedelta(minutes=10), timedelta(hours=1), timedelta(hours=6), timedelta(days=1),
                     timedelta(days=1)]
    assert key in backoff.waiting(now + timedelta(hours=23)) and key not in backoff.waiting(now + timedelta(days=1))
    backoff.succeeded(key)
    assert backoff.failed(key, now) == timedelta(minutes=10)


async def test_voyage_sends_the_kind_and_size_and_keeps_the_order():
    sent = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append((body, request.headers["authorization"]))
        data = [{"index": i, "embedding": [float(i + 1), 0.0]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": list(reversed(data))})

    embedder = VoyageEmbedder("key-123", "voyage-4", 2, http=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    vectors = await embedder.embed(["uno", "dos"], "query")

    body, auth = sent[0]
    assert body == {"input": ["uno", "dos"], "model": "voyage-4", "input_type": "query", "output_dimension": 2}
    assert auth == "Bearer key-123"
    assert vectors == [[1.0, 0.0], [1.0, 0.0]]  # back in input order, normalized
    assert embedder.name == "voyage-4:2"


def test_embeddings_are_off_without_a_provider_or_a_key(monkeypatch):
    settings = embeddings_module.settings
    monkeypatch.setattr(settings, "embedding_provider", "")
    assert build_embedder() is None
    monkeypatch.setattr(settings, "embedding_provider", "voyage")
    monkeypatch.setattr(settings, "voyage_api_key", "")
    assert build_embedder() is None
    monkeypatch.setattr(settings, "embedding_provider", "hashing")
    monkeypatch.setattr(settings, "embedding_dimensions", 128)
    assert build_embedder().name == "hashing:128"
