import io

import pytest
from PIL import Image
from sqlalchemy import select

from app.core.config import settings
from app.models import Lead, Property, PropertyMedia
from app.services import photos

KEY = {"X-API-Key": "test-key"}
LISTING = {"title": "Casa en Hernandarias", "operation": "venta", "property_type": "casa", "price": 790000,
           "currency": "USD", "bedrooms": 8, "city": "Hernandarias", "neighborhood": "Paraná Country Club",
           "amenities": ["Piscina", " quincho "], "location_reference": "Dentro del Paraná Country Club",
           "latitude": -25.45, "longitude": -54.64}


@pytest.fixture(autouse=True)
def panel(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    monkeypatch.setattr(photos, "PHOTOS_DIR", tmp_path)


def jpeg(color=(200, 30, 30), size=(800, 600)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


async def test_panel_requires_the_key(client):
    assert (await client.get("/api/v1/admin/properties")).status_code == 401


async def test_created_listing_gets_a_code_a_public_point_and_is_offered(client, session):
    created = (await client.post("/api/v1/admin/properties", json=LISTING, headers=KEY)).json()
    second = (await client.post("/api/v1/admin/properties", json=LISTING | {"publish": False}, headers=KEY)).json()
    assert (created["code"], created["status"], second["code"], second["status"]) == ("PROP-001", "disponible",
                                                                                         "PROP-002", "borrador")
    assert created["amenities"] == ["piscina", "quincho"] and created["property_type"] == "casa"
    prop = await session.scalar(select(Property).where(Property.reference_code == "PROP-001"))
    assert prop.public_latitude is not None and prop.public_latitude != prop.latitude
    public = (await client.get("/api/v1/public/listings")).json()
    assert [p["code"] for p in public] == ["PROP-001"]


async def test_marking_sold_hides_it_and_records_the_buyer(client, session, tenant):
    lead = Lead(tenant_id=tenant.id, name="Joaquín", telegram_user_id="1", source_channel="telegram")
    session.add(lead)
    await session.commit()
    created = (await client.post("/api/v1/admin/properties", json=LISTING, headers=KEY)).json()
    sold = await client.post(f"/api/v1/admin/properties/{created['id']}/status", headers=KEY,
                             json={"status": "vendida", "version": created["version"], "buyer_lead_id": str(lead.id)})
    assert sold.status_code == 200 and sold.json()["buyer"]["name"] == "Joaquín"
    assert (await client.get("/api/v1/public/listings")).json() == []
    stale = await client.post(f"/api/v1/admin/properties/{created['id']}/status", headers=KEY,
                              json={"status": "disponible", "version": created["version"]})
    assert stale.status_code == 409
    leads = (await client.get("/api/v1/admin/leads", headers=KEY)).json()
    assert leads[0]["stage"] == "ganado" and leads[0]["closed"][0]["code"] == "PROP-001"


async def test_uploaded_photos_drop_exif_and_first_one_is_the_cover(client, session, tmp_path):
    created = (await client.post("/api/v1/admin/properties", json=LISTING, headers=KEY)).json()
    files = [("files", ("a.jpg", jpeg(), "image/jpeg")), ("files", ("b.jpg", jpeg((20, 20, 200)), "image/jpeg")),
             ("files", ("notes.txt", b"not an image", "text/plain"))]
    result = (await client.post(f"/api/v1/admin/properties/{created['id']}/photos", files=files, headers=KEY)).json()
    assert result["rejected"] == ["notes.txt"]
    assert [p["is_cover"] for p in result["photos"]] == [True, False]
    stored = sorted(tmp_path.glob("PROP-001-*.jpg"))
    assert len(stored) == 2 and not Image.open(stored[0]).getexif()
    media = list(await session.scalars(select(PropertyMedia)))
    assert all(m.phash for m in media)

    cover = await client.delete(f"/api/v1/admin/photos/{result['photos'][0]['id']}", headers=KEY)
    assert cover.status_code == 204
    detail = (await client.get(f"/api/v1/admin/properties/{created['id']}", headers=KEY)).json()
    assert len(detail["photos"]) == 1 and detail["photos"][0]["is_cover"]
    assert len(list(tmp_path.glob("PROP-001-*.jpg"))) == 1


async def test_delete_removes_listing_and_its_photo_files(client, tmp_path):
    created = (await client.post("/api/v1/admin/properties", json=LISTING, headers=KEY)).json()
    await client.post(f"/api/v1/admin/properties/{created['id']}/photos",
                      files=[("files", ("a.jpg", jpeg(), "image/jpeg"))], headers=KEY)
    deleted = await client.delete(f"/api/v1/admin/properties/{created['id']}?version={created['version']}", headers=KEY)
    assert deleted.status_code == 204
    assert (await client.get(f"/api/v1/admin/properties/{created['id']}", headers=KEY)).status_code == 404
    assert not list(tmp_path.glob("*.jpg"))
