"""Refining a search the way clients do: ruling zones or types out, asking where the listings are (an overview from one
grouped query), the real number of matches, and the order of the results."""
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from test_conversation import ScriptedLLM, codes, first_reply, make_service, talk, unsigned

from app.ai.schemas import SearchFilters
from app.dialogue import facts, replies
from app.dialogue.policy import merge_filters
from app.models import Lead, LeadSearchCriteria, Property

# The demo inventory of Mohammed's real chat (17/10): 13 listings for sale, 2 of them in the Paraná Country Club.
INVENTORY = [
    ("DEMO-001", "venta", "casa", "San Bernardino", None, 280_000, "USD"),
    ("DEMO-002", "venta", "quinta", "Areguá", None, 190_000, "USD"),
    ("DEMO-003", "venta", "terreno", "Ypacaraí", None, 45_000, "USD"),
    ("DEMO-004", "venta", "departamento", "Asunción", "Villa Morra", 160_000, "USD"),
    ("DEMO-005", "venta", "casa", "Luque", None, 120_000, "USD"),
    ("DEMO-006", "venta", "terreno", "Caacupé", None, 225_000, "USD"),
    ("DEMO-007", "venta", "casa", "Encarnación", None, 210_000, "USD"),
    ("DEMO-008", "alquiler", "departamento", "Asunción", "Carmelitas", 6_500_000, "PYG"),
    ("DEMO-009", "venta", "terreno", "Hernandarias", None, 350_000, "USD"),
    ("DEMO-010", "venta", "duplex", "San Lorenzo", None, 95_000, "USD"),
    ("PROP-001", "venta", "casa", "Hernandarias", "Paraná Country Club", 790_000, "USD"),
    ("PROP-002", "venta", "casa", "Hernandarias", "Paraná Country Club", 1_200_000, "USD"),
    ("PROP-003", "venta", "casa", "Ciudad del Este", None, 550_000, "USD"),
    ("PROP-004", "venta", "departamento", "Ciudad del Este", "San José", 44_100, "USD"),
]
COUNTRY = ["PROP-001", "PROP-002"]
FOR_SALE = [code for code, operation, *_ in INVENTORY if operation == "venta"]


async def seed_inventory(session, tenant):
    start = datetime(2026, 9, 1, tzinfo=UTC)
    for index, (code, operation, kind, city, hood, price, currency) in enumerate(INVENTORY):
        session.add(Property(tenant_id=tenant.id, reference_code=code, slug=code.lower(), title=f"{kind.title()} en {city}",
                             operation=operation, status="disponible", property_type=kind, price=price, currency=currency,
                             city=city, neighborhood=hood, bedrooms=3, built_area_m2=100 + index * 10,
                             published_at=start + timedelta(days=index)))  # newest first = last in the list
    session.add(Property(tenant_id=tenant.id, reference_code="PROP-005", slug="prop-005", title="Retirada", operation="venta",
                         status="retirada", property_type="departamento", price=50_400, currency="USD",
                         city="Ciudad del Este"))
    await session.commit()


COUNTRY_SEARCH = {"intent": "buscar", "filtros": {"operation": "venta", "neighborhoods": ["Paraná Country Club"]}}
NO_MORE_COUNTRY = {"intent": "panorama", "resumen_por": "zona", "filtros": {"exclude_zones": ["Paraná Country Club"]}}


# ---------- Mohammed's chat, replayed ----------

async def test_mohammed_no_more_country_club_gets_the_other_zones_and_never_the_country_again(session, tenant, maps, redis):
    """Live, 17/10: "no quiero mas country club que otras opciones de cuidades tenes" got "Encontré 10 opciones" (there
    were 13) with PROP-002, from the country club, among the first 3. The form had no way to say "not this zone"."""
    await seed_inventory(session, tenant)
    llm = ScriptedLLM(COUNTRY_SEARCH, {"intent": "fotos", "codigo": "PROP-002"}, NO_MORE_COUNTRY,
                      {"intent": "fotos", "codigo": "PROP-002"}, {"intent": "ver_propiedad", "codigo": "PROP-002"})
    service = make_service(llm, maps, redis)

    country = await talk(service, session, tenant, "Me gustar retomar la busqueda del country club a ver que opciones tenes")
    await talk(service, session, tenant, "a ver la imagen de Prop-002")
    zones = await talk(service, session, tenant, "no quiero mas country club que otras opciones de cuidades tenes")

    assert sorted(codes(country.text)) == COUNTRY
    assert zones.plan == "panorama" and codes(zones.text) == []
    assert zones.text.startswith("Tengo 11 opciones (propiedades en venta fuera de Paraná Country Club), en estas zonas:")
    lines = zones.text.splitlines()
    assert lines[1] == "1. Ciudad del Este (San José): 2, desde USD 44.100"
    assert "Hernandarias: 1, USD 350.000" in zones.text  # the same city, outside the club
    assert "Country" not in "\n".join(lines[1:])
    assert len([line for line in lines if line[:1].isdigit()]) == 10  # every zone with listings for sale
    context = llm.calls[2]["context"]
    assert context["zonas_con_propiedades"]["Hernandarias"] == ["Paraná Country Club"]
    assert "790" not in json.dumps(context)  # names only, never prices

    picked = await talk(service, session, tenant, "1")  # a plain number picks the zone, no AI
    assert len(llm.calls) == 3 and picked.plan == "resultados"
    assert sorted(codes(picked.text)) == ["PROP-003", "PROP-004"]
    assert "Encontré 2 opciones (propiedades en venta en Ciudad del Este)" in picked.text

    photos = await talk(service, session, tenant, "Mostrame fotos del prop 002.")  # asked by its code: shown, with a reminder
    again = await talk(service, session, tenant, "contame de la PROP-002")
    assert photos.text.endswith(replies.AVOIDED_ZONE.format(code="PROP-002", zone="Paraná Country Club"))
    assert again.plan == "detalle" and "Ojo" not in again.text  # reminded once, not every message


async def test_ruling_out_a_zone_keeps_listings_without_a_neighborhood_and_counts_the_real_total(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM(COUNTRY_SEARCH, {"intent": "buscar", "filtros": {"exclude_zones": ["country club"]}})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "opciones en el country")

    result = await talk(service, session, tenant, "no quiero más country club, mostrame otras")

    # "country club" said in general: every gated community is ruled out, and it is said that way.
    assert "Encontré 11 opciones (propiedades en venta fuera de barrios cerrados). Te muestro las primeras 3" in result.text
    assert set(codes(result.text)).isdisjoint(COUNTRY)
    state = await service.history.state("telegram", "555")
    assert set(state.listed) == set(FOR_SALE) - set(COUNTRY) and state.total == 11
    assert state.filters.neighborhoods == [] and state.filters.exclude_zones == ["country club"]


async def test_all_listings_for_sale_are_counted_even_beyond_the_ones_kept(session, tenant, maps, redis, monkeypatch):
    """The old bot said "Encontré 10 opciones" because it counted its own limit, not the database."""
    monkeypatch.setattr(facts, "MAX_LISTED", 6)
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta"}}, {"intent": "ver_mas"}, {"intent": "ver_mas"})
    service = make_service(llm, maps, redis)

    first = await talk(service, session, tenant, "comprar, cualquier monto")
    second = await talk(service, session, tenant, "más")
    third = await talk(service, session, tenant, "otras")

    assert "Encontré 13 opciones (propiedades en venta). Te muestro las primeras 3" in first.text
    assert unsigned(first.text).endswith("o te digo en qué zonas están las 13.")  # no zone yet: offer an overview
    assert len(codes(second.text)) == 3
    assert third.text == replies.MORE_THAN_LISTED.format(shown=6, total=13)


async def test_a_broad_search_offers_the_zones_and_a_yes_shows_them(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"]}})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "casas en venta")

    result = await talk(service, session, tenant, "sí")

    assert result.plan == "panorama" and len(llm.calls) == 1
    assert result.text.startswith("Tengo 6 opciones (casas en venta), en estas zonas:\n1. Hernandarias "
                                   "(Paraná Country Club): 2, desde USD 790.000")


# ---------- Exclusions: how they combine over the conversation ----------

def test_exclusions_add_up_drop_the_zone_they_name_and_end_when_the_zone_is_asked_again():
    country = SearchFilters(operation="venta", cities=["Hernandarias"], neighborhoods=["Paraná Country Club"])
    out = merge_filters(country, SearchFilters(exclude_zones=["country club"]), [])
    assert (out.cities, out.neighborhoods, out.exclude_zones) == (["Hernandarias"], [], ["country club"])
    # The AI also sent quitar "zona": the zone goes, the exclusions said before stay.
    out = merge_filters(out.model_copy(update={"exclude_zones": ["Luque"]}),
                        SearchFilters(exclude_zones=["Paraná Country Club"]), ["zona"])
    assert (out.cities, out.exclude_zones) == ([], ["Luque", "Paraná Country Club"])
    # "cualquier zona" with nothing ruled out in the same message: everything is open again.
    assert merge_filters(out, None, ["zona"]).exclude_zones == []
    # Asking for the country again brings it back.
    back = merge_filters(out, SearchFilters(neighborhoods=["Paraná Country Club"]), [])
    assert (back.neighborhoods, back.exclude_zones) == (["Paraná Country Club"], ["Luque"])
    # "en Hernandarias pero no en el country", in one message.
    both = merge_filters(None, SearchFilters(cities=["Hernandarias"], exclude_zones=["Paraná Country Club"]), [])
    assert (both.cities, both.exclude_zones) == (["Hernandarias"], ["Paraná Country Club"])


def test_types_ruled_out_leave_the_search_and_come_back_when_asked():
    out = merge_filters(SearchFilters(property_types=["casa", "departamento"]),
                        SearchFilters(exclude_property_types=["departamento"]), [])
    assert (out.property_types, out.exclude_property_types) == (["casa"], ["departamento"])
    back = merge_filters(out, SearchFilters(property_types=["departamento"]), [])
    assert (back.property_types, back.exclude_property_types) == (["departamento"], [])
    assert merge_filters(out, None, ["tipo"]).exclude_property_types == []


async def test_a_type_ruled_out_is_not_listed(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Asunción", "Ciudad del Este"],
                                                       "exclude_property_types": ["departamento"]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "en Asunción o CDE, que no sea departamento")
    assert codes(result.text) == ["PROP-003"]
    assert "(propiedades en Asunción o Ciudad del Este, que no sean departamentos)" in result.text


async def test_nothing_outside_what_was_ruled_out_says_so_and_offers_it(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    land = await session.scalar(select(Property).where(Property.reference_code == "DEMO-009"))
    land.status = "vendida"  # nothing else left in Hernandarias
    await session.commit()
    llm = ScriptedLLM(
        {"intent": "buscar", "filtros": {"operation": "venta", "exclude_zones": ["Paraná Country Club"]}},
        {"intent": "buscar", "filtros": {"property_types": ["casa"], "cities": ["Hernandarias"]}},
    )
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "en venta, fuera del country")

    only_there = await talk(service, session, tenant, "casas en Hernandarias")
    shown = await talk(service, session, tenant, "sí, dale")

    assert only_there.plan == "solo_en_descartadas"
    assert ("Por ahora no tengo casas en venta en Hernandarias fuera de Paraná Country Club. Con esa búsqueda solo "
            "tengo 2 opciones en lo que me dijiste que no querías (Paraná Country Club)") in only_there.text
    assert replies.OFFER_AGENT not in only_there.text  # one question at a time
    assert sorted(codes(shown.text)) == COUNTRY and len(llm.calls) == 2
    assert (await service.history.state("telegram", "555")).filters.exclude_zones == []


async def test_alternatives_in_the_area_also_mention_matches_in_what_was_ruled_out(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM(
        {"intent": "buscar", "filtros": {"operation": "venta", "exclude_zones": ["Paraná Country Club"]}},
        {"intent": "buscar", "filtros": {"property_types": ["casa"], "cities": ["Hernandarias"]}},
    )
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "en venta, fuera del country")

    result = await talk(service, session, tenant, "casas en Hernandarias")

    assert result.plan == "alternativas" and codes(result.text) == ["DEMO-009"]  # the land in the same city
    # Said after the results, before their question.
    assert result.closing.startswith(replies.ALSO_EXCLUDED.format(names="Paraná Country Club", options="2 opciones"))
    shown = await talk(service, session, tenant, "sí")
    assert sorted(codes(shown.text)) == COUNTRY


async def test_what_was_ruled_out_is_saved_and_remembered_when_the_client_comes_back(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM(COUNTRY_SEARCH, NO_MORE_COUNTRY)
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "el country")
    await talk(service, session, tenant, "no quiero más country club")
    criteria = await session.scalar(select(LeadSearchCriteria))
    assert criteria.excluded_zones == ["Paraná Country Club"] and criteria.neighborhoods == []
    lead = await session.scalar(select(Lead))
    lead.last_contact_at = datetime.now(UTC) - timedelta(days=2)
    await session.commit()

    back = await talk(service, session, tenant, "hola")

    assert "buscabas propiedades en venta fuera de Paraná Country Club." in back.text


# ---------- Overview by type and by price ----------

async def test_overview_by_type_and_by_price_add_up_the_inventory(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "panorama", "resumen_por": "tipo", "filtros": {"operation": "venta"}},
                      {"intent": "panorama", "resumen_por": "precio", "quitar": ["operacion"]})
    service = make_service(llm, maps, redis)

    kinds = await talk(service, session, tenant, "¿qué tipo de propiedades tienen en venta?")
    prices = await talk(service, session, tenant, "¿y qué precios manejan en general?")

    assert first_reply(kinds.text).splitlines()[:3] == ["Tengo 13 opciones (propiedades en venta):",
                                            "• Casas: 6, desde USD 120.000", "• Terrenos: 3, desde USD 45.000"]
    assert prices.text.splitlines()[1:3] == ["• En venta: 13 opciones, de USD 44.100 a USD 1.200.000",
                                              "• En alquiler: 1 opción, Gs. 6.500.000 por mes"]


async def test_overview_inside_a_city_lists_its_neighborhoods(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "panorama", "resumen_por": "zona", "filtros": {"cities": ["Asunción"]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "¿en qué barrios de Asunción tenés?")
    assert result.text.splitlines()[1:3] == ["1. Carmelitas: 1 en alquiler (Gs. 6.500.000 / mes)",
                                              "2. Villa Morra: 1 en venta (USD 160.000)"]


async def test_overview_with_one_zone_offers_to_show_them_and_a_yes_lists_them(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "panorama", "resumen_por": "zona", "filtros": {"operation": "alquiler"}})
    service = make_service(llm, maps, redis)

    zones = await talk(service, session, tenant, "¿dónde tienen alquileres?")
    shown = await talk(service, session, tenant, "dale")

    assert first_reply(zones.text) == ("Tengo 1 opción (propiedades en alquiler), en Asunción (Carmelitas): Gs. 6.500.000 / mes. "
                           "¿Querés que te la muestre?")
    assert codes(shown.text) == ["DEMO-008"]


# ---------- Order and robustness ----------

async def test_cheapest_first_when_asked(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"],
                                                       "sort": "precio_menor"}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "¿cuál es la casa más barata que tenés?")
    assert codes(result.text) == ["DEMO-005", "DEMO-007", "DEMO-001"]
    assert "Te muestro las primeras 3, de la más barata a la más cara:" in result.text


async def test_a_neighborhood_filed_as_a_city_is_still_found(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Villa Morra"]}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "algo en Villa Morra")
    assert codes(result.text) == ["DEMO-004"]


# ---------- Relative requests: computed from what the client was looking at ----------

async def test_something_cheaper_is_under_the_cheapest_listing_shown(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"],
                                                       "cities": ["Hernandarias", "Ciudad del Este"]}},
                      {"intent": "buscar", "ajuste": "mas_barato"})
    service = make_service(llm, maps, redis)
    shown = await talk(service, session, tenant, "casas en Hernandarias o CDE")

    cheaper = await talk(service, session, tenant, "¿no tenés algo más barato?")

    assert sorted(codes(shown.text)) == ["PROP-001", "PROP-002", "PROP-003"]
    # No house there under USD 550.000: said, and what the area does have under other criteria is offered.
    assert cheaper.plan == "alternativas" and sorted(codes(cheaper.text)) == ["DEMO-009", "PROP-004"]
    assert "No encontré casas en venta en Hernandarias o Ciudad del Este, de menos de USD 550.000" in cheaper.text
    assert "550" not in json.dumps(llm.calls[1]["context"])  # the AI never saw a price


async def test_something_cheaper_without_anything_shown_asks_for_a_budget(session, tenant, maps, redis):
    llm = ScriptedLLM({"intent": "buscar", "ajuste": "mas_barato"})
    result = await talk(make_service(llm, maps, redis), session, tenant, "algo más barato")
    assert result.plan == "pedir_presupuesto"


async def test_more_bedrooms_than_the_listing_being_discussed(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    big = await session.scalar(select(Property).where(Property.reference_code == "DEMO-001"))
    big.bedrooms = 5
    await session.commit()
    llm = ScriptedLLM({"intent": "ver_propiedad", "codigo": "DEMO-005"},
                      {"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"]},
                       "ajuste": "mas_dormitorios"})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "contame de la DEMO-005")

    result = await talk(service, session, tenant, "me gusta pero necesito una casa con más piezas")

    assert codes(result.text) == ["DEMO-001"] and "con 4 dormitorios o más" in result.text


# ---------- Discarding a listing ----------

async def test_a_discarded_listing_is_not_offered_again(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    search = {"intent": "buscar", "filtros": {"cities": ["Ciudad del Este"]}}
    llm = ScriptedLLM(search, {"intent": "descartar", "posicion": 1}, search)
    service = make_service(llm, maps, redis)
    first = await talk(service, session, tenant, "qué tenés en CDE")
    top = codes(first.text)[0]

    gone = await talk(service, session, tenant, "la primera no me gusta")
    again = await talk(service, session, tenant, "a ver de nuevo CDE")

    assert gone.plan == "descartada" and f"({top})" in gone.text
    assert top not in codes(again.text) and len(codes(again.text)) == 1


async def test_which_one_remembers_what_it_was_for(session, tenant, maps, redis):
    """ "Mandame fotos" with two listings shown -> "¿De cuál?" -> "2": photos of the second, not its details."""
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"neighborhoods": ["Paraná Country Club"]}}, {"intent": "fotos"})
    service = make_service(llm, maps, redis)
    listed = await talk(service, session, tenant, "el country")
    which = await talk(service, session, tenant, "mandame fotos")

    second = await talk(service, session, tenant, "2")

    assert which.plan == "elegir_propiedad" and len(llm.calls) == 2
    assert second.intent == "fotos" and second.plan == "sin_fotos"  # no photo files in the tests
    assert f"({codes(listed.text)[1]})" in second.text


# ---------- Sizes, bathrooms, amenities, currencies ----------

async def test_land_size_bathrooms_and_amenities_in_other_words(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    session.add_all([
        Property(tenant_id=tenant.id, reference_code="DEMO-020", slug="d20", title="Casa grande", operation="venta",
                 status="disponible", property_type="casa", price=300_000, currency="USD", city="Luque", bathrooms=3,
                 land_area_m2=800, amenities=["Piscina climatizada", "cochera opcional"]),
        Property(tenant_id=tenant.id, reference_code="DEMO-021", slug="d21", title="Casa chica", operation="venta",
                 status="disponible", property_type="casa", price=200_000, currency="USD", city="Luque", bathrooms=1,
                 land_area_m2=300, amenities=["piscina"], parking_spaces=1),
    ])
    await session.commit()
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Luque"], "min_land_m2": 500, "min_bathrooms": 2,
                                                       "must_have": ["pileta", "garage"]}},
                      {"intent": "buscar", "quitar": ["superficie", "banos"]})
    service = make_service(llm, maps, redis)

    strict = await talk(service, session, tenant, "casa en Luque, terreno de 500 m2, 2 baños, con pileta y garage")
    relaxed = await talk(service, session, tenant, "el tamaño y los baños no importan")

    assert codes(strict.text) == ["DEMO-020"]
    assert "con 2 baños o más, con terreno de 500 m² o más, con pileta y garage" in strict.text
    assert sorted(codes(relaxed.text)) == ["DEMO-020", "DEMO-021"]  # DEMO-021 has a parking space, no "cochera" word


async def test_a_budget_in_guaranies_for_listings_in_dollars_asks_for_dollars(session, tenant, maps, redis):
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"],
                                                       "max_price": 1_000_000_000, "currency": "PYG"}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "casa hasta 1000 millones")
    assert result.plan == "otra_moneda"
    assert "Las que coinciden con lo demás están publicadas en dólares (6 opciones)" in result.text


async def test_with_an_exchange_rate_a_budget_in_guaranies_also_finds_dollar_listings(session, tenant, maps, redis,
                                                                                     monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "usd_to_pyg", 8000)
    await seed_inventory(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"],
                                                       "max_price": 1_000_000_000, "currency": "PYG"}})
    result = await talk(make_service(llm, maps, redis), session, tenant, "casa hasta 1000 millones")
    assert codes(result.text) == ["DEMO-005"]  # USD 120.000 = Gs. 960.000.000
    assert "hasta Gs. 1.000.000.000 (unos USD 125.000)" in result.text
