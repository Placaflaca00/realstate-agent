"""Results by building (dialogue/cards.py): each result goes as its own message, its main photos with its card under
them, a building once with its typologies that match; opening one sends its card, its map pin and one message per
typology; "fotos de la pileta" are the photos of the pool set, the building first. Telegram shows the photos as an
album, WhatsApp only the first one."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from sqlalchemy import select
from test_conversation import SIGNED, ScriptedLLM, codes, make_service, talk
from test_recommender_base import listing

from app.channels.telegram import TelegramClient
from app.channels.whatsapp import turn_messages
from app.dialogue import replies
from app.dialogue.cards import Card
from app.dialogue.facts import Pin
from app.models import Handoff, Project, PropertyInterest, PropertyMedia
from app.services.conversation import ConversationService, TurnResult
from app.services.history import ConversationHistory
from app.workers import telegram_bot

CDE = {"intent": "buscar", "filtros": {"cities": ["Ciudad del Este"]}}
NOW = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)


async def seed(session, tenant, *, fourth_typology=False, second_house=False):
    """Torre Lago (3 typologies, its pool not among its ⭐), Aires del Sur (a pool it has no photo of) and a house."""
    tower = Project(tenant_id=tenant.id, name="Torre Lago", developer="Constructora Lago", payment_plan=["30% de entrega"])
    south = Project(tenant_id=tenant.id, name="Aires del Sur")
    session.add_all([tower, south])
    await session.flush()
    where = {"city": "Ciudad del Este", "neighborhood": "Centro", "property_type": "departamento",
             "address": "Avda. del Lago 100", "show_exact_address": True, "latitude": -25.5, "longitude": -54.6,
             "stage": "en_pozo"}
    shared = ["piscina", "gimnasio", "quincho", "balcón", "cochera (se vende aparte)"]
    rooms = [(1, 80_000, 45), (2, 120_000, 70), (3, 200_000, 110)] + ([(3, 210_000, 120)] if fourth_typology else [])
    typologies = [listing(tenant, f"PROP-10{n}", title=f"Departamento de {beds} dormitorio{'s' if beds > 1 else ''} en Torre Lago",
                          project_id=tower.id, bedrooms=beds, price=price, built_area_m2=area, amenities=shared,
                          published_at=NOW - timedelta(hours=n), **where)
                  for n, (beds, price, area) in enumerate(rooms, start=1)]
    mono = listing(tenant, "PROP-201", title="Monoambiente en Aires del Sur", project_id=south.id, bedrooms=0,
                   price=50_000, built_area_m2=30, amenities=["piscina", "sum"], published_at=NOW - timedelta(hours=8),
                   **where | {"address": "Calle Sur 5"})
    houses = [listing(tenant, "PROP-301", city="Ciudad del Este", amenities=["quincho"],
                      published_at=NOW - timedelta(hours=9))]
    if second_house:
        houses.append(listing(tenant, "PROP-302", title="Casa con patio", city="Ciudad del Este", amenities=[],
                              published_at=NOW - timedelta(hours=10)))
    session.add_all([*typologies, mono, *houses])
    await session.flush()
    session.add_all([
        PropertyMedia(project_id=tower.id, url="/photos/facade.jpg", tags=["fachada"], is_cover=True, featured=True,
                      sort_order=1),
        PropertyMedia(project_id=tower.id, url="/photos/gym.jpg", tags=["amenities"], featured=True, sort_order=2),
        PropertyMedia(project_id=tower.id, url="/photos/quincho.jpg", tags=["quincho"], featured=True, sort_order=3),
        PropertyMedia(project_id=tower.id, url="/photos/pool.jpg", tags=["piscina"], sort_order=4),
        PropertyMedia(project_id=tower.id, url="/photos/hidden.jpg", tags=["piscina"], hidden=True, sort_order=5),
        *[PropertyMedia(property_id=p.id, url=f"/photos/plan{n}.jpg", tags=["plano"], is_cover=True, featured=True)
          for n, p in enumerate(typologies, start=1)],
        PropertyMedia(project_id=south.id, url="/photos/south.jpg", tags=["fachada"], is_cover=True, featured=True),
        PropertyMedia(property_id=houses[0].id, url="/photos/house.jpg", tags=["fachada"], is_cover=True),
    ])
    await session.commit()
    return tower, south


def heads(cards) -> list[str]:
    return [card.text.split("\n", 1)[0] for card in cards if isinstance(card, Card)]


async def test_a_search_sends_each_building_once_with_its_photos_and_card_then_the_question(session, tenant, maps,
                                                                                             redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM(CDE), maps, redis)

    result = await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")

    assert result.plan == "resultados" and result.reply.endswith("Encontré 3 opciones (propiedades en Ciudad del Este):")
    assert heads(result.cards) == ["1. **Torre Lago**", "2. **Aires del Sur**", "3. **Casa con vista al lago** (PROP-301)"]
    tower, south, house = result.cards
    assert tower.photos == ("/photos/facade.jpg", "/photos/gym.jpg", "/photos/quincho.jpg")  # its ⭐, the cover first
    assert "💰 **Desde USD 80.000** · en pozo" in tower.text and "🏠 1, 2 y 3 dormitorios · **45 a 110 m²**" in tower.text
    assert "📍 Avda. del Lago 100" in tower.text
    assert "✨ Piscina, gimnasio, quincho" in tower.text and "balcón" not in tower.text.lower()  # a unit's, not the building's
    assert "Monoambientes" in south.text and south.photos == ("/photos/south.jpg",)
    assert house.photos == ("/photos/house.jpg",) and "USD 180.000" in house.text
    assert result.closing.startswith("¿Querés ver fotos o más datos de alguna") and SIGNED in result.closing
    state = await service.history.state("telegram", "555")
    assert state.listed == ["PROP-101", "PROP-201", "PROP-301"] and state.total == 3
    assert [b.codes for b in state.buildings] == [["PROP-101", "PROP-102", "PROP-103"], ["PROP-201"]]
    # Every typology of a building shown was suggested to the client.
    assert len(list(await session.scalars(select(PropertyInterest)))) == 5


async def test_the_ai_sees_buildings_by_name_and_position_never_a_code(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM(CDE, {"intent": "ver_propiedad", "posicion": 1})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")
    await talk(service, session, tenant, "la primera")
    listed = llm.calls[1]["context"]["ultima_lista"]
    assert listed[0] == {"posicion": 1, "edificio": "Torre Lago", "tipologias": 3, "zona": "Centro, Ciudad del Este"}
    assert listed[2]["codigo"] == "PROP-301"
    assert "1. **Torre Lago**" in llm.calls[1]["history"][1]["content"]  # what it was sent, by its first line


async def test_opening_a_building_sends_its_card_its_map_pin_and_one_message_per_typology(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM(CDE, {"intent": "ver_propiedad", "posicion": 1}, {"intent": "ver_propiedad", "posicion": 2})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")

    opened = await talk(service, session, tenant, "la primera")

    assert opened.plan == "edificio" and opened.reply == "Te muestro **Torre Lago**:"
    building, where, *typologies = opened.cards
    assert building.text.startswith("**Torre Lago**, de Constructora Lago") and "💳 Con plan de pago" in building.text
    assert building.photos[0] == "/photos/facade.jpg"
    assert where == Pin(-25.5, -54.6, "Torre Lago", "Avda. del Lago 100, Centro, Ciudad del Este")
    assert heads(typologies) == ["1. **Departamento de 1 dormitorio** (PROP-101)",
                                 "2. **Departamento de 2 dormitorios** (PROP-102)",
                                 "3. **Departamento de 3 dormitorios** (PROP-103)"]
    assert typologies[0].photos == ("/photos/plan1.jpg",) and "💰 **USD 80.000**" in typologies[0].text
    assert opened.closing == replies.building_closing(0)

    second = await talk(service, session, tenant, "la 2")  # now "la 2" is the building's second typology
    assert second.plan == "detalle" and codes(second.text)[0] == "PROP-102"


async def test_a_building_named_alone_is_opened_without_the_ai(session, tenant, maps, redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM(CDE), maps, redis)  # one form: the search; the name needs no AI
    await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")
    opened = await talk(service, session, tenant, "el de Aires")
    assert opened.plan == "edificio" and opened.reply == "Te muestro **Aires del Sur**:"
    assert isinstance(opened.cards[1], Pin) and heads(opened.cards[2:]) == ["1. **Monoambiente** (PROP-201)"]


async def test_with_a_building_open_another_one_named_is_opened_not_searched_as_a_zone(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM(CDE, {"intent": "ver_propiedad", "posicion": 2}, {"intent": "pregunta_propiedad"})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")
    await talk(service, session, tenant, "la segunda")

    other = await talk(service, session, tenant, "¿y la Torre Lago?")  # read by the code: Aires del Sur hid it from the AI

    assert other.plan == "edificio" and other.reply == "Te muestro **Torre Lago**:"
    await talk(service, session, tenant, "¿Aires del Sur tiene cochera?")
    assert llm.calls[2]["context"]["otros_edificios"] == ["Aires del Sur"]  # the AI hears of the others too


async def test_a_question_about_an_amenity_gets_what_the_listing_calls_it(session, tenant, maps, redis):
    await seed(session, tenant)
    asked = {"intent": "pregunta_propiedad", "codigo": "PROP-101", "pregunta": "¿Tiene parrilla y jardín?"}
    llm = ScriptedLLM(asked, {"texto": "Sí, tiene quincho.", "sin_dato": False})
    service = ConversationService(llm, maps, ConversationHistory(redis), reword=True)
    await talk(service, session, tenant, "¿el PROP-101 tiene parrilla y jardín?")
    # Its listing says "quincho": the writer is told so, instead of answering it has no data about a parrilla.
    assert llm.calls[-1]["context"]["datos"]["lo_que_pregunta_segun_la_ficha"] == {
        "jardín": "la ficha no lo menciona", "quincho": "sí, figura como: quincho"}


async def test_looking_for_a_pool_shows_the_pool_with_the_building(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Ciudad del Este"], "must_have": ["pileta"]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "algo con pileta en CDE")
    assert heads(result.cards) == ["1. **Torre Lago**", "2. **Aires del Sur**"]  # the house has no pool
    # The pool takes the last ⭐'s place, never the cover's; the hidden pool photo never goes.
    assert result.cards[0].photos == ("/photos/facade.jpg", "/photos/gym.jpg", "/photos/pool.jpg")
    assert "✨ Piscina" in result.cards[0].text


async def test_photos_of_the_pool_come_from_its_set_and_a_missing_one_is_said_and_asked_for(session, tenant, maps,
                                                                                            redis):
    await seed(session, tenant)
    llm = ScriptedLLM(CDE, {"intent": "fotos", "posicion": 1}, {"intent": "fotos", "posicion": 2})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")

    pool = await talk(service, session, tenant, "mandame fotos de la pileta de la primera")
    assert pool.reply == "Te paso las fotos de la piscina de **Torre Lago**."
    assert pool.photos == ["/photos/facade.jpg", "/photos/pool.jpg"]  # the building first, never the pool alone

    missing = await talk(service, session, tenant, "¿y de la pileta de la segunda?")
    assert missing.plan == "sin_fotos_de" and not missing.photos
    assert missing.reply == replies.NO_PHOTOS_OF.format(of_what="de la piscina", name="Aires del Sur", advisor="Cecilia")
    asked = await talk(service, session, tenant, "sí")
    assert asked.plan == "asesor" and asked.handoff_id
    handoff = await session.get(Handoff, asked.handoff_id)
    assert "PROP-201" in handoff.summary and "fotos de la piscina" in handoff.summary


async def test_photos_of_something_the_listing_does_not_say_are_not_promised(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM(CDE, {"intent": "fotos", "posicion": 2}, {"intent": "fotos", "posicion": 1})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")
    none = await talk(service, session, tenant, "fotos del quincho de la segunda")
    assert none.reply == replies.NOT_IN_LISTING.format(what="el quincho y la parrilla", name="Aires del Sur",
                                                       advisor="Cecilia")
    plans = await talk(service, session, tenant, "los planos de la primera")
    assert plans.photos == ["/photos/plan1.jpg", "/photos/plan2.jpg", "/photos/plan3.jpg"]  # each typology's own


async def test_more_goes_through_the_buildings_typologies_then_back_to_the_other_results(session, tenant, maps, redis):
    await seed(session, tenant, fourth_typology=True, second_house=True)
    service = make_service(ScriptedLLM(CDE), maps, redis)  # the rest is read by code: "1", "sí"
    first = await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")
    assert len(first.cards) == 3 and "Hay 1 más: ¿querés ver más?" in first.closing

    opened = await talk(service, session, tenant, "1")
    assert opened.plan == "edificio" and len(opened.cards) == 2 + 3
    assert opened.closing == replies.building_closing(1)
    more = await talk(service, session, tenant, "sí")
    assert more.plan == "tipologias" and heads(more.cards) == ["4. **Departamento de 3 dormitorios** (PROP-104)"]
    assert more.closing == replies.building_closing(0) + replies.OTHER_LEFT
    others = await talk(service, session, tenant, "sí")
    assert others.reply == replies.OTHER_RESULTS.format(name="Torre Lago")
    assert heads(others.cards) == ["4. **Casa con patio** (PROP-302)"]


async def test_a_building_turned_down_is_turned_down_whole(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM(CDE, {"intent": "descartar", "posicion": 1}, CDE)
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")
    gone = await talk(service, session, tenant, "la primera no me gusta")
    assert gone.reply.startswith(replies.DISCARDED_BUILDING.format(name="Torre Lago"))
    again = await talk(service, session, tenant, "¿qué tenés en Ciudad del Este?")
    assert heads(again.cards) == ["1. **Aires del Sur**", "2. **Casa con vista al lago** (PROP-301)"]


async def test_telegram_sends_each_card_as_an_album_with_its_text_and_the_pin_as_a_venue(engine, monkeypatch, tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.services import photos

    monkeypatch.setattr(telegram_bot, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setattr(photos, "PHOTOS_DIR", tmp_path)
    for name in ("a.jpg", "b.jpg"):
        (tmp_path / name).write_bytes(b"jpg")
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        sent.append((method, request.content.decode(errors="ignore")))
        if method == "sendMediaGroup":
            return httpx.Response(200, json={"ok": True, "result": [{"photo": [{"file_id": "id-a"}]},
                                                                    {"photo": [{"file_id": "id-b"}]}]})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    telegram = TelegramClient("t0k", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    bot = telegram_bot.Bot(telegram, None, None, None)
    cards = [Card("1. **Torre Lago**\n💰 **Desde USD 80.000**", ("/photos/a.jpg", "/photos/b.jpg")),
             Pin(-25.5, -54.6, "Torre Lago", "Avda. del Lago 100"), Card("2. **Sin fotos**")]

    await telegram_bot.send_cards(bot, "9", cards, None)
    assert [method for method, _ in sent] == ["sendMediaGroup", "sendVenue", "sendMessage"]
    assert "<b>Torre Lago</b>" in sent[0][1] and "attach://p1" in sent[0][1]
    assert bot.file_ids == {"/photos/a.jpg": "id-a", "/photos/b.jpg": "id-b"}

    sent.clear()
    await telegram_bot.send_cards(bot, "9", cards[:1], None)  # the same photos again: by their id, not uploaded
    assert sent[0][0] == "sendMediaGroup" and '"media":"id-a"' in sent[0][1] and "attach://" not in sent[0][1]


def test_whatsapp_gets_one_photo_per_result_with_its_card_a_location_and_no_buttons():
    result = TurnResult("Encontré 2 opciones:", uuid4(), closing="¿Cuál te interesa? Decime el número.", cards=[
        Card("1. **Torre Lago**\n💰 **Desde USD 80.000**", ("/photos/a.jpg", "/photos/b.jpg", "/photos/c.jpg")),
        Pin(-25.5, -54.6, "Torre Lago", "Avda. del Lago 100"), Card("2. **Casa** (PROP-301)")])

    messages = turn_messages("595981000000", result, link=lambda url: f"https://sitio.test{url}")
    assert [m["type"] for m in messages] == ["text", "image", "location", "text", "text"]
    assert messages[1]["image"] == {"link": "https://sitio.test/photos/a.jpg",
                                    "caption": "1. *Torre Lago*\n💰 *Desde USD 80.000*"}  # WhatsApp's bold
    assert messages[2]["location"] == {"latitude": -25.5, "longitude": -54.6, "name": "Torre Lago",
                                       "address": "Avda. del Lago 100"}
    assert messages[-1]["text"]["body"] == "¿Cuál te interesa? Decime el número."
    assert all(m["messaging_product"] == "whatsapp" and m["to"] == "595981000000" for m in messages)
