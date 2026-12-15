import unicodedata
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Text, and_, case, cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.schemas import NearPlace, SearchFilters
from ..core.config import settings
from ..models import Property, PropertyInterest
from .google_maps import GoogleMapsClient, PlaceMatch

# Places whose Google viewport is wider than this (lakes, parks, neighborhoods, cities) are treated
# as areas: distance is measured to the edge of their bounding box, not to their center point.
AREA_MIN_DIAGONAL_M = 1500

KIND_LABELS = {
    "lago": "lago", "rio": "río", "arroyo": "arroyo", "parque": "parque", "playa": "playa", "escuela": "escuela",
    "universidad": "universidad", "hospital": "hospital", "shopping": "shopping", "supermercado": "supermercado",
    "avenida": "avenida",
}


def fold(text: str) -> str:
    """Lowercase and strip accents, matching Postgres lower(unaccent(...)) for Spanish text."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char)).strip()


# "Barrio cerrado" or "country" said in general, not one by name: every neighborhood named like one matches.
GATED = {"barrio cerrado", "barrios cerrados", "barrio privado", "barrios privados", "country", "countries", "countrys",
         "country club", "countries clubs", "condominio", "condominios"}
GATED_PARTS = ["country", "barrio cerrado", "barrio privado", "condominio", "golf"]
# Regions clients name instead of a city (departments of Paraguay, and Asunción with its metropolitan area). The
# matching is on the city of the listing; "el interior" is told to the AI as "fuera de Gran Asunción".
REGIONS = {
    "gran asuncion": ["Asunción", "Lambaré", "Fernando de la Mora", "San Lorenzo", "Luque", "Mariano Roque Alonso",
                      "Limpio", "Villa Elisa", "Ñemby", "San Antonio", "Capiatá"],
    "central": ["Areguá", "Capiatá", "Fernando de la Mora", "Guarambaré", "Itá", "Itauguá", "J. Augusto Saldívar",
                "Lambaré", "Limpio", "Luque", "Mariano Roque Alonso", "Nueva Italia", "Ñemby", "San Antonio",
                "San Lorenzo", "Villa Elisa", "Villeta", "Ypacaraí", "Ypané"],
    "cordillera": ["Caacupé", "San Bernardino", "Altos", "Atyrá", "Tobatí", "Piribebuy", "Emboscada", "Eusebio Ayala",
                   "Arroyos y Esteros", "Caraguatay", "Itacurubí de la Cordillera", "Valenzuela", "Isla Pucú"],
    "alto parana": ["Ciudad del Este", "Hernandarias", "Presidente Franco", "Minga Guazú", "Santa Rita", "Los Cedrales",
                    "Itakyry", "Juan León Mallorquín", "Naranjal", "Yguazú", "Minga Porá", "Santa Rosa del Monday"],
    "itapua": ["Encarnación", "Cambyretá", "Capitán Miranda", "Hohenau", "Obligado", "Bella Vista", "Coronel Bogado",
               "Trinidad", "Jesús", "Carmen del Paraná", "San Pedro del Paraná", "Fram", "Natalio", "Edelira"],
}
REGION_ALIASES = {"departamento central": "central", "dpto central": "central", "asuncion y alrededores": "gran asuncion",
                  "area metropolitana": "gran asuncion", "alto parana": "alto parana", "itapua": "itapua"}


def zone_parts(name: str, cities: bool = True) -> list[str]:
    """What a zone the client named matches, folded: the name itself, every gated community for "barrio cerrado", and
    (when matching cities) every city of a region for "Central" or "Gran Asunción"."""
    folded = fold(name)
    if folded in GATED:
        return list(GATED_PARTS)
    region = REGIONS.get(REGION_ALIASES.get(folded, folded))
    if region:
        return [fold(city) for city in region] if cities else []
    return [folded] if folded else []


def zone_matches(name: str, value: str | None, cities: bool = True) -> bool:
    """Same rule as the search: the listing's city or neighborhood `value` contains one of the zone's parts."""
    return bool(value) and any(part in fold(value) for part in zone_parts(name, cities))


@dataclass(frozen=True)
class ResolvedPlace:
    request: NearPlace
    match: PlaceMatch

    @property
    def is_area(self) -> bool:
        return self.match.bounds is not None and self.match.bounds.diagonal_m() >= AREA_MIN_DIAGONAL_M


@dataclass(frozen=True)
class UnresolvedPlace:
    request: NearPlace
    reason: str  # "generic_place_not_supported" | "not_found"


@dataclass(frozen=True)
class PropertyMatch:
    property: Property
    distances_m: list[int]


def place_query(request: NearPlace) -> str:
    name = request.name or ""
    label = KIND_LABELS.get(request.kind)
    if label and fold(label) not in fold(name):
        return f"{label} {name}"
    return name


async def resolve_places(maps: GoogleMapsClient, near: list[NearPlace]) -> tuple[list[ResolvedPlace], list[UnresolvedPlace]]:
    resolved: list[ResolvedPlace] = []
    unresolved: list[UnresolvedPlace] = []
    for request in near:
        if not request.name:
            unresolved.append(UnresolvedPlace(request, "generic_place_not_supported"))
            continue
        matches = await maps.find_place(place_query(request), limit=1)
        if matches:
            resolved.append(ResolvedPlace(request, matches[0]))
        else:
            unresolved.append(UnresolvedPlace(request, "not_found"))
    return resolved, unresolved


def _target(place: ResolvedPlace):
    if place.is_area:
        b = place.match.bounds
        return func.geography(func.ST_MakeEnvelope(b.west, b.south, b.east, b.north, 4326))
    return func.geography(func.ST_SetSRID(func.ST_MakePoint(place.match.longitude, place.match.latitude), 4326))


# Words clients use for an amenity -> the words listings use for it. Matching is by part of the word, so "cochera"
# also finds "cochera opcional" and "quincho" finds "quincho cubierto". The first key found in the client's word wins.
AMENITY_WORDS = {
    "pileta": ["piscina", "pileta"], "piscina": ["piscina", "pileta"], "alberca": ["piscina", "pileta"],
    "cochera": ["cochera", "garage", "garaje", "estacionamiento"], "garage": ["cochera", "garage", "garaje"],
    "garaje": ["cochera", "garage", "garaje"], "estacionamiento": ["cochera", "garage", "estacionamiento"],
    "parking": ["cochera", "garage", "estacionamiento"],
    "parrilla": ["parrilla", "quincho", "asador"], "asador": ["parrilla", "quincho", "asador"],
    "amueblado": ["amoblado", "amueblado"], "amoblado": ["amoblado", "amueblado"], "muebles": ["amoblado", "amueblado"],
    "aire": ["aire acondicionado", "split", "a/a"], "split": ["aire acondicionado", "split", "a/a"],
    "gym": ["gimnasio"], "gimnasio": ["gimnasio"], "jardin": ["jardin", "patio"],
    "perro": ["mascota"], "gato": ["mascota"], "mascota": ["mascota"],
    "seguridad": ["seguridad", "guardia", "porteria", "vigilancia"],
    "balcon": ["balcon", "sacada", "varanda"], "sacada": ["balcon", "sacada", "varanda"],
    "varanda": ["balcon", "sacada", "varanda"], "terraza": ["terraza", "balcon"],
    "churrasq": ["parrilla", "quincho", "churrasquera"], "gourmet": ["quincho", "gourmet"],
    "vaga": ["cochera", "garage", "garaje", "estacionamiento"], "garagem": ["cochera", "garage", "garaje", "estacionamiento"],
    "mobiliad": ["amoblado", "amueblado"], "academia": ["gimnasio"], "salao de festas": ["sum", "salon de eventos"],
    "sum": ["sum", "salon de usos multiples", "salon de eventos"],
    "penthouse": ["penthouse", "cobertura"], "cobertura": ["penthouse", "cobertura"], "loft": ["loft"],
}
# Kinds of unit an agency writes in the title rather than in the amenities ("Penthouse en Villa Morra").
IN_TITLE = {"penthouse", "loft"}


def _amenity_condition(wanted: str):
    """One amenity, in the amenities list (accents and case ignored) or in the column that says it. Null-safe, so
    "sin X" (negated) keeps the listings that do not say."""
    word = fold(wanted)
    words = next((alternatives for key, alternatives in AMENITY_WORDS.items() if key in word), [word] if word else [])
    if not words:
        return None
    listed = func.lower(func.unaccent(cast(cast(Property.amenities, JSONB), Text)))
    clauses = [listed.contains(fold(alternative), autoescape=True) for alternative in words]
    if words[0].startswith("amoblad"):
        clauses.append(Property.furnished.is_(True))
    if words[0].startswith("mascota"):
        clauses.append(Property.pets_allowed.is_(True))
    if words[0].startswith("cochera"):
        clauses.append(func.coalesce(Property.parking_spaces, 0) > 0)
    if words[0] in IN_TITLE:
        title = func.lower(func.unaccent(Property.title))
        clauses += [title.contains(fold(alternative), autoescape=True) for alternative in words]
    return or_(*clauses)


def _contains_any(column, names: list[str], cities: bool = True):
    """Part of the name is enough: short forms ("san ber", "asun") and partial names ("country club" for
    "Paraná Country Club", seen live) still match. Accents and case are ignored; an empty column never matches.
    `cities`: the column holds cities, so a region ("Central") stands for its cities."""
    parts = [part for name in names for part in zone_parts(name, cities)]
    if not parts:
        return None
    folded = func.lower(func.unaccent(func.coalesce(column, "")))
    return or_(*(folded.contains(part, autoescape=True) for part in parts))


def filter_conditions(tenant_id: UUID, filters: SearchFilters, lead_id: UUID | None = None,
                      loose_zones: bool = False) -> list:
    """The WHERE of a search, shared by the listing search and the inventory summary. `loose_zones`: each zone name
    may be a city or a neighborhood (for when the AI filed "Villa Morra" as a city)."""
    conditions = [Property.tenant_id == tenant_id, Property.status == "disponible"]
    if filters.operation == "inversion":
        conditions.append(Property.operation == "venta")  # en pozo, and finished ones to buy and rent out
    elif filters.operation:
        # Buying to live in or renting: a listing en pozo cannot be lived in yet.
        conditions += [Property.operation == filters.operation, Property.stage == "terminada"]
    if filters.stage:
        conditions.append(Property.stage == filters.stage)
    if filters.property_types:
        conditions.append(Property.property_type.in_(filters.property_types))
    if filters.exclude_property_types:
        conditions.append(Property.property_type.not_in(filters.exclude_property_types))
    for column, names in ((Property.city, filters.cities), (Property.neighborhood, filters.neighborhoods)):
        columns = (Property.city, Property.neighborhood) if loose_zones else (column,)
        clauses = [clause for clause in (_contains_any(c, names, cities=c is Property.city) for c in columns)
                   if clause is not None]
        if clauses:
            conditions.append(or_(*clauses))
    for column in (Property.city, Property.neighborhood):
        excluded = _contains_any(column, filters.exclude_zones, cities=column is Property.city)
        if excluded is not None:
            conditions.append(~excluded)
    if filters.min_price is not None or filters.max_price is not None:
        currencies = ("USD", "PYG") if settings.usd_to_pyg > 0 else (filters.currency,)
        conditions.append(or_(*(_price_condition(filters, currency) for currency in currencies)))
    if filters.min_bedrooms is not None:
        conditions.append(Property.bedrooms >= filters.min_bedrooms)
    if filters.max_bedrooms is not None:
        # A monoambiente without the bedrooms filled in is still a candidate (the agency may not have written 0).
        conditions.append(or_(Property.bedrooms <= filters.max_bedrooms, Property.bedrooms.is_(None)))
    if filters.min_bathrooms is not None:
        conditions.append(Property.bathrooms >= filters.min_bathrooms)
    if filters.min_built_m2 is not None:
        conditions.append(Property.built_area_m2 >= filters.min_built_m2)
    if filters.min_land_m2 is not None:
        conditions.append(Property.land_area_m2 >= filters.min_land_m2)
    for wanted in filters.must_have:
        if (condition := _amenity_condition(wanted)) is not None:
            conditions.append(condition)
    for unwanted in filters.must_not_have:
        if (condition := _amenity_condition(unwanted)) is not None:
            conditions.append(~condition)
    if lead_id:
        discarded = exists().where(PropertyInterest.lead_id == lead_id, PropertyInterest.property_id == Property.id,
                                   PropertyInterest.status == "descartada")
        conditions.append(~discarded)
    return conditions


def in_currency(amount: int, given: str, wanted: str) -> float:
    """A budget in the client's currency, in the listing's currency (settings.usd_to_pyg guaraníes per dollar)."""
    if given == wanted:
        return amount
    return amount * settings.usd_to_pyg if given == "USD" else amount / settings.usd_to_pyg


def _price_condition(filters: SearchFilters, currency: str):
    conditions = [Property.currency == currency]
    if filters.min_price is not None:
        conditions.append(Property.price >= in_currency(filters.min_price, filters.currency, currency))
    if filters.max_price is not None:
        limit = in_currency(filters.max_price, filters.currency, currency)
        conditions.append(Property.price < limit if filters.below_price else Property.price <= limit)
    return and_(*conditions)


def _near(places: list[ResolvedPlace]) -> tuple[list, list]:
    """Conditions and distance columns for the named places: within each place's distance."""
    conditions, distances = [], []
    for place in places:
        target = _target(place)
        conditions.append(func.ST_DWithin(Property.location, target, place.request.max_distance_m))
        distances.append(func.ST_Distance(Property.location, target))
    return conditions, distances


def _order(sort: str | None, distances: list) -> list:
    # Prices in USD and guaraníes are not comparable: each currency is ordered on its own, dollars first.
    by_price = {"precio_menor": [Property.currency.desc(), Property.price.asc()],
                "precio_mayor": [Property.currency.desc(), Property.price.desc()],
                "mas_grande": [func.coalesce(Property.built_area_m2, Property.land_area_m2).desc().nulls_last()],
                "mas_dormitorios": [Property.bedrooms.desc().nulls_last()]}
    newest = [Property.published_at.desc().nulls_last(), Property.created_at.desc()]
    if sort in by_price:
        return [*by_price[sort], *distances[:1], *newest, Property.id]
    if distances and sort != "recientes":
        return [distances[0], Property.id]
    return [*newest, Property.id]


@dataclass(frozen=True)
class SearchPage:
    matches: list[PropertyMatch]
    total: int  # how many listings match in all, not only the ones returned


async def search_properties(session: AsyncSession, tenant_id: UUID, filters: SearchFilters, places: list[ResolvedPlace],
                            lead_id: UUID | None = None, limit: int = 10, loose_zones: bool = False) -> SearchPage:
    near_conditions, distances = _near(places)
    total = func.count().over()  # computed before LIMIT: the real number of matches
    stmt = (select(Property, total, *distances)
            .where(*filter_conditions(tenant_id, filters, lead_id, loose_zones), *near_conditions)
            .order_by(*_order(filters.sort, distances)).limit(limit))
    rows = (await session.execute(stmt)).all()
    return SearchPage([PropertyMatch(row[0], [round(value) for value in row[2:]]) for row in rows],
                      rows[0][1] if rows else 0)


async def count_properties(session: AsyncSession, tenant_id: UUID, filters: SearchFilters, places: list[ResolvedPlace],
                           lead_id: UUID | None = None, loose_zones: bool = False, currency: str | None = None) -> int:
    near_conditions, _ = _near(places)
    priced = [Property.currency == currency] if currency else []
    return await session.scalar(select(func.count()).select_from(Property).where(
        *filter_conditions(tenant_id, filters, lead_id, loose_zones), *near_conditions, *priced)) or 0


async def count_options(session: AsyncSession, tenant_id: UUID, filters: SearchFilters, places: list[ResolvedPlace],
                        lead_id: UUID | None = None, loose_zones: bool = False) -> int:
    """How many results the matches make: a building's typologies count once (services/photo_sets.py)."""
    near_conditions, _ = _near(places)
    one = func.coalesce(Property.project_id, Property.id)
    return await session.scalar(select(func.count(func.distinct(one))).select_from(Property).where(
        *filter_conditions(tenant_id, filters, lead_id, loose_zones), *near_conditions)) or 0


# What a listing is offered as: its operation, or "en_pozo" (only for investors) when it is not built yet.
MARKET = case((Property.stage == "en_pozo", "en_pozo"), else_=Property.operation)


@dataclass(frozen=True)
class InventoryRow:
    """How many available listings share a city, neighborhood, type, market (operation or en_pozo) and currency, and
    their prices."""

    city: str
    neighborhood: str | None
    property_type: str
    operation: str
    currency: str
    count: int
    min_price: int
    max_price: int


async def summarize_properties(session: AsyncSession, tenant_id: UUID, filters: SearchFilters,
                               places: list[ResolvedPlace], lead_id: UUID | None = None,
                               loose_zones: bool = False) -> list[InventoryRow]:
    """The whole inventory that matches a search in one grouped query (an overview, without listing each one)."""
    near_conditions, _ = _near(places)
    columns = (Property.city, Property.neighborhood, Property.property_type, MARKET, Property.currency)
    stmt = (select(*columns, func.count(), func.min(Property.price), func.max(Property.price))
            .where(*filter_conditions(tenant_id, filters, lead_id, loose_zones), *near_conditions).group_by(*columns))
    return [InventoryRow(*row) for row in (await session.execute(stmt)).all()]


async def zone_names(session: AsyncSession, tenant_id: UUID) -> dict[str, list[str]]:
    """Cities with available listings and their neighborhoods: {"Hernandarias": ["Paraná Country Club"], ...}."""
    rows = await session.execute(select(Property.city, Property.neighborhood).distinct()
                                 .where(Property.tenant_id == tenant_id, Property.status == "disponible"))
    zones: dict[str, set[str]] = {}
    for city, neighborhood in rows:
        zones.setdefault(city, set())
        if neighborhood:
            zones[city].add(neighborhood)
    return {city: sorted(zones[city]) for city in sorted(zones)}
