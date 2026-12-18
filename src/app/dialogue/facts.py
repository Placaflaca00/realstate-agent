"""Every fact the bot says comes from here: SQL queries run on each turn. Nothing is taken from the AI's memory of the
chat, so a price, an availability or a listing is always what the database says right now."""
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.schemas import SearchFilters
from ..core.config import settings
from ..core.language import language, pick
from ..models import Lead, LeadSearchCriteria, Property, PropertyInterest, Visit
from ..services.google_maps import GoogleMapsClient, MapsError, MapsUnavailable
from ..services.property_search import (
    InventoryRow,
    PropertyMatch,
    ResolvedPlace,
    SearchPage,
    count_options,
    count_properties,
    fold,
    resolve_places,
    search_properties,
    summarize_properties,
    zone_matches,
)
from ..services.public_location import rounded_distance
from ..services.scheduling import human
from ..services.units import for_sale, from_price, money, project_facts, project_of, units_left, units_of
from ..services.units import summary as units_summary
from ..services.units import today as agency_today

logger = logging.getLogger(__name__)

WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
WEEKDAYS_PT = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")
MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre")
MONTHS_PT = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
             "novembro", "dezembro")
MAX_LISTED = 30  # codes kept from one search ("ver más" pages through them); the total is counted apart
# What each unit of a building has inside, not the building: left out of the building's amenities.
UNIT_AMENITIES = {"balcon", "placard", "lavadero", "vestidor", "dependencia", "cocina", "parrilla", "terraza propia"}
# Codes as clients type them: "PROP-002", "prop 2", "Prop002", "demo-5".
CODE_IN_TEXT = re.compile(r"\b(prop|demo)[\s\-_]*0*(\d{1,4})\b", re.IGNORECASE)


def normalize_code(value: str | None) -> str | None:
    if not value:
        return None
    match = CODE_IN_TEXT.search(value)
    if match:
        return f"{match.group(1).upper()}-{int(match.group(2)):03d}"
    return value.strip().upper() or None


def code_in_text(text: str) -> str | None:
    match = CODE_IN_TEXT.search(text)
    return f"{match.group(1).upper()}-{int(match.group(2)):03d}" if match else None


def format_price(price: int, currency: str, operation: str) -> str:
    amount = f"{price:,}".replace(",", ".")
    value = f"Gs. {amount}" if currency == "PYG" else f"USD {amount}"
    return value if operation == "venta" else value + pick(" / mes", " / mês")


def month_year(day: date | None) -> str | None:
    """ "diciembre de 2029" (the delivery of a building en pozo is told by month)."""
    if day is None:
        return None
    return f"{(MONTHS_PT if language() == 'pt' else MONTHS)[day.month - 1]} de {day.year}"


def format_area(m2: float | None) -> str | None:
    if not m2:
        return None
    if m2 >= 10_000:  # big plots are talked about in hectares
        return f"{m2 / 10_000:.1f}".rstrip("0").rstrip(".").replace(".", ",") + " ha"
    text = f"{m2:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")  # 1411.73 -> 1.411,73
    return text.rstrip("0").rstrip(",") + " m²"


def describe_distance(place: str, meters: int, is_area: bool) -> str:
    # Inside a big place's bounding box the distance is 0 but the house is not "on the lake".
    if is_area and meters == 0:
        return pick("en la zona de {place}", "na região de {place}").format(place=place)
    return f"{rounded_distance(meters)} de {place}"


def card(prop: Property, distances: list[str] | None = None) -> dict:
    """What a client may know about an available listing (never the exact location)."""
    data = {
        "codigo": prop.reference_code, "titulo": prop.title, "operacion": prop.operation, "tipo": prop.property_type,
        "precio": from_price(prop) or format_price(prop.price, prop.currency, prop.operation),
        "dormitorios": prop.bedrooms, "banos": prop.bathrooms,
        "construido": format_area(prop.built_area_m2), "terreno": format_area(prop.land_area_m2),
        "ciudad": prop.city, "barrio": prop.neighborhood, "referencia_ubicacion": prop.location_reference,
        "comodidades": prop.amenities or [], "distancias": distances or [],
    }
    if prop.stage == "en_pozo":
        data["en_pozo"] = True  # not built yet: sold to investors, delivered in `entrega`
        data["entrega"] = month_year(prop.delivery_date)
    if units_of(prop):  # a typology of a project: how many of its units are left
        data["unidades_disponibles"] = units_left(prop)
        data["proyecto"] = project_of(prop).name if project_of(prop) else None
    return {key: value for key, value in data.items() if value not in (None, "", [])}


def details(prop: Property, siblings: list[Property] | None = None) -> dict:
    """Everything a client may know about one listing. `siblings`: the project's other typologies still for sale."""
    data = card(prop)
    data["descripcion"] = prop.description or ""
    data |= project_facts(prop)
    if units := units_summary(prop, agency_today()):
        data["unidades"] = units
    if siblings:
        data["mismo_edificio"] = [f"{other.typology or other.title} ({other.reference_code})" for other in siblings]
        data["otras_tipologias"] = [f"{other.title} ({other.reference_code}): "
                                    f"{from_price(other) or format_price(other.price, other.currency, other.operation)}"
                                    for other in siblings]
    if prop.monthly_expenses:
        data["expensas"] = format_price(prop.monthly_expenses, prop.currency, "alquiler")
    data["amoblado"], data["mascotas"] = prop.furnished, prop.pets_allowed
    if prop.show_exact_address and prop.address:
        data["direccion"] = prop.address
    return {key: value for key, value in data.items() if value not in (None, "", [])}


def area_span(areas: list[float | None]) -> str | None:
    """ "45 a 110 m²" """
    sizes = sorted(a for a in areas if a)
    if not sizes:
        return None
    low, high = format_area(sizes[0]), format_area(sizes[-1])
    if low == high:
        return low
    return f"{low.removesuffix(' m²')} a {high}" if low.endswith(" m²") and high.endswith(" m²") else f"{low} a {high}"


def lowest_price(prop: Property) -> int:
    selling = for_sale(prop)
    return min(unit.price for unit in selling) if selling else prop.price


def building(props: list[Property], distances: list[str] | None = None, wanted: list[str] = ()) -> dict:
    """What a client may know about a building at a glance, from its typologies (`props`). What all of them have is
    the building's (its pool, its gym), but not what is inside each unit. `wanted`: amenities the client asked for,
    said first."""
    first, project = props[0], project_of(props[0])
    currencies = [p.currency for p in props]
    currency = max(set(currencies), key=currencies.count)
    shared = [a for a in first.amenities or [] if "aparte" not in a and fold(a) not in UNIT_AMENITIES
              and all(a in (p.amenities or []) for p in props)]
    asked = [fold(w) for w in wanted]
    shared.sort(key=lambda a: not any(w in fold(a) or fold(a) in w for w in asked))
    deliveries = [p.delivery_date for p in props if p.delivery_date]
    several = len(props) > 1 or len({unit.price for unit in for_sale(first)}) > 1
    data = {
        "edificio": project.name if project else first.title, "desarrolladora": project.developer if project else None,
        "tipologias": len(props), "tipos": list(dict.fromkeys(p.property_type for p in props)),
        "dormitorios": sorted({p.bedrooms for p in props if p.bedrooms is not None and p.property_type != "oficina"}),
        "superficies": area_span([p.built_area_m2 for p in props]),
        "precio": pick("desde {price}", "a partir de {price}").format(
            price=money(min(lowest_price(p) for p in props if p.currency == currency), currency))
        if several else format_price(first.price, first.currency, first.operation),
        "ciudad": first.city, "barrio": first.neighborhood, "referencia_ubicacion": first.location_reference,
        "comodidades": shared, "distancias": distances or [], "codigos": [p.reference_code for p in props],
    }
    if any(p.stage == "en_pozo" for p in props):
        data["en_pozo"], data["entrega"] = True, month_year(min(deliveries)) if deliveries else None
    if any(units_of(p) for p in props):
        left = [units_left(p) for p in props]
        data["unidades_disponibles"] = None if None in left else sum(left)
    if first.show_exact_address and first.address:
        data["direccion"] = first.address
    if project and project.construction:
        data["obra"] = project.construction
    if project and project.payment_plan:
        data["plan_de_pago"] = project.payment_plan
    return {key: value for key, value in data.items() if value not in (None, "", [])}


@dataclass(frozen=True)
class Pin:
    """A place on the map, sent as a map pin (Telegram: a venue; WhatsApp: a location message)."""

    latitude: float
    longitude: float
    name: str
    address: str


def pin(props: list[Property], name: str) -> Pin | None:
    """Where a building (or a listing) is: its exact point when the agency shows its address, else its public point
    (shifted, services/public_location.py). Always the same listing's point, so the shifted points of a building's
    typologies are never sent side by side."""
    located = sorted((p for p in props if p.latitude is not None), key=lambda p: p.reference_code)
    if not located:
        return None
    first = located[0]
    place = ", ".join(part for part in (first.neighborhood, first.city) if part)
    if first.show_exact_address and first.address:
        rest = [part for part in (first.neighborhood, first.city) if part and fold(part) not in fold(first.address)]
        return Pin(first.latitude, first.longitude, name, ", ".join([first.address, *rest]))
    if first.public_latitude is None:
        return None
    return Pin(first.public_latitude, first.public_longitude, name,
               pick("Zona aproximada: {place}", "Região aproximada: {place}").format(
                   place=first.location_reference or place))


async def siblings_of(session: AsyncSession, prop: Property) -> list[Property]:
    """The other typologies of the same project that are still for sale."""
    if prop.project_id is None:
        return []
    return list(await session.scalars(select(Property).where(
        Property.project_id == prop.project_id, Property.id != prop.id, Property.status == "disponible")
        .order_by(Property.price)))


async def find_property(session: AsyncSession, tenant_id: UUID, code: str | None) -> Property | None:
    code = normalize_code(code)
    if not code:
        return None
    return await session.scalar(select(Property).where(Property.tenant_id == tenant_id,
                                                       func.upper(Property.reference_code) == code))


async def properties_by_code(session: AsyncSession, tenant_id: UUID, codes: list[str]) -> list[Property]:
    """In the given order, only the ones still available."""
    rows = {p.reference_code: p for p in await session.scalars(select(Property).where(
        Property.tenant_id == tenant_id, Property.reference_code.in_(codes), Property.status == "disponible"))}
    return [rows[code] for code in codes if code in rows]


@dataclass
class SearchOutcome:
    found: list[Property] = field(default_factory=list)
    total: int = 0  # every listing that matches, not only the ones kept in `found`
    options: int = 0  # the results they make: a building's typologies count once
    excluded: int = 0  # listings that would match but are in a zone or of a type the client does not want
    other_currency: int = 0  # listings that match except that their price is in the other currency (no rate set)
    en_pozo: int = 0  # a search to buy: listings en pozo that match too (offered to invest, not shown as for sale)
    only_en_pozo: bool = False  # a search to buy that only matches listings en pozo: `found` are those
    relaxed: list[tuple[str, int]] = field(default_factory=list)  # nothing found: ("precio", 4) = 4 without the budget
    alternatives: list[Property] = field(default_factory=list)  # same area, other criteria relaxed
    distances: dict[str, list[str]] = field(default_factory=dict)  # code -> ["a unos 500 m de Lago Ypacaraí"]
    generic_places: list[str] = field(default_factory=list)  # "cerca de un lago" without a name
    places_not_found: list[str] = field(default_factory=list)
    maps_error: bool = False


@dataclass
class OverviewGroup:
    """One line of an overview: a zone, a type or an operation, with the inventory rows it adds up."""

    key: str  # city or neighborhood name, property type, or operation
    rows: list[InventoryRow]
    details: list[str] = field(default_factory=list)  # neighborhoods inside a city, most listings first
    choice: dict | None = None  # the zone a client picking this line asks for: {"cities": [...], "neighborhoods": [...]}

    @property
    def count(self) -> int:
        return sum(row.count for row in self.rows)


@dataclass
class Overview(SearchOutcome):
    """What the agency has for a search, grouped, from one aggregate query: the bot can say where the listings are
    and what they cost without showing them one by one."""

    by: str = "zona"
    groups: list[OverviewGroup] = field(default_factory=list)


def has_criteria(filters: SearchFilters | None) -> bool:
    # An order alone is a search too: "¿cuál es la más barata que tenés?" lists everything, cheapest first.
    return bool(filters and (has_location(filters) or has_extra_criteria(filters) or has_exclusions(filters)
                             or filters.sort))


def has_location(filters: SearchFilters) -> bool:
    return bool(filters.cities or filters.neighborhoods or filters.near)


def has_exclusions(filters: SearchFilters) -> bool:
    return bool(filters.exclude_zones or filters.exclude_property_types)


PRICE_FIELDS = ("min_price", "max_price", "below_price")
RELAXABLE = {"operation": None, "stage": None, "property_types": [], "min_price": None, "max_price": None,
             "below_price": False, "min_bedrooms": None, "max_bedrooms": None, "min_bathrooms": None,
             "min_built_m2": None, "min_land_m2": None, "must_have": [], "must_not_have": []}


def has_extra_criteria(filters: SearchFilters) -> bool:
    """Criteria other than the zone, that can be relaxed to offer alternatives in the same area."""
    return any(getattr(filters, name) not in (None, [], False) for name in RELAXABLE)


def without_exclusions(filters: SearchFilters) -> SearchFilters:
    return filters.model_copy(update={"exclude_zones": [], "exclude_property_types": []})


def avoided_zone(prop: Property, filters: SearchFilters | None) -> str | None:
    """The zone of this listing that the client said they do not want ("Paraná Country Club"), if any. Same matching
    as the search: part of the name, accents and case ignored."""
    for zone in (filters.exclude_zones if filters else []):
        if zone_matches(zone, prop.neighborhood, cities=False):
            return prop.neighborhood
        if zone_matches(zone, prop.city):
            return prop.city
    return None


async def _places(maps: GoogleMapsClient, filters: SearchFilters, outcome: SearchOutcome) -> list[ResolvedPlace] | None:
    """The named places of a search, found on the map. None when the search cannot run; `outcome` says why."""
    named = [place for place in filters.near if place.name]
    outcome.generic_places = [place.kind for place in filters.near if not place.name]
    if outcome.generic_places:
        return None
    try:
        resolved, unresolved = await resolve_places(maps, named) if named else ([], [])
    except (MapsError, MapsUnavailable):
        logger.exception("Place lookup failed")
        outcome.maps_error = True
        return None
    outcome.places_not_found = [u.request.name for u in unresolved if u.request.name]
    return None if outcome.places_not_found else resolved


async def search(session: AsyncSession, maps: GoogleMapsClient, tenant_id: UUID, lead_id: UUID | None,
                 filters: SearchFilters) -> SearchOutcome:
    outcome = SearchOutcome()
    resolved = await _places(maps, filters, outcome)
    if resolved is None:
        return outcome

    async def run(variant: SearchFilters) -> tuple[SearchPage, bool]:
        page = await search_properties(session, tenant_id, variant, resolved, lead_id, MAX_LISTED)
        if page.matches or not (variant.cities or variant.neighborhoods):
            return page, False
        # The AI may file a neighborhood as a city or the other way round ("Villa Morra" as a city): the same names,
        # matched against either column.
        return await search_properties(session, tenant_id, variant, resolved, lead_id, MAX_LISTED, loose_zones=True), True

    used = filters
    page, loose = await run(used)
    if not page.matches and resolved and (filters.cities or filters.neighborhoods):
        # A named place is more precise than a city the client (or the AI) guessed for it ("Paraná Country Club" is
        # in Hernandarias, not Ciudad del Este): search around the place alone.
        used = filters.model_copy(update={"cities": [], "neighborhoods": []})
        page, loose = await run(used)
    elif not page.matches and filters.cities and filters.neighborhoods:
        used = filters.model_copy(update={"cities": []})
        page, loose = await run(used)
    if not page.matches and used.operation == "venta" and not used.stage:
        # Nothing built matches a search to buy, but the same search en pozo may (an agency may only have buildings
        # under construction): those are shown, said to be en pozo, instead of relaxing the type or the rooms.
        en_pozo = used.model_copy(update={"operation": "inversion", "stage": "en_pozo"})
        pozo_page, pozo_loose = await run(en_pozo)
        if pozo_page.matches:
            used, page, loose, outcome.only_en_pozo = en_pozo, pozo_page, pozo_loose, True
    places = [(p.match.name, p.is_area) for p in resolved]
    if not page.matches and has_location(filters) and has_extra_criteria(filters):
        # Nothing matches everything: what exists in the same area (still outside the zones and types the client
        # does not want), instead of a dead end.
        # The budget is relaxed last: "algo más barato" must not get the expensive ones back as alternatives.
        alternatives = SearchPage([], 0)
        if filters.min_price is not None or filters.max_price is not None:
            alternatives, _ = await run(filters.model_copy(update={name: value for name, value in RELAXABLE.items()
                                                                   if name not in PRICE_FIELDS}))
        if not alternatives.matches:
            alternatives, _ = await run(filters.model_copy(update=RELAXABLE))
        outcome.alternatives = [m.property for m in alternatives.matches]
        _keep_distances(outcome, alternatives.matches, places)
    outcome.found, outcome.total = [m.property for m in page.matches], page.total
    outcome.options = len({p.project_id or p.id for p in outcome.found})
    if page.total > len(page.matches):  # more than were kept: counted in the database
        outcome.options = await count_options(session, tenant_id, used, resolved, lead_id, loose)
    _keep_distances(outcome, page.matches, places)
    if not page.matches and not outcome.alternatives:
        outcome.relaxed = await _relaxations(session, tenant_id, lead_id, used, resolved, loose)
    if used.max_price is not None or used.min_price is not None:
        # Without an exchange rate a budget in guaraníes only matches listings in guaraníes: count the ones in dollars
        # (or the other way round) so the client can be asked for the budget in that currency.
        other = "USD" if used.currency == "PYG" else "PYG"
        if settings.usd_to_pyg <= 0:
            outcome.other_currency = await count_properties(
                session, tenant_id, used.model_copy(update={"min_price": None, "max_price": None}), resolved, lead_id,
                loose, currency=other)
    if has_exclusions(used):
        everything = await count_properties(session, tenant_id, without_exclusions(used), resolved, lead_id, loose)
        outcome.excluded = max(everything - page.total, 0)
    if page.matches:
        outcome.en_pozo = await _also_en_pozo(session, tenant_id, lead_id, used, resolved, loose)
    return outcome


async def _also_en_pozo(session: AsyncSession, tenant_id: UUID, lead_id: UUID | None, filters: SearchFilters,
                        places: list[ResolvedPlace], loose: bool) -> int:
    """For a search to buy: how many listings en pozo match it too (worth telling: they are for investors)."""
    if filters.operation != "venta" or filters.stage:
        return 0
    return await count_properties(session, tenant_id, filters.model_copy(update={"operation": "inversion",
                                                                              "stage": "en_pozo"}),
                                  places, lead_id, loose)


async def overview(session: AsyncSession, maps: GoogleMapsClient, tenant_id: UUID, lead_id: UUID | None,
                   filters: SearchFilters, by: str) -> Overview:
    """The listings that match `filters`, grouped by zone, type or operation (`by`: zona | tipo | precio)."""
    outcome = Overview(by=by)
    resolved = await _places(maps, filters, outcome)
    if resolved is None:
        return outcome
    loose = False
    rows = await summarize_properties(session, tenant_id, filters, resolved, lead_id)
    if not rows and (filters.cities or filters.neighborhoods):
        loose = True
        rows = await summarize_properties(session, tenant_id, filters, resolved, lead_id, loose_zones=True)
    outcome.total = sum(row.count for row in rows)
    if has_exclusions(filters):
        everything = await count_properties(session, tenant_id, without_exclusions(filters), resolved, lead_id, loose)
        outcome.excluded = max(everything - outcome.total, 0)
    outcome.groups = _group(rows, by, filters)
    if rows:
        outcome.en_pozo = await _also_en_pozo(session, tenant_id, lead_id, filters, resolved, loose)
    return outcome


def _group(rows: list[InventoryRow], by: str, filters: SearchFilters) -> list[OverviewGroup]:
    groups: dict[str, OverviewGroup] = {}
    for row in rows:
        if by == "tipo":
            key, choice = row.property_type, None
        elif by == "precio":
            key, choice = row.operation, None
        elif filters.cities and not filters.neighborhoods:
            # "¿qué zonas tenés en Asunción?": its neighborhoods (listings without one are counted under the city).
            key = row.neighborhood or row.city
            choice = {"cities": [row.city], "neighborhoods": [row.neighborhood] if row.neighborhood else []}
        else:
            key, choice = row.city, {"cities": [row.city], "neighborhoods": []}
        group = groups.setdefault(key, OverviewGroup(key, [], choice=choice))
        group.rows.append(row)
    for group in groups.values():
        if by == "zona" and group.choice and group.choice["neighborhoods"] == []:
            inside: dict[str, int] = {}
            for row in group.rows:
                if row.neighborhood and row.neighborhood != group.key:
                    inside[row.neighborhood] = inside.get(row.neighborhood, 0) + row.count
            group.details = sorted(inside, key=lambda name: (-inside[name], name))
    return sorted(groups.values(), key=lambda group: (-group.count, fold(group.key)))


# Criteria a client can drop one at a time, to say what changing it would give ("con otro presupuesto hay 4").
RELAX_GROUPS = {
    "precio": {"min_price": None, "max_price": None, "below_price": False},
    "tipo": {"property_types": []},
    "zona": {"cities": [], "neighborhoods": [], "near": []},
    "dormitorios": {"min_bedrooms": None, "max_bedrooms": None},
    "banos": {"min_bathrooms": None},
    "superficie": {"min_built_m2": None, "min_land_m2": None},
    "comodidades": {"must_have": [], "must_not_have": []},
}


async def _relaxations(session: AsyncSession, tenant_id: UUID, lead_id: UUID | None, filters: SearchFilters,
                       places: list[ResolvedPlace], loose: bool) -> list[tuple[str, int]]:
    found = []
    for name, update in RELAX_GROUPS.items():
        if all(getattr(filters, key) in (None, [], False) for key in update):
            continue  # the client did not ask for it
        count = await count_properties(session, tenant_id, filters.model_copy(update=update),
                                       [] if name == "zona" else places, lead_id, loose and name != "zona")
        if count:
            found.append((name, count))
    if filters.operation == "venta" and not filters.stage:
        # Buying finds only finished listings; the same search en pozo is worth telling (to invest, not to move in).
        count = await count_properties(session, tenant_id, filters.model_copy(update={"operation": "inversion",
                                                                                      "stage": "en_pozo"}),
                                       places, lead_id, loose)
        if count:
            found.append(("en_pozo", count))
    return sorted(found, key=lambda item: -item[1])


def round_price(value: float, currency: str) -> int:
    """A computed limit as a person would say it: USD to the thousand, guaraníes to the hundred thousand."""
    step = 100_000 if currency == "PYG" else 1_000
    return max(round(value / step) * step, step)


def similar_to(prop: Property, saved: SearchFilters | None) -> SearchFilters:
    """Like this listing: same operation and type, a price within 25%, any zone (still outside the ones ruled out). Like
    a listing en pozo: other listings en pozo."""
    pozo = prop.stage == "en_pozo"
    return SearchFilters(operation="inversion" if pozo else prop.operation, stage="en_pozo" if pozo else None,
                         property_types=[prop.property_type], currency=prop.currency,
                         min_price=round_price(prop.price * 0.75, prop.currency),
                         max_price=round_price(prop.price * 1.25, prop.currency),
                         exclude_zones=list(saved.exclude_zones) if saved else [])


def _keep_distances(outcome: SearchOutcome, matches: list[PropertyMatch], places: list[tuple[str, bool]]) -> None:
    for match in matches:
        if match.distances_m:
            outcome.distances[match.property.reference_code] = [
                describe_distance(name, meters, is_area) for (name, is_area), meters in zip(places, match.distances_m, strict=False)]


async def active_criteria(session: AsyncSession, lead: Lead) -> LeadSearchCriteria | None:
    return await session.scalar(select(LeadSearchCriteria).where(LeadSearchCriteria.lead_id == lead.id,
                                                                 LeadSearchCriteria.is_active.is_(True)))


def filters_from_criteria(criteria: LeadSearchCriteria | None) -> SearchFilters | None:
    if criteria is None:
        return None
    return SearchFilters(operation=criteria.operation, property_types=criteria.property_types or [],
                         cities=criteria.cities or [], neighborhoods=criteria.neighborhoods or [],
                         min_price=criteria.min_price, max_price=criteria.max_price, currency=criteria.currency or "USD",
                         min_bedrooms=criteria.min_bedrooms, max_bedrooms=criteria.max_bedrooms,
                         stage=criteria.stage, must_have=criteria.must_have or [],
                         min_bathrooms=criteria.min_bathrooms,
                         min_built_m2=int(criteria.min_built_area_m2) if criteria.min_built_area_m2 else None,
                         min_land_m2=int(criteria.min_land_area_m2) if criteria.min_land_area_m2 else None,
                         exclude_zones=criteria.excluded_zones or [],
                         exclude_property_types=criteria.excluded_property_types or [])


def similar_filters(photo: dict, saved: SearchFilters | None) -> SearchFilters:
    """Same kind of property as the client's photo, within what they already told us (operation, zone, budget)."""
    kind = photo.get("tipo")
    base = saved.model_copy(update={"min_bedrooms": None, "must_have": [], "near": []}) if saved else SearchFilters()
    return base.model_copy(update={"property_types": [kind] if kind else base.property_types})


async def returning_facts(session: AsyncSession, lead: Lead, now: datetime) -> dict:
    """What a client who comes back after a pause had going on, read from the database (not from the old chat)."""
    last = lead.last_contact_at.astimezone(now.tzinfo)
    days = (now.date() - last.date()).days
    if language() == "pt":
        when = ("hoje" if days == 0 else "ontem" if days == 1 else
                f"na {WEEKDAYS_PT[last.weekday()]} {last:%d/%m}" if days < 7 else f"há {days} dias")
    else:
        when = ("hoy" if days == 0 else "ayer" if days == 1 else
                f"el {WEEKDAYS[last.weekday()]} {last:%d/%m}" if days < 7 else f"hace {days} días")
    seen = await session.execute(
        select(Property.reference_code, Property.title, Property.status, PropertyInterest.status)
        .join(PropertyInterest, PropertyInterest.property_id == Property.id)
        .where(PropertyInterest.lead_id == lead.id, PropertyInterest.status != "descartada")
        .order_by(PropertyInterest.updated_at.desc()).limit(3))
    visits = await session.execute(
        select(Visit.starts_at, Visit.status, Property.reference_code, Property.title)
        .join(Property, Property.id == Visit.property_id)
        .where(Visit.lead_id == lead.id, Visit.starts_at >= now, Visit.status.in_(("solicitada", "confirmada")))
        .order_by(Visit.starts_at).limit(3))
    return {
        "ultima_vez": when,
        # `mirada`: they opened it (details, photos, the website), not only saw it in a list of results.
        "propiedades_vistas": [{"codigo": code, "titulo": title, "disponible": status == "disponible",
                                "mirada": interest == "vista"} for code, title, status, interest in seen],
        "visitas_pendientes": [{"codigo": code, "titulo": title, "cuando": human(start.astimezone(now.tzinfo)),
                                "confirmada": status == "confirmada"} for start, status, code, title in visits],
    }


def upcoming_days(now: datetime) -> dict[str, str]:
    """Next 7 days by name, e.g. {"mañana (lunes)": "2026-10-05", "sábado": "2026-10-10"}: models get weekday
    arithmetic wrong, so they are given the actual dates."""
    days = {}
    for offset in range(1, 8):
        day = now + timedelta(days=offset)
        name = WEEKDAYS[day.weekday()]
        days[f"mañana ({name})" if offset == 1 else name] = day.strftime("%Y-%m-%d")
    return days


def visit_rules() -> dict:
    days = sorted(int(day) for day in settings.visit_weekdays.split(",") if day.strip())
    names = WEEKDAYS_PT if language() == "pt" else WEEKDAYS
    span = f"{names[days[0]]} a {names[days[-1]]}" if days == list(range(days[0], days[-1] + 1)) else \
        ", ".join(names[day] for day in days)
    return {"dias": span, "desde": settings.visit_start_hour, "hasta": settings.visit_end_hour,
            "anticipacion_horas": settings.visit_min_notice_hours}
