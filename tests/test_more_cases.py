"""Cases from the catalog of what clients ask real-estate agents (regions, gated communities, "sin X", comparisons,
similar listings, agency questions, several requests in one message...). The AI only fills the form: here the forms
are scripted and the tests check what the code decides from them."""
import json

from sqlalchemy import select
from test_conversation import ScriptedLLM, codes, make_service, talk, unsigned
from test_search_refinements import COUNTRY, seed_inventory

from app.ai.schemas import SearchFilters
from app.dialogue import replies
from app.dialogue.policy import DialogueManager, merge_filters
from app.models import Handoff, Property, PropertyInterest
from app.services.conversation import ConversationService
from app.services.history import ConversationHistory


async def set_fields(session, code, **values):
    prop = await session.scalar(select(Property).where(Property.reference_code == code))
    for name, value in values.items():
        setattr(prop, name, value)
    await session.commit()


# ---------- Zones said in general: gated communities, regions ----------

async def test_gated_communities_in_general_are_ruled_out_or_searched(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"],
                                                       "exclude_zones": ["barrio cerrado"]}},
                      {"intent": "panorama", "resumen_por": "zona", "filtros": {"neighborhoods": ["barrio cerrado"]}})
    service = make_service(llm, maps, redis)

    outside = await talk(service, session, tenant, "casas en venta, nada de countries")
    gated = await talk(service, session, tenant, "¿y qué countries tienen?")

    assert set(codes(outside.text)).isdisjoint(COUNTRY)
    assert "(casas en venta fuera de barrios cerrados)" in outside.text
    assert "Tengo 2 opciones (casas en venta en barrios cerrados), en Hernandarias (Paraná Country Club)" in gated.text


async def test_a_region_stands_for_its_cities_and_the_interior_is_outside_gran_asuncion(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "cities": ["Central"]}},
                      {"intent": "panorama", "resumen_por": "zona",
                       "filtros": {"exclude_zones": ["Gran Asunción"]}, "quitar": ["zona"]})
    service = make_service(llm, maps, redis)

    central = await talk(service, session, tenant, "algo en venta en Central")
    state = await service.history.state("telegram", "555")
    interior = await talk(service, session, tenant, "¿y en el interior qué tienen?")

    assert set(state.listed) == {"DEMO-002", "DEMO-003", "DEMO-005", "DEMO-010"}  # Areguá, Ypacaraí, Luque, San Lorenzo
    assert "Encontré 4 opciones (propiedades en venta en Central)" in central.text
    assert "Asunción" not in interior.text.split("\n", 1)[1] and "Luque" not in interior.text
    assert "Ciudad del Este" in interior.text


def test_naming_a_city_brings_it_back_from_a_region_that_was_ruled_out():
    out = merge_filters(SearchFilters(exclude_zones=["Gran Asunción"]), SearchFilters(cities=["Luque"]), [])
    assert (out.cities, out.exclude_zones) == (["Luque"], [])


# ---------- "Sin X", "no necesito X", switching operation ----------

async def test_without_an_amenity_keeps_listings_that_do_not_say(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    await set_fields(session, "DEMO-007", amenities=["Pileta", "quincho"])
    await set_fields(session, "DEMO-005", amenities=[])
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"],
                                                       "cities": ["Luque", "Encarnación"], "must_not_have": ["piscina"]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "casa en Luque o Encarnación sin pileta")
    assert codes(result.text) == ["DEMO-005"] and "sin piscina" in result.text


def test_wanting_and_not_wanting_an_amenity_replace_each_other():
    out = merge_filters(SearchFilters(must_have=["piscina", "cochera"]), SearchFilters(must_not_have=["piscina"]), [])
    assert (out.must_have, out.must_not_have) == (["cochera"], ["piscina"])
    back = merge_filters(out, SearchFilters(must_have=["piscina"]), [])
    assert (back.must_have, back.must_not_have) == (["piscina"], [])


def test_switching_between_buying_and_renting_drops_the_budget():
    buying = SearchFilters(operation="venta", max_price=150_000, currency="USD", cities=["Luque"])
    renting = merge_filters(buying, SearchFilters(operation="alquiler"), [])
    assert (renting.operation, renting.max_price, renting.cities) == ("alquiler", None, ["Luque"])
    with_rent = merge_filters(buying, SearchFilters(operation="alquiler", max_price=3_000_000, currency="PYG"), [])
    assert (with_rent.max_price, with_rent.currency) == (3_000_000, "PYG")


# ---------- Relative changes ----------

async def test_bigger_than_what_was_shown_and_a_larger_budget(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"],
                                                       "max_price": 300_000}},
                      {"intent": "buscar", "ajuste": "mas_grande"},
                      {"intent": "buscar", "ajuste": "mas_presupuesto"})
    service = make_service(llm, maps, redis)
    shown = await talk(service, session, tenant, "casas hasta 300 mil")
    bigger = await talk(service, session, tenant, "algo más grande")
    stretch = await talk(service, session, tenant, "puedo estirar un poco")

    assert sorted(codes(shown.text)) == ["DEMO-001", "DEMO-005", "DEMO-007"]  # 100, 140 and 160 m² in the seed
    assert "de 180 m² construidos o más" in bigger.text  # 10% over the biggest shown, rounded
    assert "hasta USD 360.000" in stretch.text


async def test_like_number_two_but_cheaper(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"neighborhoods": ["Paraná Country Club"]}},
                      {"intent": "buscar", "ajuste": "mas_barato", "posicion": 1, "quitar": ["zona"]})
    service = make_service(llm, maps, redis)
    listed = await talk(service, session, tenant, "el country")
    first = codes(listed.text)[0]
    price = "1.200.000" if first == "PROP-002" else "790.000"

    cheaper = await talk(service, session, tenant, "como la primera pero más barata")

    assert f"de menos de USD {price}" in cheaper.text


async def test_an_approximate_budget_allows_a_little_over(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "precio_aproximado": True,
                       "filtros": {"operation": "venta", "property_types": ["casa"], "max_price": 110_000}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "casa por unos 110 mil")
    assert codes(result.text) == ["DEMO-005"] and "hasta USD 121.000" in result.text  # USD 120.000 is close enough


# ---------- None of these, similar ones, comparing ----------

async def test_none_of_them_discards_the_page_shown(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta"}}, {"intent": "descartar", "todas": True},
                      {"intent": "afirmacion"})
    service = make_service(llm, maps, redis)
    first = await talk(service, session, tenant, "en venta")

    none = await talk(service, session, tenant, "no me gusta ninguna")
    others = await talk(service, session, tenant, "sí")

    assert none.text.startswith(replies.DISCARDED_ALL.format(count=3)) and none.text.endswith(replies.SHOW_OTHERS)
    assert others.plan == "resultados" and set(codes(others.text)).isdisjoint(codes(first.text))
    discarded = await session.scalars(select(PropertyInterest).where(PropertyInterest.status == "descartada"))
    assert len(list(discarded)) == 3


async def test_similar_listings_are_the_same_kind_at_a_similar_price(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "similares", "codigo": "DEMO-001"})
    result = await talk(make_service(llm, maps, redis), session, tenant, "¿tenés otra como la DEMO-001?")
    assert result.plan == "parecidas" and codes(result.text) == ["DEMO-001", "DEMO-007"]  # named once, in the intro
    assert "Parecidas a Casa en San Bernardino (DEMO-001), casas en venta, entre USD 210.000 y USD 350.000:" in result.text


async def test_not_available_offers_similar_ones_and_a_yes_shows_them(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    await set_fields(session, "DEMO-001", status="vendida")
    service = make_service(ScriptedLLM(), maps, redis)

    gone = await talk(service, session, tenant, "DEMO-001")
    similar = await talk(service, session, tenant, "sí")

    assert gone.plan == "no_disponible" and similar.plan == "parecidas"
    assert codes(similar.text) == ["DEMO-001", "DEMO-007"]


async def test_comparing_puts_the_data_side_by_side_without_an_opinion(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Ciudad del Este"]}}, {"intent": "comparar"})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "qué tenés en CDE")

    result = await talk(service, session, tenant, "¿cuál me recomendás?")

    assert result.plan == "comparacion" and sorted(set(codes(result.text))) == ["PROP-003", "PROP-004"]
    assert "• USD 550.000 · 3 dorm. · 220 m² construidos" in result.text
    assert result.text.endswith(replies.COMPARE_FOOTER)


# ---------- Agency questions ----------

async def test_agency_questions_get_the_agency_text_or_go_to_an_agent(session, tenant, maps, redis):
    llm = ScriptedLLM({"intent": "consulta", "tema": "horario"}, {"intent": "consulta", "tema": "comision"},
                      {"intent": "consulta", "tema": "bot"}, {"intent": "consulta", "tema": "opinion"})
    service = ConversationService(llm, maps, ConversationHistory(redis), reword=False)
    service.manager = DialogueManager(maps, None, faq={"horario": "Atendemos de lunes a viernes de 8 a 18."})

    hours = await talk(service, session, tenant, "¿a qué hora atienden?")
    fee = await talk(service, session, tenant, "¿cuánto cobran de comisión?")
    bot = await talk(service, session, tenant, "¿sos un robot?")
    opinion = await talk(service, session, tenant, "¿Lambaré es seguro?")

    assert unsigned(hours.text).endswith("Atendemos de lunes a viernes de 8 a 18.") and hours.handoff_id is None
    assert fee.text.endswith(replies.CONSULT_TO_AGENT.format(topic="la comisión")) and fee.handoff_id
    assert "asistente virtual" in bot.text
    assert opinion.text == replies.AGENT_ALREADY  # the same agent request, which now has both questions
    handoff = await session.get(Handoff, fee.handoff_id)
    assert handoff.reason == "fuera_de_alcance"
    assert handoff.summary == "Consulta (comision): ¿cuánto cobran de comisión?\nConsulta (opinion): ¿Lambaré es seguro?"


# ---------- A question the data does not answer ----------

async def test_a_question_without_data_offers_an_agent_and_yes_sends_the_question(session, tenant, maps, redis):
    await seed_inventory(session, tenant)

    class Words(ScriptedLLM):
        """Understanding is scripted; the writer says the data has no answer."""

        async def structured(self, system, context, history, schema):
            if schema.__name__ == "WrittenReply":
                return schema.model_validate({"texto": "De PROP-003 no tengo ese dato.", "sin_dato": True})
            return await super().structured(system, context, history, schema)

    llm = Words({"intent": "pregunta_propiedad", "codigo": "PROP-003", "pregunta": "¿tiene título?"})
    service = ConversationService(llm, maps, ConversationHistory(redis), reword=True)

    asked = await talk(service, session, tenant, "¿la PROP-003 tiene título?")
    yes = await talk(service, session, tenant, "sí")

    assert unsigned(asked.text).endswith("De PROP-003 no tengo ese dato.\n\n" + replies.ASK_ADVISOR_QUESTION)
    handoff = await session.get(Handoff, yes.handoff_id)
    assert handoff.reason == "fuera_de_alcance" and handoff.summary == "Pregunta sobre PROP-003: ¿tiene título?"


# ---------- Several requests in one message ----------

async def test_photos_and_a_question_in_one_message_are_both_answered(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    await set_fields(session, "PROP-003", pets_allowed=True)
    llm = ScriptedLLM({"intent": "fotos", "codigo": "PROP-003",
                       "tambien": [{"intent": "pregunta_propiedad", "pregunta": "¿acepta mascotas?"}]})
    result = await talk(make_service(llm, maps, redis), session, tenant,
                        "mandame fotos de la PROP-003 y decime si acepta mascotas")
    first, second = result.text.split("\n\n", 1)
    assert "PROP-003" in first and second.startswith("Sobre Casa en Ciudad del Este (PROP-003) tengo estos datos")
    assert "• Acepta mascotas: sí" in second


async def test_a_search_and_an_agency_question_in_one_message(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Luque"]},
                       "tambien": [{"intent": "consulta", "tema": "financiacion"}]})
    result = await talk(make_service(llm, maps, redis), session, tenant, "casas en Luque, ¿tienen financiación?")
    assert codes(result.text) == ["DEMO-005"]
    # Answered once the results are shown, before their question.
    assert unsigned(result.closing).startswith(replies.CONSULT_TO_AGENT.format(topic="la financiación"))
    assert result.handoff_id is not None


# ---------- Nothing found: what changing one criterion would give ----------

async def test_nothing_found_counts_what_each_change_would_give(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"],
                                                       "max_price": 100_000, "min_bedrooms": 3}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "casa de 3 piezas hasta 100 mil")
    assert result.plan == "sin_resultados"
    # Every listing of the seed has 3 bedrooms, so fewer bedrooms would not help and is not offered.
    assert "Sí tengo 6 opciones con otro presupuesto y 3 opciones de otro tipo de propiedad. ¿Qué cambiamos?" in result.text


# ---------- References the AI gets ----------

async def test_the_last_list_carries_each_listing_zone_for_the_ai(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"property_types": ["casa"], "operation": "venta"}},
                      {"intent": "ver_propiedad", "codigo": "DEMO-005"})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "casas en venta")
    await talk(service, session, tenant, "la de Luque")
    listed = llm.calls[1]["context"]["ultima_lista"]
    assert {"zona"} <= set(listed[0]) and "120" not in json.dumps(llm.calls[1]["context"])


async def test_the_cheapest_of_everything_needs_no_other_criteria(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"sort": "precio_menor", "operation": "venta"}},
                      {"intent": "buscar", "quitar": ["operacion"], "filtros": {"sort": "precio_menor"}})
    service = make_service(llm, maps, redis)
    sale = await talk(service, session, tenant, "¿cuál es la más barata que tenés para comprar?")
    assert codes(sale.text)[:2] == ["PROP-004", "DEMO-003"]  # USD 44.100, then USD 45.000


async def test_two_requests_about_different_listings_each_get_their_own(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Ciudad del Este"]}},
                      {"intent": "fotos", "posicion": 1,
                       "tambien": [{"intent": "ver_propiedad", "posicion": 2}]})
    service = make_service(llm, maps, redis)
    listed = await talk(service, session, tenant, "qué tenés en CDE")
    first, second = codes(listed.text)[:2]

    result = await talk(service, session, tenant, "fotos de la 1 y contame de la 2")

    photos_part, details_part = result.text.split("\n\n", 1)
    assert f"({first})" in photos_part and f"({second})" in details_part and f"({first})" not in details_part
