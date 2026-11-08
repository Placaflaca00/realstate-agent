import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.ai.providers import LLMError
from app.ai.schemas import SearchFilters
from app.core.config import settings
from app.dialogue import replies, replies_pt
from app.dialogue.facts import describe_distance, format_area, format_price, normalize_code, upcoming_days
from app.dialogue.policy import merge_filters
from app.dialogue.records import forget_saved_search
from app.models import Handoff, InboundMessage, Lead, LeadSearchCriteria, Property, PropertyInterest, SellerOffer
from app.services.conversation import ConversationService
from app.services.google_maps import Bounds, PlaceMatch
from app.services.history import ConversationHistory

LAKE = PlaceMatch(name="Lago Ypacaraí", formatted_address="Lago Ypacaraí, Paraguay", latitude=-25.33, longitude=-57.32,
                  place_id="lake", bounds=Bounds(south=-25.42, west=-57.39, north=-25.25, east=-57.25))


class ScriptedLLM:
    """Stands in for the AI: returns the queued forms in order and records what it was given."""

    def __init__(self, *items):
        self.items = list(items)
        self.calls: list[dict] = []

    async def structured(self, system, context, history, schema):
        self.calls.append({"system": system, "context": context, "history": history, "schema": schema.__name__})
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return schema.model_validate(item)


def make_service(llm, maps, redis, **kwargs) -> ConversationService:
    """Templates only (no AI rewording), so tests see exactly what the code decided."""
    return ConversationService(llm, maps, ConversationHistory(redis), reword=False, **kwargs)


async def seed(session, tenant):
    session.add_all([
        Property(tenant_id=tenant.id, reference_code="DEMO-001", slug="d1", title="Casa con vista al lago", operation="venta", status="disponible",
                 property_type="casa", price=180_000, currency="USD", city="San Bernardino", bedrooms=3,
                 latitude=-25.31, longitude=-57.24, description="Casa luminosa con muelle", amenities=["piscina", "muelle"]),
        Property(tenant_id=tenant.id, reference_code="DEMO-002", slug="d2", title="Casa chica", operation="venta", status="disponible",
                 property_type="casa", price=90_000, currency="USD", city="San Bernardino", bedrooms=1,
                 latitude=-25.31, longitude=-57.245),
        Property(tenant_id=tenant.id, reference_code="DEMO-003", slug="d3", title="Casa en Asunción", operation="venta", status="disponible",
                 property_type="casa", price=150_000, currency="USD", city="Asunción", bedrooms=3,
                 latitude=-25.29, longitude=-57.58),
    ])
    await session.commit()


async def seed_country_club(session, tenant):
    """The listings of Joaquín's real conversation."""
    session.add_all([
        Property(tenant_id=tenant.id, reference_code="PROP-001", slug="p1", title="Residencia con quincho", operation="venta",
                 status="disponible", property_type="casa", price=790_000, currency="USD", city="Hernandarias",
                 neighborhood="Paraná Country Club", bedrooms=8),
        Property(tenant_id=tenant.id, reference_code="PROP-002", slug="p2", title="Residencia moderna", operation="venta",
                 status="disponible", property_type="casa", price=1_200_000, currency="USD", city="Hernandarias",
                 neighborhood="Paraná Country Club", bedrooms=5),
        Property(tenant_id=tenant.id, reference_code="PROP-004", slug="p4", title="Departamentos Brazos del Paraná",
                 operation="venta", status="disponible", property_type="departamento", price=44_100, currency="USD",
                 city="Ciudad del Este", neighborhood="San José", bedrooms=2),
    ])
    await session.commit()


async def talk(service, session, tenant, *texts, user="555"):
    return await service.handle(session, tenant, channel="telegram", conversation=user, user_ref=user, name="Ana",
                                texts=list(texts), provider_message_ids=[f"{user}:{i}:{t[:10]}" for i, t in enumerate(texts)])


SIGNED = "\n\nMaría Cecilia Calcena\nReal Estate Advisor"  # the conftest's advisor


def first_reply(reply: str, name: str | None = "Ana", language: str = "es") -> str:
    """A new client's first reply without what frames it: the thanks before it and the advisor's signature after."""
    texts = replies_pt if language == "pt" else replies
    opening = texts.FIRST_CONTACT_OPENING.format(name=texts.name_suffix(name))
    assert reply.startswith(opening) and SIGNED in reply, reply
    return reply.removeprefix(opening).split(SIGNED)[0]


def unsigned(reply: str) -> str:
    """A reply without the advisor's signature (it closes a new client's first reply)."""
    return reply.split(SIGNED)[0]


def codes(text: str) -> list[str]:
    import re
    return re.findall(r"\b[A-Z]{2,}-\d{3}\b", text)


# ---------- Search: the database decides what exists ----------

async def test_search_lists_what_the_database_has_and_remembers_the_lead(session, tenant, maps, redis):
    await seed(session, tenant)
    maps.places["Lago Ypacaraí"] = LAKE
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"], "min_bedrooms": 3,
                                                       "near": [{"name": "Lago Ypacaraí", "kind": "lago"}]}})
    service = make_service(llm, maps, redis)

    result = await talk(service, session, tenant, "busco casa de 3 dormitorios cerca del lago Ypacaraí")

    assert (result.intent, result.plan) == ("buscar", "resultados")
    assert codes(result.reply) == ["DEMO-001"]  # 1-bedroom and Asunción excluded by the query
    assert "USD 180.000" in result.reply and "a aproximadamente 1 km de Lago Ypacaraí" in result.reply
    assert first_reply(result.reply).startswith("Encontré 1 opción")
    assert result.reply.endswith(f"🏠 Todas las propiedades: {settings.public_website_url}")
    lead = await session.scalar(select(Lead).where(Lead.telegram_user_id == "555"))
    assert (lead.intent, lead.stage) == ("comprar", "contactado")
    criteria = await session.scalar(select(LeadSearchCriteria).where(LeadSearchCriteria.lead_id == lead.id))
    assert (criteria.operation, criteria.min_bedrooms) == ("venta", 3)
    assert list(await session.scalars(select(PropertyInterest.status))) == ["sugerida"]
    assert [m["role"] for m in await service.history.get("telegram", "555")] == ["user", "assistant"]


async def test_the_ai_cannot_put_words_in_the_reply(session, tenant, maps, redis):
    """Seen live: the AI answered "no tenemos" from memory although the database had listings. Now an extra
    "response" in its form is simply ignored: the reply is built from the query."""
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Asunción"]},
                       "response": "No tenemos nada en Asunción, perdón por lo que te dije antes."})
    result = await talk(make_service(llm, maps, redis), session, tenant, "¿qué tenés en Asunción?")

    assert codes(result.reply) == ["DEMO-003"]
    assert "No tenemos" not in result.reply and "perdón" not in result.reply


async def test_the_ai_never_sees_prices_or_availability(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["San Bernardino"]}}, {"intent": "ver_propiedad", "posicion": 1})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "casas en San Bernardino")
    await talk(service, session, tenant, "la primera")

    context = json.dumps(llm.calls[1]["context"], ensure_ascii=False)
    assert "ultima_lista" in context and "DEMO-001" in context
    assert "180" not in context and "disponible" not in context


async def test_joaquin_changing_zones_is_searched_every_time(session, tenant, maps, redis):
    """Joaquín, live: country club -> Ciudad del Este -> "Y country club". The old bot answered the last one from memory
    ("la única opción es PROP-004") and offered visit times for the wrong listing."""
    await seed_country_club(session, tenant)
    llm = ScriptedLLM(
        {"intent": "buscar", "filtros": {"neighborhoods": ["Paraná Country Club"]}},
        {"intent": "buscar", "filtros": {"operation": "venta"}, "quitar": ["precio"]},
        {"intent": "buscar", "filtros": {"cities": ["Ciudad del Este"]}},
        {"intent": "buscar", "filtros": {"neighborhoods": ["Paraná Country Club"]}},
        {"intent": "ver_propiedad"},
    )
    service = make_service(llm, maps, redis)

    texts = ["Qué opciones tenes en el Paraná country club ?", "No tengo un presupuesto. Si es posible para compra",
             "En ciudad del este tenes?", "Y country club", "Quiero ver la propiedad del Paraná country club"]
    results = [await talk(service, session, tenant, text) for text in texts]

    assert [sorted(codes(r.reply)) for r in results[:4]] == [["PROP-001", "PROP-002"], ["PROP-001", "PROP-002"],
                                                             ["PROP-004"], ["PROP-001", "PROP-002"]]
    assert results[4].plan == "elegir_propiedad"  # two listings in the club: it asks which, it does not guess
    second_option = codes(next(line for line in results[4].reply.splitlines() if line.startswith("2.")))[0]
    picked = await talk(service, session, tenant, "2")  # a plain number needs no AI
    assert picked.plan == "detalle" and f"({second_option})" in picked.reply and len(llm.calls) == 5


async def test_merging_keeps_criteria_and_replaces_the_zone_as_a_whole():
    saved = SearchFilters(operation="venta", property_types=["casa"], cities=["Ciudad del Este"], max_price=300_000)
    merged = merge_filters(saved, SearchFilters(neighborhoods=["Paraná Country Club"]), [])
    assert (merged.operation, merged.property_types, merged.cities, merged.neighborhoods, merged.max_price) == (
        "venta", ["casa"], [], ["Paraná Country Club"], 300_000)
    relaxed = merge_filters(merged, None, ["precio", "tipo"])
    assert (relaxed.max_price, relaxed.property_types) == (None, [])
    assert merge_filters(saved, SearchFilters(cities=["Luque"]), []).cities == ["Luque"]


async def test_more_results_page_through_the_same_search(session, tenant, maps, redis):
    for number in range(1, 6):
        session.add(Property(tenant_id=tenant.id, reference_code=f"DEMO-{number:03d}", slug=f"d{number}", title=f"Casa {number}",
                             operation="venta", status="disponible", property_type="casa", price=100_000 + number,
                             currency="USD", city="Luque"))
    await session.commit()
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Luque"]}}, {"intent": "ver_mas"}, {"intent": "ver_mas"})
    service = make_service(llm, maps, redis)

    first = await talk(service, session, tenant, "casas en Luque")
    second = await talk(service, session, tenant, "tenés más?")
    third = await talk(service, session, tenant, "más")

    assert len(codes(first.reply)) == 3 and "Encontré 5 opciones" in first.reply and "ver más" in first.reply
    assert len(codes(second.reply)) == 2 and second.reply.startswith("Estas son más opciones:\n4.")
    assert set(codes(first.reply)).isdisjoint(codes(second.reply))
    assert third.reply == replies.NO_MORE


async def test_no_exact_match_offers_what_exists_in_the_same_area(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "alquiler_temporal", "cities": ["Asunción"]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "alquiler por días en Asunción")

    assert result.plan == "alternativas" and codes(result.reply) == ["DEMO-003"]
    assert "No encontré propiedades en alquiler temporal en Asunción, pero en esa zona tengo" in result.reply


async def test_nothing_found_suggests_what_to_change(session, tenant, maps, redis):
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"property_types": ["estancia"], "max_price": 50_000}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "estancia hasta 50 mil")

    assert result.plan == "sin_resultados"
    assert "Por ahora no tengo estancias, hasta USD 50.000" in result.reply
    assert "otro presupuesto u otro tipo de propiedad" in result.reply


async def test_a_search_without_any_criteria_asks_for_them(session, tenant, maps, redis):
    llm = ScriptedLLM({"intent": "buscar"})
    result = await talk(make_service(llm, maps, redis), session, tenant, "quiero ver opciones")
    assert result.plan == "pedir_datos" and replies.ASK_SEARCH_DETAILS in result.reply


async def test_reset_forgets_the_saved_search(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Asunción"], "min_bedrooms": 3}})
    await talk(make_service(llm, maps, redis), session, tenant, "casas en Asunción de 3 dormitorios")

    await forget_saved_search(session, "555")

    assert await session.scalar(select(LeadSearchCriteria).where(LeadSearchCriteria.is_active.is_(True))) is None


async def test_named_place_wins_over_a_city_the_ai_guessed(session, tenant, maps, redis):
    await seed(session, tenant)
    maps.places["Lago Ypacaraí"] = LAKE
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"property_types": ["casa"], "cities": ["Asunción"],
                                                       "near": [{"name": "Lago Ypacaraí", "kind": "lago"}]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "casas cerca del lago Ypacaraí")
    assert sorted(codes(result.reply)) == ["DEMO-001", "DEMO-002"]


async def test_neighborhood_wins_over_a_city_the_ai_guessed(session, tenant, maps, redis):
    await seed_country_club(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Ciudad del Este"], "neighborhoods": ["Paraná Country Club"]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "casas en el Paraná Country Club")
    assert sorted(codes(result.reply)) == ["PROP-001", "PROP-002"]


async def test_generic_place_asks_for_its_name(session, tenant, maps, redis):
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"near": [{"name": None, "kind": "lago"}]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "algo cerca de un lago")
    assert result.plan == "lugar_generico" and "cerca de un lago" in result.reply


# ---------- One listing: details, questions, codes ----------

async def test_details_come_from_the_database_and_codes_typed_by_the_client_win(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "ver_propiedad", "codigo": "DEMO-003"})  # the AI guessed wrong
    result = await talk(make_service(llm, maps, redis), session, tenant, "contame de la demo 1")

    # A short card: the key data in bold, the rest (the description) answered when asked.
    assert result.plan == "detalle" and "**Casa con vista al lago** (DEMO-001)\n\n💰 **USD 180.000**" in result.reply
    assert "📐 3 dormitorios" in result.reply and "Casa luminosa con muelle" not in result.reply
    assert list(await session.scalars(select(PropertyInterest.status))) == ["vista"]


async def test_a_message_that_is_just_a_code_needs_no_ai_and_unknown_codes_are_reported(session, tenant, maps, redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM(), maps, redis)

    known = await talk(service, session, tenant, "Prop 1")
    unknown = await talk(service, session, tenant, "demo 77")

    assert known.plan == "codigo_inexistente" and "PROP-001" in known.reply  # there is no PROP-001 in this seed
    assert unknown.reply == replies.UNKNOWN_CODE.format(code="DEMO-077")
    assert normalize_code("prop-2") == "PROP-002"


async def test_question_gets_the_listing_data_and_the_ai_only_words_it(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "ver_propiedad", "codigo": "DEMO-001"},
                      {"intent": "pregunta_propiedad", "pregunta": "¿tiene piscina?"})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "DEMO 1, contame")

    result = await talk(service, session, tenant, "¿tiene piscina?")

    assert result.plan == "respuesta_pregunta"
    assert "Sobre Casa con vista al lago (DEMO-001) tengo estos datos" in result.reply
    assert "• Tiene: piscina, muelle" in result.reply


async def test_listing_no_longer_available_is_not_described_visited_or_explained(session, tenant, maps, redis):
    await seed(session, tenant)
    prop = await session.scalar(select(Property).where(Property.reference_code == "DEMO-001"))
    prop.status = "vendida"
    await session.commit()
    llm = ScriptedLLM({"intent": "agendar_visita", "codigo": "DEMO-001", "horario": "2026-10-20T10:00"})

    result = await talk(make_service(llm, maps, redis), session, tenant, "quiero visitar la DEMO-001 el martes a las 10")

    assert result.plan == "no_disponible"
    assert "Casa con vista al lago (DEMO-001) ya no está disponible" in result.reply and "vendid" not in result.reply
    assert result.booked_visit_id is None and not list(await session.scalars(select(Handoff)))


# ---------- Entries: website, recognized photo, unknown photo ----------

async def test_client_arriving_from_the_website_gets_that_listing_without_ai(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "fotos"})
    service = make_service(llm, maps, redis)

    result = await service.handle(session, tenant, channel="telegram", conversation="9", user_ref="9", name="Ana",
                                  texts=["Hola, vengo de la página web y me interesa la propiedad DEMO-001"],
                                  provider_message_ids=["9:1"], from_listing="DEMO-001")

    assert result.plan == "presentar_propiedad" and llm.calls == []
    # From the website's button: straight to that listing, signed, without the website they come from.
    assert result.reply.startswith("¡Hola, Ana! Gracias por escribirme ✨\n👀 Estás viendo **Casa con vista al lago** "
                                   "(DEMO-001)\n\n💰 **USD 180.000**\n📐 3 dormitorios")
    assert result.reply.endswith("María Cecilia Calcena\nReal Estate Advisor")
    interest = await session.scalar(select(PropertyInterest))
    assert (interest.status, interest.source) == ("vista", "web")
    state = await service.history.state("telegram", "9")
    assert state.current == "DEMO-001"  # "mandame fotos" next refers to it


async def test_unknown_listing_from_the_website_asks_which_one(session, tenant, maps, redis):
    result = await make_service(ScriptedLLM(), maps, redis).handle(
        session, tenant, channel="telegram", conversation="9", user_ref="9", name=None, texts=["Hola"],
        provider_message_ids=["9:1"], from_listing="NOPE-1")
    assert result.plan == "cual_propiedad"


async def test_unknown_photo_offers_similar_listings_found_by_code(session, tenant, maps, redis):
    """The vision model only described the photo; the search (its type + the client's saved zone) picks listings."""
    await seed(session, tenant)
    session.add(Property(tenant_id=tenant.id, reference_code="DEMO-004", slug="d4", title="Departamento en Asunción",
                         operation="venta", status="disponible", property_type="departamento", price=120_000,
                         currency="USD", city="Asunción"))
    await session.commit()
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "cities": ["Asunción"]}})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "busco algo en Asunción")

    result = await service.handle(session, tenant, channel="telegram", conversation="555", user_ref="555", name="Ana",
                                  texts=["Te mando una foto de una propiedad."], provider_message_ids=["555:9"],
                                  photo_description={"es_propiedad": True, "tipo": "casa", "descripcion": "Casa con piscina"})

    assert result.plan == "parecidas" and codes(result.reply) == ["DEMO-003"]  # casa + Asunción
    assert result.reply.startswith("Esa propiedad no la tenemos publicada, pero tengo estas parecidas")


async def test_unknown_photo_of_a_type_we_lack_offers_other_listings(session, tenant, maps, redis):
    await seed(session, tenant)
    result = await make_service(ScriptedLLM(), maps, redis).handle(
        session, tenant, channel="telegram", conversation="7", user_ref="7", name=None, texts=["foto"],
        provider_message_ids=["7:1"], photo_description={"es_propiedad": True, "tipo": "estancia"})
    assert result.plan == "parecidas" and len(codes(result.reply)) == 3


# ---------- Small talk, errors ----------

async def test_greetings_and_thanks_need_no_ai(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)

    hello = await talk(service, session, tenant, "Hola, buenas!")
    again = await talk(service, session, tenant, "hola")
    thanks = await talk(service, session, tenant, "muchas gracias!")

    assert hello.plan == "bienvenida" and "https://catalogo.test/" in hello.reply
    assert again.plan == "saludo" and thanks.reply == "¡De nada, Ana! Cualquier cosa, escribime por acá."


async def test_ai_failure_answers_with_an_apology_and_keeps_the_message(session, tenant, maps, redis):
    result = await talk(make_service(ScriptedLLM(LLMError("503")), maps, redis), session, tenant, "busco casa en Luque")
    assert result.reply == replies.APOLOGY and result.intent is None
    assert len(list(await session.scalars(select(InboundMessage)))) == 1


async def test_not_understood_twice_offers_an_agent(session, tenant, maps, redis):
    llm = ScriptedLLM({"intent": "no_entendido"}, {"intent": "no_entendido"})
    service = make_service(llm, maps, redis)
    first = await talk(service, session, tenant, "asdkj")
    second = await talk(service, session, tenant, "qwe")
    assert replies.OFFER_AGENT not in first.reply and second.reply.endswith(replies.OFFER_AGENT)


# ---------- A new client's first message ----------

async def test_a_new_client_who_says_hello_gets_the_advisors_welcome_signed_with_the_website(session, tenant, maps, redis):
    service = make_service(ScriptedLLM({"intent": "saludo"}, {"intent": "saludo"}), maps, redis)
    first = await talk(service, session, tenant, "hola")
    again = await talk(service, session, tenant, "hola?")

    assert first.reply == (
        "¡Hola, Ana! Gracias por contactarme ✨ Va a ser un gusto ayudarte en tu consulta inmobiliaria.\n\n"
        "Si buscás una propiedad, contame qué tenés en mente (zona, presupuesto, para vivir o para invertir) y te muestro "
        "opciones. Si querés que venda tu propiedad o tu proyecto, mandame la info o el brochure en PDF y en breve te "
        "respondo.\n\n"
        f"María Cecilia Calcena\nReal Estate Advisor\n🏠 Todas las propiedades: {settings.public_website_url}")
    assert again.reply == replies.HELLO_AGAIN  # signed once: the rest of the chat goes straight to the point


async def test_the_websites_general_button_is_welcomed_without_sending_them_back_to_the_website(session, tenant, maps,
                                                                                                redis):
    service = make_service(ScriptedLLM({"intent": "saludo"}), maps, redis)
    result = await service.handle(session, tenant, channel="telegram", conversation="8", user_ref="8", name=None,
                                  texts=["Hola"], provider_message_ids=["8:1"], entry_source="web")
    assert result.reply.startswith("¡Hola! Gracias por contactarme desde la web ✨")
    assert result.reply.endswith("María Cecilia Calcena\nReal Estate Advisor")


# ---------- Back from the catalog: who they are to us decides what they hear ----------

async def from_catalog(service, session, tenant, code="DEMO-001"):
    return await service.handle(session, tenant, channel="telegram", conversation="555", user_ref="555", name="Ana",
                                texts=[f"Me interesa la propiedad {code} (la vi en el catálogo web)"],
                                provider_message_ids=[f"555:web:{code}"], from_listing=code, entry_source="web")


async def test_from_the_catalog_in_the_same_chat_it_goes_straight_to_the_listing_and_minds_the_budget(
        session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"], "max_price": 150_000}})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "busco casa hasta 150 mil")

    back = await from_catalog(service, session, tenant)  # a few minutes later, from the catalog's button

    assert back.reply.startswith("¡Buena elección! 👌\n👀 Estás viendo **Casa con vista al lago** (DEMO-001)\n\n"
                                 "💰 **USD 180.000**")
    assert "Gracias por" not in back.reply and "¡Hola" not in back.reply and SIGNED not in back.reply
    assert back.reply.endswith("Ojo: está por encima de lo que me dijiste (hasta USD 180.000). Si querés, te muestro "
                               "opciones dentro de ese presupuesto.".replace("180.000", "150.000"))
    assert (await service.history.state("telegram", "555")).current == "DEMO-001"  # "¿y cuánto sale?" is about it


async def test_from_the_catalog_with_a_listing_already_shown_in_the_chat(session, tenant, maps, redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM({"intent": "ver_propiedad", "codigo": "DEMO-001"}), maps, redis)
    await talk(service, session, tenant, "contame de la DEMO-001")
    back = await from_catalog(service, session, tenant)
    assert back.reply.startswith("¡Es la que estábamos viendo! 👌\n👀 **Casa con vista al lago** (DEMO-001)")


async def test_from_the_catalog_days_later_they_are_welcomed_back(session, tenant, maps, redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM({"intent": "saludo"}), maps, redis)
    await talk(service, session, tenant, "hola")
    lead = await session.scalar(select(Lead))
    lead.last_contact_at -= timedelta(days=2)
    await session.commit()

    back = await from_catalog(service, session, tenant)

    assert back.reply.startswith("¡Hola de nuevo, Ana! 😊 Qué bueno que volviste.\n👀 Estás viendo **Casa con vista al "
                                 "lago** (DEMO-001)\n\n💰 **USD 180.000**")
    assert SIGNED not in back.reply  # signed once, in their very first message


# ---------- Owners who want to sell ----------

async def test_owner_is_interviewed_one_question_at_a_time_and_handed_to_an_agent(session, tenant, maps, redis):
    llm = ScriptedLLM(
        {"intent": "vender", "vendedor": {"operacion": "venta", "tipo": "casa", "ciudad": "Luque"}},
        {"intent": "vender", "vendedor": {"dormitorios": 3}},
        {"intent": "vender", "vendedor": {"m2": 450}},
    )
    service = make_service(llm, maps, redis)

    asked = [await talk(service, session, tenant, text) for text in ("quiero vender mi casa en Luque", "3", "450 m2")]
    done = await talk(service, session, tenant, "no")  # no price in mind: skipped, not asked again

    assert [first_reply(asked[0].reply)] + [a.reply for a in asked[1:]] == [
        replies.SELLER_QUESTIONS["dormitorios"], replies.SELLER_QUESTIONS["m2"],
        replies.SELLER_QUESTIONS["precio"].format(advisor="Cecilia")]
    assert done.plan == "vendedor_listo" and "una casa, para vender, en Luque, 3 dormitorios, 450 m²" in done.reply
    assert "Se lo paso a Cecilia para que lo revise" in done.reply
    offer = await session.get(SellerOffer, done.offer_id)  # waits for the advisor in the panel and on Telegram
    assert (offer.status, offer.city, offer.bedrooms, offer.area_m2) == ("pendiente", "Luque", 3, 450)
    assert done.handoff_id is None
    assert (await session.scalar(select(Lead))).intent == "vender"


# ---------- Formatting ----------

def test_prices_and_areas_are_formatted_the_paraguayan_way():
    assert format_price(280_000, "USD", "venta") == "USD 280.000"
    assert format_price(6_500_000, "PYG", "alquiler") == "Gs. 6.500.000 / mes"
    assert format_area(1411.73) == "1.411,73 m²" and format_area(750) == "750 m²" and format_area(150_000) == "15 ha"


def test_upcoming_days_give_the_real_date_for_each_weekday():
    sunday = datetime(2026, 10, 4, 10, 30, tzinfo=ZoneInfo("America/Asuncion"))
    days = upcoming_days(sunday)
    assert days["mañana (lunes)"] == "2026-10-05" and days["sábado"] == "2026-10-10" and days["domingo"] == "2026-10-11"


def test_distance_inside_a_big_area_is_described_not_zero():
    assert describe_distance("Lago Ypacaraí", 0, is_area=True) == "en la zona de Lago Ypacaraí"
    assert describe_distance("Shopping del Sol", 0, is_area=False) == "a menos de 300 m de Shopping del Sol"


async def test_part_of_a_neighborhood_name_finds_it(session, tenant, maps, redis):
    """Seen live: the AI wrote just "country club"; the listings are in "Paraná Country Club"."""
    await seed_country_club(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"neighborhoods": ["country club"]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "y country club")
    assert sorted(codes(result.reply)) == ["PROP-001", "PROP-002"]
