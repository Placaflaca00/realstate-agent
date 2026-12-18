"""Building photos and photo sets.

A building (a project) has photos of its own: its facade, its pool, its amenities. They are kept once, on the project,
and each of its typologies shows them besides its own (its floor plan, its rooms). Each photo has its sets ("fachada",
"piscina", "plano"…): the code seeds them from what the vision model wrote about the photo, and the advisor corrects
them in the panel. So the bot picks photos by what they show, with code: "fotos de la piscina" are the photos in the
pool set, and a building with a pool but no photo of it says so. Up to 3 photos of each section are ⭐ main ones (what
goes with a result); a hidden photo is never shown to clients, nor used by the recommender or to recognize photos.
"""
import hashlib
import re
from collections import defaultdict
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Project, Property, PropertyMedia
from .property_search import fold

# In the order the panel shows them. The keys are the rooms the vision model names (ai/vision.py, "ambiente").
SETS = {"fachada": "Fachada", "piscina": "Piscina", "quincho": "Quincho y parrilla", "amenities": "Amenities",
        "vista": "Vista", "balcón": "Balcón", "patio": "Patio", "jardín": "Jardín", "living": "Living",
        "comedor": "Comedor", "cocina": "Cocina", "dormitorio": "Dormitorios", "baño": "Baños", "plano": "Planos",
        "otro": "Otras"}
BUILDING_SETS = {"fachada", "piscina", "quincho", "amenities", "vista"}  # what a building shows of itself
# A photo of a general room ("Amenities: terraza con piscina de borde infinito") also shows what its text names.
GENERAL_ROOMS = {"amenities", "otro"}
ALSO = {"piscina": re.compile(r"\bpiscinas?\b"), "quincho": re.compile(r"\b(quinchos?|parrillas?)\b")}
# What a listing says it has, and the set whose photos show it (the panel warns when one is missing).
AMENITY_SETS = {"piscina": "piscina", "quincho": "quincho", "parrilla": "quincho", "jardin": "jardín"}
FEATURED_MAX = 3
BUILDING = "edificio"  # the building's section in the panel (the others are its typologies, by id)
BUILDING_MAIN = ("fachada", "piscina", "amenities", "quincho", "vista")  # its ⭐ when the advisor chose none
TYPOLOGY_MAIN = ("plano", "living", "comedor", "dormitorio", "cocina", "baño", "balcón")
# What a client asks to see, in their words ("fotos de la pileta", "fotos da piscina"): the set that shows it.
ASKED = {key: re.compile(rf"\b({words})\b") for key, words in {
    "fachada": r"fachadas?|frente|por fuera|exterior",
    "piscina": r"piscinas?|piletas?|albercas?",
    "quincho": r"quinchos?|parrillas?|asador(es)?|churrasqueiras?|area gourmet",
    "amenities": r"amenities|amenidades|gimnasios?|gym|academia|spa|sauna|salon(es)?|coworking|areas? comun(es)?",
    "vista": r"vistas?",
    "balcón": r"balcon(es)?|sacadas?|varandas?",
    "patio": r"patios?",
    "jardín": r"jardin(es)?",
    "living": r"living|sala de estar",
    "comedor": r"comedor",
    "cocina": r"cocinas?|cozinhas?",
    "dormitorio": r"dormitorios?|piezas?|habitacion(es)?|cuartos?|suites?|quartos?",
    "baño": r"banos?|banheiros?",
    "plano": r"planos?|plantas?",
}.items()}


def seed_sets(description: str | None) -> list[str]:
    """A photo's sets from what the vision model wrote about it ("Piscina: …", "Amenities: terraza con piscina…")."""
    if not description:
        return []
    room = fold(description.split(":", 1)[0])
    sets = [key for key in SETS if fold(key) == room][:1] or ["otro"]
    if sets[0] in GENERAL_ROOMS:
        text = fold(description)
        found = [key for key, words in ALSO.items() if words.search(text)]
        sets = found or sets
    return sets


def asked_sets(text: str) -> list[str]:
    """The sets a client asks to see, in the order of SETS ("fotos de la pileta y del quincho" -> piscina, quincho)."""
    folded = fold(text)
    return [key for key, words in ASKED.items() if words.search(folded)]


def of_listing():
    """Joins a listing to the photos it shows: its own and its building's."""
    return or_(PropertyMedia.property_id == Property.id,
               and_(PropertyMedia.project_id.is_not(None), PropertyMedia.project_id == Property.project_id))


def of_tenant(tenant_id: UUID):
    """Every photo of the agency: its listings' and its buildings'."""
    return (select(PropertyMedia).outerjoin(Property, Property.id == PropertyMedia.property_id)
            .outerjoin(Project, Project.id == PropertyMedia.project_id)
            .where(or_(Property.tenant_id == tenant_id, Project.tenant_id == tenant_id)))


def in_order(photos: list[PropertyMedia]) -> list[PropertyMedia]:
    """One section's photos as shown: its cover, its ⭐ ones, then the rest in their order."""
    return sorted(photos, key=lambda m: (not m.is_cover, not m.featured, m.sort_order))


def listing_order(own: list[PropertyMedia], building: list[PropertyMedia]) -> list[PropertyMedia]:
    """A typology's photos: the building's cover (what it is), its own (its plan, its rooms), then the building's."""
    building = in_order(building)
    return building[:1] + in_order(own) + building[1:]


def own_photos(photos: list[PropertyMedia]) -> list[PropertyMedia]:
    """Of the photos a listing shows, only its own: its rooms and its plan. Where the typologies of a building are seen
    side by side (the web catalog, the panel's lists) its facade would make them all look the same. One without photos
    of its own shows its building's."""
    return [m for m in photos if m.property_id is not None] or photos


async def listing_photos(session: AsyncSession, property_ids: list[UUID], *, hidden: bool = False,
                         described: bool = False) -> dict[UUID, list[PropertyMedia]]:
    """Each listing's photos in order, its building's included. `hidden`: the hidden ones too (the panel)."""
    if not property_ids:
        return {}
    stmt = (select(Property.id, PropertyMedia).select_from(Property).join(PropertyMedia, of_listing())
            .where(Property.id.in_(list(set(property_ids))), PropertyMedia.kind == "photo"))
    if not hidden:
        stmt = stmt.where(PropertyMedia.hidden.is_(False))
    if described:
        stmt = stmt.where(PropertyMedia.description.is_not(None))
    own: dict[UUID, list[PropertyMedia]] = defaultdict(list)
    building: dict[UUID, list[PropertyMedia]] = defaultdict(list)
    for property_id, media in await session.execute(stmt):
        (own if media.property_id else building)[property_id].append(media)
    return {pid: listing_order(own[pid], building[pid]) for pid in set(own) | set(building)}


def main_photos(photos: list[PropertyMedia], building: bool) -> list[PropertyMedia]:
    """A section's ⭐ photos (at most 3); when the advisor chose none, the cover and the best ones by their sets."""
    shown = in_order([m for m in photos if not m.hidden])
    chosen = [m for m in shown if m.featured][:FEATURED_MAX]
    if chosen:
        return chosen
    chosen = [m for m in shown if m.is_cover][:1]
    for key in BUILDING_MAIN if building else TYPOLOGY_MAIN:
        if any(key in (m.tags or []) for m in chosen):  # one of each: the cover facade, then the pool, not two facades
            continue
        photo = next((m for m in shown if key in (m.tags or [])), None)
        if photo is not None and len(chosen) < FEATURED_MAX:
            chosen.append(photo)
    chosen += [m for m in shown if m not in chosen][:FEATURED_MAX - len(chosen)]
    return chosen


async def section_photos(session: AsyncSession, *, project_ids: list[UUID] = (), property_ids: list[UUID] = ()
                         ) -> dict[UUID, list[PropertyMedia]]:
    """The photos of buildings (by project id) or the own photos of listings (by property id), each in order, the
    hidden ones left out."""
    owner = PropertyMedia.project_id if project_ids else PropertyMedia.property_id
    ids = list(set(project_ids or property_ids))
    if not ids:
        return {}
    found: dict[UUID, list[PropertyMedia]] = defaultdict(list)
    for media in await session.scalars(select(PropertyMedia).where(owner.in_(ids), PropertyMedia.kind == "photo",
                                                                   PropertyMedia.hidden.is_(False))):
        found[media.project_id or media.property_id].append(media)
    return {key: in_order(photos) for key, photos in found.items()}


def showing(main: list[PropertyMedia], photos: list[PropertyMedia], wanted: list[str]) -> list[PropertyMedia]:
    """The main photos, with one of what the client looks for ("con piscina") when none of them shows it: it takes the
    place of the last one, never of the cover (a pool photo never goes alone)."""
    chosen = list(main)
    for key in wanted:
        if any(key in (m.tags or []) for m in chosen):
            continue
        photo = next((m for m in photos if key in (m.tags or []) and m not in chosen), None)
        if photo is None:
            continue
        if len(chosen) >= FEATURED_MAX:
            spare = next((m for m in reversed(chosen[1:]) if not set(m.tags or []) & set(wanted)), None)
            if spare is None:
                continue
            chosen.remove(spare)
        chosen.append(photo)
    return chosen


def of_sets(photos: list[PropertyMedia], sets: list[str]) -> list[PropertyMedia]:
    return [m for m in photos if set(m.tags or []) & set(sets)]


def reviewed(reviewed_at: datetime | None, photos: list[PropertyMedia]) -> bool:
    """Checked by the advisor, and no photo added since."""
    return reviewed_at is not None and all(m.created_at is None or m.created_at <= reviewed_at for m in photos)


def problems(photos: list[PropertyMedia], amenities: list[str], building: list[PropertyMedia] | None = None,
             typologies: list[tuple[str, list[PropertyMedia]]] = ()) -> list[str]:
    """What the photos of a listing or building lack or contradict, for the advisor (code only, free). `photos`: all
    of them; `building`: the building's own (None for a listing of no building); `typologies`: (name, own photos)."""
    shown = [m for m in photos if not m.hidden]
    found = []
    if building is not None and not any("fachada" in (m.tags or []) for m in building if not m.hidden):
        found.append("No hay ninguna foto de la fachada.")
    has = {key for m in shown for key in m.tags or []}
    said = {AMENITY_SETS[key] for key in (fold(a) for a in amenities) if key in AMENITY_SETS}
    for key in sorted(said - has, key=list(SETS).index):
        found.append(f"La ficha dice {SETS[key].lower()}, pero no hay fotos en «{SETS[key]}».")
    for key in sorted((has & set(AMENITY_SETS.values())) - said, key=list(SETS).index):
        found.append(f"Hay fotos en «{SETS[key]}», pero la ficha no dice {SETS[key].lower()}.")
    for name, own in typologies:
        if not any("plano" in (m.tags or []) for m in own if not m.hidden):
            found.append(f"{name}: no tiene foto del plano.")
    if untagged := sum(1 for m in shown if not m.tags):
        found.append(f"{untagged} foto{'s' if untagged > 1 else ''} todavía sin conjunto: la IA las mira en unos "
                     "minutos, o elegilo vos.")
    return found


async def split_project(session: AsyncSession, project: Project) -> dict:
    """Moves into the building the photos its typologies were given a copy of: one copy is kept and the others are
    deleted (the same file, byte for byte). A photo is the building's when it shows what a building shares (its
    facade, pool, amenities) or when every typology has it. Then each photo gets its sets and each section its cover
    and ⭐ photos, where it had none. Returns what was done and the files to delete once committed."""
    from .photos import local_file  # photos imports this module

    typologies = list(await session.scalars(select(Property).where(Property.project_id == project.id)))
    rows = list(await session.scalars(select(PropertyMedia).where(
        PropertyMedia.property_id.in_([p.id for p in typologies]), PropertyMedia.kind == "photo")))
    building = list(await session.scalars(select(PropertyMedia).where(PropertyMedia.project_id == project.id)))
    for media in rows + building:
        if not media.tags and media.description:
            media.tags = seed_sets(media.description)
    copies: dict[str, list[PropertyMedia]] = defaultdict(list)
    for media in rows:
        path = local_file(media.url)
        if path is not None:
            copies[hashlib.sha256(path.read_bytes()).hexdigest()].append(media)
    moved, files, gone = 0, [], set()
    for group in copies.values():
        owners = {m.property_id for m in group}
        if len(owners) < len(group):  # the same file twice in one typology: left as it is
            continue
        shared = len(typologies) > 1 and len(owners) == len(typologies)
        if not shared and not set(group[0].tags or []) & BUILDING_SETS:
            continue
        keep = min(group, key=lambda m: (m.description is None, m.sort_order))
        keep.property_id, keep.project_id, keep.is_cover, keep.featured = None, project.id, False, False
        # Each copy was described on its own: what any of them saw (a pool on that terrace) the photo shows.
        seen = [key for key in ALSO if any(key in (m.tags or []) for m in group)]
        if seen:
            keep.tags = [key for key in dict.fromkeys([*(keep.tags or []), *seen]) if key not in GENERAL_ROOMS]
        for media in group:
            if media is not keep:
                files.append(media.url)
                gone.add(media.id)
                await session.delete(media)
        building.append(keep)
        moved += 1
    await session.flush()
    own = {p.id: [m for m in rows if m.property_id == p.id and m.id not in gone] for p in typologies}
    _settle(building, BUILDING_MAIN)
    for photos in own.values():
        _settle(photos, TYPOLOGY_MAIN)
    return {"building": len(building), "moved": moved, "copies_deleted": len(files), "files": files,
            "typologies": {p.typology or p.reference_code: len(own[p.id]) for p in typologies}}


def _settle(photos: list[PropertyMedia], main: tuple[str, ...]) -> None:
    """A section's cover (its first photo of the first main set) and its ⭐ photos, where it has none."""
    if not photos:
        return
    if not any(m.is_cover for m in photos):
        first = next((m for key in main[:1] for m in sorted(photos, key=lambda m: m.sort_order)
                      if key in (m.tags or [])), None) or min(photos, key=lambda m: m.sort_order)
        first.is_cover = True
    if not any(m.featured for m in photos):
        for media in main_photos(photos, building=main is BUILDING_MAIN):
            media.featured = True
