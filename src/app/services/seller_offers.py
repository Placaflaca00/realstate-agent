"""Properties owners offer through the bot ("quiero venderle mi casa a Ceci"): the advisor decides, the bot tells them.

The bot asks the owner for what the advisor needs to decide (dialogue/policy.py, intent "vender") and files the offer
here. The advisor gets it on Telegram with two buttons, and in the panel's "Captaciones" tab.
- Accepted: the owner is told the advisor is interested and will get in touch, and they are put in touch. The advisor
  gets the owner's number (asked for with Telegram's share button when the bot does not have it); meanwhile the bot
  stays quiet and forwards to the advisor, as with any agent who takes a client (handoffs.py).
- Declined: the owner is thanked.
Whichever way it is decided, the owner is told once: `client_told_at` is claimed before anything is sent.

Brochure mode (kind "brochure"): a developer or owner sends a project's brochure and/or price list in PDF instead of
answering questions (dialogue/policy.py, `from_documents`). Its PDFs are kept with the offer (offer_documents); the
advisor gets them on Telegram with the same two buttons, and in the panel. A price list sent in the following days
joins the brochure the advisor has not decided yet.

Step 2: once its PDFs are complete, the whole project is read (services/project_draft.py) and its sender is asked what
it still needs (services/project_checklist.py); only then the advisor gets it, as one clean card. Accepted, it is
loaded and published at once (services/project_import.py, as the official projects); declined, nothing of it stays.
A project already loaded is not read again (services/project_update.py): its new price list is compared with the
loaded one, and accepting it updates only what changed."""
import logging
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..models import Agent, Handoff, Lead, OfferDocument, Project, SellerOffer, Tenant
from . import project_import, project_update
from .documents import MATERIAL, WITH_PRICES, ReceivedDocument, sheet_rows, store, stored_file
from .handoffs import AWAITING_PREFIX, _hand_over
from .project_checklist import missing
from .project_draft import amounts_in, discard, drafts_folder, kind_of, pdf_text
from .property_search import fold
from .visits import AgentNotice, ButtonOutcome, _say

logger = logging.getLogger(__name__)

ACCEPT_PREFIX = "oa:"   # advisor: "me interesa"
DECLINE_PREFIX = "od:"  # advisor: "no, gracias"
BROCHURE_OPEN_DAYS = 7  # a PDF sent within a week completes the brochure the advisor has not decided yet
DOCUMENT_NAMES = {"brochure": "brochure", "lista_precios": "lista de precios",
                  "brochure_con_precios": "brochure con precios", "sin_leer": "PDF sin leer"}
TYPE_NAMES = {"casa": "casas", "departamento": "departamentos", "duplex": "dúplex", "terreno": "terrenos",
              "local": "locales", "oficina": "oficinas", "deposito": "depósitos", "quinta": "quintas",
              "estancia": "estancias"}
MONEY = {"USD": "USD", "PYG": "Gs.", "BRL": "R$"}


def advisor_name(lead: Lead) -> str:
    return settings.advisor_short_name or _say(lead, "el asesor", "o corretor")


def first_name(lead: Lead) -> str:
    return f", {lead.name.split()[0]}" if lead.name and lead.name.strip() else ""


async def file(session: AsyncSession, tenant_id: UUID, lead: Lead, info: dict, summary: str) -> SellerOffer:
    """The owner's answers (dialogue SellerInfo) as an offer waiting for the advisor."""
    offer = SellerOffer(tenant_id=tenant_id, lead_id=lead.id, agent_id=lead.assigned_agent_id,
                        operation=info.get("operacion") or "venta", property_type=info.get("tipo"),
                        city=info.get("ciudad"), neighborhood=info.get("barrio"), bedrooms=info.get("dormitorios"),
                        area_m2=info.get("m2"), price=info.get("precio"),
                        currency=info.get("moneda") or ("USD" if info.get("precio") else None),
                        details=info.get("detalles") or "", summary=summary[:500], status="pendiente")
    session.add(offer)
    await session.flush()
    return offer


def same_project(a: str, b: str) -> bool:
    """ "Boquerón Plaza" and "BOQUERON PLAZA Torre Viviendas" name the same project: one contains the other."""
    a, b = fold(a), fold(b)
    return bool(a and b and (a in b or b in a))


# Words that name what a project is, not which one: "Torre Lago" and "Torre Sol" share only "torre".
GENERIC_WORDS = {"torre", "torres", "tower", "towers", "edificio", "residencial", "residence", "residences",
                 "condominio", "multiuso", "proyecto", "projeto", "lista", "precios", "precio", "tabla", "inventario",
                 "brochure", "fase", "etapa", "lanzamiento", "departamentos", "oficinas", "business", "garden", "park",
                 "plaza", "center", "centro", "home", "homes", "living", "suites", "the", "vista", "view", "lago",
                 "parque", "jardin", "jardines", "villa", "sol", "gran", "grand", "royal", "premium", "life"}
AREA = re.compile(r"(\d[\d.,]*)\s*(?:m²|m2|mts2?|mt2)", re.IGNORECASE)
SHARED_AREAS = 2  # a price list whose name is not the brochure's is its own when the brochure writes 2 of its sizes


def name_words(name: str | None) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]{3,}", fold(name or "")) if word not in GENERIC_WORDS}


def file_text(document: ReceivedDocument) -> str:
    """The text of a file still in memory (CPU-bound): a PDF's pages, a sheet's rows; a photo has none."""
    if not document.data:
        return ""
    kind = kind_of(document.data)
    if kind == "pdf":
        try:
            return pdf_text(document.data)
        except Exception:  # noqa: BLE001 — a PDF it cannot open says nothing
            return ""
    if kind == "hoja":
        return " ".join(line for _, rows in sheet_rows(document.data) for line in rows)
    return ""


def shared_areas(brochure_text: str, list_text: str) -> int:
    """How many sizes of a price list (numbers with decimals: 35.36, 61,25) the brochure writes as m²."""
    areas = set().union(*(amounts_in(match) for match in AREA.findall(brochure_text))) if brochure_text else set()
    return len({value for value in amounts_in(list_text) if value != int(value)} & areas)


def split_by_project(documents: list[ReceivedDocument]) -> list[list[ReceivedDocument]]:
    """Files sent at once, by project (CPU-bound: run it in a thread). The AI named each file's project; the code
    decides which go together: a file joins another whose project has the same name or a word of it ("Lago Garden
    II" and "Multiuso - Lago 2 e 3"), or a brochure that writes the sizes of its price list. A file with no name
    joins the first project. Brochures first: each presents its project."""
    groups: list[list[ReceivedDocument]] = []
    texts: dict[int, str] = {}

    def text(document: ReceivedDocument) -> str:
        if id(document) not in texts:
            texts[id(document)] = file_text(document)
        return texts[id(document)]

    def named_alike(a: ReceivedDocument, b: ReceivedDocument) -> bool:
        return bool(a.project and b.project and (same_project(a.project, b.project)
                                                 or name_words(a.project) & name_words(b.project)))

    for document in sorted(documents, key=lambda d: d.kind not in MATERIAL):
        group = next((g for g in groups if any(named_alike(document, d) for d in g)), None)
        if group is None and document.kind not in MATERIAL and groups:
            scores = [max((shared_areas(text(d), text(document)) for d in g if d.kind in MATERIAL), default=0)
                      for g in groups]
            best = max(scores)
            group = groups[scores.index(best)] if best >= SHARED_AREAS and scores.count(best) == 1 else None
        if group is None and not document.project and groups:
            group = groups[0]
        if group is None:
            groups.append([document])
        else:
            group.append(document)
    return groups


async def open_brochure(session: AsyncSession, lead: Lead, project: str | None, now: datetime) -> SellerOffer | None:
    """The sender's latest brochure still waiting for the advisor (sent this week), for the PDFs that complete it. A
    PDF that names another project than the brochure does is a new offer."""
    offers = await session.scalars(
        select(SellerOffer).where(SellerOffer.lead_id == lead.id, SellerOffer.kind == "brochure",
                                  SellerOffer.status == "pendiente",
                                  SellerOffer.created_at >= now - timedelta(days=BROCHURE_OPEN_DAYS))
        .order_by(SellerOffer.created_at.desc()))
    return next((offer for offer in offers if not (project and offer.project) or same_project(project, offer.project)),
                None)


async def file_documents(session: AsyncSession, tenant_id: UUID, lead: Lead, documents: list[ReceivedDocument],
                         note: str, now: datetime) -> tuple[SellerOffer, bool, list[OfferDocument]]:
    """The PDFs someone sent at once (a brochure, its price list) as one offer for the advisor: a new one, or the
    brochure they sent before that these complete. `note`: what they wrote with them. Returns the offer, whether it is
    new, and the documents added."""
    documents = sorted(documents, key=lambda d: d.kind not in MATERIAL)  # the brochure first: it presents the project
    project = next((d.project for d in documents if d.project), None)
    offer = await open_brochure(session, lead, project, now)
    created = offer is None
    if created:
        offer = SellerOffer(tenant_id=tenant_id, lead_id=lead.id, agent_id=lead.assigned_agent_id, kind="brochure",
                            operation="venta", details=note[:1000], summary="", status="pendiente")
        session.add(offer)
        await session.flush()
    elif note:
        offer.details = f"{offer.details}\n{note}".strip()[:2000]
    added = []
    for document in documents:
        store(document)  # the PDF is written for the advisor only now that it is kept
        added.append(OfferDocument(tenant_id=tenant_id, offer_id=offer.id, kind=document.kind,
                                   file_name=document.file_name[:255], size_bytes=document.size_bytes,
                                   pages=document.pages, telegram_file_id=document.telegram_file_id,
                                   stored_as=document.stored_as, read_by=document.read_by, sha256=document.sha256,
                                   reading=document.reading | ({"precios_sueltos": True} if document.some_prices else {})))
    session.add_all(added)
    for reading in (d.reading for d in documents):
        offer.project = offer.project or (reading.get("proyecto") or "")[:160] or None
        offer.city = offer.city or (reading.get("ciudad") or "")[:120] or None
        offer.neighborhood = offer.neighborhood or (reading.get("barrio") or "")[:120] or None
        offer.property_type = offer.property_type or next(iter(reading.get("tipos") or []), None)
        if offer.price is None and reading.get("precio_desde"):
            offer.price, offer.currency = reading["precio_desde"], reading.get("moneda") or "USD"
        if reading.get("operacion") == "alquiler" and created:
            offer.operation = "alquiler"
    offer.summary = f"el brochure de {offer.project}" if offer.project else "un brochure"
    await session.flush()
    return offer, created, added


async def documents_of(session: AsyncSession, offer_id: UUID) -> list[OfferDocument]:
    return list(await session.scalars(select(OfferDocument).where(OfferDocument.offer_id == offer_id)
                                      .order_by(OfferDocument.created_at)))


def material_lines(offer: SellerOffer, documents: list[OfferDocument]) -> list[str]:
    """What the advisor has of a brochure offer, and what is missing (the panel and Telegram say the same)."""
    kinds = {d.kind for d in documents}
    lines = []
    if kinds & set(WITH_PRICES):
        lines.append("✅ Con lista de precios")
    elif offer.asked_for == "precios":
        lines.append("⚠️ Sin lista de precios: dice que no la tiene" if offer.has_none
                     else "⏳ Sin lista de precios todavía: se la pedí")
    elif kinds == {"sin_leer"}:
        lines.append("❔ No lo pude abrir: fijate vos si trae precios")
    else:
        lines.append("⚠️ Sin lista de precios")
    if not kinds & set(MATERIAL):
        lines.append("⚠️ Sin brochure: dice que no lo tiene" if offer.asked_for == "brochure" and offer.has_none
                     else "⏳ Sin brochure todavía: se lo pedí" if offer.asked_for == "brochure"
                     else "⚠️ Solo la lista de precios, sin brochure")
    if any(d.reading.get("precios_sueltos") for d in documents) and not kinds & set(WITH_PRICES):
        lines.append("El brochure trae algún precio suelto, no la lista")
    return lines


def _and(words: list[str]) -> str:
    """ "departamentos, oficinas y locales" """
    return ", ".join(words[:-1]) + f" y {words[-1]}" if len(words) > 1 else "".join(words)


def _price(amount: int, currency: str | None) -> str:
    return f"{MONEY.get(currency or 'USD', 'USD')} {amount:,}".replace(",", ".")


def project_facts(offer: SellerOffer, documents: list[OfferDocument]) -> dict:
    """What the PDFs say of the project (the first PDF that says each thing: the brochure goes first)."""
    ordered = sorted(documents, key=lambda d: d.kind not in MATERIAL)
    facts: dict = {}
    for reading in (d.reading for d in ordered):
        for name in ("proyecto", "desarrolladora", "ciudad", "barrio", "unidades", "precio_desde", "precio_hasta",
                     "moneda", "entrega", "resumen"):
            if facts.get(name) in (None, "") and reading.get(name) not in (None, ""):
                facts[name] = reading[name]
        facts.setdefault("tipos", [])
        facts["tipos"] += [t for t in reading.get("tipos") or [] if t not in facts["tipos"]]
    return facts


def project_lines(offer: SellerOffer, documents: list[OfferDocument]) -> list[str]:
    """The project in two or three lines: name and place, what it has, and the AI's summary."""
    facts = project_facts(offer, documents)
    place = ", ".join(p for p in (facts.get("barrio"), facts.get("ciudad")) if p)
    head = " · ".join(p for p in (offer.project or "Proyecto sin nombre", place,
                                  f"de {facts['desarrolladora']}" if facts.get("desarrolladora") else None) if p)
    prices = None
    if facts.get("precio_desde"):
        prices = f"desde {_price(facts['precio_desde'], facts.get('moneda'))}" + (
            f" hasta {_price(facts['precio_hasta'], facts.get('moneda'))}"
            if (facts.get("precio_hasta") or 0) > facts["precio_desde"] else "")
    what = " · ".join(p for p in (
        _and([TYPE_NAMES.get(t, t) for t in facts["tipos"][:3]]).capitalize() or None,
        f"{facts['unidades']} unidades" if facts.get("unidades") else None, prices,
        f"entrega {facts['entrega']}" if facts.get("entrega") else None) if p)
    return [line for line in (head, what, facts.get("resumen")) if line]


STAGES = {"en_pozo": "En pozo", "terminada": "Terminado"}


def draft_typologies(draft: dict) -> list[dict]:
    """Each typology of a drafted project as the advisor sees it: name, area, rooms, units for sale, "desde"."""
    rows = []
    for typology in draft["spec"]["typologies"]:
        units = [u for u in draft["units"] if u["typology"] in typology["list"]]
        selling = [u for u in units if u["status"] == "disponible" and u["price"]]
        cheapest = min(selling, key=lambda u: u["price"]) if selling else None
        areas = [u["area_m2"] for u in units if u["area_m2"]]
        rows.append({"name": typology["name"], "type": typology["property_type"], "bedrooms": typology["bedrooms"],
                     "bathrooms": typology["bathrooms"],
                     "area": _area(min(areas), max(areas)) if areas else _area(typology.get("area_m2"), None),
                     "units": len(units), "selling": len(selling),
                     "from": _price(cheapest["price"], cheapest["currency"]) if cheapest
                     else _price(typology["price"], typology.get("currency")) if typology.get("price") else None,
                     "photos": len(typology.get("photos", []))})
    return rows


def _area(low: float | None, high: float | None) -> str | None:
    def show(value: float) -> str:
        return f"{value:g}".replace(".", ",")
    if not low:
        return None
    return f"{show(low)} m²" if not high or round(high, 1) == round(low, 1) else f"{show(low)} a {show(high)} m²"


def draft_facts(draft: dict) -> dict:
    """The project's own lines for the advisor (Telegram and the panel say the same)."""
    spec = draft["spec"]
    place = spec["location"]
    when = spec.get("delivery_text") or spec.get("delivery")
    validity = (spec.get("price_list") or {}).get("valid_until")
    return {"name": spec.get("name"), "developer": spec.get("developer"),
            "place": ", ".join(x for x in (place.get("neighborhood"), place.get("city")) if x) or None,
            "address": place.get("address"), "located": place.get("latitude") is not None,
            "map": (f"https://www.google.com/maps?q={place['latitude']},{place['longitude']}"
                    if place.get("latitude") is not None else None),
            "stage": " · ".join(x for x in (STAGES.get(spec.get("stage") or ""), f"entrega {when}" if when else None)
                                if x) or None,
            "payment": spec.get("payment_plan") or [], "extras": spec.get("extras") or [],
            "amenities": spec.get("amenities") or [], "description": spec.get("description") or "",
            "price_list": " · ".join(x for x in ((spec.get("price_list") or {}).get("name"),
                                               f"vale hasta {validity}" if validity else None) if x) or None}


REUSED_STATUS = {"pendiente": "todavía no lo decidiste", "aceptada": "lo aceptaste", "rechazada": "lo rechazaste"}
CHANGE_LINES = {  # (one unit, several units)
    "vendidas": ("se vendió", "se vendieron"), "reservadas": ("se reservó", "se reservaron"),
    "ya_no_estan": ("ya no está en la lista (queda vendida)", "ya no están en la lista (quedan vendidas)"),
    "volvieron": ("volvió a la venta", "volvieron a la venta"), "nuevas": ("es nueva", "son nuevas")}


def _units(n: int) -> str:
    return f"{n} unidad" if n == 1 else f"{n} unidades"


def _codes(codes: list[str], shown: int = 6) -> str:
    return ", ".join(codes[:shown]) + (f" y {len(codes) - shown} más" if len(codes) > shown else "")


def reused_line(draft: dict) -> str | None:
    """The same PDFs came before: "🔁 Son los mismos PDF que te mandó Ana el 05/11 (lo rechazaste)…"."""
    earlier = draft.get("reused")
    if not earlier:
        return None
    when = datetime.fromisoformat(earlier["date"]).strftime("%d/%m")
    return (f"🔁 Son los mismos PDF que te mandó {earlier['sender'] or 'otra persona'} el {when} "
            f"({REUSED_STATUS.get(earlier['status'], earlier['status'])}): no los leí de nuevo.")


def unverified_line(draft: dict) -> str | None:
    """A list that came as a photo (or a scanned PDF): its numbers could not be checked against a text."""
    if not draft.get("unverified"):
        return None
    if draft.get("mode") == "actualizar":
        return "⚠️ La lista vino en foto: no pude comparar sus precios con un texto. Revisá los cambios antes de aceptar."
    return ("⚠️ La lista vino en foto: no pude comparar sus precios con un texto. Al aceptarlo se carga sin publicar: "
            "revisá los precios en Propiedades y publicalo.")


def doubtful_line(draft: dict) -> str | None:
    doubtful = draft.get("doubtful") or []
    if not doubtful:
        return None
    shown = "; ".join(f"{u['code']} ({u['why']})" for u in doubtful[:3]) + (" y más" if len(doubtful) > 3 else "")
    updating = draft.get("mode") == "actualizar"
    return (f"⚠️ {_units(len(doubtful))} con precio dudoso, "
            + ("no la" if len(doubtful) == 1 else "no las") + (" cambio" if updating else " cargo")
            + f": {shown}. Si está{'' if len(doubtful) == 1 else 'n'} bien, incluila"
            + ("" if len(doubtful) == 1 else "s") + " en el panel.")


def change_lines(draft: dict) -> list[str]:
    """A new price list of a loaded project: what it changes (services/project_update.py); its brochure again: that
    it was not read."""
    if draft.get("mode") == "existente":
        return [(f"«{draft['spec']['name']}» ya está cargado: no lo leí de nuevo. Si te mandan su lista de precios "
                 "nueva, la comparo con la cargada.")]
    found, name = draft["changes"], draft["spec"]["name"]
    lines = [f"«{name}» ya está cargado: comparé la lista nueva con la cargada, unidad por unidad."]
    if found["precios"]:
        prices = found["precios"]
        shown = ", ".join(f"{code} {_price(old, currency)} → {_price(new, currency)}"
                          for code, old, new, currency in prices[:3])
        lines.append(f"• {len(prices)} precio{' cambió' if len(prices) == 1 else 's cambiaron'}: {shown}"
                     + (f" y {len(prices) - 3} más" if len(prices) > 3 else ""))
    for key, (one, several) in CHANGE_LINES.items():
        if found[key]:
            lines.append(f"• {_units(len(found[key]))} {one if len(found[key]) == 1 else several}: {_codes(found[key])}")
    if len(found["ya_no_estan"]) >= 3 and len(found["ya_no_estan"]) > found["a_la_venta"] / 2:
        lines.append("⚠️ Faltan muchas de las que estaban a la venta: fijate si es la lista completa antes de aceptar.")
    if not any(found[key] for key in project_update.CHANGES):
        lines.append("• La lista es igual a la cargada: no cambia nada.")
    if draft.get("outside"):
        lines.append(f"⚠️ {outside_text(draft['outside'])}: no {'la' if len(draft['outside']) == 1 else 'las'} agrego.")
    return lines


def outside_text(outside: list[dict]) -> str:
    """ "2 unidades de una tipología que no está cargada (Penthouse)" """
    names = list(dict.fromkeys(u["typology"] for u in outside))
    which = "una tipología que no está cargada" if len(names) == 1 else "tipologías que no están cargadas"
    return f"{_units(len(outside))} de {which} ({', '.join(names)})"


def draft_lines(draft: dict) -> list[str]:
    """The project as the advisor's Telegram message shows it."""
    if draft.get("mode"):
        return change_lines(draft) + [line for line in (unverified_line(draft), doubtful_line(draft),
                                                        reused_line(draft)) if line] + (
            [f"⚠️ {len(draft['problems'])} datos de la lista no coinciden con el PDF: revisalos en el panel."]
            if draft.get("problems") else [])
    facts = draft_facts(draft)
    head = " · ".join(x for x in (facts["name"], facts["place"], f"de {facts['developer']}" if facts["developer"]
                                  else None) if x)
    lines = [head]
    if facts["stage"] or facts["payment"]:
        lines.append(" · ".join(x for x in (facts["stage"], ", ".join(facts["payment"][:4]) or None) if x))
    if facts["address"] or facts["located"]:
        lines.append(f"📍 {facts['address'] or 'Ubicación marcada'}" + (" (en el mapa)" if facts["located"] else ""))
    for row in draft_typologies(draft):
        detail = " · ".join(x for x in (row["area"], f"{row['selling']} de {row['units']} disponibles"
                                        if row["units"] else None, f"desde {row['from']}" if row["from"] else None)
                            if x)
        lines.append(f"• {row['name']}: {detail}" if detail else f"• {row['name']}")
    lacking = missing(draft)
    if lacking:
        lines.append("⚠️ Falta: " + ", ".join(m.label for m in lacking[:6]) + (" y más" if len(lacking) > 6 else "")
                     + ". Completalo en el panel (Captaciones) antes de aceptar, o se carga sin publicar.")
    if draft.get("problems"):
        lines.append(f"⚠️ {len(draft['problems'])} datos de la lista no coinciden con el PDF: revisalos en el panel.")
    return lines + [line for line in (unverified_line(draft), doubtful_line(draft), reused_line(draft)) if line]


async def publish_draft(session: AsyncSession, offer: SellerOffer) -> str:
    """The accepted project, loaded with the same importer as the official ones: published when nothing is missing,
    as drafts otherwise. Never over a project of the same name already loaded. A new price list of a loaded project
    updates it (services/project_update.py). Returns a line for the advisor."""
    draft = offer.draft
    if draft.get("mode") == "existente":
        offer.project_id, offer.draft_status = UUID(draft["project_id"]), "cargada"
        return "Ya lo tenías cargado: no cambié nada."
    if draft.get("mode") == "actualizar":
        return await project_update.apply_update(session, offer)
    spec = draft["spec"]
    if not spec.get("name") or not spec["location"].get("city"):
        offer.draft_status = "fallo"
        return "No lo pude cargar: le falta el nombre o la ciudad. Completalo en el panel."
    if any(t["property_type"] is None for t in spec["typologies"]) or not spec["typologies"]:
        offer.draft_status = "fallo"
        return "No lo pude cargar: falta el tipo de alguna tipología. Completalo en el panel."
    if await session.scalar(select(Project.id).where(Project.tenant_id == offer.tenant_id,
                                                     Project.name == spec["name"])):
        offer.draft_status = "fallo"
        return f"Ya tenés cargado un proyecto «{spec['name']}»: no lo cargué de nuevo para no pisarlo."
    tenant = await session.get(Tenant, offer.tenant_id)
    complete = not missing(draft) and not draft.get("unverified")  # a list in a photo: the advisor checks it first
    written: list = []
    try:
        async with session.begin_nested():
            project, listings, _ = await project_import.load(
                session, tenant, spec, draft["units"], drafts_folder(offer.id), publish=complete, texts=True,
                written=written, actor="captacion")
    except Exception:  # a draft the importer refuses: the offer stays accepted, the advisor loads it by hand
        logger.exception("could not load the project of offer %s", offer.id)
        for path in written:
            path.unlink(missing_ok=True)
        offer.draft_status = "fallo"
        return "No lo pude cargar en el sistema: avisá a soporte (el error quedó anotado)."
    offer.project_id, offer.draft_status = project.id, "cargada"
    codes = ", ".join(p.reference_code for p in listings)
    units = sum(len(p.units) for p in listings)
    doubtful = draft.get("doubtful") or []
    left_out = (f" No cargué {_units(len(doubtful))} con precio dudoso ({_codes([u['code'] for u in doubtful], 5)}): "
                + ("agregala a mano si está bien." if len(doubtful) == 1 else "agregalas a mano si están bien.")
                if doubtful else "")
    why = ("la lista vino en foto, revisá sus precios en Propiedades y publicalo" if draft.get("unverified")
           and not missing(draft) else "le faltan datos. Completalos en Propiedades y publicalo")
    return (f"Lo cargué y publiqué: {codes} ({len(listings)} tipologías, {units} unidades). El bot ya lo ofrece."
            if complete else f"Lo cargué sin publicar ({codes}): {why}.") + left_out


def document_label(document: OfferDocument) -> str:
    """ "Brochure · 19 págs · 11,4 MB" """
    size = (f"{document.size_bytes / 1024 / 1024:.1f} MB".replace(".", ",") if document.size_bytes >= 1024 * 1024
            else f"{max(round(document.size_bytes / 1024), 1)} KB")
    pages = f"{document.pages} pág{'s' if document.pages != 1 else ''}" if document.pages else None
    name = DOCUMENT_NAMES[document.kind]
    return " · ".join(p for p in (name[:1].upper() + name[1:], pages, size) if p)


async def _agent(session: AsyncSession, offer: SellerOffer) -> Agent | None:
    """Its advisor: the owner's agent, or the first active one with Telegram connected (one in the demo)."""
    agent = await session.get(Agent, offer.agent_id) if offer.agent_id else None
    if agent is None:
        agent = await session.scalar(select(Agent).where(Agent.tenant_id == offer.tenant_id, Agent.is_active,
                                                         Agent.telegram_user_id.is_not(None))
                                     .order_by(Agent.created_at).limit(1))
        offer.agent_id = agent.id if agent else None
    return agent


DRAFT_NOTICES = {  # the advisor's message on a read brochure offer: (its first line, the question at its end)
    "nuevo": ("📄 Te mandaron un proyecto para que lo vendas",
              ("¿Te interesa venderlo? Con «Me interesa» se carga y se publica (el bot empieza a ofrecerlo), y le aviso "
               "al dueño y te paso su contacto; con «No, gracias» le agradezco de tu parte. Lo ves completo en el "
               "panel, en Captaciones.")),
    "actualizar": ("📄 Te mandaron una lista de precios nueva de un proyecto que ya tenés",
                   ("¿Actualizo los precios? Con «Me interesa» actualizo solo lo que cambió, y le aviso al que la mandó "
                    "y te paso su contacto; con «No, gracias» no cambio nada y le agradezco de tu parte. Lo ves "
                    "completo en el panel, en Captaciones.")),
    "existente": ("📄 Te mandaron el brochure de un proyecto que ya tenés",
                  ("No hay nada nuevo para cargar. Con «Me interesa» le aviso al que lo mandó y te paso su contacto; "
                   "con «No, gracias» le agradezco de tu parte.")),
}


def owner_line(lead: Lead) -> str:
    return f"{lead.name or 'sin nombre'}{' · ' + lead.phone if lead.phone else ''}" + (
        " · escribe en portugués" if lead.language == "pt" else "")


async def notice(session: AsyncSession, offer_id: UUID) -> AgentNotice | None:
    """The advisor's Telegram message about a new offer, with the two buttons."""
    offer = await session.get(SellerOffer, offer_id)
    if offer is None:
        return None
    lead = await session.get(Lead, offer.lead_id)
    agent = await _agent(session, offer)
    await session.commit()
    if agent is None or not agent.telegram_user_id:
        return None
    buttons = [("✅ Me interesa", f"{ACCEPT_PREFIX}{offer.id}"), ("✖️ No, gracias", f"{DECLINE_PREFIX}{offer.id}")]
    if offer.kind == "brochure" and offer.draft:
        documents = await documents_of(session, offer.id)
        head, question = DRAFT_NOTICES[offer.draft.get("mode") or "nuevo"]
        text = "\n".join([
            head, f"De: {owner_line(lead)}", *draft_lines(offer.draft),
            *([f"Escribió: {offer.details}"] if offer.details else []),
            "PDF: " + " | ".join(document_label(d) for d in documents) + " (te los mandé arriba)", "", question])
        return AgentNotice(agent.telegram_user_id, text[:3900], buttons)
    if offer.kind == "brochure":
        documents = await documents_of(session, offer.id)
        text = "\n".join([
            "📄 Te mandaron un brochure para que lo vendas", f"De: {owner_line(lead)}", *project_lines(offer, documents),
            *([f"Escribió: {offer.details}"] if offer.details else []), *material_lines(offer, documents),
            "PDF: " + " | ".join(document_label(d) for d in documents) + " (te los mandé arriba)",
            "", ("¿Te interesa venderlo? Con «Me interesa» le aviso que te interesa y te paso su contacto; con «No, "
                 "gracias» le agradezco de tu parte. También podés decidir en el panel, en Captaciones.")])
        return AgentNotice(agent.telegram_user_id, text[:3900], buttons)
    text = (f"🏠 Te ofrecen una propiedad\nDueño: {owner_line(lead)}\n{offer.summary[:1].upper()}{offer.summary[1:]}"
            + (f"\nDetalles: {offer.details}" if offer.details else "")
            + "\n\n¿Te interesa? Con «Me interesa» le aviso que te interesa y te paso su contacto; con «No, gracias» le "
              "agradezco de tu parte. También podés decidir en el panel, en Captaciones.")
    return AgentNotice(agent.telegram_user_id, text[:3900], buttons)


async def files_for_advisor(session: AsyncSession, offer_id: UUID,
                            document_ids: list[UUID] | None = None) -> tuple[str | None, str, list[tuple[str, str]]]:
    """The PDFs of a brochure offer for the advisor's Telegram: (their chat, a line about them, [(file id, caption)]).
    With `document_ids`, only those: the ones that came after the advisor got the offer."""
    offer = await session.get(SellerOffer, offer_id)
    if offer is None:
        return None, "", []
    agent = await _agent(session, offer)
    lead = await session.get(Lead, offer.lead_id)
    documents = [d for d in await documents_of(session, offer_id)
                 if d.telegram_file_id and (document_ids is None or d.id in document_ids)]
    project = offer.project or "su proyecto"
    files = [(d.telegram_file_id, f"📎 {document_label(d)} · {project}") for d in documents]
    labels = " y ".join(DOCUMENT_NAMES[d.kind] for d in documents)
    line = (f"📎 {lead.name or 'El dueño'} te mandó también {labels} de {project}. " + " ".join(material_lines(
        offer, await documents_of(session, offer_id))) + " (también está en el panel, en Captaciones)")
    return (agent.telegram_user_id if agent else None), line, files


async def decide(session: AsyncSession, tenant_id: UUID, offer_id: UUID, accept: bool, via: str) -> tuple[SellerOffer | None, str]:
    """Records the advisor's decision once. Returns the offer and "ok", "not_found" or "already" (decided before)."""
    offer = await session.scalar(select(SellerOffer).where(SellerOffer.id == offer_id, SellerOffer.tenant_id == tenant_id)
                                 .with_for_update())
    if offer is None:
        return None, "not_found"
    if offer.status != "pendiente":
        return offer, "already"
    offer.status, offer.decided_at, offer.decided_via = ("aceptada" if accept else "rechazada"), datetime.now(UTC), via
    if offer.kind == "brochure" and offer.draft:
        if accept:
            offer.draft = {**offer.draft, "loaded": await publish_draft(session, offer)}
        else:
            discard(offer.id)
    return offer, "ok"


async def claim_untold(session: AsyncSession) -> list[UUID]:
    """Decided offers whose owner was not told yet, marked as told so no other run tells them again."""
    rows = await session.execute(update(SellerOffer).where(SellerOffer.status != "pendiente",
                                                           SellerOffer.client_told_at.is_(None))
                                 .values(client_told_at=datetime.now(UTC)).returning(SellerOffer.id))
    return list(rows.scalars())


async def tell(session: AsyncSession, offer_id: UUID) -> ButtonOutcome | None:
    """What to send after the decision: to the owner, and to the advisor when they decided in the panel (on Telegram
    the message with the buttons is replaced instead). An accepted offer opens the contact between the two."""
    offer = await session.get(SellerOffer, offer_id, populate_existing=True)  # decided by another process: reread it
    if offer is None or offer.status == "pendiente":
        return None
    lead = await session.get(Lead, offer.lead_id)
    agent = await _agent(session, offer)
    name, what = advisor_name(lead), offer.summary
    brochure = offer.kind == "brochure"
    # How the advisor's messages name it: "la propiedad de Rosa (una casa…)", "Boquerón Plaza, de Rosa".
    theirs = (f"{offer.project or 'el proyecto'}, de {lead.name or 'el dueño'}" if brochure
              else f"la propiedad de {lead.name or 'el dueño'} ({what})")
    if offer.status == "rechazada":
        thanks = (_say(lead, f"¡Gracias por pasarle {what} a {name}{first_name(lead)}! 🙏 Por ahora no lo va a poder "
                             "tomar. Si más adelante tenés otro, o querés buscar una propiedad, escribime cuando quieras.",
                       f"Obrigado por enviar {'o material do ' + offer.project if offer.project else 'o seu material'} "
                       f"para {name}{first_name(lead)}! 🙏 Por enquanto não vai poder aceitá-lo. Se depois tiver outro, "
                       "ou quiser procurar um imóvel, me escreva quando quiser.") if brochure
                  else _say(lead, f"¡Gracias por ofrecerle tu propiedad a {name}{first_name(lead)}! 🙏 Por ahora no la va "
                                  "a poder tomar. Si más adelante tenés otra, o querés buscar una, escribime cuando quieras.",
                            f"Obrigado por oferecer seu imóvel para {name}{first_name(lead)}! 🙏 Por enquanto não vai "
                            "poder aceitá-lo. Se depois tiver outro, ou quiser procurar um, me escreva quando quiser."))
        return ButtonOutcome(
            "declined", "Listo, le agradezco de tu parte.",
            presser_text=f"✖️ No te interesó {theirs}. Ya le agradecí de tu parte.",
            client_chat=lead.telegram_user_id, client_language=lead.language, client_text=thanks)
    handoff = Handoff(tenant_id=offer.tenant_id, lead_id=lead.id, reason="captacion", status="in_progress",
                      agent_id=agent.id if agent else None,
                      summary=(f"Brochure aceptado para vender: {offer.project or 'proyecto sin nombre'}" if brochure
                               else f"Propiedad ofrecida y aceptada: {what}")[:2000])
    session.add(handoff)
    await session.flush()
    offer.handoff_id = handoff.id
    news = (_say(lead, f"¡Buenas noticias{first_name(lead)}! ✨ A {name} le interesó vender {offer.project or 'tu proyecto'} "
                       "y se va a comunicar con vos.",
                 f"Boas notícias{first_name(lead)}! ✨ {name} se interessou em vender "
                 f"{offer.project or 'o seu projeto'} e vai entrar em contato com você.") if brochure
            else _say(lead, f"¡Buenas noticias{first_name(lead)}! ✨ A {name} le interesó tu propiedad ({what}) y se va a "
                            "comunicar con vos.",
                      f"Boas notícias{first_name(lead)}! ✨ {name} se interessou pelo seu imóvel ({what}) e vai entrar em "
                      "contato com você."))
    decided_here = offer.decided_via == "telegram"
    loaded = f" {offer.draft['loaded']}" if brochure and offer.draft and offer.draft.get("loaded") else ""
    if agent is None or not agent.telegram_user_id:  # nobody to hand the number to: the agency calls them
        return ButtonOutcome("accepted", "Le aviso.", client_chat=lead.telegram_user_id, client_text=news,
                             client_language=lead.language)
    if lead.phone:
        outcome = _hand_over(handoff, lead, agent, lead.phone,
                             presser_text=f"✅ Te interesó {theirs}.{loaded} Te mandé su contacto abajo." if decided_here
                             else None)
        return replace(outcome, client_text=news + _say(lead, " En breve te escribe.", " Logo te escreve."))
    waiting = f"✅ Te interesó {theirs}.{loaded} Le avisé y le pedí su número: te lo paso apenas lo comparta."
    return ButtonOutcome(
        "accepted", "Le aviso y le pido su número.", presser_text=waiting if decided_here else None,
        agent_chat=None if decided_here else agent.telegram_user_id, agent_text=None if decided_here else waiting,
        client_chat=lead.telegram_user_id, ask_client_contact=True, client_language=lead.language,
        client_text=news + _say(lead, f" ¿Le compartís tu número? Tocá el botón de abajo (solo se lo paso a {name}).",
                                f" Pode compartilhar seu número? Toque no botão abaixo (só passo para {name})."),
        awaiting_contact=(lead.telegram_user_id, f"{AWAITING_PREFIX}{handoff.id}"))


async def decide_on_telegram(session: AsyncSession, offer_id: UUID, accept: bool, pressed_by: str) -> ButtonOutcome:
    """The advisor pressed a button of the offer's message."""
    offer = await session.get(SellerOffer, offer_id, populate_existing=True)
    if offer is None:
        return ButtonOutcome("not_found", "No encontré esa propiedad ofrecida.")
    agent = await _agent(session, offer)
    if agent is None or agent.telegram_user_id != pressed_by:
        return ButtonOutcome("forbidden", "Esta propiedad se la ofrecieron a otro asesor.")
    offer, status = await decide(session, offer.tenant_id, offer_id, accept, via="telegram")
    if status == "already":
        return ButtonOutcome("already", "Ya la habías decidido (en el panel o acá).")
    offer.client_told_at = datetime.now(UTC)  # told right now, by this press
    outcome = await tell(session, offer_id)
    await session.commit()
    return outcome


async def overdue_drafts(session: AsyncSession, now: datetime, wait_hours: int,
                         stuck_minutes: int) -> tuple[list[UUID], list[tuple[UUID, str]]]:
    """Brochure offers that waited too long: (offers the advisor gets now, (offer, chat) to read now).
    - asking the sender, who has not answered for `wait_hours`: the advisor gets it with what is missing;
    - being read for `stuck_minutes` (the reading was lost in a restart): the advisor gets the PDFs;
    - the bot asked for the price list (or the brochure) `wait_hours` ago and it never came: read as it is."""
    ready, to_read = [], []
    for offer in await session.scalars(select(SellerOffer).where(
            SellerOffer.kind == "brochure", SellerOffer.status == "pendiente",
            SellerOffer.draft_status.in_(("preguntando", "leyendo")))):
        limit = timedelta(hours=wait_hours) if offer.draft_status == "preguntando" else timedelta(minutes=stuck_minutes)
        if offer.draft_updated_at and now - offer.draft_updated_at >= limit:
            offer.draft_status = "lista"
            ready.append(offer.id)
    if settings.project_drafts:
        for offer in await session.scalars(select(SellerOffer).where(
                SellerOffer.kind == "brochure", SellerOffer.status == "pendiente", SellerOffer.draft_status.is_(None),
                SellerOffer.asked_for.is_not(None), SellerOffer.created_at <= now - timedelta(hours=wait_hours))):
            lead = await session.get(Lead, offer.lead_id)
            if lead and lead.telegram_user_id:
                offer.draft_status, offer.draft_updated_at = "leyendo", now
                to_read.append((offer.id, lead.telegram_user_id))
            else:
                offer.draft_status = "lista"
                ready.append(offer.id)
    await session.commit()
    return ready, to_read


def _forget_photos(offer_id: UUID) -> int:
    if not drafts_folder(offer_id).is_dir():
        return 0
    discard(offer_id)
    return 1


async def forget_old_files(session: AsyncSession, now: datetime) -> tuple[int, int]:
    """Files of decided offers that are no longer needed: (PDFs deleted, photo folders deleted).
    - Declined `declined_files_days` ago: its PDFs (the panel then says they are in the advisor's Telegram, where they
      stay) and the photos taken out of them. Their fingerprints stay, so the same PDFs sent again are known.
    - Loaded `loaded_photos_days` ago: the photos taken out of its brochure, already copied into its listings. Its PDFs
      stay: they are the project's brochure."""
    pdfs = folders = 0
    declined = await session.scalars(select(SellerOffer.id).where(
        SellerOffer.kind == "brochure", SellerOffer.status == "rechazada",
        SellerOffer.decided_at <= now - timedelta(days=settings.declined_files_days)))
    for offer_id in list(declined):
        for document in await documents_of(session, offer_id):
            if document.stored_as:
                path = stored_file(document.stored_as)
                if path:
                    path.unlink(missing_ok=True)
                    pdfs += 1
                document.stored_as = None
        folders += _forget_photos(offer_id)
    loaded = await session.scalars(select(SellerOffer.id).where(
        SellerOffer.kind == "brochure", SellerOffer.status == "aceptada", SellerOffer.draft_status == "cargada",
        SellerOffer.decided_at <= now - timedelta(days=settings.loaded_photos_days)))
    for offer_id in list(loaded):
        folders += _forget_photos(offer_id)
    await session.commit()
    return pdfs, folders
