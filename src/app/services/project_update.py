"""What was read before is not read again (Captaciones, brochure mode, step 2): the code looks before any money is
spent.
- A project already loaded (`loaded_project`: by its name, in the same city). Its new price list is read alone, the
  cheap half of a reading (`read_list`), and compared unit by unit, by code, with the loaded one (`update_draft`): the
  advisor sees what changed and, accepting, only that is written, with the importer that loaded the project
  (`apply_update`, services/project_import.py). What the new list leaves empty (an orientation, the parking's m²)
  keeps its loaded value; a typology the list does not show is not touched. Its brochure alone says nothing new: it is
  not read (`known_draft`).
- The same files read for an earlier offer, by their fingerprint (`earlier_reading`): that reading is copied.

A price that jumps from the loaded one is set aside for the advisor, as one that does not agree with the rest of its
list (project_draft.doubtful_prices): the unit keeps its loaded price until the advisor includes it."""
import copy
import logging
import re
import shutil
from collections import defaultdict
from datetime import date
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import OfferDocument, Project, Property, SellerOffer, Tenant
from . import project_import
from .project_draft import day_of, doubtful_prices, drafts_folder, extract_photos, read_price_list, set_aside
from .property_search import fold
from .units import money

logger = logging.getLogger(__name__)

READ_KINDS = ("brochure", "brochure_con_precios", "lista_precios")  # the PDFs a reading reads
# Words that do not tell one project from another: "47TH TOWER" and "47th Tower Residences" are the same project.
GENERIC_WORDS = {"torre", "torres", "tower", "towers", "edificio", "residencial", "residence", "residences",
                 "condominio", "complejo", "proyecto", "the", "de", "del", "la", "el", "los", "las", "y", "en"}
CITY_ALIASES = {"cde": "ciudad del este"}
SAME_PROJECT_CODES = 0.5   # a list whose codes are less than half loaded is another project's (a similar name)
PRICE_JUMP = (0.6, 1.4)    # a unit's new price out of this range of its loaded one is doubtful
CHANGES = ("precios", "vendidas", "reservadas", "volvieron", "nuevas", "ya_no_estan")


def name_words(name: str | None) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", fold(name or "")) if w not in GENERIC_WORDS and len(w) > 1}


def same_name(a: str | None, b: str | None) -> bool:
    """The same words, or all the shorter name's when it says enough (two words, or a number): "Boquerón Plaza" is
    "BOQUERON PLAZA Torre Viviendas"; "Los Lapachos" is not "Aires Los Lapachos", nor "Lapachos II"."""
    x, y = sorted((name_words(a), name_words(b)), key=len)
    return bool(x) and (x == y or x < y and (len(x) >= 2 or any(c.isdigit() for w in x for c in w)))


def _city(name: str | None) -> str:
    words = fold(name or "").strip()
    return CITY_ALIASES.get(words, words)


def same_city(a: str | None, b: str | None) -> bool:
    x, y = _city(a), _city(b)
    return not x or not y or x in y or y in x


async def loaded_project(session: AsyncSession, offer: SellerOffer) -> Project | None:
    """The loaded project the offer's PDFs present (`offer.project`, as the first reading named it), when exactly one
    has that name and is not in another city."""
    if not offer.project:
        return None
    found = [p for p in await session.scalars(select(Project).where(Project.tenant_id == offer.tenant_id))
             if same_name(p.name, offer.project)]
    if found and offer.city:
        cities = dict((await session.execute(select(Property.project_id, Property.city).where(
            Property.project_id.in_([p.id for p in found]), Property.city.is_not(None)))).all())
        found = [p for p in found if same_city(cities.get(p.id), offer.city)]
    return found[0] if len(found) == 1 else None


async def listings(session: AsyncSession, project: Project) -> list[Property]:
    return list(await session.scalars(select(Property).where(Property.project_id == project.id)
                                      .order_by(Property.reference_code)))


def _loaded(listed: list[Property]) -> dict[str, tuple[str, object]]:
    """{code: (typology, unit)} of what is loaded; codes compared as the AI writes them (upper case)."""
    return {unit.code.upper(): (prop.typology, unit) for prop in listed for unit in prop.units}


def known_draft(project: Project) -> dict:
    """A brochure alone of a loaded project: nothing to read, nothing to ask."""
    return {"mode": "existente", "project_id": str(project.id), "spec": {"name": project.name}, "units": [],
            "doubtful": [], "photos": [], "problems": [], "answers": {}, "unknown": [], "asked": {}}


async def read_list(reader, session: AsyncSession, project: Project, lists: list[bytes]) -> dict:
    """The new price list, read as any list (project_draft.read_price_list) with the loaded typologies' names. Kept
    as it was read, to compare it again later (the same files sent again, or the advisor including a unit)."""
    names = [p.typology for p in await listings(session, project) if p.typology]
    listed = await read_price_list(reader, lists, names)
    return {key: listed[key] for key in ("units", "name", "validity", "problems", "settled", "read_by", "unverified")}


def jumps(units: list[dict], loaded: dict) -> dict[str, str]:
    why = {}
    for unit in units:
        before = loaded.get(unit["code"].upper(), (None, None))[1]
        if before is None or not unit["price"] or not before.price:
            continue
        if unit["currency"] != before.currency:
            why[unit["code"]] = f"estaba en {before.currency} y la lista nueva dice {unit['currency']}"
        elif not PRICE_JUMP[0] <= unit["price"] / before.price <= PRICE_JUMP[1]:
            why[unit["code"]] = (f"antes {money(before.price, before.currency)}, la lista nueva dice "
                                 f"{money(unit['price'], unit['currency'])}")
    return why


def changes(units: list[dict], doubtful: list[dict], loaded: dict) -> dict:
    """What the new list changes of the loaded units: each kind of change with the units' codes. A typology the list
    does not show is not touched; in one it shows, a unit it no longer has is sold (as the importer does)."""
    found = {key: [] for key in CHANGES}
    listed = {u["code"].upper() for u in units + doubtful}
    # The typologies the update writes: a doubtful unit keeps its loaded values, a new doubtful one is not added.
    covered = {u["typology"] for u in units + [d for d in doubtful if d["code"].upper() in loaded]}
    for unit in units:
        before = loaded.get(unit["code"].upper(), (None, None))[1]
        if before is None:
            found["nuevas"].append(unit["code"])
            continue
        if unit["status"] != before.status:
            found[{"vendida": "vendidas", "reservada": "reservadas", "disponible": "volvieron"}[unit["status"]]].append(
                before.code)
        if unit["status"] != "vendida" and unit["price"] and before.price and unit["price"] != before.price:
            found["precios"].append([before.code, before.price, unit["price"], unit["currency"]])
    selling = [(code, u) for code, (typology, u) in loaded.items() if typology in covered and u.status != "vendida"]
    found["ya_no_estan"] = [u.code for code, u in selling if code not in listed]
    found["a_la_venta"] = len(selling)  # to tell a list that is not whole (many units for sale missing from it)
    return found


def update_draft(project: Project, listed: list[Property], read: dict, today: date,
                 reused: dict | None = None) -> dict | None:
    """The new list against the loaded units (no AI). None when it is not this project's list: less than half of its
    codes are loaded (another project with a similar name), and it is read as a new project."""
    loaded = _loaded(listed)
    units = copy.deepcopy(read["units"])
    if loaded and units and sum(u["code"].upper() in loaded for u in units) < SAME_PROJECT_CODES * len(units):
        return None
    names = {fold(p.typology): p.typology for p in listed if p.typology}
    known, outside = [], []
    for unit in units:  # a loaded unit keeps its typology; a new one takes the loaded typology of the same name
        typology = loaded[unit["code"].upper()][0] if unit["code"].upper() in loaded else names.get(fold(unit["typology"]))
        (known if typology else outside).append(unit | {"typology": typology or unit["typology"]})
    trusted, doubtful = set_aside(known, doubtful_prices(known) | jumps(known, loaded))
    until = day_of(read["validity"], today)
    return {"mode": "actualizar", "project_id": str(project.id), "read": read, "reused": reused,
            "spec": {"name": project.name, "price_list": {"name": read["name"] or project.price_list,
                                                          "validity_text": read["validity"],
                                                          "valid_until": until.isoformat() if until else None}},
            "units": trusted, "doubtful": doubtful, "outside": outside, "changes": changes(trusted, doubtful, loaded),
            "photos": [], "problems": read["problems"], "settled": read["settled"], "read_by": read["read_by"],
            "unverified": bool(read.get("unverified")), "answers": {}, "unknown": [], "asked": {}}


async def current_changes(session: AsyncSession, draft: dict) -> dict:
    """The changes against what is loaded now (an agent may have changed a unit since the list was read)."""
    project = await session.get(Project, UUID(draft["project_id"]))
    loaded = _loaded(await listings(session, project)) if project else {}
    return changes(draft["units"], draft["doubtful"], loaded)


def _as_item(typology: str, unit) -> dict:
    return {"code": unit.code, "typology": typology, "price": unit.price, "currency": unit.currency,
            "status": unit.status, **{field: getattr(unit, field) for field in project_import.UNIT_FIELDS}}


def _merged(new: dict, old: tuple | None) -> dict:
    """What the new list says over the loaded unit: what it leaves empty keeps its loaded value."""
    if old is None:
        return new
    item = _as_item(*old)
    item.update({k: v for k, v in new.items() if k in project_import.UNIT_FIELDS and v not in (None, [], {}, "")})
    item.update(price=new["price"], currency=new["currency"], status=new["status"])
    return item


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def update_summary(name: str, found: dict, draft: dict) -> str:
    parts = [part for part in (
        found["precios"] and _count(len(found["precios"]), "precio cambió", "precios cambiaron"),
        found["vendidas"] and _count(len(found["vendidas"]), "unidad se vendió", "unidades se vendieron"),
        found["reservadas"] and _count(len(found["reservadas"]), "unidad se reservó", "unidades se reservaron"),
        found["ya_no_estan"] and _count(len(found["ya_no_estan"]), "unidad ya no estaba en la lista (quedó vendida)",
                                        "unidades ya no estaban en la lista (quedaron vendidas)"),
        found["volvieron"] and _count(len(found["volvieron"]), "unidad volvió a la venta", "unidades volvieron a la venta"),
        found["nuevas"] and _count(len(found["nuevas"]), "unidad nueva", "unidades nuevas")) if part]
    text = (f"Actualicé {name}: {', '.join(parts)}." if parts
            else f"La lista nueva de {name} es igual a la cargada: no cambió nada.")
    if draft["doubtful"]:
        one = len(draft["doubtful"]) == 1
        text += (f" No toqué {_count(len(draft['doubtful']), 'unidad', 'unidades')} con precio dudoso "
                 f"({', '.join(u['code'] for u in draft['doubtful'][:5])}): {'revisala' if one else 'revisalas'} a mano.")
    if draft["outside"]:
        names = list(dict.fromkeys(u["typology"] for u in draft["outside"]))
        which = "una tipología que no está cargada" if len(names) == 1 else "tipologías que no están cargadas"
        text += f" No agregué {_count(len(draft['outside']), 'unidad', 'unidades')} de {which} ({', '.join(names)})."
    return text


async def apply_update(session: AsyncSession, offer: SellerOffer) -> str:
    """The advisor accepted the new list: the loaded units take what it says, checked again against what is loaded
    now. Returns a line for the advisor."""
    draft = offer.draft
    project = await session.get(Project, UUID(draft["project_id"]))
    if project is None:
        offer.draft_status = "fallo"
        return "Ese proyecto ya no está cargado: no actualicé nada."
    loaded = _loaded(await listings(session, project))
    kept = [_as_item(*loaded[u["code"].upper()]) for u in draft["doubtful"] if u["code"].upper() in loaded]
    units = [_merged(u, loaded.get(u["code"].upper())) for u in draft["units"]] + kept
    found = changes(draft["units"], draft["doubtful"], loaded)
    offer.project_id, offer.draft_status = project.id, "cargada"
    if not units:
        return update_summary(project.name, found, draft)
    spec = {"name": project.name, "price_list": draft["spec"]["price_list"], "location": {},
            "typologies": [{"name": t, "list": [t]} for t in dict.fromkeys(u["typology"] for u in units)]}
    try:
        async with session.begin_nested():
            await project_import.load(session, await session.get(Tenant, offer.tenant_id), spec, units, Path(),
                                      publish=False, actor="captacion")
    except Exception:  # the offer stays accepted; the advisor updates it by hand
        logger.exception("could not update project %s from offer %s", project.id, offer.id)
        offer.draft_status = "fallo"
        return "No pude actualizar la lista en el sistema: avisá a soporte (el error quedó anotado)."
    return update_summary(project.name, found, draft)


async def earlier_reading(session: AsyncSession, offer: SellerOffer, documents: list[OfferDocument],
                          update: bool) -> SellerOffer | None:
    """The latest other offer that had these PDFs and no other (the same files: their fingerprint) and was read: as
    a new project, or (`update`) as a new list of a loaded one. One read with more files is another reading: it may
    hold another project's units."""
    mine = {d.sha256 for d in documents if d.sha256 and d.kind in READ_KINDS}
    if not mine:
        return None
    candidates = select(OfferDocument.offer_id).where(OfferDocument.tenant_id == offer.tenant_id,
                                                      OfferDocument.sha256.in_(mine), OfferDocument.offer_id != offer.id)
    had = defaultdict(set)
    for offer_id, fingerprint in (await session.execute(select(OfferDocument.offer_id, OfferDocument.sha256).where(
            OfferDocument.offer_id.in_(candidates), OfferDocument.kind.in_(READ_KINDS),
            OfferDocument.sha256.is_not(None)))).all():
        had[offer_id].add(fingerprint)
    ids = [offer_id for offer_id, fingerprints in had.items() if fingerprints == mine]
    if not ids:
        return None
    for other in await session.scalars(select(SellerOffer).where(SellerOffer.id.in_(ids))
                                       .order_by(SellerOffer.created_at.desc())):
        if other.draft and ("read" in other.draft if update else not other.draft.get("mode")):
            return other
    return None


def reused_from(earlier: SellerOffer, sender: str | None) -> dict:
    return {"offer_id": str(earlier.id), "status": earlier.status, "sender": sender,
            "date": earlier.created_at.date().isoformat()}


def reuse(earlier: SellerOffer, offer_id: UUID, brochure: bytes | None, sender: str | None) -> dict:
    """The earlier reading of the same PDFs as this offer's draft, with its photos (taken out of the brochure again,
    with no AI, when the earlier offer was declined and its photos deleted). What its sender answered stays: it is
    the project's; what they did not know is asked again (CPU-bound: run it in a thread)."""
    draft = copy.deepcopy(earlier.draft)
    draft.pop("loaded", None)
    draft.update(asked={}, unknown=[], reused=reused_from(earlier, sender))
    source, target = drafts_folder(earlier.id), drafts_folder(offer_id)
    if source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True)
    elif brochure and draft["photos"]:
        extract_photos(brochure, target, {p["page"]: {"muestra": p["muestra"], "tipologia": p.get("tipologia")}
                                          for p in draft["photos"]})
    present = {path.name for path in target.glob("*.jpg")} if target.is_dir() else set()
    draft["photos"] = [p for p in draft["photos"] if p["file"] in present]
    spec = draft["spec"]
    spec["shared_photos"] = [name for name in spec["shared_photos"] if name in present]
    for typology in spec["typologies"]:
        typology["photos"] = [name for name in typology["photos"] if name in present]
    return draft
