"""Clients like you and the photos' style (RECOMMENDER.md, phase 5): what similar clients did with a listing, who liked
the same, photos as vectors, and how both join the score, the ranker's inputs and the panel."""
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select
from test_matching import NOW, a_client, catalog, matched

from app.ai.embeddings import HashingEmbedder, normalize
from app.core.config import settings
from app.models import LeadSignal, ListingEmbedding, PropertyMedia
from app.services import crowd as crowd_module
from app.services import photos as photos_module
from app.services.crowd import Crowd
from app.services.listing_images import look_fit, resemblance, style_fit, sync_images
from app.services.listing_vectors import sync_listings
from app.services.matching import Extras, match_lead, run_matching, sync_note_vectors
from app.services.ranker import FEATURES

KEY = {"X-API-Key": "test-key"}
POOL = [("piscina y quincho con parrilla",), ("vista al lago",)]
OTHERS = ["oficina en el microcentro para alquilar", "terreno para galpón industrial", "local comercial sobre avenida",
          "departamento monoambiente amoblado para estudiantes", "estancia ganadera en el Chaco",
          "depósito con acceso para camiones", "quinta con árboles frutales", "dúplex con jardín para mascotas"]


@pytest.fixture(autouse=True)
def plain_similarities(monkeypatch):
    monkeypatch.setattr(settings, "match_sim_floor", 0.0)
    monkeypatch.setattr(settings, "match_sim_ceiling", 1.0)
    monkeypatch.setattr(settings, "usd_to_pyg", 0)
    monkeypatch.setattr(settings, "crowd_min_similarity", 0.5)
    monkeypatch.setattr(settings, "crowd_min_support", 2)
    monkeypatch.setattr(settings, "panel_api_key", "test-key")


async def strangers(session, tenant, count):
    """Clients who want other things: "clients like you" needs at least 10 clients with notes."""
    return [await a_client(session, tenant, [(text,)], user=f"s{number}") for number, text in enumerate(OTHERS[:count])]


def signal(lead, prop, kind, days_ago=1):
    return LeadSignal(lead_id=lead.id, property_id=prop.id, kind=kind, created_at=NOW - timedelta(days=days_ago))


# ---------- clients like you ----------

def test_similar_clients_count_only_with_enough_of_them_and_by_how_alike_they_are(monkeypatch):
    me, close, closer, far = uuid4(), uuid4(), uuid4(), uuid4()
    listing = uuid4()
    crowd = Crowd(neighbours={me: [(closer, 0.9), (close, 0.6)]},
                  reactions={close: {listing: -1.0}, closer: {listing: 1.0}, far: {listing: -1.0}})

    score = crowd.score(me, listing)
    assert score.support == 2 and score.crowd == pytest.approx((0.9 - 0.6) / 1.5)  # the far client is not a neighbour
    monkeypatch.setattr(settings, "crowd_min_support", 3)
    assert crowd.score(me, listing).support == 0 and crowd.score(me, listing).crowd == 0.0  # one or two: an anecdote


def test_who_liked_what_you_liked_also_liked_this():
    me, b, c, d = uuid4(), uuid4(), uuid4(), uuid4()
    liked, other, unrelated = uuid4(), uuid4(), uuid4()
    crowd = Crowd(reactions={me: {liked: 1.0}, b: {liked: 1.0, other: 1.0}, c: {liked: 0.5, other: 1.0}},
                  likers={liked: {me, b, c}, other: {b, c}, unrelated: {d}})

    score = crowd.score(me, other)
    assert (score.also_support, score.example) == (2, liked) and score.also_liked == pytest.approx(1.0)
    assert crowd.score(me, unrelated).also_support == 0


async def test_with_few_clients_there_is_no_crowd_yet(session, tenant):
    embedder = HashingEmbedder(256)
    await catalog(session, tenant)
    me = await a_client(session, tenant, POOL, user="1")
    await a_client(session, tenant, POOL, user="2")
    await sync_note_vectors(session, embedder, tenant.id)

    crowd = await crowd_module.build(session, embedder, tenant.id, NOW)

    assert crowd.neighbours == {} and crowd.score(me.id, uuid4()).support == 0


def test_the_agencys_average_taste_is_removed_before_comparing_clients():
    common = np.array([1.0, 0.0, 0.0])
    tastes = np.array([common + [0, 0.3, 0], common + [0, 0.3, 0.05], common + [0, 0, 0.3], common + [0, -0.3, 0]])
    tastes /= np.linalg.norm(tastes, axis=1, keepdims=True)
    assert (tastes @ tastes.T).min() > 0.8  # raw: everyone looks alike
    rest = crowd_module.centered(tastes)
    assert rest[0] @ rest[1] > 0.9 and rest[0] @ rest[3] < 0  # without the common part: who is really alike


async def test_the_crowd_is_built_from_taste_vectors_and_fading_signals(session, tenant):
    embedder = HashingEmbedder(256)
    props = await catalog(session, tenant)
    me = await a_client(session, tenant, POOL, user="1")
    twin = await a_client(session, tenant, POOL, user="2")
    sibling = await a_client(session, tenant, [*POOL, ("cerca de un colegio",)], user="3")
    stranger, *_ = await strangers(session, tenant, 7)
    session.add_all([signal(twin, props["CARA"], "visita"), signal(sibling, props["CARA"], "fotos"),
                     signal(sibling, props["CARA"], "detalle"), signal(stranger, props["CARA"], "descartada"),
                     signal(me, props["LAGO"], "mostrada")])
    await session.commit()
    await sync_note_vectors(session, embedder, tenant.id)

    crowd = await crowd_module.build(session, embedder, tenant.id, NOW)

    assert {other for other, _ in crowd.neighbours[me.id]} == {twin.id, sibling.id}  # not the strangers
    assert crowd.reactions[twin.id][props["CARA"].id] == pytest.approx(0.5 ** (1 / 60), rel=1e-3)
    assert crowd.reactions[stranger.id][props["CARA"].id] < 0
    assert props["LAGO"].id not in crowd.reactions.get(me.id, {})  # only shown in a list: says nothing
    score = crowd.score(me.id, props["CARA"].id)
    assert score.support == 2 and score.crowd > 0.9


async def test_matching_adds_the_crowd_to_the_score_the_ranker_inputs_and_the_panel(session, tenant, client):
    embedder = HashingEmbedder(256)
    props = await catalog(session, tenant)
    me = await a_client(session, tenant, POOL, user="1")
    for user in ("2", "3"):
        other = await a_client(session, tenant, POOL, user=user)
        session.add(signal(other, props["LAGO"], "visita"))
    await strangers(session, tenant, 7)
    await session.commit()
    await sync_listings(session, embedder, tenant.id)
    await sync_note_vectors(session, embedder, tenant.id)

    await run_matching(session, embedder, tenant.id, NOW)

    lago = (await matched(session, me))["LAGO-1"]
    assert lago.details["parts"]["crowd"] == pytest.approx(1.0, abs=0.02)  # a visit yesterday, barely faded
    assert set(lago.details["features"]) == set(FEATURES)
    assert lago.details["features"]["crowd_support"] == 2 and lago.details["features"]["style"] is None
    alone = (await matched(session, me))["CIUD-1"]
    assert alone.details["features"]["crowd"] is None and alone.details["crowd"] is None  # unknown, not "disliked"
    shown = await client.get(f"/api/v1/admin/leads/{me.id}/matches", headers=KEY)
    lago_json = next(m for m in shown.json() if m["property"]["code"] == "LAGO-1")
    assert lago_json["crowd"]["clients"] == 2 and "name" not in lago_json["crowd"]


# ---------- photos ----------

class Colors:
    """Stands in for the image model: a photo's vector is its average color; words get a fixed direction."""

    name, dimensions = "colors:3", 3

    def __init__(self):
        self.calls = 0

    async def embed_images(self, paths):
        self.calls += 1
        vectors = []
        for path in paths:
            try:
                with Image.open(path) as image:
                    vectors.append(normalize([float(v) + 1 for v in np.asarray(image.convert("RGB")).mean(axis=(0, 1))]))
            except OSError:
                vectors.append(None)
        return vectors

    async def embed(self, texts, kind="query"):
        return [normalize([0.0, 0.0, 1.0]) if "azul" in text else normalize([1.0, 0.0, 0.0]) for text in texts]


def paint(folder: Path, name: str, color: tuple[int, int, int]) -> str:
    Image.new("RGB", (8, 8), color).save(folder / name)
    return f"/photos/{name}"


async def test_photos_become_vectors_once_and_leave_with_the_photo(session, tenant, tmp_path, monkeypatch):
    monkeypatch.setattr(photos_module, "PHOTOS_DIR", tmp_path)
    props = await catalog(session, tenant)
    blue = PropertyMedia(property_id=props["LAGO"].id, url=paint(tmp_path, "a.jpg", (0, 0, 200)), size_bytes=1)
    broken = PropertyMedia(property_id=props["LAGO"].id, url="/photos/broken.jpg", size_bytes=2)
    (tmp_path / "broken.jpg").write_bytes(b"not a photo")
    session.add_all([blue, broken])
    await session.commit()
    images = Colors()

    first = await sync_images(session, images, tenant.id)
    again = await sync_images(session, images, tenant.id)
    await session.delete(blue)
    await session.commit()
    await sync_images(session, images, tenant.id)

    assert (first, again) == (1, 0)  # the broken file is skipped (and tried again later), the same photo not re-sent
    rows = list(await session.scalars(select(ListingEmbedding).where(ListingEmbedding.model == "colors:3")))
    assert rows == []


def test_style_compares_each_photo_with_the_closest_of_the_other_listing():
    kitchen, bedroom, other_kitchen = [1.0, 0.0], [0.0, 1.0], [0.8, 0.6]
    mine, theirs = np.array([kitchen, bedroom]), np.array([other_kitchen])
    assert resemblance(mine, theirs) == pytest.approx((0.8 + 0.6) / 2)
    liked, discarded, me = uuid4(), uuid4(), uuid4()
    photos = {me: np.array([kitchen]), liked: np.array([kitchen]), discarded: np.array([bedroom])}
    style, like = style_fit(photos, me, {liked: 3.0, discarded: -2.0}, 0.0, 1.0)
    assert style == pytest.approx(3 / 5) and like == liked
    unlike = {me: np.array([kitchen]), liked: np.array([bedroom])}
    assert style_fit(unlike, me, {liked: 1.0}, 0.0, 1.0) == (0.0, None)  # liked, but it does not look like it
    assert style_fit(photos, me, {}, 0.0, 1.0) == (None, None)
    assert style_fit({}, me, {liked: 1.0}, 0.0, 1.0) == (None, None)  # no photos: unknown
    notes = [(3.0, [1.0, 0.0]), (1.0, [0.0, 1.0])]
    assert look_fit(np.array([kitchen]), notes) == pytest.approx(3 / 4)
    assert look_fit(None, notes) is None


async def test_a_listing_that_looks_like_what_they_liked_scores_higher(session, tenant, tmp_path, monkeypatch, client):
    monkeypatch.setattr(photos_module, "PHOTOS_DIR", tmp_path)
    embedder, images = HashingEmbedder(256), Colors()
    props = await catalog(session, tenant)
    me = await a_client(session, tenant, [("casa con piscina azul",)])
    blue, red = (0, 0, 220), (220, 0, 0)
    for key, color in (("LAGO", blue), ("CARA", blue), ("CIUDAD", red)):
        session.add(PropertyMedia(property_id=props[key].id, url=paint(tmp_path, f"{key}.jpg", color), size_bytes=1))
    session.add(signal(me, props["LAGO"], "fotos"))
    await session.commit()
    await sync_listings(session, embedder, tenant.id)
    await sync_note_vectors(session, embedder, tenant.id)
    await sync_images(session, images, tenant.id)
    await sync_note_vectors(session, images, tenant.id)

    await match_lead(session, embedder, me.id, NOW, extras=Extras(images=images))
    await session.commit()

    found = await matched(session, me)
    assert "LAGO-1" not in found  # they already know it
    cara, ciudad = found["CARA-1"].details, found["CIUD-1"].details
    assert cara["features"]["style"] == pytest.approx(1.0) and ciudad["features"]["style"] < 0.6
    assert cara["parts"]["style"] > ciudad["parts"]["style"]
    assert cara["features"]["look"] > ciudad["features"]["look"]  # "azul" notes against blue photos
    assert cara["features"]["photos"] == 1
    shown = await client.get(f"/api/v1/admin/leads/{me.id}/matches", headers=KEY)
    assert next(m for m in shown.json() if m["property"]["code"] == "CARA-1")["looks_like"] == "LAGO-1"
