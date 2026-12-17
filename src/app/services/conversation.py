"""One client turn, in four steps:

1. Understand (AI or simple rules): what does the client want? The AI only fills in a form; it cannot write a reply.
2. Decide (code): fixed rules pick what to do from that form and the conversation state.
3. Look up (SQL): every fact (listings, prices, availability, the agent's calendar) is read from the database now.
4. Write (template, optionally reworded by the AI): the reply is built from a template with those facts. The AI may
   make it sound natural; if its wording changes any fact, the template is sent instead.

So the bot never answers from the AI's memory of the chat, and never says something the database does not say."""
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.providers import LLMError, LLMProvider
from ..core.config import settings
from ..core.language import pick, set_language, speaking
from ..dialogue import replies
from ..dialogue.cards import Card, headlines
from ..dialogue.facts import active_criteria, filters_from_criteria, returning_facts, upcoming_days
from ..dialogue.policy import DialogueManager, Outcome, Turn, listing_titles, listing_zones
from ..dialogue.records import forget_saved_search, get_or_create_lead
from ..dialogue.texts import texts
from ..dialogue.understanding import Interpreter
from ..dialogue.writer import Draft, Writer
from ..models import InboundMessage, Lead, Property, Tenant
from . import outreach, quality
from .google_maps import GoogleMapsClient
from .guardrails import MUTED, MUTED_PT, Guardrails
from .history import ConversationHistory, DialogueState
from .property_search import zone_names
from .scheduling import VisitScheduler, human

__all__ = ["ConversationService", "TurnResult", "forget_saved_search"]

logger = logging.getLogger(__name__)

PENDING_FOR_AI = {
    "dato_proyecto": "El asistente le preguntó un dato que falta del proyecto que ofrece para vender (su brochure).",
    "ofrecer_asesor": "El asistente le preguntó si quiere que lo contacte un asesor.",
    "elegir_horario": "El asistente le ofreció horarios de visita (ver horarios_ofrecidos) y le pidió que elija uno.",
    "elegir_propiedad": "El asistente le preguntó de cuál propiedad de ultima_lista habla.",
    "ofrecer_zonas": "El asistente le ofreció decirle en qué zonas están las propiedades encontradas.",
    "elegir_zona": "El asistente le mostró en qué zonas tiene propiedades (ver zonas_ofrecidas) y le preguntó de cuál "
                   "quiere ver las opciones.",
    "ver_descartadas": "El asistente le dijo que solo tiene opciones en zonas o tipos que el cliente había descartado, "
                       "y le preguntó si quiere verlas igual.",
    "ofrecer_mas": "El asistente le preguntó si quiere ver otras opciones de la misma búsqueda.",
    "ofrecer_parecidas": "El asistente le dijo que esa propiedad ya no está disponible y le preguntó si quiere que le "
                         "busque algo parecido.",
    "permiso_recomendaciones": "El asistente le preguntó si quiere que más adelante le escriba cuando entre una "
                               "propiedad que vaya con lo que busca. \"sí\"/\"dale\" es afirmacion; \"no\" es negacion.",
    "ofrecer_fotos": "El asistente le escribió por su cuenta contándole de una propiedad (la propiedad_actual) y le "
                     "preguntó si quiere ver las fotos.",
    "ofrecer_visita": "El asistente le escribió por su cuenta sobre una propiedad que el cliente ya había visto (la "
                      "propiedad_actual) y le preguntó si quiere coordinar una visita.",
    "lista_precios": "El cliente mandó el brochure de un proyecto para que la asesora lo venda y el asistente le preguntó "
                     "si tiene la lista de precios (otro PDF). \"No tengo\"/\"no hay\" es negacion; \"sí\"/\"ahora te "
                     "la mando\" es afirmacion.",
    "brochure": "El cliente mandó la lista de precios de un proyecto para que la asesora lo venda y el asistente le "
                "preguntó si tiene también el brochure (otro PDF). \"No tengo\" es negacion; \"sí\"/\"ahora te lo "
                "mando\" es afirmacion.",
}
MAX_ZONES_FOR_AI = 60  # cities in the AI's list of zone names (only names: nothing it could state as a fact)


@dataclass(frozen=True)
class TurnResult:
    reply: str
    lead_id: UUID
    intent: str | None = None  # what the client wanted (None for website/photo entries and errors)
    plan: str = ""             # which reply the code chose, e.g. "resultados", "visita_reservada"
    photos: list[str] = field(default_factory=list)  # listing photo URLs to send after the reply
    booked_visit_id: UUID | None = None  # a visit was pre-booked: the agent must be asked to confirm it
    handoff_id: UUID | None = None  # a new request for an agent: the agent must be told
    written: str = ""  # "ia" (AI wording passed the checks) or "plantilla[: why]" (template sent as is)
    offer_id: UUID | None = None  # an owner offered a property: the advisor must be asked to decide
    card_photo: str | None = None  # send the reply as this listing photo's caption
    offer_update: tuple[UUID, list[UUID]] | None = None  # PDFs that joined an offer the advisor has: send them to her
    draft_offer: UUID | None = None  # brochure, step 2: read the whole project now (services/project_draft.py)
    ready_offer: UUID | None = None  # brochure, step 2: the project is complete: the advisor gets it now
    question_id: UUID | None = None  # a question for the advisor: she gets it on Telegram, to answer by replying
    cards: list = field(default_factory=list)  # after the reply, one message each: a result's photos and card, a pin
    closing: str = ""  # after the cards: the question that ends them
    also_read: list = field(default_factory=list)   # other projects sent at once: read them too (step 2)
    also_ready: list = field(default_factory=list)  # other projects complete in this turn: the advisor gets them

    @property
    def text(self) -> str:
        """Everything the client reads this turn, in order."""
        return "\n\n".join(part for part in (self.reply, *(card.text for card in self.cards if isinstance(card, Card)),
                                                self.closing) if part)


class ConversationService:
    def __init__(self, llm: LLMProvider, maps: GoogleMapsClient, history: ConversationHistory,
                 timezone: str = settings.tenant_timezone, guardrails: Guardrails | None = None,
                 scheduler: VisitScheduler | None = None, reword: bool = settings.reply_rewording):
        self.history, self.tz, self.guardrails = history, ZoneInfo(timezone), guardrails
        self.scheduler = scheduler
        self.interpreter = Interpreter(llm)
        self.manager = DialogueManager(maps, scheduler, timezone)
        self.writer = Writer(llm, enabled=reword)

    async def handle(self, session: AsyncSession, tenant: Tenant, *, channel: str, conversation: str, user_ref: str,
                     name: str | None, texts: list[str], provider_message_ids: list[str],
                     from_listing: str | None = None, entry_source: str = "chat",
                     photo_description: dict | None = None, language_hint: str = "es",
                     documents: list | None = None, location: tuple[float, float] | None = None,
                     draft_ready: UUID | None = None) -> TurnResult:
        """`entry_source`: where the message came from: "chat" (they wrote to us), "web" (a website button: with
        `from_listing`, the listing's code they tapped) or "foto" (`from_listing` recognized from their photo). `photo_description`: what a vision model saw in a client photo that is
        not one of ours (similar listings are searched). `language_hint`: a new client's language until they write
        something clear (their Telegram app's language). `documents`: PDFs they sent (services/documents.py
        ReceivedDocument), already read and sorted out by the code: brochure mode of Captaciones. `location`: a pin
        they sent. `draft_ready`: not a message of theirs: the project of their brochure offer was read, the bot
        asks them what it still needs (step 2)."""
        if from_listing and entry_source == "chat":
            entry_source = "web"  # a listing code they arrived with came from a website button
        lead = await get_or_create_lead(session, tenant.id, channel, user_ref, name, language_hint)
        with speaking(lead.language):  # every reply of this turn is in the client's language
            return await self._turn(session, tenant, lead, channel, conversation, list(texts), provider_message_ids,
                                    from_listing, entry_source, photo_description, documents or [], location,
                                    draft_ready)

    async def _turn(self, session: AsyncSession, tenant: Tenant, lead: Lead, channel: str, conversation: str,
                    messages: list[str], provider_message_ids: list[str], from_listing: str | None, entry_source: str,
                    photo_description: dict | None, documents: list,
                    location: tuple[float, float] | None = None, draft_ready: UUID | None = None) -> TurnResult:
        started = time.monotonic()
        for message_id, text in zip(provider_message_ids, messages, strict=False):
            await session.execute(insert(InboundMessage).values(
                tenant_id=tenant.id, lead_id=lead.id, provider=channel, provider_message_id=message_id,
                conversation=conversation, text=text[:4000]).on_conflict_do_nothing())
        text = "\n".join(messages)
        if self.guardrails:
            text = self.guardrails.clip(text)
        now = datetime.now(self.tz)

        state = await self.history.state(channel, conversation)
        returning = None
        # A reply to a message we sent them on our own (RECOMMENDER.md, phase 3): the chat continues about that listing.
        answering = await outreach.answered(session, lead, now)
        if lead.last_contact_at and now - lead.last_contact_at >= timedelta(hours=settings.new_session_after_hours):
            # Long pause: a fresh chat. What we know about the client comes from the database, not the old chat.
            await self.history.clear(channel, conversation)
            state = None
            returning = None if answering else await returning_facts(session, lead, now)
        if state is None:
            state = DialogueState(filters=filters_from_criteria(await active_criteria(session, lead)))
        if answering:
            listing = await session.get(Property, answering.property_id) if answering.property_id else None
            if listing:
                state.current, state.pending = listing.reference_code, answering.follow_up
            await self.history.append(channel, conversation, {"role": "assistant", "content": answering.text})
        turn = Turn(session, tenant, lead, state, text, now, returning, asked=state.pending,
                    first_contact=lead.last_contact_at is None, origin=entry_source)
        state.pending = None  # a question is answered in the next message or dropped; replies ask again if needed
        if turn.asked != "ofrecer_asesor":
            state.open_question = None

        understanding, answer = None, None
        try:
            if turn.asked == "dato_proyecto" and not documents and not draft_ready:
                answer = await self.manager.project_answer(turn, location)
            if draft_ready:
                outcome = await self.manager.from_draft(turn, draft_ready)
            elif answer:
                outcome = answer
            elif documents:
                outcome = await self.manager.from_documents(turn, documents)
            elif from_listing:
                outcome = await self.manager.from_listing(turn, from_listing, from_photo=entry_source == "foto")
            elif photo_description is not None:
                outcome = await self.manager.similar_to_photo(turn, photo_description)
            else:
                history = await self.history.get(channel, conversation)
                understanding = await self.interpreter.read(text, turn.asked, await self._context(turn), history,
                                                            state.choosing_for, state.choosing_question)
                if understanding.idioma and understanding.idioma != lead.language:
                    # The client writes in the other language: from this reply on, the bot answers in it.
                    lead.language = understanding.idioma
                    set_language(lead.language)
                outcome = await self.manager.respond(turn, understanding)
        except LLMError:
            logger.exception("understanding failed for %s/%s", channel, conversation)
            state.pending = turn.asked
            outcome = Outcome(Draft("error", texts.APOLOGY, rephrase=False))
        if not outcome.draft.text:  # nothing to say (an event about an offer already decided)
            await session.commit()
            await self.history.save_state(channel, conversation, state)
            return TurnResult("", lead.id, None, outcome.draft.kind)
        self.manager.open_chat(turn, outcome)
        # Results end with their question: a note about them ("también hay 2 en pozo") goes before it, not before them.
        note, outcome.draft.note = (outcome.draft.note, None) if outcome.cards else (None, outcome.draft.note)
        reply, written = await self.writer.write(outcome.draft, text, opening=state.bot_turns == 0)
        answers = []
        for extra in outcome.extra:  # other requests of the same message, answered after the main one
            more, _ = await self.writer.write(extra, text, opening=False)
            answers.append(more)
        if not outcome.cards:
            reply = "\n\n".join([reply, *answers])
        for draft in (outcome.draft, *outcome.extra):
            if draft.unanswered:  # the reply ends offering an agent: "sí" sends them the question
                state.pending, state.open_question = "ofrecer_asesor", (state.current or "", draft.question or text)
        if outcome.off_topic and self.guardrails and await self.guardrails.off_topic(channel, conversation):
            reply = pick(MUTED, MUTED_PT)
        if turn.asked == "dato_proyecto" and not answer and not draft_ready and not outcome.draft.kind.startswith("borrador"):
            reply += await self.manager.draft_reminder(turn) or ""  # they asked something else: the question again
        # After results, the other answers come once the results are shown, before their question.
        closing = "\n\n".join(part for part in (note, *(answers if outcome.cards else []), outcome.closing) if part)
        if outcome.footer:  # the advisor's signature closes everything sent
            if closing:
                closing += "\n\n" + outcome.footer
            else:
                reply += "\n\n" + outcome.footer
        # What the client read, as the history keeps it: each card by its first line (the AI rereads it).
        said_back = "\n\n".join(part for part in (reply, headlines(outcome.cards), closing) if part)

        if answering:
            await outreach.record_answer(session, answering, outcome.draft.kind, now)
        state.bot_turns += 1
        lead.last_contact_at = now
        if lead.stage == "nuevo":
            lead.stage = "contactado"
        intent = understanding.intent if understanding else None
        # Kept for the quality report, with what the code sees go wrong in it (services/quality.py).
        said = "" if draft_ready else text
        previous = next((m["content"] for m in reversed(await self.history.get(channel, conversation))
                         if m.get("role") == "user"), None)
        signals = quality.signals_of(client_text=said, previous=previous, plan=outcome.draft.kind, intent=intent,
                                     written=written, unanswered=any(d.unanswered for d in (outcome.draft, *outcome.extra)),
                                     seconds=time.monotonic() - started)
        quality.record(session, tenant.id, lead.id, channel, conversation, said, said_back, intent, outcome.draft.kind,
                       written, signals, time.monotonic() - started)
        await session.commit()
        await self.history.save_state(channel, conversation, state)
        # Off-topic turns are kept out of the history: they would be re-read on every later turn.
        if draft_ready:  # the bot writes on its own: no message of theirs to keep
            await self.history.append(channel, conversation, {"role": "assistant", "content": said_back})
        elif not outcome.off_topic:
            await self.history.append(channel, conversation, {"role": "user", "content": text},
                                      {"role": "assistant", "content": said_back})
        logger.info("turn %s/%s intent=%s plan=%s listings=%s written=%s%s", channel, conversation, intent,
                    outcome.draft.kind, outcome.draft.must_keep or "-", written,
                    f" signals={','.join(signals)}" if signals else "")
        notify = outcome.handoff.id if outcome.handoff else None
        return TurnResult(reply, lead.id, intent, outcome.draft.kind, outcome.photos,
                          outcome.visit.id if outcome.visit else None, notify, written,
                          outcome.offer.id if outcome.offer else None, outcome.card_photo, outcome.offer_update,
                          outcome.draft_offer, outcome.ready_offer, outcome.question, outcome.cards, closing,
                          outcome.also_read, outcome.also_ready)

    async def _context(self, t: Turn) -> dict:
        """What the AI needs to understand references ("la primera", "el de las 10", "sí"). References only: no
        prices or availability, so there is nothing it could repeat as a fact."""
        state = t.state
        view, shown = state.in_view()
        visible = view[:max(shown, 1)] if view else []
        titles = await listing_titles(t.session, t.tenant.id, [*visible, *([state.current] if state.current else [])])
        context = {
            "fecha_hoy": f"{replies.WEEKDAY_NAMES[t.now.weekday()]} {t.now:%d/%m/%Y %H:%M}",
            "proximos_dias": upcoming_days(t.now),
            "cliente": {"nombre": t.lead.name},
        }
        zones = await zone_names(t.session, t.tenant.id)
        if zones:
            # So "el country", "cde" or "san ber" are written as the listings write them, and a neighborhood is not
            # filed as a city. Names only: how many listings there are or what they cost is not the AI's business.
            context["zonas_con_propiedades"] = {city: hoods[:12] for city, hoods in list(zones.items())[:MAX_ZONES_FOR_AI]}
        if t.asked in PENDING_FOR_AI:
            context["pregunta_pendiente"] = PENDING_FOR_AI[t.asked]
            if t.asked == "elegir_propiedad" and state.choosing_for:
                context["pregunta_pendiente"] += f" Lo preguntó porque el cliente quería: {state.choosing_for}."
        elif t.asked == "vendedor" and state.seller_asked:
            context["pregunta_pendiente"] = ("El asistente está anotando los datos de la propiedad que el cliente quiere "
                                             f"vender o alquilar. Le preguntó: {replies.SELLER_QUESTIONS[state.seller_asked[-1]].format(advisor=replies.advisor())}")
            context["vendedor_hasta_ahora"] = state.seller.model_dump(exclude_none=True)
        if state.filters:
            context["busqueda_actual"] = state.filters.model_dump(exclude_defaults=True)
        if visible:
            places = await listing_zones(t.session, t.tenant.id, visible)
            # A building of the results has no code of its own: the client picks it by its position or its name.
            context["ultima_lista"] = [
                {"posicion": number, "edificio": building.name, "tipologias": len(building.codes),
                 "zona": places.get(code, "")} if (building := None if state.building else state.option(code)) else
                {"posicion": number, "codigo": code, "titulo": titles.get(code, ""), "zona": places.get(code, "")}
                for number, code in enumerate(visible, start=1)]
        if state.building:
            context["edificio_abierto"] = state.building_name
            # Its typologies hide the other buildings of the results: "¿y el 47th?" names one, it is not a zone.
            if others := [b.name for b in state.buildings if b.project != state.building]:
                context["otros_edificios"] = others
        if state.current:
            context["propiedad_actual"] = {"codigo": state.current, "titulo": titles.get(state.current, "")}
        if state.offered_zones:
            context["zonas_ofrecidas"] = [{"opcion": number, "zona": option.label}
                                          for number, option in enumerate(state.offered_zones, start=1)]
        if state.offered_slots:
            context["horarios_ofrecidos"] = [
                {"opcion": number, "texto": human(datetime.fromisoformat(slot)), "iso": slot}
                for number, slot in enumerate(state.offered_slots, start=1)]
        return context
