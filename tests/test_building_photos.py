"""A building's photos are kept once, on the building, and each typology shows them after its own; each photo has its
sets (fachada, piscina, plano…), seeded by code from what the vision model wrote and corrected by the advisor in the
panel, who also picks the ⭐ main ones and marks the building checked (services/photo_sets.py)."""
import io

import pytest
from PIL import Image
from sqlalchemy import select
from test_crowd_and_photos import Colors
from test_recommender_base import listing

from app.core.config import settings
from app.models import ListingEmbedding, Project, Property, PropertyMedia, Tenant
from app.services import photos
from app.services.listing_images import sync_images
from app.services.photo_sets import listing_photos, main_photos, problems, seed_sets, split_project

KEY = {"X-API-Key": "test-key"}


@pytest.fixture(autouse=True)
def folder(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    monkeypatch.setattr(photos, "PHOTOS_DIR", tmp_path)
    return tmp_path


def picture(folder, name: str, color: tuple[int, int, int]) -> str:
    Image.new("RGB", (8, 8), color).save(folder / name)
    return f"/photos/{name}"


def copy(folder, source: str, name: str) -> str:
    (folder / name).write_bytes((folder / source.removeprefix("/photos/")).read_bytes())
    return f"/photos/{name}"


def jpeg(color=(200, 30, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (800, 600), color).save(buffer, "JPEG")
    return buffer.getvalue()


async def tower(session, tenant, folder) -> tuple[Project, Property, Property]:
    """Two typologies loaded the old way: each with a copy of the facade and the gym, its own plan; the pool only in
    one of them."""
    project = Project(tenant_id=tenant.id, name="Torre Lago")
    session.add(project)
    await session.flush()
    one = listing(tenant, "PROP-001", project_id=project.id, typology="1 dormitorio", property_type="departamento")
    two = listing(tenant, "PROP-002", project_id=project.id, typology="2 dormitorios", property_type="departamento")
    session.add_all([one, two])
    await session.flush()
    facade, gym = picture(folder, "facade.jpg", (10, 10, 200)), picture(folder, "gym.jpg", (200, 200, 10))
    rows = [
        (one, facade, "Fachada: Torre de 20 pisos", 1, True), (one, picture(folder, "plan1.jpg", (1, 1, 1)),
                                                               "Plano: Plano de 1 dormitorio", 2, False),
        (one, gym, "Amenities: Gimnasio con cintas", 3, False),
        (one, picture(folder, "pool.jpg", (10, 200, 200)), "Amenities: Terraza con piscina", 4, False),
        (two, copy(folder, facade, "facade2.jpg"), "Fachada: Render de la torre", 1, False),
        (two, picture(folder, "plan2.jpg", (2, 2, 2)), "Plano: Plano de 2 dormitorios", 2, True),
        (two, copy(folder, gym, "gym2.jpg"), "Amenities: Sala de gimnasio", 3, False),
    ]
    session.add_all([PropertyMedia(property_id=prop.id, url=url, description=what, sort_order=order, is_cover=cover)
                     for prop, url, what, order, cover in rows])
    await session.commit()
    return project, one, two


def test_a_photo_is_in_the_sets_of_what_it_shows():
    assert seed_sets("Piscina: Piscina infinita al atardecer") == ["piscina"]
    assert seed_sets("Amenities: Render de una terraza con piscina de borde infinito") == ["piscina"]
    assert seed_sets("Amenities: Quincho con parrilla y mesas") == ["quincho"]
    assert seed_sets("Amenities: Gimnasio moderno") == ["amenities"]
    assert seed_sets("Fachada: Torre con una piscina en la azotea") == ["fachada"]  # a facade, not a pool photo
    assert seed_sets("Baño: Baño de visitas") == ["baño"]
    assert seed_sets("Garaje: dos autos") == ["otro"] and seed_sets(None) == []


async def test_the_copies_go_to_the_building_once_and_each_typology_keeps_its_own(session, tenant, folder):
    project, one, two = await tower(session, tenant, folder)
    done = await split_project(session, project)
    await session.commit()

    assert (done["building"], done["moved"], done["copies_deleted"]) == (3, 3, 2)
    assert sorted(done["files"]) == ["/photos/facade2.jpg", "/photos/gym2.jpg"]
    building = list(await session.scalars(select(PropertyMedia).where(PropertyMedia.project_id == project.id)
                                          .order_by(PropertyMedia.sort_order)))
    # Every typology had the facade and the gym; the pool was in one only, but a pool is the building's.
    assert [m.tags for m in building] == [["fachada"], ["amenities"], ["piscina"]]
    assert [(m.is_cover, m.featured) for m in building] == [(True, True), (False, True), (False, True)]
    shown = await listing_photos(session, [one.id, two.id])
    assert [m.url for m in shown[one.id]] == ["/photos/facade.jpg", "/photos/plan1.jpg", "/photos/gym.jpg",
                                              "/photos/pool.jpg"]
    assert [m.url for m in shown[two.id]] == ["/photos/facade.jpg", "/photos/plan2.jpg", "/photos/gym.jpg",
                                              "/photos/pool.jpg"]
    own = {m.url: (m.is_cover, m.featured) for m in await session.scalars(
        select(PropertyMedia).where(PropertyMedia.property_id.is_not(None)))}
    assert own == {"/photos/plan1.jpg": (True, True), "/photos/plan2.jpg": (True, True)}

    again = await split_project(session, project)
    assert (again["moved"], again["copies_deleted"]) == (0, 0)


async def test_the_main_photos_are_the_chosen_ones_or_the_cover_and_the_best_by_their_sets(session, tenant, folder):
    project, one, _ = await tower(session, tenant, folder)
    await split_project(session, project)
    building = list(await session.scalars(select(PropertyMedia).where(PropertyMedia.project_id == project.id)))
    for media in building:
        media.featured = False
    by_tag = {m.tags[0]: m for m in building}
    second = PropertyMedia(project_id=project.id, url="/photos/facade-b.jpg", tags=["fachada"], sort_order=9)
    building.append(second)
    assert [m.tags[0] for m in main_photos(building, building=True)] == ["fachada", "piscina", "amenities"]
    assert second not in main_photos(building, building=True)  # not two facades
    by_tag["amenities"].featured = True
    assert main_photos(building, building=True) == [by_tag["amenities"]]
    by_tag["amenities"].hidden = True
    assert by_tag["amenities"] not in main_photos(building, building=True)
    shown = await listing_photos(session, [one.id])
    assert "/photos/gym.jpg" not in [m.url for m in shown[one.id]]  # hidden: never shown to clients


def test_the_panel_is_told_what_the_photos_lack_or_contradict():
    facade = PropertyMedia(tags=["fachada"])
    pool = PropertyMedia(tags=["piscina"])
    plan = PropertyMedia(tags=["plano"])
    assert problems([facade, plan], ["Piscina", "gimnasio"], [facade], [("1 dormitorio", [plan])]) == [
        "La ficha dice piscina, pero no hay fotos en «Piscina»."]
    assert problems([pool, PropertyMedia(tags=[])], ["gimnasio"], [pool], [("Oficina", [])]) == [
        "No hay ninguna foto de la fachada.", "Hay fotos en «Piscina», pero la ficha no dice piscina.",
        "Oficina: no tiene foto del plano.", "1 foto todavía sin conjunto: la IA las mira en unos minutos, o elegilo vos."]
    assert problems([facade], ["parrilla"]) == ["La ficha dice quincho y parrilla, pero no hay fotos en «Quincho y parrilla»."]


async def test_a_building_photo_is_recognized_and_embedded_for_each_typology(session, tenant, folder):
    project, *_ = await tower(session, tenant, folder)
    await split_project(session, project)
    await session.commit()
    indexed = await photos.indexed_photos(session, tenant.id)
    assert ("PROP-001", "/photos/facade.jpg") in indexed and ("PROP-002", "/photos/facade.jpg") in indexed
    images = Colors()
    assert await sync_images(session, images, tenant.id) == 5  # 3 of the building + 2 plans, each embedded once
    rows = list(await session.scalars(select(ListingEmbedding).where(ListingEmbedding.model == images.name)))
    assert len(rows) == 4 + 4 and images.calls == 1
    assert await sync_images(session, images, tenant.id) == 0


async def test_the_advisor_checks_the_photos_of_a_building_by_section(client, session, tenant, folder):
    project, one, two = await tower(session, tenant, folder)
    await split_project(session, project)
    await session.commit()
    url = f"/api/v1/admin/properties/{one.id}/photo-sections"
    sections = (await client.get(url, headers=KEY)).json()
    assert [s["title"] for s in sections["sections"]] == ["Edificio", "1 dormitorio", "2 dormitorios"]
    assert sections["reviewed"] is False and sections["name"] == "Torre Lago"
    # The listing helper says "quincho": the gym is not one, so the panel asks for its photo.
    assert sections["problems"] == ["La ficha dice quincho y parrilla, pero no hay fotos en «Quincho y parrilla»."]
    building = {p["tags"][0]: p for p in sections["sections"][0]["photos"]}
    assert all(p["main"] for p in building.values())

    plan1 = sections["sections"][1]["photos"][0]
    moved = await client.patch(f"/api/v1/admin/photos/{plan1['id']}", json={"section": "edificio"}, headers=KEY)
    assert moved.status_code == 200
    fourth = await client.patch(f"/api/v1/admin/photos/{plan1['id']}", json={"featured": True}, headers=KEY)
    assert fourth.status_code == 422 and "3 principales" in fourth.text
    back = await client.patch(f"/api/v1/admin/photos/{plan1['id']}", json={"section": str(one.id)}, headers=KEY)
    assert back.json()["is_cover"]  # the only photo of its section again

    hidden = await client.patch(f"/api/v1/admin/photos/{building['fachada']['id']}", json={"hidden": True}, headers=KEY)
    assert hidden.json()["hidden"] and not hidden.json()["is_cover"] and not hidden.json()["featured"]
    tags = await client.patch(f"/api/v1/admin/photos/{building['amenities']['id']}", json={"tags": ["quincho"]},
                              headers=KEY)
    assert tags.json()["tags"] == ["quincho"]
    wrong = await client.patch(f"/api/v1/admin/photos/{building['amenities']['id']}", json={"tags": ["sotano"]},
                               headers=KEY)
    assert wrong.status_code == 422

    sections = (await client.get(url, headers=KEY)).json()
    covers = [p for p in sections["sections"][0]["photos"] if p["is_cover"]]
    assert len(covers) == 1 and covers[0]["tags"] == ["quincho"]  # the hidden facade handed its cover on
    assert sections["problems"] == ["No hay ninguna foto de la fachada."]  # and now the quincho has its photo

    checked = (await client.post(f"/api/v1/admin/properties/{two.id}/photos/reviewed", headers=KEY)).json()
    assert checked["reviewed"] is True
    listed = {p["code"]: p for p in (await client.get("/api/v1/admin/properties", headers=KEY)).json()}
    assert listed["PROP-001"]["photos_reviewed"] is True  # the same building
    added = await client.post(f"/api/v1/admin/projects/{project.id}/photos", headers=KEY,
                              files=[("files", ("lobby.jpg", jpeg(), "image/jpeg"))])
    assert added.status_code == 200 and added.json()["photos"][-1]["url"].startswith("/photos/EDIF-")
    assert (await client.get(url, headers=KEY)).json()["reviewed"] is False  # a new photo: to check again


async def test_a_photo_of_another_agency_cannot_be_touched(client, session, tenant, folder):
    other = Tenant(slug="otra", name="Otra")
    session.add(other)
    await session.flush()
    project, *_ = await tower(session, other, folder)
    await split_project(session, project)
    await session.commit()
    media = await session.scalar(select(PropertyMedia).where(PropertyMedia.project_id == project.id))
    assert (await client.patch(f"/api/v1/admin/photos/{media.id}", json={"hidden": True}, headers=KEY)).status_code == 404
    assert (await client.delete(f"/api/v1/admin/photos/{media.id}", headers=KEY)).status_code == 404
