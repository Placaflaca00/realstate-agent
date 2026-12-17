"""Step 2 and 3 of a turn: decide what to do and get the facts. Plain code, fixed rules: for each intent, which query
runs and which reply template is filled. The AI has no say here."""
import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from ..ai.schemas import SearchFilters, SellerInfo, Understanding
from ..core.config import settings
from ..models import Handoff, Lead, Project, Property, SellerOffer, Tenant, Visit
from ..services import knowledge, project_update, seller_offers
from ..services.documents import KEPT, MATERIAL, PDF_LINE, WITH_PRICES, ReceivedDocument
from ..services.google_maps import GoogleMapsClient
from ..services.history import BuildingOption, DialogueState, ZoneOption
from ..services.photo_sets import AMENITY_SETS, BUILDING_SETS, asked_sets, of_sets, section_photos
from ..services.photos import listing_photo_urls
from ..services.project_checklist import MAX_ASKS, apply_answer, to_ask
from ..services.property_search import fold, zone_parts
from ..services.scheduling import VisitScheduler, human
from ..services.units import project_of
from . import replies as es
from .cards import Card, Option, building_cards, group, result_cards, typology_cards
from .facts import (
    Pin,
    SearchOutcome,
    avoided_zone,
    card,
    details,
    find_property,
    format_price,
    has_criteria,
    has_location,
    lowest_price,
    normalize_code,
    overview,
    properties_by_code,
    round_price,
    search,
    siblings_of,
    similar_filters,
    similar_to,
    visit_rules,
    without_exclusions,
)
from .records import discard, mark_interest, open_handoff, record_consent, record_signals, save_criteria
from .texts import texts as r  # replies in the client's language; `es` for what agents read
from .understanding import names_building
from .writer import Draft

logger = logging.getLogger(__name__)

PAGE = 3  # listings shown at once
CLARIFY = {"elegir_propiedad", "cual_propiedad", "codigo_inexistente", "cual_comparar"}  # replies that ask "which one?"
LAND_TYPES = {"terreno", "quinta", "estancia"}  # "más grande" means more land, not more built m²
ROOT = Path(__file__).resolve().parents[3]
# Agency questions whose answer is about papers: the agent sees "pregunta por documentación legal".
PAPERWORK = {"documentos", "proceso_compra", "gastos"}
PAYMENT_TOPICS = {"financiacion", "formas_pago"}  # answered from the project's own plan when there is one


def load_faq(path: str = settings.agency_faq_file) -> dict[str, str]:
    """The agency's own answers (agency_faq.json). Empty answers are left out: those questions go to an agent."""
    file = Path(path) if Path(path).is_absolute() else ROOT / path
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("agency FAQ %s not readable: agency questions go to an agent", file)
        return {}
    return {topic: answer.strip() for topic, answer in data.items()
            if not topic.startswith("_") and isinstance(answer, str) and answer.strip()}
SELF_GREETING = {"bienvenida", "bienvenida_de_nuevo", "saludo", "presentar_propiedad", "error"}
SELLER_FIELDS = ("operacion", "tipo", "zona", "dormitorios", "m2", "precio")
# An owner or developer who says they have a brochure is asked for the PDF instead of the questions.
BROCHURE_WORDS = re.compile(r"\b(brochure|brochur|broshure|brouchure|brochu|folleto|lista de precios|tabela|pdf)\b",
                            re.IGNORECASE)
ROOMS_MATTER = {"casa", "departamento", "duplex", "quinta"}
MAX_PHOTOS = 10  # photos sent at once (a Telegram album)


@dataclass
class Turn:
    """One client message being handled."""

    session: AsyncSession
    tenant: Tenant
    lead: Lead
    state: DialogueState
    text: str
    now: datetime
    returning: dict | None = None  # facts about a client who comes back after a long pause
    asked: str | None = None       # what the bot asked in its previous message (state.pending before this turn)
    first_contact: bool = False    # the client's very first message to us: the advisor's welcome and signature
    origin: str = "chat"           # where it came from: "chat" (wrote to us), "web" (a website button), "foto"


@dataclass
class Outcome:
    draft: Draft
    photos: list[str] = field(default_factory=list)
    listing: Property | None = None  # the one listing this reply is about, when there is one
    extra: list[Draft] = field(default_factory=list)  # answers to other requests in the same message, sent after
    handoff: Handoff | None = None  # a new request for an agent: the agent must be notified
    visit: Visit | None = None      # a pre-booked visit: the agent must be asked to confirm it
    offer: SellerOffer | None = None  # an owner's property for the advisor: they must be asked to decide
    off_topic: bool = False
    footer: str | None = None       # sent as is after everything else (the advisor's signature on a first message)
    card_photo: str | None = None   # the reply goes as this photo's caption (a listing opened from the website)
    # PDFs that joined a brochure the advisor already got: (offer id, document ids), she gets them on Telegram
    offer_update: tuple[UUID, list[UUID]] | None = None
    draft_offer: UUID | None = None  # brochure, step 2: its PDFs are complete, the whole project is read now
    also_read: list[UUID] = field(default_factory=list)  # other projects sent at once: read now too, asked after
    ready_offer: UUID | None = None  # brochure, step 2: nothing more to ask the sender, the advisor gets it now
    also_ready: list[UUID] = field(default_factory=list)  # other projects of theirs complete in the same turn
    question: UUID | None = None     # a question for the advisor, who may answer it on Telegram (services/knowledge.py)
    cards: list[Card | Pin] = field(default_factory=list)  # sent after the reply: one message per result (cards.py)
    closing: str | None = None       # sent after the cards: the question that ends them


def same_zone(a: str, b: str) -> bool:
    """ "country club" and "Paraná Country Club" name the same zone: one contains the other (accents, case ignored).
    A region contains its cities ("Central" and "Luque"), and "barrio cerrado" every gated community."""
    parts_a, parts_b = zone_parts(a) or [fold(a)], zone_parts(b) or [fold(b)]
    return any(x and y and (x in y or y in x) for x in parts_a for y in parts_b)


def same_word(a: str, b: str) -> bool:
    a, b = fold(a), fold(b)
    return bool(a and b and (a in b or b in a))


def merge_filters(base: SearchFilters | None, new: SearchFilters | None, remove: list[str]) -> SearchFilters:
    """The search after this message: what the client changed replaces what they had; the rest stays. A new zone
    replaces the old zone as a whole ("y en el country?" after "en Ciudad del Este" means the country, not both).
    What the client rules out ("no quiero más country club") adds up turn after turn, and is no longer searched for;
    naming that zone or type again brings it back."""
    merged = (base or SearchFilters()).model_copy(deep=True)
    for criterion in remove:
        if criterion == "operacion":
            merged.operation = merged.stage = None
        elif criterion == "etapa":
            merged.stage = None
        elif criterion == "tipo":
            merged.property_types = []
            if not (new and new.exclude_property_types):  # "cualquier tipo": nothing ruled out either
                merged.exclude_property_types = []
        elif criterion == "zona":
            merged.cities, merged.neighborhoods, merged.near = [], [], []
            if not (new and new.exclude_zones):  # "cualquier zona"; but "no quiero más X" drops X and rules it out
                merged.exclude_zones = []
        elif criterion == "precio":
            merged.min_price = merged.max_price = None
            merged.below_price = False
        elif criterion == "dormitorios":
            merged.min_bedrooms = merged.max_bedrooms = None
        elif criterion == "banos":
            merged.min_bathrooms = None
        elif criterion == "superficie":
            merged.min_built_m2 = merged.min_land_m2 = None
        elif criterion == "comodidades":
            merged.must_have, merged.must_not_have = [], []
        elif criterion == "orden":
            merged.sort = None
    if new is None:
        return merged
    if new.operation:
        switched = merged.operation and merged.operation != new.operation and \
            {merged.operation, new.operation} != {"venta", "inversion"}  # buying and investing share a budget
        if switched and new.min_price is None and new.max_price is None:
            # A budget to buy is not a rent (nor a monthly rent a nightly one): switching drops it.
            merged.min_price = merged.max_price = None
            merged.below_price = False
        merged.operation = new.operation
        if new.operation != "inversion" and not new.stage:
            merged.stage = None  # "en pozo" is only for investors: buying to live in or renting drops it
    if new.stage:
        merged.stage = new.stage
        if new.stage == "en_pozo":
            merged.operation = "inversion"
    if new.property_types:
        merged.property_types = list(new.property_types)
    if new.cities or new.neighborhoods or new.near:
        merged.cities, merged.neighborhoods, merged.near = list(new.cities), list(new.neighborhoods), list(new.near)
    if new.min_price is not None or new.max_price is not None:
        merged.min_price, merged.max_price, merged.currency = new.min_price, new.max_price, new.currency
        merged.below_price = new.below_price
    for name in ("min_bedrooms", "max_bedrooms", "min_bathrooms", "min_built_m2", "min_land_m2"):
        if getattr(new, name) is not None:
            setattr(merged, name, getattr(new, name))
    # "monoambiente" after "3 dormitorios" (or the other way round) replaces it instead of finding nothing.
    if new.min_bedrooms is not None and new.max_bedrooms is None and (merged.max_bedrooms or 0) < new.min_bedrooms:
        merged.max_bedrooms = None
    if new.max_bedrooms is not None and new.min_bedrooms is None and (merged.min_bedrooms or 0) > new.max_bedrooms:
        merged.min_bedrooms = None
    if new.property_types and "departamento" not in new.property_types and new.max_bedrooms is None:
        merged.max_bedrooms = None  # a monoambiente is an apartment: "¿y casas?" does not keep it
    if new.must_have:
        merged.must_have = list(new.must_have)
    merged.must_not_have = [word for word in merged.must_not_have
                            if not any(same_word(word, wanted) for wanted in new.must_have)]
    merged.must_not_have += [word for word in new.must_not_have
                             if not any(same_word(word, known) for known in merged.must_not_have)]
    merged.must_have = [word for word in merged.must_have
                        if not any(same_word(word, unwanted) for unwanted in new.must_not_have)]
    if new.sort:
        merged.sort = new.sort
    named = [*new.cities, *new.neighborhoods, *(place.name for place in new.near if place.name)]
    merged.exclude_zones = [zone for zone in merged.exclude_zones if not any(same_zone(zone, name) for name in named)]
    merged.exclude_property_types = [kind for kind in merged.exclude_property_types if kind not in new.property_types]
    for zone in new.exclude_zones:
        if zone.strip() and not any(same_zone(zone, known) for known in merged.exclude_zones):
            merged.exclude_zones.append(zone.strip())
    merged.exclude_property_types += [kind for kind in new.exclude_property_types
                                      if kind not in merged.exclude_property_types]
    if new.exclude_zones:
        def wanted(name: str | None) -> bool:
            return not (name and any(same_zone(name, zone) for zone in new.exclude_zones))
        merged.cities = [city for city in merged.cities if wanted(city)]
        merged.neighborhoods = [hood for hood in merged.neighborhoods if wanted(hood)]
        merged.near = [place for place in merged.near if wanted(place.name)]
    merged.property_types = [kind for kind in merged.property_types if kind not in new.exclude_property_types]
    return merged


def in_dollars(filters: SearchFilters) -> tuple[SearchFilters, str | None]:
    """A budget in reais, in dollars at the agency's rate (settings.usd_to_brl), and a note saying so. Without a rate
    the budget is dropped and the note asks for it in dollars: listings are priced in dollars or guaraníes."""
    if filters.currency != "BRL":
        return filters, None
    reais = filters.max_price if filters.max_price is not None else filters.min_price
    if settings.usd_to_brl <= 0 or reais is None:
        dropped = filters.model_copy(update={"min_price": None, "max_price": None, "below_price": False, "currency": "USD"})
        return dropped, r.ASK_BUDGET_IN_DOLLARS if reais is not None else None

    def dollars(value: int | None) -> int | None:
        return None if value is None else round_price(value / settings.usd_to_brl, "USD")

    converted = filters.model_copy(update={"min_price": dollars(filters.min_price), "max_price": dollars(filters.max_price),
                                           "currency": "USD"})
    rate = f"{settings.usd_to_brl:.2f}".replace(".", ",")
    note = r.FROM_REAIS.format(reais=es._amount(reais), dollars=es._amount(dollars(reais)), rate=rate)
    return converted, note


def parse_day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


class DialogueManager:
    def __init__(self, maps: GoogleMapsClient, scheduler: VisitScheduler | None, timezone: str = settings.tenant_timezone,
                 faq: dict[str, str] | None = None):
        self.maps, self.scheduler, self.tz = maps, scheduler, ZoneInfo(timezone)
        self.faq = load_faq() if faq is None else faq

    # ---------- entry points ----------

    async def respond(self, t: Turn, u: Understanding) -> Outcome:
        if u.nombre and not t.lead.name:
            t.lead.name = u.nombre.strip()[:160]
        handler = {
            "saludo": self._greeting, "buscar": self._search, "panorama": self._overview, "ver_mas": self._more,
            "ver_propiedad": self._details, "descartar": self._discard, "similares": self._similar,
            "comparar": self._compare, "consulta": self._consult,
            "pregunta_propiedad": self._question, "fotos": self._photos, "agendar_visita": self._visit,
            "hablar_con_asesor": self._advisor, "vender": self._seller, "afirmacion": self._yes, "negacion": self._no,
            "agradecimiento": self._thanks, "no_escribir_mas": self._stop_writing, "fuera_de_tema": self._off_topic,
            "no_entendido": self._not_understood,
        }[u.intent]
        outcome = await handler(t, u)
        if u.intent != "no_entendido":
            t.state.not_understood = 0
        if outcome.listing is not None:
            self._flag_avoided(t, outcome.listing, outcome.draft)
        for extra in u.tambien if outcome.draft.kind not in CLARIFY else []:
            # "Mandame fotos y decime si acepta mascotas": each request is answered, in order, in one reply.
            # A listing named in the extra request wins; otherwise it is about the same listing as the main one.
            focus = outcome.listing.reference_code if outcome.listing else u.codigo
            code = extra.codigo or (None if extra.posicion else focus)
            more = Understanding(intent=extra.intent, codigo=code, posicion=None if code else extra.posicion,
                                 pregunta=extra.pregunta, tema=extra.tema, dia=extra.dia, horario=extra.horario)
            added = await {"fotos": self._photos, "ver_propiedad": self._details, "pregunta_propiedad": self._question,
                           "consulta": self._consult, "agendar_visita": self._visit}[extra.intent](t, more)
            if added.draft.kind in CLARIFY:
                continue  # one question back at a time: the main reply already says what the bot needs
            if added.listing is not None:
                self._flag_avoided(t, added.listing, added.draft)
            outcome.extra.append(added.draft)
            outcome.photos = outcome.photos or added.photos
            outcome.handoff = outcome.handoff or added.handoff
            outcome.visit = outcome.visit or added.visit
            outcome.listing = outcome.listing or added.listing
        return outcome

    async def from_listing(self, t: Turn, code: str, from_photo: bool) -> Outcome:
        """The client tapped a listing on the website, or sent a photo the code recognized."""
        prop = await find_property(t.session, t.tenant.id, code)
        if prop is None:
            return Outcome(Draft("cual_propiedad", r.WHICH_PROPERTY, rephrase=False))
        if prop.status != "disponible":
            return self._not_available(t, prop)
        state = t.state
        seen_before = prop.reference_code == state.current or prop.reference_code in state.seen()
        state.current = prop.reference_code
        await mark_interest(t.session, t.lead, [prop], "vista", source="foto" if from_photo else "web")
        record_signals(t.session, t.lead, [prop], "foto_cliente" if from_photo else "web")
        item = card(prop)
        # From the website, what they hear depends on who they are to us: a new client is welcomed (and the advisor
        # signs); one who wrote in this chat a little while ago (the same session, NEW_SESSION_AFTER_HOURS) goes
        # straight to it, without greeting them again; one who comes back after a pause is welcomed back.
        if from_photo or t.first_contact:
            text = r.introduce(item, t.lead.name, from_photo)
        elif state.bot_turns:
            text = r.introduce_again(item, seen_before)
        else:
            text = r.introduce_back(item, t.lead.name, t.returning)
        kind = "foto_reconocida" if from_photo else "presentar_propiedad"
        outcome = Outcome(Draft(kind, text, facts={"propiedad": item}, must_keep=[prop.reference_code],
                                rephrase=from_photo), listing=prop)
        if not from_photo:  # the chat shows what they are looking at: its photo, with this card under it
            outcome.card_photo = next(iter(await listing_photo_urls(t.session, prop.id, limit=1)), None)
        self._flag_avoided(t, prop, outcome.draft)
        self._flag_over_budget(t, prop, outcome.draft)
        return outcome

    def _flag_over_budget(self, t: Turn, prop: Property, draft: Draft) -> None:
        """A listing picked on the website above the budget they told us in this chat: said, with what we can do."""
        filters = t.state.filters
        if not filters or not filters.max_price or filters.currency != prop.currency or prop.price <= filters.max_price * 1.05:
            return
        note = r.OVER_BUDGET.format(budget=format_price(filters.max_price, filters.currency, prop.operation))
        draft.note = f"{draft.note} {note}" if draft.note else note

    async def similar_to_photo(self, t: Turn, photo: dict) -> Outcome:
        """A photo that is not one of ours: a vision model described it; this search finds similar listings."""
        filters = similar_filters(photo, t.state.filters)
        outcome = await search(t.session, self.maps, t.tenant.id, t.lead.id, filters)
        if not outcome.found and filters.property_types:
            outcome = await search(t.session, self.maps, t.tenant.id, t.lead.id,
                                   filters.model_copy(update={"property_types": []}))
        found = outcome.found
        if not found:
            return Outcome(Draft("foto_no_nuestra", r.PHOTO_NOT_OURS))
        page = self._list(t, found, outcome.options)
        return await self._results(t, "parecidas", page, 1, r.PHOTO_SIMILAR_INTRO, outcome.distances,
                                   closing=r.PHOTO_SIMILAR_CLOSING, source="foto")

    async def from_documents(self, t: Turn, documents: list[ReceivedDocument]) -> Outcome:
        """PDFs they sent (Captaciones, brochure mode). What each one is, the code decided (services/documents.py).
        Brochures and price lists go to the advisor at once, as one offer; the bot asks once for what is missing (the
        price list of a brochure without prices, the brochure of a price list alone) and adds it when it comes."""
        kept = [d for d in documents if d.kind in KEPT]
        refused = [d for d in documents if d.kind not in KEPT]
        if not kept:
            return Outcome(Draft("pdf_no_aceptado", self._refused(refused[0]), rephrase=False))
        state = t.state
        note = "\n".join(line for line in t.text.splitlines() if line.strip() and not line.startswith(PDF_LINE))
        projects = await asyncio.to_thread(seller_offers.split_by_project, kept) if len(kept) > 1 else [kept]
        if len(projects) > 1 and settings.project_drafts:
            return await self._several_projects(t, projects, refused, note)
        offer, created, added = await seller_offers.file_documents(t.session, t.tenant.id, t.lead, kept, note, t.now)
        kinds = {d.kind for d in await seller_offers.documents_of(t.session, offer.id)}
        what = r.documents_said([d.kind for d in kept], offer.project)
        prices, material = bool(kinds & set(WITH_PRICES)), bool(kinds & set(MATERIAL))
        ask = None
        # A new price list of a project already loaded needs no brochure: it is compared with the loaded one.
        known = prices and not material and settings.project_drafts and await project_update.loaded_project(
            t.session, offer) is not None
        if offer.asked_for is None and prices and not material and not known:
            offer.asked_for, ask = "brochure", r.PRICE_LIST_ONLY.format(what=what)
        elif offer.asked_for is None and material and not prices and kinds != {"sin_leer"}:
            loose = any(d.some_prices for d in kept)
            offer.asked_for = "precios"
            ask = (r.BROCHURE_SOME_PRICES if loose else r.BROCHURE_NO_PRICES).format(what=what)
        # Step 2: the advisor gets the project once it is read and complete (from_draft), not each PDF as it comes.
        drafting = settings.project_drafts and kinds != {"sin_leer"} and offer.draft_status in (None, "leyendo",
                                                                                                "preguntando")
        read_now = None
        if ask:
            state.pending = "lista_precios" if offer.asked_for == "precios" else "brochure"
            state.brochure_offer = str(offer.id)
            text, kind = ask, "pedir_lo_que_falta"
        elif kinds == {"sin_leer"}:
            text, kind = r.PDF_TOO_HEAVY.format(advisor=r.advisor()), "pdf_sin_leer"
        elif drafting:
            offer.draft_status, offer.draft_updated_at, read_now = "leyendo", t.now, offer.id
            text, kind = r.BROCHURE_READING.format(what=what, advisor=r.advisor()), "brochure_leyendo"
        else:
            template = r.BROCHURE_DONE if created else r.BROCHURE_ADDED
            text, kind = template.format(what=what, advisor=r.advisor()), "brochure_recibido"
        state.seller, state.seller_asked = SellerInfo(), []  # whatever they were answering, the brochure says it
        if t.lead.intent in (None, "desconocido"):
            t.lead.intent = "vender"
        others = " ".join(r.PDF_NOT_BROCHURE_TOO.format(name=d.file_name, what=d.reading.get("que_es") or "otra cosa")
                          for d in refused if d.kind == "otro") or None
        if drafting:  # nothing goes to the advisor yet
            return Outcome(Draft(kind, text, rephrase=False, note=others), draft_offer=read_now)
        return Outcome(Draft(kind, text, rephrase=False, note=others), offer=offer if created else None,
                       offer_update=None if created else (offer.id, [d.id for d in added]))

    async def _several_projects(self, t: Turn, projects: list[list[ReceivedDocument]], refused: list[ReceivedDocument],
                                note: str) -> Outcome:
        """Files of several projects sent at once: one offer each, never one project made of them all. Every one is
        read now; the sender is asked what each still needs one project at a time (from_draft)."""
        reading, said = [], []
        for number, files in enumerate(projects):
            offer, _, _ = await seller_offers.file_documents(t.session, t.tenant.id, t.lead, files,
                                                             note if number == 0 else "", t.now)
            said.append(r.documents_said([d.kind for d in files], offer.project))
            if offer.draft_status in (None, "leyendo", "preguntando"):
                offer.draft_status, offer.draft_updated_at = "leyendo", t.now
                reading.append(offer.id)
        t.state.seller, t.state.seller_asked = SellerInfo(), []
        if t.lead.intent in (None, "desconocido"):
            t.lead.intent = "vender"
        others = " ".join(r.PDF_NOT_BROCHURE_TOO.format(name=d.file_name, what=d.reading.get("que_es") or "otra cosa")
                          for d in refused if d.kind == "otro") or None
        text = r.SEVERAL_PROJECTS_READING.format(count=len(projects), what=r.and_list(said), advisor=r.advisor())
        return Outcome(Draft("brochure_leyendo", text, rephrase=False, note=others),
                       draft_offer=reading[0] if reading else None, also_read=reading[1:])

    async def _waiting_draft(self, t: Turn, but: UUID) -> SellerOffer | None:
        """Another project of the same sender, read and waiting for its questions (sent with others at once)."""
        return await t.session.scalar(
            select(SellerOffer).where(SellerOffer.lead_id == t.lead.id, SellerOffer.kind == "brochure",
                                      SellerOffer.status == "pendiente", SellerOffer.draft_status == "preguntando",
                                      SellerOffer.id != but, SellerOffer.draft.is_not(None))
            .order_by(SellerOffer.created_at).limit(1))

    # ---------- brochure, step 2: the project, completed by asking its sender ----------

    async def from_draft(self, t: Turn, offer_id: UUID) -> Outcome:
        """The project was read (services/project_draft.py): ask its sender the first thing it still needs, or pass
        it to the advisor when nothing is missing (or it could not be read)."""
        offer = await t.session.get(SellerOffer, offer_id)
        if offer is None or offer.status != "pendiente" or offer.draft_status in ("lista", "cargada"):
            return Outcome(Draft("borrador_nada", "", rephrase=False))
        if not offer.draft:
            offer.draft_status = "lista"
            return Outcome(Draft("borrador_enviado", r.DRAFT_SENT.format(advisor=r.advisor()), rephrase=False),
                           ready_offer=offer.id)
        asking = await t.session.get(SellerOffer, UUID(t.state.brochure_offer)) if t.state.brochure_offer else None
        if asking is not None and asking.id != offer.id and asking.status == "pendiente" and \
                asking.draft_status == "preguntando":
            # They are answering about another of their projects: this one's questions come after (_ask_draft), and
            # the question they are answering stays asked.
            offer.draft_status, offer.draft_updated_at = "preguntando", t.now
            t.state.pending = t.asked
            return Outcome(Draft("borrador_nada", "", rephrase=False))
        return await self._ask_draft(t, offer, self._draft_intro(offer))

    @staticmethod
    def _draft_intro(offer: SellerOffer) -> str:
        items = to_ask(offer.draft)
        project = offer.draft["spec"].get("name") or offer.project or "tu proyecto"
        return r.DRAFT_INTRO.format(project=project, advisor=r.advisor(), missing=r.draft_missing(len(items))) \
            if items else ""

    async def project_answer(self, t: Turn, location: tuple[float, float] | None) -> Outcome | None:
        """Their answer to what the bot asked of their project. None when it is not an answer (a question of their
        own): the conversation goes on as usual and the question is asked again at the end."""
        state = t.state
        offer = await t.session.get(SellerOffer, UUID(state.brochure_offer)) if state.brochure_offer else None
        key = state.project_field
        if offer is None or offer.status != "pendiente" or offer.draft_status != "preguntando" or not key:
            return None
        if location is None and (not t.text.strip() or t.text.strip().endswith("?")):
            return None
        draft = offer.draft
        result = await apply_answer(draft, key, t.text, t.now.date(), self.maps, location)
        offer.draft_updated_at = t.now
        if result == "invalido" and draft["asked"].get(key, 0) < MAX_ASKS:
            return await self._ask_draft(t, offer, r.DRAFT_AGAIN, again=key)
        if result == "invalido":
            draft.setdefault("unknown", []).append(key)
        flag_modified(offer, "draft")
        prefix = r.DRAFT_NOTED if result == "ok" else r.DRAFT_SKIPPED.format(advisor=r.advisor())
        return await self._ask_draft(t, offer, prefix)

    async def _ask_draft(self, t: Turn, offer: SellerOffer, prefix: str, again: str | None = None) -> Outcome:
        """The next question of the checklist (or `again`, the same one), or the advisor gets the project. Then the
        next project of theirs waiting for its questions, if they sent several at once."""
        state, draft = t.state, offer.draft
        items = to_ask(draft)
        item = next((i for i in items if i.key == again), None) if again else (items[0] if items else None)
        if item is None:
            offer.draft_status, offer.draft_updated_at = "lista", t.now
            state.brochure_offer = state.project_field = None
            flag_modified(offer, "draft")
            text = prefix + r.DRAFT_DONE.format(advisor=r.advisor())
            following = await self._waiting_draft(t, offer.id)
            if following is None:
                return Outcome(Draft("borrador_listo", text, rephrase=False), ready_offer=offer.id)
            after = await self._ask_draft(t, following, self._draft_intro(following))
            ready = [offer.id] + ([after.ready_offer] if after.ready_offer else []) + after.also_ready
            return Outcome(Draft(after.draft.kind, f"{text}\n\n{after.draft.text}", rephrase=False),
                           ready_offer=ready[0], also_ready=ready[1:])
        draft.setdefault("asked", {})[item.key] = draft["asked"].get(item.key, 0) + 1
        flag_modified(offer, "draft")
        offer.draft_status, offer.draft_updated_at = "preguntando", t.now
        state.pending, state.brochure_offer, state.project_field = "dato_proyecto", str(offer.id), item.key
        question = r.PROJECT_QUESTIONS[item.field].format(typology=item.typology or "")
        return Outcome(Draft("borrador_pregunta", prefix + question, rephrase=False))

    async def draft_reminder(self, t: Turn) -> str | None:
        """The question of their project still waiting, to end a reply that was about something else."""
        state = t.state
        offer = await t.session.get(SellerOffer, UUID(state.brochure_offer)) if state.brochure_offer else None
        if offer is None or offer.draft_status != "preguntando" or not state.project_field:
            return None
        item = next((i for i in to_ask(offer.draft) if i.key == state.project_field), None)
        if item is None:
            return None
        state.pending = "dato_proyecto"
        return r.DRAFT_REMINDER.format(project=offer.draft["spec"].get("name") or offer.project or "tu proyecto",
                                       question=r.PROJECT_QUESTIONS[item.field].format(typology=item.typology or ""))

    def _refused(self, document: ReceivedDocument) -> str:
        if document.kind == "otro":
            return r.PDF_NOT_BROCHURE.format(what=document.reading.get("que_es") or "otra cosa", advisor=r.advisor())
        return {"protegido": r.PDF_LOCKED, "danado": r.PDF_BROKEN}.get(document.kind, r.NOT_A_PDF)

    def open_chat(self, t: Turn, outcome: Outcome) -> None:
        """The first reply of a session greets, whatever was asked. A new client's first reply also thanks them for
        writing and ends with the advisor's signature (and the website, unless they came from it)."""
        if t.state.bot_turns:
            return
        kind = outcome.draft.kind
        if t.first_contact and kind != "error":
            # The website closes the signature, unless they came from it or the reply already gives it.
            outcome.footer = r.signature(with_website=t.origin != "web" and
                                         settings.public_website_url not in outcome.draft.text)
            if kind not in SELF_GREETING:
                outcome.draft.text = r.FIRST_CONTACT_OPENING.format(name=r.name_suffix(t.lead.name)) + outcome.draft.text
            return
        if kind not in SELF_GREETING:
            outcome.draft.text = r.greeting(t.lead.name, returning=bool(t.returning)) + outcome.draft.text

    # ---------- intents ----------

    async def _greeting(self, t: Turn, u: Understanding) -> Outcome:
        if t.returning:
            filters = t.state.filters
            search_text = r.describe_search(filters, exclusions=not has_location(filters)) if has_criteria(filters) else None
            text = r.welcome_back(t.lead.name, t.returning, search_text)
            # Never reworded: where they left off, the catalog and the advisor must all be there.
            return Outcome(Draft("bienvenida_de_nuevo", text, facts=t.returning, rephrase=False))
        if t.state.bot_turns:
            return Outcome(Draft("saludo", r.HELLO_AGAIN))
        # Whoever starts a chat by saying hello gets the advisor's own welcome, as they wrote it: never reworded, and
        # signed (a new client's is signed in open_chat).
        outcome = Outcome(Draft("bienvenida", r.first_contact(t.lead.name, from_web=t.origin == "web"), rephrase=False))
        if not t.first_contact:
            outcome.footer = r.signature(with_website=t.origin != "web")
        return outcome

    async def _search(self, t: Turn, u: Understanding) -> Outcome:
        if u.opcion_zona and t.state.offered_zones:
            return await self._pick_zone(t, u.opcion_zona, u)
        filters = merge_filters(None if u.nueva_busqueda else t.state.filters, u.filtros, u.quitar)
        if u.precio_aproximado and u.filtros and u.filtros.max_price and u.filtros.min_price is None:
            # "Unos 100 mil": a little over is fine (the reply says the limit used).
            filters = filters.model_copy(update={"max_price": round_price(u.filtros.max_price * 1.1, filters.currency)})
        if u.ajuste:
            adjusted = await self._adjust(t, u, filters, u.ajuste)
            if isinstance(adjusted, Outcome):
                return adjusted
            filters = adjusted
        filters, note = in_dollars(filters)
        if not has_criteria(filters):
            t.state.filters = None
            outcome = Outcome(Draft("pedir_datos", r.ASK_SEARCH_DETAILS))
        else:
            outcome = await self.run_search(t, filters)
        if note:
            outcome.draft.note = f"{outcome.draft.note} {note}" if outcome.draft.note else note
        return outcome

    async def _adjust(self, t: Turn, u: Understanding, filters: SearchFilters, how: str) -> SearchFilters | Outcome:
        """ "Algo más barato", "con más dormitorios", "más grande", "puedo estirar un poco": compared with what the
        client was looking at (a listing they name, the one being talked about, or the last page shown), read from the
        database now. The AI never sees these prices."""
        state = t.state
        if u.codigo or u.posicion:  # "como la 2 pero más barata"
            reference, ask = await self._resolve(t, u)
            if ask:
                return Outcome(ask)
            seen = [reference]
        else:
            codes = [state.current] if state.current else state.last_page(PAGE)
            seen = await properties_by_code(t.session, t.tenant.id, codes) if codes else []
        if how == "mas_presupuesto":
            if filters.max_price is None:
                return Outcome(Draft("pedir_presupuesto", r.ASK_BUDGET))
            return filters.model_copy(update={"max_price": round_price(filters.max_price * 1.2, filters.currency),
                                              "below_price": False})
        if how == "mas_grande":
            land = all(kind in LAND_TYPES for kind in ([p.property_type for p in seen] or filters.property_types or ["casa"]))
            sizes = [size for size in ((p.land_area_m2 if land else p.built_area_m2) for p in seen) if size]
            if not sizes:
                return filters.model_copy(update={"sort": "mas_grande"})
            return filters.model_copy(update={"min_land_m2" if land else "min_built_m2": int(round(max(sizes) * 1.1, -1))})
        if how == "mas_barato":
            if not seen:
                return Outcome(Draft("pedir_presupuesto", r.ASK_BUDGET))
            currencies = [p.currency for p in seen]
            currency = max(set(currencies), key=currencies.count)
            cheapest = min(p.price for p in seen if p.currency == currency)
            return filters.model_copy(update={"min_price": None, "max_price": cheapest, "currency": currency,
                                              "below_price": True})
        rooms = [p.bedrooms for p in seen if p.bedrooms]
        if not rooms and not filters.min_bedrooms:
            if filters.max_bedrooms is not None:  # "con una pieza más" after a monoambiente
                return filters.model_copy(update={"min_bedrooms": filters.max_bedrooms + 1, "max_bedrooms": None})
            return Outcome(Draft("pedir_dormitorios", r.ASK_BEDROOMS))
        return filters.model_copy(update={"min_bedrooms": max([*rooms, filters.min_bedrooms or 0]) + 1,
                                          "max_bedrooms": None})

    async def run_search(self, t: Turn, filters: SearchFilters) -> Outcome:
        outcome = await search(t.session, self.maps, t.tenant.id, t.lead.id, filters)
        await self._remember(t, filters)
        if problem := self._place_problem(outcome):
            return problem
        t.state.offered_zones = []
        # "fuera de X" is said when the search has no zone of its own, or when ruling X out removed something.
        search_text = r.describe_search(filters, exclusions=not has_location(filters) or outcome.excluded > 0)
        if outcome.found:
            t.state.misses = 0
            page = self._list(t, outcome.found, outcome.options)
            # A search with no zone can match many listings all over: offer where they are (an overview).
            offer_zones = not has_location(filters) and t.state.total > PAGE
            buildings = all(t.state.option(code) for code in t.state.listed)
            shown_text = search_text
            if outcome.only_en_pozo:  # to buy, only en pozo matches: said first, then what is shown is en pozo
                shown_text = r.describe_search(filters.model_copy(update={"operation": "inversion", "stage": "en_pozo"}),
                                               exclusions=not has_location(filters) or outcome.excluded > 0)
            intro = r.results_intro(t.state.total, len(page), shown_text, sort=filters.sort, buildings=buildings)
            if outcome.only_en_pozo:
                intro = f"{r.ONLY_EN_POZO.format(search=search_text)} {intro}"
            result = await self._results(t, "resultados", page, 1, intro, outcome.distances, offer_zones)
            draft = result.draft
            draft.facts = {"busqueda": search_text, "total": t.state.total}
            notes = []
            if outcome.other_currency:
                other = r.CURRENCY_NAME["USD" if filters.currency == "PYG" else "PYG"]
                notes.append(r.OTHER_CURRENCY_TOO.format(options=r.options(outcome.other_currency), other=other))
            if outcome.en_pozo:
                notes.append(r.ALSO_EN_POZO.format(options=r.options(outcome.en_pozo)))
            draft.note = " ".join(notes) or None
            return result
        if outcome.alternatives:
            t.state.misses += 1
            page = self._list(t, outcome.alternatives, len(group(outcome.alternatives)))
            t.state.current = None
            result = await self._results(t, "alternativas", page, 1, r.ALTERNATIVES_INTRO.format(search=search_text),
                                         outcome.distances, closing=r.ALTERNATIVES_CLOSING)
            draft = result.draft
            draft.facts = {"busqueda": search_text}
            if outcome.excluded:
                # What does match is in a zone or type the client ruled out: worth knowing, and theirs to choose.
                draft.note = r.ALSO_EXCLUDED.format(names=r.excluded_names(filters), options=r.options(outcome.excluded))
                t.state.pending = "ver_descartadas"
            if t.state.misses >= settings.searches_before_offering_agent:
                self._offer_agent(t, draft, result)
            return result
        return self._nothing(t, filters, outcome, search_text)

    async def _results(self, t: Turn, kind: str, page: list[Option], start: int, intro: str,
                       distances: dict[str, list[str]], offer_zones: bool = False, closing: str | None = None,
                       source: str = "conversation") -> Outcome:
        """A page of results: the intro, then one message per result (its photos and card), then the question. The
        listings shown are recorded as suggested to the client."""
        state = t.state
        shown = [prop for option in page for prop in option.props]
        await mark_interest(t.session, t.lead, shown, "sugerida", source=source)
        record_signals(t.session, t.lead, shown, "mostrada")
        cards = await result_cards(t.session, page, start, distances, state.filters)
        left = max(state.total - state.shown, 0)
        if closing is None:
            closing = r.results_closing(left, state.total, all(option.project for option in page), offer_zones)
            if offer_zones:
                state.pending = "ofrecer_zonas"
            elif left:
                state.pending = "ofrecer_mas"
        return Outcome(Draft(kind, intro, must_keep=[p.reference_code for p in shown], rephrase=False), cards=cards,
                       closing=closing)

    async def _overview(self, t: Turn, u: Understanding) -> Outcome:
        by = u.resumen_por or "zona"
        base = None if u.nueva_busqueda else t.state.filters
        if base and by == "zona" and not (u.filtros and has_location(u.filtros)):
            # "¿qué otras zonas tenés?": the zone being looked at does not limit the answer (what was ruled out does).
            base = base.model_copy(update={"cities": [], "neighborhoods": [], "near": []})
        filters, note = in_dollars(merge_filters(base, u.filtros, u.quitar))
        outcome = await self.run_overview(t, filters, by)
        if note:
            outcome.draft.note = f"{outcome.draft.note} {note}" if outcome.draft.note else note
        return outcome

    async def run_overview(self, t: Turn, filters: SearchFilters, by: str) -> Outcome:
        """Where the listings are (or which types, or which prices) from one grouped query, not one by one."""
        result = await overview(t.session, self.maps, t.tenant.id, t.lead.id, filters, by)
        await self._remember(t, filters)
        if problem := self._place_problem(result):
            return problem
        state = t.state
        state.forget_results()
        state.offered_zones = []
        search_text = r.describe_search(filters) if has_criteria(filters) else None
        if not result.total:
            return self._nothing(t, filters, result, search_text or r.EVERYTHING_PUBLISHED)
        state.misses = 0
        if by == "zona":
            state.offered_zones = [ZoneOption(label=r.zone_label(group), **group.choice)
                                   for group in result.groups[:r.MAX_OVERVIEW_LINES] if group.choice]
            state.pending = "elegir_zona"
        facts = {"busqueda": search_text, "total": result.total,
                 "grupos": [{"nombre": group.key, "cantidad": group.count} for group in result.groups]}
        draft = Draft("panorama", r.overview(result, search_text), facts=facts, rephrase=False)
        if result.en_pozo:
            draft.note = r.ALSO_EN_POZO.format(options=r.options(result.en_pozo))
        return Outcome(draft)

    async def _pick_zone(self, t: Turn, number: int, u: Understanding | None) -> Outcome:
        """The client picked a zone of the last overview by its number ("2", "la segunda")."""
        options = t.state.offered_zones
        if not 1 <= number <= len(options):
            t.state.pending = "elegir_zona"
            return Outcome(Draft("elegir_zona", r.WHICH_ZONE.format(zones=r.zones_list([o.label for o in options])),
                                 rephrase=False))
        option = options[number - 1]
        base = (t.state.filters or SearchFilters()).model_copy(
            update={"cities": list(option.cities), "neighborhoods": list(option.neighborhoods)})
        extra = u.filtros.model_copy(update={"cities": [], "neighborhoods": [], "near": []}) if u and u.filtros else None
        return await self.run_search(t, merge_filters(base, extra, [c for c in (u.quitar if u else []) if c != "zona"]))

    async def _remember(self, t: Turn, filters: SearchFilters) -> None:
        if not has_criteria(filters):
            t.state.filters = None
            return
        t.state.filters = filters
        await save_criteria(t.session, t.lead, filters)
        if filters.operation:
            t.lead.intent = {"venta": "comprar", "inversion": "invertir"}.get(filters.operation, "alquilar")

    def _place_problem(self, outcome: SearchOutcome) -> Outcome | None:
        if outcome.maps_error:
            return Outcome(Draft("error_mapas", r.MAPS_ERROR, rephrase=False))
        if outcome.generic_places:
            kinds = " o ".join(r.PLACE_KIND.get(kind, "ese lugar") for kind in outcome.generic_places)
            return Outcome(Draft("lugar_generico", r.GENERIC_PLACE.format(kinds=kinds)))
        if outcome.places_not_found:
            return Outcome(Draft("lugar_no_encontrado", r.PLACE_NOT_FOUND.format(names=", ".join(outcome.places_not_found))))
        return None

    def _nothing(self, t: Turn, filters: SearchFilters, outcome: SearchOutcome, search_text: str) -> Outcome:
        """Nothing matches. If something does in what the client ruled out, say so and offer it; else what to change."""
        state = t.state
        state.misses += 1
        state.forget_results()
        if outcome.other_currency:
            other = r.CURRENCY_NAME["USD" if filters.currency == "PYG" else "PYG"]
            draft = Draft("otra_moneda", r.ASK_OTHER_CURRENCY.format(search=search_text, other=other,
                                                                     options=r.options(outcome.other_currency)),
                          facts={"busqueda": search_text, "cantidad": outcome.other_currency})
        elif outcome.excluded:
            state.pending = "ver_descartadas"
            draft = Draft("solo_en_descartadas", r.only_excluded(search_text, filters, outcome.excluded),
                          facts={"busqueda": search_text, "cantidad": outcome.excluded})
        elif outcome.relaxed:
            draft = Draft("sin_resultados", r.no_results_but(search_text, filters, outcome.relaxed),
                          facts={"busqueda": search_text})
        else:
            draft = Draft("sin_resultados", r.no_results(filters, search_text), facts={"busqueda": search_text})
        if state.misses >= settings.searches_before_offering_agent:
            self._offer_agent(t, draft)
        return Outcome(draft)

    async def _more(self, t: Turn, u: Understanding) -> Outcome:
        state = t.state
        opened = state.building_name
        if state.building:
            if state.typologies_shown < len(state.typologies):
                return await self._more_typologies(t)
            state.close_building()  # all of the building's seen: "ver más" is the other results
        if not state.listed and has_criteria(state.filters):
            return await self.run_search(t, state.filters)  # after an overview, "mostrame" means the listings
        total = max(state.total, len(state.listed))
        if not state.listed or state.shown >= len(state.listed):
            if total > len(state.listed):
                state.pending = "ofrecer_zonas"
                return Outcome(Draft("sin_mas", r.MORE_THAN_LISTED.format(shown=len(state.listed), total=total)))
            return Outcome(Draft("sin_mas", r.NO_MORE))
        codes = state.listed[state.shown:state.shown + PAGE]
        page = await self._options(t, codes)
        start, state.shown = state.shown + 1, state.shown + len(codes)
        if not page:
            return Outcome(Draft("sin_mas", r.NO_MORE))
        search_text = r.describe_search(state.filters) if state.filters else r.YOUR_SEARCH
        buildings = all(option.project for option in page)
        intro = r.OTHER_RESULTS.format(name=opened) if opened else \
            r.results_intro(total, len(page), search_text, start=start, buildings=buildings)
        return await self._results(t, "resultados", page, start, intro, {})

    async def _more_typologies(self, t: Turn) -> Outcome:
        state = t.state
        codes = state.typologies[state.typologies_shown:state.typologies_shown + PAGE]
        page = await properties_by_code(t.session, t.tenant.id, codes)
        start, state.typologies_shown = state.typologies_shown + 1, state.typologies_shown + len(codes)
        if not page:
            return Outcome(Draft("sin_mas", r.NO_MORE))
        record_signals(t.session, t.lead, page, "mostrada")
        cards = await typology_cards(t.session, page, start, state.building_name)
        return Outcome(Draft("tipologias", r.MORE_OF_BUILDING.format(name=state.building_name),
                             must_keep=[p.reference_code for p in page], rephrase=False),
                       cards=cards, closing=self._building_closing(t))

    async def _discard(self, t: Turn, u: Understanding) -> Outcome:
        """ "Esa no me gusta": the listing is not offered again in this client's searches."""
        state = t.state
        if u.todas:  # "ninguna me gusta": every listing on the last page shown
            view, shown = state.in_view()
            codes = state.last_page(PAGE) or ([state.current] if state.current else [])
            props = await properties_by_code(t.session, t.tenant.id, codes)
            if not props:
                return Outcome(Draft("cual_propiedad", r.WHICH_PROPERTY, rephrase=False))
            count = len(view[max(shown - PAGE, 0):shown]) or len(props)  # a building counts once
            text = r.DISCARDED_ALL.format(count=count) if count > 1 else \
                r.DISCARDED.format(title=props[0].title, code=props[0].reference_code)
        else:
            prop, option, ask = await self._option(t, u)
            if ask:
                return Outcome(ask)
            props = await properties_by_code(t.session, t.tenant.id, option.codes) if option else [prop]
            text = r.DISCARDED_BUILDING.format(name=option.name) if option else \
                r.DISCARDED.format(title=prop.title, code=prop.reference_code)
        record_signals(t.session, t.lead, props, "descartada", t.text)  # their words say why, if they said it
        for prop in props:
            await discard(t.session, t.lead, prop)
            self._forget(t, prop.reference_code)
        if state.building and state.typologies_shown < len(state.typologies):
            state.pending = "ofrecer_mas"
            return Outcome(Draft("descartada", f"{text} {r.SHOW_OTHERS}", rephrase=False))
        if state.shown < len(state.listed):
            state.pending = "ofrecer_mas"
            return Outcome(Draft("descartada", f"{text} {r.SHOW_OTHERS}", rephrase=False))
        return Outcome(Draft("descartada", f"{text} {r.CHANGE_SOMETHING}", rephrase=False))

    def _forget(self, t: Turn, code: str) -> None:
        """A discarded listing leaves the lists the client pages through (a building, with its last typology)."""
        state = t.state
        if code in state.typologies:
            if state.typologies.index(code) < state.typologies_shown:
                state.typologies_shown -= 1
            state.typologies.remove(code)
            if not state.typologies:
                state.close_building()
        holder = next((b for b in state.buildings if code in b.codes), None)
        if holder and len(holder.codes) > 1:
            if holder.codes[0] == code and code in state.listed:
                state.listed[state.listed.index(code)] = holder.codes[1]
            holder.codes.remove(code)
        else:
            if holder:
                state.buildings.remove(holder)
            if code in state.listed:
                if state.listed.index(code) < state.shown:
                    state.shown -= 1
                state.listed.remove(code)
                state.total = max(state.total - 1, len(state.listed))
        if state.current == code:
            state.current = None

    async def _similar(self, t: Turn, u: Understanding) -> Outcome:
        """ "¿Tenés otra como esa?": same operation and type, price within 25%, outside the zones ruled out."""
        prop, ask = await self._resolve(t, u)
        if ask:
            return Outcome(ask)
        record_signals(t.session, t.lead, [prop], "parecidas")  # "otra como esa": they liked this one
        extra = u.filtros.model_copy(update={"operation": None, "property_types": []}) if u.filtros else None
        outcome = await self._similar_to(t, prop, merge_filters(similar_to(prop, t.state.filters), extra, []))
        if outcome.draft.kind == "sin_parecidas" and extra and has_location(extra):
            # "Otra como esa de Luque": the zone may only say which listing; try any zone before saying no.
            outcome = await self._similar_to(t, prop, similar_to(prop, t.state.filters))
        return outcome

    async def _similar_to(self, t: Turn, prop: Property, filters: SearchFilters) -> Outcome:
        outcome = await search(t.session, self.maps, t.tenant.id, t.lead.id, filters)
        found = [p for p in outcome.found if p.reference_code != prop.reference_code]
        if not found:
            return Outcome(Draft("sin_parecidas", r.SIMILAR_NONE.format(title=prop.title, code=prop.reference_code)))
        await self._remember(t, filters)
        others = group(outcome.found)
        total = outcome.options - (len(others) - len(group(found)))
        page = self._list(t, found, total)
        intro = r.SIMILAR_INTRO.format(title=prop.title, code=prop.reference_code, search=r.describe_search(filters))
        return await self._results(t, "parecidas", page, 1, intro, outcome.distances)

    async def _compare(self, t: Turn, u: Understanding) -> Outcome:
        """Side by side, from the database: never an opinion on which is better."""
        state = t.state
        codes = [code for code in (normalize_code(c) for c in u.codigos) if code]
        view, shown = state.in_view()
        for position in u.posiciones:
            index = len(view) - 1 if position == -1 else position - 1
            if 0 <= index < len(view):
                codes.append(view[index])
        if not codes:
            codes = view[max(shown - PAGE, 0):shown]
        props = await properties_by_code(t.session, t.tenant.id, list(dict.fromkeys(codes))[:3])
        if len(props) < 2:
            return Outcome(Draft("cual_comparar", r.WHICH_TO_COMPARE, rephrase=False))
        items = [details(p) for p in props]
        return Outcome(Draft("comparacion", r.compare(items), facts={"propiedades": items}, rephrase=False))

    async def _consult(self, t: Turn, u: Understanding) -> Outcome:
        """Agency and process questions: the agency's own text, or an agent. The AI never answers these."""
        topic = u.tema or "otro"
        if topic == "bot":
            return Outcome(Draft("consulta", r.BOT_IDENTITY.format(agency=settings.agency_name)))
        if topic == "sitio_web":
            return Outcome(Draft("consulta", r.WEBSITE.format(url=settings.public_website_url), rephrase=False))
        prop = await find_property(t.session, t.tenant.id, t.state.current) if t.state.current else None
        project = project_of(prop) if prop else None
        if topic in PAYMENT_TOPICS and project and project.payment_plan:
            # The listing they are looking at belongs to a project with its own plan: that plan, from the database.
            item = details(prop)
            return Outcome(Draft("plan_de_pago", r.payment_plan(item), facts={"propiedad": item},
                                 must_keep=[prop.reference_code]), listing=prop)
        # What the advisor answered before and chose to keep (services/knowledge.py), then the agency's own text.
        if answer := await knowledge.topic_answer(t.session, t.tenant.id, topic) or self.faq.get(topic):
            return Outcome(Draft("consulta", answer, rephrase=False))
        reason = "documentacion" if topic in PAPERWORK else "fuera_de_alcance"
        handoff = await open_handoff(t.session, t.tenant.id, t.lead, reason, f"Consulta ({topic}): {t.text[:400]}", prop,
                                     append=True)
        asked = await knowledge.ask(t.session, t.tenant.id, t.lead, t.text, topic=topic, handoff=handoff)
        text = r.OPINION_TO_AGENT if topic == "opinion" else r.CONSULT_TO_AGENT.format(topic=r.TOPICS.get(topic, "eso"))
        return Outcome(Draft("consulta_asesor", text if handoff else r.AGENT_ALREADY), handoff=handoff, question=asked.id)

    async def _details(self, t: Turn, u: Understanding) -> Outcome:
        prop, option, ask = await self._option(t, u)
        if ask:
            return Outcome(ask)
        if option:
            return await self._open_building(t, option)
        if prop.status != "disponible":
            return self._not_available(t, prop)
        t.state.current = prop.reference_code
        await mark_interest(t.session, t.lead, [prop], "vista")
        record_signals(t.session, t.lead, [prop], "detalle")
        item = details(prop, await siblings_of(t.session, prop))
        # A short card, written by the code as is (its structure and bold are the point); questions get the rest.
        return Outcome(Draft("detalle", r.detail(item), facts={"propiedad": item}, must_keep=[prop.reference_code],
                             rephrase=False), listing=prop)

    async def _open_building(self, t: Turn, option: BuildingOption) -> Outcome:
        """ "La 2", "el de Lapachos": the building, its photos and card, its map pin, and its typologies that match
        (3 at a time, each with its own photos)."""
        state = t.state
        props = await properties_by_code(t.session, t.tenant.id, option.codes)
        if not props:
            return self._not_available(t, await find_property(t.session, t.tenant.id, option.codes[0]))
        currency = props[0].currency
        props.sort(key=lambda p: (p.currency != currency, lowest_price(p)))  # the cheapest first
        state.building, state.building_name = option.project, option.name
        state.typologies = [p.reference_code for p in props]
        page = props[:PAGE]
        state.typologies_shown = len(page)
        state.current = props[0].reference_code if len(props) == 1 else None
        await mark_interest(t.session, t.lead, page, "vista")
        record_signals(t.session, t.lead, page, "detalle")
        cards = await building_cards(t.session, props, page, state.filters)
        return Outcome(Draft("edificio", r.BUILDING_INTRO.format(name=option.name), facts={"edificio": option.name},
                             must_keep=[p.reference_code for p in page], rephrase=False),
                       listing=props[0], cards=cards, closing=self._building_closing(t))

    def _building_closing(self, t: Turn) -> str:
        """What to do with the typologies shown; "ver más" for the rest of them, else for the other results."""
        state = t.state
        left = len(state.typologies) - state.typologies_shown
        closing = r.building_closing(left)
        others = max(state.total, len(state.listed)) - state.shown
        if not left and others > 0:
            closing += r.OTHER_LEFT if others == 1 else r.OTHERS_LEFT.format(count=others)
        if left or others:
            state.pending = "ofrecer_mas"
        return closing

    async def _question(self, t: Turn, u: Understanding) -> Outcome:
        prop, ask = await self._resolve(t, u, building_ok=True)
        if ask:
            return Outcome(ask)
        if prop.status != "disponible":
            return self._not_available(t, prop)
        t.state.current = prop.reference_code
        record_signals(t.session, t.lead, [prop], "pregunta", u.pregunta or t.text)
        item = details(prop, await siblings_of(t.session, prop))
        # Checked just above, so "¿sigue disponible?" gets a yes instead of "no tengo ese dato".
        facts = {"propiedad": item | {"disponible": "sí, sigue disponible"}}
        # "¿Tiene quincho?" when the listing says "área gourmet": the same words the photo sets go by.
        asked = set(asked_sets(u.pregunta or t.text)) & set(AMENITY_SETS.values())
        if has := {key: [a for a in prop.amenities or [] if key in asked_sets(a)] for key in sorted(asked)}:
            facts["lo_que_pregunta_segun_la_ficha"] = {key: f"sí, figura como: {', '.join(found)}" if found else
                                                       "la ficha no lo menciona" for key, found in has.items()}
        if learned := await knowledge.answers_for(t.session, prop):  # what the advisor answered before and kept
            facts["respuestas_de_la_asesora"] = learned
        return Outcome(Draft("respuesta_pregunta", r.question_fallback(item), facts=facts,
                             question=u.pregunta or t.text), listing=prop)

    async def _photos(self, t: Turn, u: Understanding) -> Outcome:
        """Its photos, or only those of what they ask to see ("fotos de la pileta"): the photos in that set
        (services/photo_sets.py), a building's after its cover. A set without photos is said, never filled with others."""
        state = t.state
        sets = asked_sets(t.text)
        of_building = bool(sets) and set(sets) <= BUILDING_SETS  # the pool of a typology is its building's
        prop, option, ask = await self._option(t, u, building_ok=not sets or of_building)
        if ask:
            return Outcome(ask)
        if prop.status != "disponible":
            return self._not_available(t, prop)
        record_signals(t.session, t.lead, [prop], "fotos")
        if option is None:
            state.current = prop.reference_code
        project = project_of(prop)
        if project and (option or of_building):
            name = project.name
            building = (await section_photos(t.session, project_ids=[project.id])).get(project.id, [])
            if sets and not of_building:  # "los planos de Lapachos": each typology's own
                typologies = option.codes if option else [prop.reference_code]
                found = await properties_by_code(t.session, t.tenant.id, typologies)
                own = await section_photos(t.session, property_ids=[p.id for p in found])
                photos = of_sets([m for p in found for m in own.get(p.id, [])], sets)
            elif sets:
                photos = of_sets(building, sets)
                photos = [m for m in building[:1] if photos and m not in photos] + photos  # never a pool photo alone
            else:
                photos = building
        else:
            name = f"{prop.title} ({prop.reference_code})"
            urls = await listing_photo_urls(t.session, prop.id)
            if not sets:
                if not urls:
                    return Outcome(Draft("sin_fotos", r.NO_PHOTOS.format(title=prop.title, code=prop.reference_code)),
                                   listing=prop)
                return Outcome(Draft("fotos", r.PHOTOS.format(title=prop.title, code=prop.reference_code),
                                     rephrase=False), photos=urls, listing=prop)
            own = (await section_photos(t.session, property_ids=[prop.id])).get(prop.id, [])
            photos = of_sets(own, sets)
        if not photos:
            return self._no_photos_of(t, prop, name, sets)
        text = r.PHOTOS_OF.format(of_what=r.of_sets(sets), name=name) if sets else r.BUILDING_PHOTOS.format(name=name)
        return Outcome(Draft("fotos", text, rephrase=False), photos=[m.url for m in photos[:MAX_PHOTOS]], listing=prop)

    def _no_photos_of(self, t: Turn, prop: Property, name: str, sets: list[str]) -> Outcome:
        """No photo shows what they asked to see: said as it is (the listing says it has it, or does not say), and the
        advisor offered, who can send them."""
        if not sets:
            return Outcome(Draft("sin_fotos", r.NO_PHOTOS.format(title=prop.title, code=prop.reference_code)),
                           listing=prop)
        amenity_sets = set(AMENITY_SETS.values())
        said = set(asked_sets(" ".join(prop.amenities or []))) & amenity_sets
        what, of_what = r.set_names(sets), r.of_sets(sets)
        if not set(sets) <= amenity_sets:
            text = r.NO_PHOTOS_OF_ROOM.format(of_what=of_what, name=name, advisor=r.advisor())
        elif said & set(sets):
            text = r.NO_PHOTOS_OF.format(of_what=of_what, name=name, advisor=r.advisor())
        else:
            text = r.NOT_IN_LISTING.format(what=what, name=name, advisor=r.advisor())
        # "Sí": the advisor gets the request, as a question she can answer (services/knowledge.py).
        t.state.pending = "ofrecer_asesor"
        t.state.open_question = (prop.reference_code, f"¿Me pueden mandar fotos {es.of_sets(sets)}?")
        return Outcome(Draft("sin_fotos_de", text, rephrase=False), listing=prop)

    async def _visit(self, t: Turn, u: Understanding) -> Outcome:
        state = t.state
        # Still about the listing whose times were offered (the AI often repeats its code from the context).
        same_listing = not (u.codigo or u.posicion) or normalize_code(u.codigo) == state.visit_for
        choosing = bool(state.visit_for) and same_listing and (
            t.asked == "elegir_horario" or u.opcion_horario or (u.horario or "")[:16] in state.offered_slots)
        if choosing:
            prop, ask = await find_property(t.session, t.tenant.id, state.visit_for), None
        else:
            prop, ask = await self._resolve(t, u, building_ok=True)
        if ask:
            return Outcome(ask)
        if prop is None or prop.status != "disponible":
            return self._not_available(t, prop) if prop else Outcome(Draft("cual_propiedad", r.WHICH_PROPERTY, rephrase=False))
        if choosing and state.offered_slots and not (u.horario or u.dia or u.opcion_horario):
            # "¿a qué hora?" while choosing: the same times again, not a new set (seen in testing).
            state.pending = "elegir_horario"
            slots = [human(datetime.fromisoformat(slot)) for slot in state.offered_slots]
            return Outcome(Draft("elegir_horario", r.WHICH_SLOT.format(slots=r.slots_list(slots)), rephrase=False))
        requested = u.horario
        if u.opcion_horario and state.visit_for == prop.reference_code and state.offered_slots:
            index = u.opcion_horario - 1
            if not 0 <= index < len(state.offered_slots):
                state.pending = "elegir_horario"
                slots = [human(datetime.fromisoformat(slot)) for slot in state.offered_slots]
                return Outcome(Draft("elegir_horario", r.WHICH_SLOT.format(slots=r.slots_list(slots)), rephrase=False))
            requested = state.offered_slots[index]
        if self.scheduler is None:
            return await self._visit_by_agent(t, prop, self._parse(requested))
        day = parse_day(u.dia)
        result = await self.scheduler.schedule(t.session, t.tenant.id, t.lead, prop, requested, day=day)
        if result.status == "reservada":
            t.lead.stage = "visita_agendada"
            state.offered_slots, state.visit_for, state.current = [], None, prop.reference_code
            when = human(result.requested)
            # Kept as a record for the panel; the agent is asked to confirm by the visit notification itself.
            await open_handoff(t.session, t.tenant.id, t.lead, "coordinar_visita",
                               f"Visita a {prop.reference_code} el {human(result.requested, 'es')} (PRE-RESERVADA, "
                               f"confirmar con el cliente). Mensaje: {t.text[:300]}", prop)
            record_signals(t.session, t.lead, [prop], "visita")
            draft = Draft("visita_reservada", r.VISIT_BOOKED.format(title=prop.title, code=prop.reference_code, when=when),
                          facts={"cuando": when}, must_keep=[prop.reference_code])
            self._ask_recommendations(t, draft)
            return Outcome(draft, visit=result.visit, listing=prop)
        if result.status in r.SLOT_REASONS and result.alternatives:
            slots = [human(slot) for slot in result.alternatives]
            state.offered_slots = [slot.strftime("%Y-%m-%dT%H:%M") for slot in result.alternatives]  # local time
            state.visit_for, state.pending = prop.reference_code, "elegir_horario"
            rules = visit_rules()
            reason = r.SLOT_REASONS[result.status].format(
                when=human(result.requested) if result.requested else "", days=rules["dias"], start=rules["desde"],
                end=rules["hasta"], notice=rules["anticipacion_horas"])
            if day and result.status == "sin_horario" and result.alternatives[0].date() != day:
                reason = r.DAY_FULL.format(weekday=r.WEEKDAY_NAMES[day.weekday()], day=f"{day:%d/%m}")
            text = (reason + " " if reason else "") + r.SLOTS.format(title=prop.title, code=prop.reference_code,
                                                                     slots=r.slots_list(slots))
            return Outcome(Draft("elegir_horario", text, rephrase=False), listing=prop)
        return await self._visit_by_agent(t, prop, result.requested)

    async def _visit_by_agent(self, t: Turn, prop: Property, requested: datetime | None) -> Outcome:
        """No calendar, calendar error, or no free time: an agent coordinates it, and is told now."""
        when = human(requested) if requested else None
        for_agent = f" el {human(requested, 'es')}" if requested else ""
        record_signals(t.session, t.lead, [prop], "visita")
        handoff = await open_handoff(t.session, t.tenant.id, t.lead, "coordinar_visita",
                                     f"Visita a {prop.reference_code}{for_agent} (coordinar a mano). "
                                     f"Mensaje: {t.text[:300]}", prop)
        text = r.VISIT_BY_AGENT.format(title=prop.title, code=prop.reference_code,
                                       when=r.VISIT_PREFERRED.format(when=when) if when else "")
        return Outcome(Draft("visita_a_coordinar", text, must_keep=[prop.reference_code]), handoff=handoff, listing=prop)

    async def _advisor(self, t: Turn, u: Understanding) -> Outcome:
        prop = await find_property(t.session, t.tenant.id, t.state.current) if t.state.current else None
        handoff = await open_handoff(t.session, t.tenant.id, t.lead, u.motivo_asesor or "pide_humano", t.text[:500], prop)
        return Outcome(Draft("asesor", r.AGENT_COMING if handoff else r.AGENT_ALREADY), handoff=handoff)

    async def _seller(self, t: Turn, u: Understanding) -> Outcome:
        state = t.state
        if not state.seller_asked and BROCHURE_WORDS.search(t.text):  # "te paso el brochure del proyecto"
            return Outcome(Draft("pedir_brochure", r.ASK_FOR_BROCHURE, rephrase=False))
        merged = state.seller.model_dump() | {k: v for k, v in (u.vendedor or SellerInfo()).model_dump().items() if v is not None}
        info = SellerInfo.model_validate(merged)
        if info.operacion:
            t.lead.intent = "vender" if info.operacion == "venta" else "poner_en_alquiler"
        missing = {"operacion": not info.operacion, "tipo": not info.tipo, "zona": not (info.ciudad or info.barrio),
                   "dormitorios": info.tipo in ROOMS_MATTER and info.dormitorios is None, "m2": not info.m2,
                   "precio": not info.precio}
        ask = next((name for name in SELLER_FIELDS if missing[name] and name not in state.seller_asked), None)
        if ask:
            state.seller, state.pending = info, "vendedor"
            state.seller_asked = [*state.seller_asked, ask]
            return Outcome(Draft("vendedor_pregunta", r.SELLER_QUESTIONS[ask].format(advisor=r.advisor()),
                                 facts={"datos_anotados": info.model_dump(exclude_none=True)}))
        summary = r.seller_summary(info.model_dump())
        # The advisor decides in the panel or on Telegram (services/seller_offers.py); the owner is told either way.
        offer = await seller_offers.file(t.session, t.tenant.id, t.lead, info.model_dump(),
                                         es.seller_summary(info.model_dump()))
        state.seller, state.seller_asked = SellerInfo(), []
        return Outcome(Draft("vendedor_listo", r.SELLER_DONE.format(summary=summary, advisor=r.advisor()),
                             facts={"resumen": summary}), offer=offer)

    async def _yes(self, t: Turn, u: Understanding) -> Outcome:
        state = t.state
        if t.asked == "permiso_recomendaciones":
            record_consent(t.session, t.lead, "opted_in", t.now, t.text)
            return Outcome(Draft("permiso_si", r.RECOMMENDATIONS_YES, rephrase=False))
        # A reply to a message we sent on our own about a listing (RECOMMENDER.md, phase 3): "sí" is what we offered.
        if t.asked == "ofrecer_fotos" and state.current:
            return await self._photos(t, Understanding(intent="fotos", codigo=state.current))
        if t.asked == "ofrecer_visita" and state.current:
            return await self._visit(t, Understanding(intent="agendar_visita", codigo=state.current))
        if t.asked == "ofrecer_asesor" and state.open_question:
            # A question about a listing the data did not answer: the agent gets the question itself.
            code, question = state.open_question
            prop = await find_property(t.session, t.tenant.id, code)
            state.open_question = None
            handoff = await open_handoff(t.session, t.tenant.id, t.lead, "fuera_de_alcance",
                                         f"Pregunta sobre {code}: {question}"[:500], prop, append=True)
            asked = await knowledge.ask(t.session, t.tenant.id, t.lead, question, prop, handoff=handoff)
            return Outcome(Draft("asesor", r.AGENT_COMING if handoff else r.AGENT_ALREADY), handoff=handoff,
                           question=asked.id)
        if t.asked == "ofrecer_asesor":
            summary = f"No encontró lo que busca: {es.describe_search(state.filters)}." if state.filters else t.text
            handoff = await open_handoff(t.session, t.tenant.id, t.lead, "sin_resultados", summary)
            return Outcome(Draft("asesor", r.AGENT_COMING if handoff else r.AGENT_ALREADY), handoff=handoff)
        if t.asked == "elegir_horario" and state.offered_slots:
            state.pending = "elegir_horario"
            slots = [human(datetime.fromisoformat(slot)) for slot in state.offered_slots]
            return Outcome(Draft("elegir_horario", r.WHICH_SLOT.format(slots=r.slots_list(slots)), rephrase=False))
        if t.asked == "elegir_propiedad":
            again = Understanding(intent=state.choosing_for or "ver_propiedad", pregunta=state.choosing_question)
            _, ask = await self._resolve(t, again)
            return Outcome(ask or Draft("cual_propiedad", r.WHICH_PROPERTY, rephrase=False))
        if t.asked == "vendedor":
            return await self._seller(t, u)
        if t.asked in ("lista_precios", "brochure"):  # "sí" without the PDF: it is still awaited
            state.pending = t.asked
            return Outcome(Draft("esperar_pdf", r.SEND_PRICE_LIST if t.asked == "lista_precios" else r.SEND_BROCHURE,
                                 rephrase=False))
        if t.asked == "ofrecer_zonas":
            return await self.run_overview(t, state.filters or SearchFilters(), "zona")
        if t.asked == "ofrecer_mas":
            return await self._more(t, u)
        if t.asked == "ofrecer_parecidas" and state.similar_to:
            prop = await find_property(t.session, t.tenant.id, state.similar_to)
            if prop:
                return await self._similar_to(t, prop, similar_to(prop, state.filters))
        if t.asked == "elegir_zona" and state.offered_zones:
            if len(state.offered_zones) == 1:
                return await self._pick_zone(t, 1, None)
            state.pending = "elegir_zona"
            labels = [option.label for option in state.offered_zones]
            return Outcome(Draft("elegir_zona", r.WHICH_ZONE.format(zones=r.zones_list(labels)), rephrase=False))
        if t.asked == "ver_descartadas" and state.filters:
            return await self.run_search(t, without_exclusions(state.filters))
        if state.current and (prop := await find_property(t.session, t.tenant.id, state.current)) and prop.status == "disponible":
            return Outcome(Draft("siguiente_paso", r.WHAT_NEXT_LISTING.format(title=prop.title)))
        return Outcome(Draft("que_buscas", r.WHAT_NEXT_GENERIC))

    async def _no(self, t: Turn, u: Understanding) -> Outcome:
        if t.asked == "permiso_recomendaciones":
            record_consent(t.session, t.lead, "opted_out", t.now, t.text)
            return Outcome(Draft("permiso_no", r.RECOMMENDATIONS_NO, rephrase=False))
        if t.asked == "ofrecer_asesor" and t.state.open_question:
            t.state.open_question = None
            return Outcome(Draft("ok", r.ANYTHING_ELSE))
        if t.asked == "ofrecer_asesor":
            return Outcome(Draft("seguimos", r.KEEP_SEARCHING))
        if t.asked == "elegir_horario":
            return Outcome(Draft("otro_horario", r.SLOT_DECLINED))
        if t.asked == "vendedor":
            return await self._seller(t, u)  # "no sé" / "no tengo": that question is skipped, the next one asked
        if t.asked in ("lista_precios", "brochure"):  # "no tengo": the advisor gets the brochure as it is
            offer = await t.session.get(SellerOffer, UUID(t.state.brochure_offer)) if t.state.brochure_offer else None
            if offer is not None and offer.status == "pendiente":
                offer.has_none = True
            t.state.brochure_offer = None
            if offer is not None and settings.project_drafts and offer.draft_status in (None, "leyendo"):
                offer.draft_status, offer.draft_updated_at = "leyendo", t.now  # the advisor gets it once it is read
                return Outcome(Draft("sin_lo_que_falta", r.WITHOUT_IT_READING.format(advisor=r.advisor()),
                                     rephrase=False), draft_offer=offer.id)
            return Outcome(Draft("sin_lo_que_falta", r.WITHOUT_IT.format(advisor=r.advisor()), rephrase=False))
        if t.asked == "elegir_zona":
            return Outcome(Draft("otro_criterio", r.ZONE_DECLINED))
        if t.asked == "ver_descartadas":
            return Outcome(Draft("otro_criterio", r.EXCLUDED_DECLINED))
        return Outcome(Draft("ok", r.ANYTHING_ELSE))

    async def _thanks(self, t: Turn, u: Understanding) -> Outcome:
        draft = Draft("de_nada", r.YOU_ARE_WELCOME.format(name=r.name_suffix(t.lead.name)))
        if has_criteria(t.state.filters) or t.state.current or t.state.listed:  # they looked for something
            self._ask_recommendations(t, draft)
        return Outcome(draft)

    async def _stop_writing(self, t: Turn, u: Understanding) -> Outcome:
        """ "No me escriban más": nothing is sent to them on our own anymore. They can still write to us."""
        record_consent(t.session, t.lead, "opted_out", t.now, t.text)
        return Outcome(Draft("no_escribir_mas", r.WONT_WRITE_AGAIN, rephrase=False))

    async def _off_topic(self, t: Turn, u: Understanding) -> Outcome:
        return Outcome(Draft("fuera_de_tema", r.OFF_TOPIC, rephrase=False), off_topic=True)

    async def _not_understood(self, t: Turn, u: Understanding) -> Outcome:
        t.state.not_understood += 1
        if t.asked == "vendedor":
            return await self._seller(t, u)
        draft = Draft("no_entendido", r.NOT_UNDERSTOOD)
        if t.state.not_understood >= 2:
            self._offer_agent(t, draft)
        return Outcome(draft)

    # ---------- helpers ----------

    def _list(self, t: Turn, found: list[Property], total: int) -> list[Option]:
        """Remember the results found, a building once (so "la primera" or "ver más" work), and return the first
        page. `total`: how many results there are in all."""
        state, options = t.state, group(found)
        state.close_building()
        state.listed = [option.code for option in options]
        state.buildings = [BuildingOption(project=str(o.project.id), name=o.name, codes=[p.reference_code for p in o.props])
                           for o in options if o.project]
        state.total = max(total, len(options))
        page = options[:PAGE]
        state.shown = len(page)
        state.current = found[0].reference_code if len(found) == 1 else None
        return page

    async def _options(self, t: Turn, codes: list[str]) -> list[Option]:
        """The results these codes of `listed` stand for, with what is still available."""
        state = t.state
        found = {p.reference_code: p for p in await properties_by_code(t.session, t.tenant.id, state.expand(codes))}
        options = [Option([found[c] for c in state.codes_of(code) if c in found]) for code in codes]
        return [option for option in options if option.props]

    def _offer_agent(self, t: Turn, draft: Draft, results: Outcome | None = None) -> None:
        """Offered once per session: the client says yes or no to it next turn (decided by code, see _yes/_no). After
        `results`, it closes them (after their cards)."""
        if t.state.agent_offered or t.state.pending:  # one question per message
            return
        if results is not None and results.closing:
            results.closing += "\n\n" + r.OFFER_AGENT
        else:
            draft.text += "\n\n" + r.OFFER_AGENT
        t.state.agent_offered, t.state.pending = True, "ofrecer_asesor"

    def _ask_recommendations(self, t: Turn, draft: Draft) -> None:
        """May we write later with a listing that fits what they look for? Asked once per client, at a natural pause
        (a goodbye, a booked visit), never in the greeting and never next to another question. Added as a note, so the
        AI never rewords it (RECOMMENDER.md, permission)."""
        lead = t.lead
        if lead.marketing_consent != "unknown" or lead.consent_asked_at or t.state.pending:
            return
        draft.note = f"{draft.note} {r.ASK_RECOMMENDATIONS}" if draft.note else r.ASK_RECOMMENDATIONS
        lead.consent_asked_at, t.state.pending = t.now, "permiso_recomendaciones"

    def _not_available(self, t: Turn, prop: Property) -> Outcome:
        if t.state.current == prop.reference_code:
            t.state.current = None
        t.state.pending, t.state.similar_to = "ofrecer_parecidas", prop.reference_code  # "¿algo parecido?" -> "sí"
        # Sold, reserved, withdrawn or draft: the client only learns it is not available, never why.
        return Outcome(Draft("no_disponible", r.NOT_AVAILABLE.format(title=prop.title, code=prop.reference_code),
                             rephrase=False))

    def _flag_avoided(self, t: Turn, prop: Property, draft: Draft) -> None:
        """The client asked for a listing in a zone or of a type they said they do not want: it is shown (they asked
        for it by name), with a reminder, once per listing."""
        filters = t.state.filters
        if not filters or prop.reference_code in t.state.warned or prop.status != "disponible":
            return
        if zone := avoided_zone(prop, filters):
            note = r.AVOIDED_ZONE.format(code=prop.reference_code, zone=zone)
        elif prop.property_type in filters.exclude_property_types:
            note = r.AVOIDED_TYPE.format(code=prop.reference_code, kind=r.TYPE_SINGULAR[prop.property_type])
        else:
            return
        t.state.warned.append(prop.reference_code)
        draft.note = note

    async def _resolve(self, t: Turn, u: Understanding, building_ok: bool = False) -> tuple[Property | None, Draft | None]:
        """The listing the client means (for a building of the results, its first typology)."""
        prop, _, ask = await self._option(t, u, building_ok)
        return prop, ask

    async def _option(self, t: Turn, u: Understanding, building_ok: bool = False
                      ) -> tuple[Property | None, BuildingOption | None, Draft | None]:
        """The listing the client means: a code they gave, a position in the list they look at, a building they name,
        the one being talked about, or the only one listed. Otherwise a question asking which one. The building too
        when they mean a building ("la 2" among the results, "el de Lapachos"), not one of its typologies; then the
        listing is its first typology. `building_ok`: with a building open and no typology named, the building is meant
        (a question about it, a visit to it)."""
        state = t.state
        codes, shown = state.in_view()
        code = normalize_code(u.codigo)
        if not code and u.posicion and codes:
            index = len(codes) - 1 if u.posicion == -1 else u.posicion - 1
            if 0 <= index < len(codes):
                code = codes[index]
                if not state.building and (option := state.option(code)):
                    return await self._building_listing(t, option), option, None
        if not code and (option := await self._named_building(t)):
            return await self._building_listing(t, option), option, None
        if not code:
            code = state.current or (codes[0] if len(codes) == 1 else None)
            if code and not state.building and (option := state.option(code)):
                return await self._building_listing(t, option), option, None
        if not code and state.building and building_ok:
            option = BuildingOption(project=state.building, name=state.building_name or "", codes=state.typologies)
            return await self._building_listing(t, option), option, None
        if not code:
            visible = codes[:max(shown, PAGE)]
            found = {p.reference_code: p for p in await properties_by_code(t.session, t.tenant.id, visible)}
            labels = [(None, b.name) if not state.building and (b := state.option(c)) else (c, found[c].title)
                      for c in visible if c in found]
            if labels:
                state.pending = "elegir_propiedad"
                state.choosing_for, state.choosing_question = u.intent, u.pregunta
                return None, None, Draft("elegir_propiedad", r.which_property(labels), rephrase=False)
            return None, None, Draft("cual_propiedad", r.WHICH_PROPERTY, rephrase=False)
        prop = await find_property(t.session, t.tenant.id, code)
        if prop is None:
            return None, None, Draft("codigo_inexistente", r.UNKNOWN_CODE.format(code=code), rephrase=False)
        return prop, None, None

    async def _building_listing(self, t: Turn, option: BuildingOption) -> Property | None:
        """The typology that stands for a building: its first one still available (else its first, to say so)."""
        available = await properties_by_code(t.session, t.tenant.id, option.codes)
        return available[0] if available else await find_property(t.session, t.tenant.id, option.codes[0])

    async def _named_building(self, t: Turn) -> BuildingOption | None:
        """A building the client names ("el de Lapachos", "fotos de la pileta del 47th"): one of the results, else any
        of the agency's (with all its typologies for sale). Only when exactly one is named."""
        text = fold(t.text)
        named = [b for b in t.state.buildings if names_building(b.name, text)]
        if named:
            return named[0] if len(named) == 1 else None
        projects = [p for p in await t.session.scalars(select(Project).where(Project.tenant_id == t.tenant.id))
                    if names_building(p.name, text)]
        if len(projects) != 1:
            return None
        codes = list(await t.session.scalars(select(Property.reference_code).where(
            Property.project_id == projects[0].id, Property.status == "disponible").order_by(Property.price)))
        return BuildingOption(project=str(projects[0].id), name=projects[0].name, codes=codes) if codes else None

    def _parse(self, value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
        return moment.replace(tzinfo=self.tz) if moment.tzinfo is None else moment.astimezone(self.tz)


async def listing_titles(session: AsyncSession, tenant_id, codes: list[str]) -> dict[str, str]:
    if not codes:
        return {}
    rows = await session.execute(select(Property.reference_code, Property.title)
                                 .where(Property.tenant_id == tenant_id, Property.reference_code.in_(codes)))
    return dict(rows.all())


async def listing_zones(session: AsyncSession, tenant_id, codes: list[str]) -> dict[str, str]:
    """ "Villa Morra, Asunción" per code: so "la de Luque" can be told apart (a place name, not a fact like a price)."""
    if not codes:
        return {}
    rows = await session.execute(select(Property.reference_code, Property.neighborhood, Property.city)
                                 .where(Property.tenant_id == tenant_id, Property.reference_code.in_(codes)))
    return {code: ", ".join(part for part in (hood, city) if part) for code, hood, city in rows}
