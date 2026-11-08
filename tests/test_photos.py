import io
import json
import random
import sys
from pathlib import Path

import httpx
import pytest
from PIL import Image, ImageDraw, ImageOps
from sqlalchemy import select

from app.channels.telegram import TelegramClient, TelegramError, parse_update
from app.models import Property, PropertyMedia
from app.services import photos as photo_service
from app.services.conversation import ConversationService
from app.services.guardrails import TOO_MANY_IMAGES, Guardrails
from app.services.history import ConversationHistory
from app.services.photos import PhotoIndex, local_file, register_local_photos


def scene(seed: int) -> Image.Image:
    """A textured synthetic photo; each seed gives a different scene."""
    rng = random.Random(seed)
    image = Image.new("RGB", (1200, 900), (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255)))
    draw = ImageDraw.Draw(image)
    for _ in range(400):
        x, y, r = rng.randint(0, 1200), rng.randint(0, 900), rng.randint(4, 40)
        color = (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255))
        (draw.ellipse if rng.random() < 0.5 else draw.rectangle)([x - r, y - r, x + r, y + r], fill=color)
    return image


def to_bytes(image: Image.Image, quality: int = 90) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


def index_of(*codes_and_seeds) -> PhotoIndex:
    index = PhotoIndex()
    for code, seed in codes_and_seeds:
        index.add(code, scene(seed))
    return index


def test_same_photo_is_recognized_after_resizing_compression_screenshot_and_crop():
    index = index_of(("DEMO-001", 1), ("DEMO-002", 2), ("DEMO-002", 3), ("DEMO-003", 4))
    original = scene(3)
    variants = {
        "resized": original.resize((400, 300)),
        "jpeg30": Image.open(io.BytesIO(to_bytes(original, quality=30))),
        "screenshot": ImageOps.expand(original.resize((900, 675)), border=(40, 160, 40, 220), fill=(245, 245, 245)),
        "crop": original.crop((100, 90, 1140, 830)),
    }
    for name, image in variants.items():
        result = index.match(to_bytes(image))
        assert (result.status, result.code) == ("match", "DEMO-002"), name


def test_unknown_photo_is_not_matched_and_garbage_is_rejected():
    index = index_of(("DEMO-001", 1), ("DEMO-002", 2))
    assert index.match(to_bytes(scene(99))).status == "none"
    assert index.match(b"definitely not an image").status == "invalid"
    assert index.match(b"\xff" * (photo_service.MAX_CLIENT_IMAGE_BYTES + 1)).status == "invalid"


def demo_photos() -> list[tuple[str, Image.Image]]:
    """The demo illustrations as scripts/generate_demo_photos.py draws and saves them (JPEG 88), by file name. Drawn
    here so the test does not need them in the photos folder, which holds the agency's real photos."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from generate_demo_photos import draw_listing
    from seed_demo import LISTINGS
    photos = [(listing["reference_code"] + ("" if view == 1 else "-2"),
               Image.open(io.BytesIO(to_bytes(draw_listing(listing, view), quality=88))))
              for listing in LISTINGS for view in (1, 2)]
    return sorted(photos, key=lambda photo: photo[0] + ".jpg")


def test_demo_photos_are_recognized_and_unrelated_images_never_match():
    """Regression: unrelated images used to pile votes onto 4-5 points of one demo photo and 'match' it."""
    photos = demo_photos()
    index = PhotoIndex()
    for name, image in photos:
        index.add(name[:8], image, ignore_bottom_px=photo_service.DEMO_LABEL_BAND_PX)

    for name, original in photos[::3]:
        screenshot = ImageOps.expand(original.resize((900, 675)), border=(40, 160, 40, 220), fill=(245, 245, 245))
        assert (index.match(to_bytes(screenshot)).code, index.match(to_bytes(original.resize((400, 300)))).code) == (name[:8],) * 2
    assert [index.match(to_bytes(scene(1000 + seed))).status for seed in range(40)] == ["none"] * 40


def test_same_photo_on_two_listings_is_ambiguous_not_a_guess():
    index = index_of(("DEMO-001", 7), ("DEMO-005", 7))
    result = index.match(to_bytes(scene(7)))
    assert result.status == "ambiguous" and set(result.candidates) == {"DEMO-001", "DEMO-005"}


async def test_local_photos_are_registered_with_fingerprints_once(session, tenant, tmp_path):
    session.add(Property(tenant_id=tenant.id, reference_code="DEMO-001", slug="d1", title="Casa", operation="venta",
                         property_type="casa", price=1, city="Luque", status="disponible"))
    await session.flush()
    scene(1).save(tmp_path / "DEMO-001.jpg")
    scene(2).save(tmp_path / "DEMO-001-2.jpg")
    scene(3).save(tmp_path / "NOPE-9.jpg")
    (tmp_path / "broken.jpg").write_bytes(b"x")

    assert await register_local_photos(session, tenant.id, tmp_path) == 2
    assert await register_local_photos(session, tenant.id, tmp_path) == 2

    media = list(await session.scalars(select(PropertyMedia).order_by(PropertyMedia.sort_order)))
    assert [(m.url, m.is_cover, m.sort_order) for m in media] == [("/photos/DEMO-001.jpg", True, 0), ("/photos/DEMO-001-2.jpg", False, 2)]
    assert all(len(m.phash) == 16 for m in media)


def test_photo_urls_cannot_escape_the_photos_folder():
    assert local_file("/photos/../../../.env") is None
    assert local_file("https://example.com/x.jpg") is None


def test_telegram_photo_message_keeps_the_largest_size():
    update = {"update_id": 1, "message": {"message_id": 2, "chat": {"id": 9, "type": "private"}, "from": {"id": 9},
                                          "caption": "¿esta casa?", "photo": [
                                              {"file_id": "small", "width": 90, "height": 60, "file_size": 1000},
                                              {"file_id": "big", "width": 1280, "height": 853, "file_size": 90000}]}}
    message = parse_update(update)
    assert (message.photo_file_id, message.text) == ("big", "¿esta casa?")


async def test_album_is_uploaded_with_sendmediagroup_and_downloads_are_capped():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "photos/a.jpg", "file_size": 20 * 1024 * 1024}})
        return httpx.Response(200, json={"ok": True, "result": {}})

    client = TelegramClient("t0k", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await client.send_photos("9", [("a.jpg", b"1"), ("b.jpg", b"2")], caption="Fotos")
    assert seen[0].url.path.endswith("/sendMediaGroup")
    body = seen[0].content.decode(errors="ignore")
    assert 'name="p0"' in body and 'name="p1"' in body and "attach://p1" in body

    with pytest.raises(TelegramError, match="too large"):
        await client.download_photo("x")


class Forms:
    def __init__(self, *forms):
        self.forms, self.calls = list(forms), []

    async def structured(self, system, context, history, schema):
        self.calls.append(context)
        return schema.model_validate(self.forms.pop(0))


async def with_photo(session, tenant, tmp_path, code="DEMO-001", title="Casa con vista al lago"):
    prop = Property(tenant_id=tenant.id, reference_code=code, slug=code.lower(), title=title, operation="venta",
                    property_type="casa", price=280_000, city="San Bernardino", status="disponible")
    session.add(prop)
    await session.flush()
    scene(1).save(tmp_path / f"{code}.jpg")
    await register_local_photos(session, tenant.id, tmp_path)
    await session.commit()


async def test_recognized_photo_presents_the_listing_and_then_its_photos_are_sent(session, tenant, maps, redis, tmp_path):
    await with_photo(session, tenant, tmp_path)
    llm = Forms({"intent": "fotos"})
    service = ConversationService(llm, maps, ConversationHistory(redis), reword=False)

    entry = await service.handle(session, tenant, channel="telegram", conversation="9", user_ref="9", name=None,
                                 texts=["Te mando una foto de una propiedad."], provider_message_ids=["9:1"],
                                 from_listing="DEMO-001", entry_source="foto")
    photos = await service.handle(session, tenant, channel="telegram", conversation="9", user_ref="9", name=None,
                                  texts=["tenés más fotos?"], provider_message_ids=["9:2"])

    assert entry.plan == "foto_reconocida" and "¡Reconocí la propiedad de tu foto! Es Casa con vista al lago" in entry.reply
    assert photos.photos == ["/photos/DEMO-001.jpg"]
    assert photos.reply == "Te paso las fotos de Casa con vista al lago (DEMO-001)."
    assert "Te mando" in json.dumps(await service.history.get("telegram", "9"), ensure_ascii=False)


async def test_photos_after_a_single_search_result_go_to_that_listing(session, tenant, maps, redis, tmp_path):
    await with_photo(session, tenant, tmp_path)
    llm = Forms({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"]}},
                {"intent": "fotos"})  # no code, like the real AI often does
    service = ConversationService(llm, maps, ConversationHistory(redis), reword=False)

    await service.handle(session, tenant, channel="telegram", conversation="9", user_ref="9", name=None,
                         texts=["busco una casa para comprar"], provider_message_ids=["9:1"])
    result = await service.handle(session, tenant, channel="telegram", conversation="9", user_ref="9", name=None,
                                  texts=["tenes fotos?"], provider_message_ids=["9:2"])

    assert result.photos == ["/photos/DEMO-001.jpg"]
    assert llm.calls[1]["propiedad_actual"]["codigo"] == "DEMO-001"


async def test_photos_without_a_listing_or_without_files_never_promise_anything(session, tenant, maps, redis):
    session.add(Property(tenant_id=tenant.id, reference_code="DEMO-002", slug="d2", title="Quinta en Areguá",
                         operation="venta", property_type="quinta", price=1, city="Areguá", status="disponible"))
    await session.commit()
    service = ConversationService(Forms({"intent": "fotos"}, {"intent": "fotos", "codigo": "DEMO-002"}),
                                  maps, ConversationHistory(redis), reword=False)

    unknown = await service.handle(session, tenant, channel="telegram", conversation="5", user_ref="5", name=None,
                                   texts=["fotos?"], provider_message_ids=["5:1"])
    no_photos = await service.handle(session, tenant, channel="telegram", conversation="5", user_ref="5", name=None,
                                     texts=["fotos de la quinta de Areguá"], provider_message_ids=["5:2"])

    assert unknown.photos == [] and unknown.plan == "cual_propiedad"
    assert no_photos.photos == [] and no_photos.reply.startswith("Quinta en Areguá (DEMO-002) todavía no tiene fotos")


async def test_images_per_day_are_limited(redis):
    guard = Guardrails(redis, images_per_day=2)
    results = [await guard.allow_image("telegram", "9") for _ in range(4)]
    assert [r.allowed for r in results] == [True, True, False, False]
    assert results[2].reply == TOO_MANY_IMAGES and results[3].reply is None
