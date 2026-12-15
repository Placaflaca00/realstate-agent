"""Clients who write in Portuguese get every reply in Portuguese, written by people (replies_pt.py), never translated by
the AI. The AI only says which language a message is in; the code keeps it per client."""
import re
import string
from datetime import UTC, date, datetime, timedelta

from test_conversation import ScriptedLLM, first_reply, make_service, talk
from test_visit_confirmation import FakeCalendar, pre_booked_visit

from app.core.language import pick, speaking
from app.dialogue import replies, replies_pt
from app.dialogue.understanding import shortcut
from app.dialogue.writer import Draft, Writer
from app.models import Agent, Lead, Property
from app.services.guardrails import TOO_FAST, TOO_FAST_PT, Guardrails
from app.services.scheduling import human
from app.services.visits import confirm_visit, due_reminders

SEARCH_PT = {"intent": "buscar", "idioma": "pt", "filtros": {"property_types": ["departamento"], "cities": ["Asunción"]}}


def public(module) -> dict:
    return {name: value for name, value in vars(module).items()
            if not name.startswith("_") and not callable(value) and not isinstance(value, type(re))}


def fields(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_portuguese_has_every_reply_with_the_same_blanks():
    functions = {name for name, value in vars(replies).items() if callable(value) and not name.startswith("_")
                 and getattr(value, "__module__", "") == replies.__name__}
    assert functions <= set(vars(replies_pt)), functions - set(vars(replies_pt))
    spanish, portuguese = public(replies), public(replies_pt)
    assert set(spanish) <= set(portuguese), set(spanish) - set(portuguese)
    for name, value in spanish.items():
        other = portuguese[name]
        if isinstance(value, str):
            assert fields(value) == fields(other), name  # the code fills the same {blanks} in both
        elif isinstance(value, dict):
            assert set(value) == set(other), name
            for key, text in value.items():
                if isinstance(text, str):
                    assert fields(text) == fields(other[key]), (name, key)
        elif isinstance(value, tuple):
            assert len(value) == len(other), name


def test_plain_portuguese_messages_switch_the_language_and_plain_spanish_ones_do_not():
    assert (shortcut("oi", None).intent, shortcut("oi", None).idioma) == ("saludo", "pt")
    assert shortcut("obrigado!", None).idioma == "pt" and shortcut("sim", "ofrecer_asesor").intent == "afirmacion"
    assert shortcut("não", "ofrecer_asesor").intent == "negacion"
    # "ok", "sí" or "hola" do not say much: the conversation keeps its language
    assert shortcut("ok", "ofrecer_asesor").idioma is None and shortcut("hola", None).idioma is None


async def seed_apartments(session, tenant):
    session.add_all([
        Property(tenant_id=tenant.id, reference_code="PROP-010", slug="p10", title="Departamento con balcón",
                 operation="venta", status="disponible", property_type="departamento", price=95_000, currency="USD",
                 city="Asunción", bedrooms=2, amenities=["balcón", "piscina", "cochera"]),
        Property(tenant_id=tenant.id, reference_code="PROP-011", slug="p11", title="Monoambiente en pozo",
                 operation="venta", status="disponible", property_type="departamento", price=48_000, currency="USD",
                 city="Asunción", bedrooms=0, stage="en_pozo", delivery_date=date(2029, 12, 1)),
        Property(tenant_id=tenant.id, reference_code="PROP-012", slug="p12", title="Departamento en alquiler",
                 operation="alquiler", status="disponible", property_type="departamento", price=600, currency="USD",
                 city="Asunción", bedrooms=1),
    ])
    await session.commit()


async def test_a_client_writing_in_portuguese_is_answered_in_portuguese_and_it_is_remembered(session, tenant, maps, redis):
    await seed_apartments(session, tenant)
    llm = ScriptedLLM(SEARCH_PT, {"intent": "buscar", "idioma": "es", "filtros": {"operation": "alquiler"}})
    service = make_service(llm, maps, redis)

    first = await talk(service, session, tenant, "Oi, tem apartamento em Asunción?")
    assert first_reply(first.text, language="pt").startswith("Encontrei 3 opções (apartamentos em Asunción)")
    assert "**Monoambiente en pozo** (PROP-011)\n💰 **USD 48.000** · na planta, entrega em dezembro de 2029" in first.text
    assert "Quer ver fotos" in first.text
    lead = await session.get(Lead, first.lead_id)
    assert lead.language == "pt"

    thanks = await talk(service, session, tenant, "obrigado")  # no AI: a plain thanks
    assert thanks.text == "De nada, Ana! Qualquer coisa, me escreva por aqui. " + replies_pt.ASK_RECOMMENDATIONS

    back = await talk(service, session, tenant, "¿y algo en alquiler?")  # writes in Spanish again
    assert "Encontré 1 opción" in back.text and "PROP-012" in back.text
    await session.refresh(lead)
    assert lead.language == "es"


async def test_a_new_client_from_a_portuguese_telegram_is_greeted_in_portuguese(session, tenant, maps, redis):
    await seed_apartments(session, tenant)
    service = make_service(ScriptedLLM(), maps, redis)
    result = await service.handle(session, tenant, channel="telegram", conversation="9", user_ref="9", name="João",
                                  texts=["Hola, vengo de la página web"], provider_message_ids=["9:1"],
                                  from_listing="PROP-010", language_hint="pt")
    assert result.text.startswith("Oi, João! Obrigado por me escrever ✨\n👀 Você está vendo **Departamento con balcón** "
                                   "(PROP-010)\n\n💰 **USD 95.000**\n📐 2 quartos")


async def test_investors_see_listings_en_pozo_and_buyers_or_renters_do_not(session, tenant, maps, redis):
    await seed_apartments(session, tenant)
    llm = ScriptedLLM(
        {"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["departamento"]}},
        {"intent": "buscar", "filtros": {"operation": "inversion"}},
        {"intent": "buscar", "filtros": {"operation": "inversion", "stage": "en_pozo"}},
        {"intent": "buscar", "filtros": {"operation": "alquiler"}},
    )
    service = make_service(llm, maps, redis)
    buy = await talk(service, session, tenant, "busco departamento para comprar")
    invest = await talk(service, session, tenant, "y para invertir?")
    pozo = await talk(service, session, tenant, "solo en pozo")
    rent = await talk(service, session, tenant, "y en alquiler?")
    assert re.findall(r"PROP-\d+", buy.text) == ["PROP-010"]
    assert set(re.findall(r"PROP-\d+", invest.text)) == {"PROP-010", "PROP-011"}
    assert "(departamentos en pozo)" in pozo.text and re.findall(r"PROP-\d+", pozo.text) == ["PROP-011"]
    assert "en pozo, entrega en diciembre de 2029" in pozo.text
    assert re.findall(r"PROP-\d+", rent.text) == ["PROP-012"]  # renting drops "en pozo"
    lead = await session.get(Lead, rent.lead_id)
    assert lead.intent == "alquilar"


async def test_a_buyer_who_only_matches_listings_en_pozo_is_shown_them_said_to_be_en_pozo(session, tenant, maps, redis):
    await seed_apartments(session, tenant)
    llm = ScriptedLLM(
        {"intent": "buscar", "filtros": {"operation": "venta", "max_bedrooms": 0, "property_types": ["departamento"]}},
        {"intent": "buscar", "nueva_busqueda": True,
         "filtros": {"operation": "venta", "max_bedrooms": 0, "cities": ["Asunción"], "property_types": ["departamento"]}},
    )
    service = make_service(llm, maps, redis)
    anywhere = await talk(service, session, tenant, "un monoambiente para comprar")
    assert anywhere.plan == "resultados"
    assert ("Con entrega inmediata no tengo monoambientes en venta: lo que tengo está en pozo (todavía en obra). "
            "Encontré 1 opción (monoambientes en pozo):") in anywhere.text
    # With a zone too: what matches en pozo, never other types or a rent of the zone (the old "alternativas")
    in_zone = await talk(service, session, tenant, "un monoambiente para comprar en Asunción")
    assert in_zone.plan == "resultados" and re.findall(r"PROP-\d+", in_zone.text) == ["PROP-011"]
    assert "(PROP-011)\n💰 **USD 48.000** · en pozo, entrega" in in_zone.text


async def test_monoambiente_and_portuguese_amenities(session, tenant, maps, redis):
    await seed_apartments(session, tenant)
    llm = ScriptedLLM(
        {"intent": "buscar", "filtros": {"operation": "inversion", "property_types": ["departamento"], "max_bedrooms": 0}},
        {"intent": "buscar", "idioma": "pt", "nueva_busqueda": True,
         "filtros": {"property_types": ["departamento"], "must_have": ["sacada"]}},
    )
    service = make_service(llm, maps, redis)
    mono = await talk(service, session, tenant, "un monoambiente para invertir")
    assert "monoambientes para invertir" in mono.text and re.findall(r"PROP-\d+", mono.text) == ["PROP-011"]
    balcony = await talk(service, session, tenant, "apartamento com sacada")
    assert re.findall(r"PROP-\d+", balcony.text) == ["PROP-010"]  # "sacada" finds the listing that says "balcón"


async def test_a_budget_in_reais_is_searched_in_dollars_at_the_agencys_rate(session, tenant, maps, redis, monkeypatch):
    from app.core.config import settings
    await seed_apartments(session, tenant)
    monkeypatch.setattr(settings, "usd_to_brl", 5.5)
    llm = ScriptedLLM({"intent": "buscar", "idioma": "pt", "filtros": {"operation": "inversion", "max_price": 300000,
                                                                       "currency": "BRL"}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "algo para investir até 300 mil reais")
    assert "até USD 55.000" in result.text and re.findall(r"PROP-\d+", result.text) == ["PROP-011"]
    assert "Considerei R$ 300.000 como uns USD 55.000 (cotação da imobiliária: R$ 5,50 por dólar)." in result.text


async def test_without_a_rate_reais_are_not_guessed(session, tenant, maps, redis, monkeypatch):
    from app.core.config import settings
    await seed_apartments(session, tenant)
    monkeypatch.setattr(settings, "usd_to_brl", 0)
    llm = ScriptedLLM({"intent": "buscar", "idioma": "pt", "filtros": {"property_types": ["departamento"],
                                                                       "max_price": 300000, "currency": "BRL"}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "apartamento até 300 mil reais")
    assert "Encontrei 3 opções" in result.text  # searched without the budget
    assert result.closing.startswith(replies_pt.ASK_BUDGET_IN_DOLLARS)  # after the results, before their question


async def test_listing_questions_in_portuguese_go_to_the_ai_in_portuguese_and_the_rest_is_sent_as_written():
    llm = ScriptedLLM({"texto": "Sim, tem piscina.", "sin_dato": False})
    writer = Writer(llm)
    with speaking("pt"):
        text, how = await writer.write(Draft("resultados", "Encontrei 1 opção."), "tem?", opening=False)
        assert (text, how) == ("Encontrei 1 opção.", "plantilla") and not llm.calls
        answer, how = await writer.write(Draft("respuesta_pregunta", "Sobre X tenho:\n• Tem: piscina",
                                               facts={"propiedad": {"comodidades": ["piscina"]}},
                                               question="tem piscina?"), "tem piscina?", opening=False)
    assert (answer, how) == ("Sim, tem piscina.", "ia") and llm.calls[0]["context"]["idioma"] == "pt"


async def test_visit_messages_reach_the_client_in_their_language_and_the_agent_in_spanish(session, tenant):
    visit = await pre_booked_visit(session, tenant)
    lead = await session.get(Lead, visit.lead_id)
    lead.language = "pt"
    await session.commit()
    outcome = await confirm_visit(session, FakeCalendar(), visit.id, pressed_by="111")
    assert outcome.client_text.startswith("Pronto! Sua visita a Casa con vista al lago está CONFIRMADA para "
                                          "quarta-feira 07/10 às 16:00.")
    assert "miércoles 07/10 a las 16:00" in outcome.agent_text

    reminders = await due_reminders(session, now=visit.starts_at - timedelta(hours=3))
    client = next(r for r in reminders if r.chat_id == "222")
    assert client.text.startswith("Lembrete: sua visita a Casa con vista al lago é quarta-feira 07/10 às 16:00.")


async def test_guardrail_notices_and_dates_follow_the_language(redis):
    guard = Guardrails(redis, per_minute=1)
    with speaking("pt"):
        results = [await guard.before_turn("telegram", "1", f"msg {i}") for i in range(2)]
        assert results[1].reply == TOO_FAST_PT and pick("a", "b") == "b"
        assert human(datetime(2026, 10, 17, 10, 0, tzinfo=UTC)) == "sábado 17/10 às 10:00"
    assert pick("a", "b") == "a" and TOO_FAST.startswith("Estás")
    assert human(datetime(2026, 10, 17, 10, 0, tzinfo=UTC), "es") == "sábado 17/10 a las 10:00"


async def test_panel_listing_en_pozo_is_for_sale_and_shows_its_delivery(client, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    key = {"X-API-Key": "test-key"}
    listing = {"title": "Torre en pozo", "operation": "alquiler", "property_type": "departamento", "price": 50400,
               "city": "Ciudad del Este", "stage": "en_pozo", "delivery_date": "2029-12-01"}
    refused = await client.post("/api/v1/admin/properties", json=listing, headers=key)
    assert refused.status_code == 422 and "elegí la operación Venta" in refused.text
    created = (await client.post("/api/v1/admin/properties", json=listing | {"operation": "venta"}, headers=key)).json()
    assert (created["stage"], created["delivery_date"]) == ("en_pozo", "2029-12-01")
    finished = (await client.put(f"/api/v1/admin/properties/{created['id']}", headers=key,
                                 json=listing | {"operation": "venta", "stage": "terminada", "version": created["version"]})).json()
    assert (finished["stage"], finished["delivery_date"]) == ("terminada", None)  # a finished listing has no delivery
    public = (await client.get("/api/v1/public/listings")).json()
    assert public[0]["stage"] == "terminada"


async def test_agents_are_told_the_client_writes_in_portuguese(session, tenant):
    from app.dialogue.records import open_handoff
    from app.services.handoffs import handoff_notice
    agent = Agent(tenant_id=tenant.id, name="Asesor", email="a@x.com", telegram_user_id="111")
    lead = Lead(tenant_id=tenant.id, telegram_user_id="333", name="João", language="pt")
    session.add_all([agent, lead])
    await session.commit()
    handoff = await open_handoff(session, tenant.id, lead, "pide_humano", "quero falar com alguém")
    await session.commit()
    notice = await handoff_notice(session, handoff.id, [{"role": "user", "content": "quero falar com alguém"}])
    assert "João · escribe en portugués" in notice.text and "Cliente: quero falar com alguém" in notice.text


def test_criteria_for_investors_and_monoambientes_combine_like_a_person_means_them():
    from app.ai.schemas import SearchFilters
    from app.dialogue.policy import merge_filters
    pozo = merge_filters(None, SearchFilters(stage="en_pozo", max_price=60000), [])
    assert (pozo.operation, pozo.stage) == ("inversion", "en_pozo")
    buy = merge_filters(pozo, SearchFilters(operation="venta"), [])
    assert (buy.operation, buy.stage, buy.max_price) == ("venta", None, 60000)  # same budget to buy or invest
    rent = merge_filters(pozo, SearchFilters(operation="alquiler"), [])
    assert (rent.stage, rent.max_price) == (None, None)  # a budget to buy is not a rent
    assert merge_filters(pozo, None, ["etapa"]).stage is None
    mono = merge_filters(None, SearchFilters(property_types=["departamento"], max_bedrooms=0), [])
    assert merge_filters(mono, SearchFilters(min_bedrooms=3), []).max_bedrooms is None
    assert merge_filters(mono, SearchFilters(property_types=["casa"]), []).max_bedrooms is None
    assert merge_filters(merge_filters(None, SearchFilters(min_bedrooms=3), []), SearchFilters(max_bedrooms=0), []).min_bedrooms is None


def test_one_bathroom_is_singular_and_the_city_is_not_repeated():
    item = {"titulo": "Casa", "codigo": "DEMO-005", "precio": "USD 1", "dormitorios": 1, "banos": 1, "ciudad": "Luque",
            "referencia_ubicacion": "Luque, a unos 10 minutos del aeropuerto"}
    assert "📐 1 dormitorio · 1 baño\n📍 Luque, a unos 10 minutos del aeropuerto\n" in replies.detail(item)
    assert "📐 1 quarto · 1 banheiro\n📍 Luque, a unos 10 minutos del aeropuerto\n" in replies_pt.detail(item)
    assert "• 1 dormitorio · 1 baño\n• Ubicación: Luque, a unos 10 minutos del aeropuerto" in replies.question_fallback(item)
    other = item | {"barrio": "Villa Morra", "ciudad": "Asunción", "referencia_ubicacion": "zona Shopping del Sol"}
    assert "📍 zona Shopping del Sol (Villa Morra, Asunción)" in replies.detail(other)
