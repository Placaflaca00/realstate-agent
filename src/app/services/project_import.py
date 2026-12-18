"""Loads a project sold by units into the listings: one listing per typology, each with its table of units, grouped
under its project. The same code loads the official projects (scripts/import_project.py, from a spec written by
hand and the developers' price lists) and the projects people send as a brochure (Captaciones, step 2: the spec the
code and the AI drafted, services/project_draft.py), when the advisor accepts them.

A spec ("Spec format" in OficialData/proyectos.json): name, developer, description, payment_plan, conditions, extras,
construction, agent_notes, price_list {name, valid_until}, location {city, neighborhood, address, show_exact_address,
reference, latitude, longitude, source}, amenities, shared_photos, typologies [{list, name, title, property_type,
bedrooms, bathrooms, amenities, description, photos}]; a drafted one also stage, delivery and operation. A photo is
its file's name, or {file, crop, what}: the part of the page to keep, and what it shows ("Piscina: con jacuzzi, en la
azotea"), which gives its sets as the vision model's text would, without calling it.

Loaded again (a new price list), units are matched by their code: a changed price is kept as that unit's price
history, a unit missing from the new list is marked sold, and each listing's "desde" price, area and status follow its
units (services/units.py). Texts, location and photos are only written when a typology is created, so what agents
changed in the panel stays (place_photos puts the photos as the spec says, when asked). The spec's shared photos are the building's: kept once, on the project, and shown by every
typology after its own (services/photo_sets.py)."""
import io
import json
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

from PIL import Image
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Agent, Project, Property, PropertyMedia, PropertyStatusHistory, PropertyUnit, Tenant
from .photo_sets import seed_sets
from .photos import fingerprint, save_uploaded_photo, upload_image
from .public_location import refresh_public_location
from .units import for_sale, money, refresh_listing, set_price

ACTOR = "importador"
SPEC_TEXT = "ficha"  # who wrote what a photo shows: the spec, not a vision model
UNIT_FIELDS = ("floor", "area_m2", "terrace_m2", "total_m2", "orientation", "payment", "details")


def photo_bytes(folder: Path, entry: str | dict) -> tuple[str, bytes]:
    """A photo of the brochure, cropped when the spec says so (pages with text around a render)."""
    name = entry if isinstance(entry, str) else entry["file"]
    path = folder / name
    if isinstance(entry, str) or "crop" not in entry:
        return name, path.read_bytes()
    with Image.open(path) as image:
        buffer = io.BytesIO()
        image.convert("RGB").crop(tuple(entry["crop"])).save(buffer, "PNG")
        return name, buffer.getvalue()


def apply_texts(prop: Property, spec: dict, typology: dict) -> None:
    place = spec["location"]
    prop.title, prop.description = typology["title"], typology["description"]
    prop.operation, prop.stage = spec.get("operation", "venta"), spec.get("stage", "en_pozo")
    prop.delivery_date = date.fromisoformat(spec["delivery"]) if spec.get("delivery") else None
    prop.property_type, prop.bedrooms, prop.bathrooms = typology["property_type"], typology["bedrooms"], typology["bathrooms"]
    if typology.get("price"):  # a drafted typology without a price list: the "desde" its sender gave
        prop.price, prop.currency = typology["price"], typology.get("currency", "USD")
    if typology.get("area_m2") and not prop.built_area_m2:
        prop.built_area_m2 = typology["area_m2"]
    prop.amenities = [a.lower() for a in dict.fromkeys(typology.get("amenities", []) + spec.get("amenities", []))]
    prop.city, prop.neighborhood, prop.address = place["city"], place.get("neighborhood"), place.get("address")
    prop.show_exact_address, prop.location_reference = place.get("show_exact_address", False), place.get("reference")
    if (prop.latitude, prop.longitude) != (place.get("latitude"), place.get("longitude")):
        prop.latitude, prop.longitude, prop.location_source = place.get("latitude"), place.get("longitude"), place.get("source")
        refresh_public_location(prop)


def apply_project(project: Project, spec: dict, texts: bool) -> None:
    price_list = spec.get("price_list") or {}
    project.price_list = price_list.get("name")
    project.price_valid_until = date.fromisoformat(price_list["valid_until"]) if price_list.get("valid_until") else None
    if texts:
        project.developer, project.description = spec.get("developer"), spec.get("description", "")
        project.payment_plan, project.conditions = spec.get("payment_plan", []), spec.get("conditions", [])
        project.extras, project.construction = spec.get("extras", []), spec.get("construction")
        project.agent_notes = spec.get("agent_notes", "")


def update_units(session, prop: Property, listed: list[dict]) -> dict:
    """Units by code: new ones added, the rest updated, the ones the list no longer has marked sold."""
    existing = {unit.code: unit for unit in prop.units}
    counts = {"nuevas": 0, "precio_cambiado": 0, "ya_no_estan": 0}
    for order, item in enumerate(listed):
        unit = existing.get(item["code"])
        if unit is None:
            unit = PropertyUnit(property_id=prop.id, code=item["code"])
            prop.units.append(unit)
            counts["nuevas"] += 1
        for field in UNIT_FIELDS:
            setattr(unit, field, item[field])
        unit.sort_order, unit.status = order, item["status"]
        price = item["price"] if item["price"] is not None else unit.price  # a sold unit keeps its last known price
        if unit.price is not None and price is not None and price != unit.price:
            counts["precio_cambiado"] += 1
        set_price(session, prop, unit, price, item["currency"])
    gone = [unit for code, unit in existing.items() if code not in {item["code"] for item in listed}]
    for unit in gone:
        if unit.status != "vendida":
            unit.status = "vendida"
            counts["ya_no_estan"] += 1
    return counts


async def add_photos(session, owner: Property | Project, folder: Path, entries: list, written: list[Path],
                     dry_run: bool) -> int:
    """A listing's or a building's photos, the first one as cover. A dry run only checks that each one can be read."""
    building = isinstance(owner, Project)
    code = building_code(owner) if building else owner.reference_code
    entries = each_once(entries)
    for order, entry in enumerate(entries, start=1):
        name, data = photo_bytes(folder, entry)
        if dry_run:
            continue
        saved = save_uploaded_photo(code, data)
        if saved is None:
            raise ValueError(f"{code}: no se pudo leer la foto {name}")
        path, phash = saved
        written.append(path)
        media = PropertyMedia(property_id=None if building else owner.id, project_id=owner.id if building else None,
                              kind="photo", url=f"/photos/{path.name}", object_key=f"local/{path.name}",
                              mime_type="image/jpeg", size_bytes=path.stat().st_size,
                              alt_text=owner.name if building else owner.title, sort_order=order,
                              is_cover=order == 1, phash=phash)
        describe(media, entry)
        session.add(media)
    return len(entries)


def each_once(entries: list) -> list:
    return [json.loads(key) for key in dict.fromkeys(json.dumps(e, sort_keys=True) for e in entries)]


def describe(media: PropertyMedia, entry: str | dict) -> None:
    """What the spec says the photo shows, and the sets it goes in. Without it, the vision model writes it later."""
    if isinstance(entry, dict) and entry.get("what"):
        media.description, media.description_model = entry["what"], SPEC_TEXT
        media.tags = seed_sets(entry["what"])


async def place_photos(session: AsyncSession, project: Project, listings: list[Property], spec: dict, folder: Path,
                       written: list[Path], gone: list[str], dry_run: bool) -> str:
    """Puts a loaded project's photos as its spec says: which are the building's and which each typology's, their order,
    the cover and what each one shows. A photo already loaded is recognized by its fingerprint and kept (its file, its
    star, hidden or not); one that is missing is added; the copies left over are deleted (`gone`: their urls). Photos the
    spec does not have (an agent uploaded them) stay, after the spec's. Returns a report line."""
    by_name = {prop.typology: prop for prop in listings}
    sections = [(project, each_once(spec.get("shared_photos", [])))]
    sections += [(by_name[typology["name"]], each_once(typology.get("photos", []))) for typology in spec["typologies"]]
    rows = list(await session.scalars(select(PropertyMedia).where(
        or_(PropertyMedia.project_id == project.id, PropertyMedia.property_id.in_([p.id for p in listings])),
        PropertyMedia.kind == "photo").order_by(PropertyMedia.sort_order, PropertyMedia.id)))
    loaded: dict[str | None, list[PropertyMedia]] = defaultdict(list)
    for media in rows:
        loaded[media.phash].append(media)

    wanted = []  # (owner, its photos: the entry, its fingerprint and the loaded photo it is)
    for owner, entries in sections:
        photos = []
        for entry in entries:
            name, data = photo_bytes(folder, entry)
            image = upload_image(data)
            if image is None:
                raise ValueError(f"{spec['name']}: no se pudo leer la foto {name}")
            photos.append([entry, fingerprint(image), None])
        wanted.append((owner, photos))
    for same_owner in (True, False):  # first the ones already in their place, then the ones that have to move
        for owner, photos in wanted:
            for photo in (photo for photo in photos if photo[2] is None):
                copies = loaded[photo[1]]
                photo[2] = next((m for m in copies if not same_owner or owner.id in (m.project_id, m.property_id)), None)
                if photo[2] is not None:
                    copies.remove(photo[2])

    added = moved = 0
    placed: dict = {}
    for owner, photos in wanted:
        building = isinstance(owner, Project)
        for order, (entry, _, media) in enumerate(photos, start=1):
            if media is None:
                added += 1
                await add_photos(session, owner, folder, [entry], written, dry_run)
                if dry_run:
                    continue
                await session.flush()
                media = await session.scalar(select(PropertyMedia).where(
                    PropertyMedia.url == f"/photos/{written[-1].name}"))
            elif owner.id not in (media.project_id, media.property_id):
                moved += 1
                media.featured = False  # it was one of the main ones of another section
            media.project_id, media.property_id = (owner.id, None) if building else (None, owner.id)
            media.alt_text = owner.name if building else owner.title
            media.sort_order, media.is_cover = order, order == 1
            describe(media, entry)
        placed[owner.id] = len(photos)
    known = {phash for _, photos in wanted for _, phash, _ in photos}
    copies = [media for phash in known for media in loaded[phash]]
    for media in copies:
        gone.append(media.url)
        await session.delete(media)
    for media in (m for phash, left in loaded.items() if phash not in known for m in left):
        owner_id = media.project_id or media.property_id
        placed[owner_id] = placed.get(owner_id, 0) + 1
        media.sort_order, media.is_cover = placed[owner_id], placed[owner_id] == 1
    await session.flush()
    return (f"  fotos: {len(rows)} cargadas, {moved} cambian de lugar, {added} nuevas, {len(copies)} copias de más "
            "borradas")


def building_code(project: Project) -> str:
    """How a building's photo files are named (a listing's start with its code)."""
    return f"EDIF-{project.id.hex[:8]}"


async def load(session: AsyncSession, tenant: Tenant, spec: dict, units: list[dict], photos: Path, *, publish: bool,
               texts: bool = False, dry_run: bool = False, written: list[Path] | None = None,
               actor: str = ACTOR, place: bool = False, gone: list[str] | None = None) -> tuple[Project, list[Property], list[str]]:
    """Loads (or updates) one project. `photos`: the folder of its photo files; `written`: photo files saved so far,
    for the caller to remove if it does not commit. `place`: puts its photos as the spec says too (`gone`: the urls of
    the copies deleted, whose files the caller removes once committed). Returns the project, its listings and a report line each."""
    from ..api.v1.admin import next_code  # the panel's codes (PROP-001…); imported here, the panel imports this module

    written = written if written is not None else []
    report = []
    project = await session.scalar(select(Project).where(Project.tenant_id == tenant.id, Project.name == spec["name"]))
    created = project is None
    if created:
        project = Project(tenant_id=tenant.id, name=spec["name"])
        session.add(project)
    apply_project(project, spec, texts=created or texts)
    await session.flush()
    shared = await add_photos(session, project, photos, spec.get("shared_photos", []), written, dry_run) if created else 0
    report.append(f"{spec['name']}: proyecto {'nuevo' if created else 'actualizado'}, {len(units)} unidades en la lista"
                  + (f", {shared} foto{'s' if shared > 1 else ''} del edificio" if shared else ""))

    known = {word for typology in spec["typologies"] for word in typology["list"]}
    unknown = sorted({unit["typology"] for unit in units} - known)
    if unknown:
        raise ValueError(f"{spec['name']}: la lista tiene tipologías que la ficha no conoce: {unknown}")
    agent_id = await session.scalar(select(Agent.id).where(Agent.tenant_id == tenant.id, Agent.is_active)
                                    .order_by(Agent.created_at).limit(1))
    listings = []
    for typology in spec["typologies"]:
        listed = [unit for unit in units if unit["typology"] in typology["list"]]
        prop = await session.scalar(select(Property).where(Property.project_id == project.id,
                                                           Property.typology == typology["name"]))
        new = prop is None
        if new:
            code = await next_code(session, tenant)
            status = "disponible" if publish else "borrador"
            prop = Property(tenant_id=tenant.id, reference_code=code, slug=code.lower(), listing_agent_id=agent_id,
                            project_id=project.id, typology=typology["name"], status=status, price=0, currency="USD",
                            version=1, units=[], published_at=datetime.now(UTC) if publish else None)
            apply_texts(prop, spec, typology)
            session.add(prop)
            await session.flush()
            session.add(PropertyStatusHistory(property_id=prop.id, from_status=None, to_status=status, actor=actor))
        elif texts:
            apply_texts(prop, spec, typology)
        counts = update_units(session, prop, listed)
        refresh_listing(session, prop, actor=actor)
        prop.version += 1
        own = [entry for entry in typology.get("photos", []) if entry not in spec.get("shared_photos", [])]
        count = await add_photos(session, prop, photos, own, written, dry_run) if new else 0
        await session.flush()
        listings.append(prop)
        selling = for_sale(prop)
        price = f"desde {money(prop.price, prop.currency)}" if selling else "sin unidades a la venta"
        report.append(f"  {prop.reference_code} {typology['name']}: {len(selling)} de {len(prop.units)} disponibles, "
                      f"{price}, {prop.status}{' (nueva)' if new else ''}"
                      f"{f', {count} fotos' if count else ''}"
                      + "".join(f", {n} {label.replace('_', ' ')}" for label, n in counts.items() if n and not new))
    if place and not created:
        report.append(await place_photos(session, project, listings, spec, photos, written,
                                         gone if gone is not None else [], dry_run))
    return project, listings, report
