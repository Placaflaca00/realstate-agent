import json
import random

from PIL import Image

from app.models import Property
from app.services.google_maps import haversine_m
from app.services.photos import register_local_photos
from app.services.public_location import approximate_point, refresh_public_location, rounded_distance
from app.workers.telegram_bot import for_agent, parse_start


def a_listing(tenant, **overrides) -> Property:
    values = {"reference_code": "DEMO-001", "slug": "demo-001", "title": "Casa en San Bernardino", "operation": "venta",
              "property_type": "casa", "price": 280_000, "currency": "USD", "city": "San Bernardino", "status": "disponible",
              "location_reference": "A pocas cuadras del lago", "latitude": -25.3105, "longitude": -57.2930,
              "address": "Calle Secreta 123", "description": "Casa luminosa"}
    prop = Property(tenant_id=tenant.id, **(values | overrides))
    refresh_public_location(prop, random.Random(prop.reference_code))
    return prop


def test_public_point_is_shifted_but_inside_the_circle():
    rng = random.Random(1)
    for _ in range(200):
        lat, lng = approximate_point(-25.3105, -57.2930, 600, rng)
        assert haversine_m(-25.3105, -57.2930, lat, lng) <= 600 * 0.6 + 1
    assert approximate_point(-25.3, -57.3, 600, random.Random("X")) == approximate_point(-25.3, -57.3, 600, random.Random("X"))


def test_no_exact_pin_means_no_public_point():
    prop = Property(latitude=None, longitude=None, public_latitude=1.0, public_longitude=1.0)
    refresh_public_location(prop)
    assert prop.public_latitude is None and prop.public_longitude is None


def test_distances_for_clients_are_coarse():
    assert [rounded_distance(m) for m in (120, 480, 1100, 2400, 23_000)] == [
        "a menos de 300 m", "a unos 500 m", "a aproximadamente 1 km", "a unos 2 km", "a unos 25 km"]


async def test_public_listings_never_expose_the_exact_location(client, session, tenant):
    session.add_all([a_listing(tenant), a_listing(tenant, reference_code="DEMO-002", slug="d2", status="borrador")])
    await session.commit()

    listings = (await client.get("/api/v1/public/listings")).json()
    detail = (await client.get("/api/v1/public/listings/demo-001")).json()

    assert [item["code"] for item in listings] == ["DEMO-001"]
    raw = json.dumps([listings, detail])
    assert not any("price" in item or "currency" in item for item in (*listings, detail))  # prices are never public
    assert "-25.3105" not in raw and "-57.293," not in raw and "Calle Secreta" not in raw
    approx = detail["approximate_location"]
    assert haversine_m(-25.3105, -57.2930, approx["latitude"], approx["longitude"]) <= approx["radius_m"]
    assert detail["telegram_url"] == "https://t.me/agentState_bot?start=web-DEMO-001"
    assert detail["location_reference"] == "A pocas cuadras del lago"
    assert (await client.get("/api/v1/public/listings/DEMO-002")).status_code == 404


async def test_address_is_public_only_when_the_agency_allows_it(client, session, tenant):
    session.add(a_listing(tenant, show_exact_address=True))
    await session.commit()
    assert (await client.get("/api/v1/public/listings/DEMO-001")).json()["address"] == "Calle Secreta 123"


async def test_registered_photos_are_listed_cover_first(client, session, tenant, tmp_path):
    for name in ("DEMO-001-2.jpg", "DEMO-001.jpg", "DEMO-0010.jpg"):
        Image.new("RGB", (40, 30), "white").save(tmp_path / name)
    (tmp_path / "notes.txt").write_text("x")
    session.add(a_listing(tenant))
    await session.flush()
    await register_local_photos(session, tenant.id, tmp_path)
    await session.commit()
    assert (await client.get("/api/v1/public/listings/DEMO-001")).json()["photos"] == ["/photos/DEMO-001.jpg", "/photos/DEMO-001-2.jpg"]


async def test_the_root_opens_the_panel_and_the_old_page_stays_for_local_use(client):
    root = await client.get("/")  # the public website is the catalog, a separate site
    assert root.status_code == 307 and root.headers["location"] == "/admin/"
    page = await client.get("/index.html")
    assert page.status_code == 200 and "Consultar por Telegram" in page.text
    assert (await client.get("/app.js")).status_code == 200


def test_start_payload_says_where_the_link_was_and_which_listing():
    assert parse_start("/start web-prop-003") == (True, "web", "PROP-003")  # the website's button of a listing
    assert parse_start("/start web") == (True, "web", None)                 # the website's general button
    assert parse_start("/start demo-003") == (True, "web", "DEMO-003")       # links made before the source was added
    assert parse_start("/start") == (True, None, None)                      # opened the bot in Telegram: a chat
    assert parse_start("/start@agentState_bot web-DEMO-001") == (True, "web", "DEMO-001")
    assert parse_start("/start <script>") == (False, None, None)
    assert parse_start("hola") == (False, None, None)


def test_an_agent_attending_the_client_reads_a_catalog_tap_in_words():
    assert for_agent("/start web-PROP-009") == "🔗 Tocó «Consultar» en el catálogo, en la propiedad PROP-009"
    assert for_agent("/start web") == "🔗 Abrió el chat desde el catálogo"
    assert for_agent("¿tiene cochera?") == "¿tiene cochera?"
