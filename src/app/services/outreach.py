"""Messages to clients who went quiet (RECOMMENDER.md, phase 3).

Once an hour the worker looks for clients who may be written to:
- they said yes to being written to, have not bought or rented, are not "frío", and have a channel;
- they have not written for `silence_days`;
- no message is waiting for them, and the last one was more than `gap_days` ago (`retry_days` if they did not answer);
- they have no visit coming and no agent handling them.

For each one, code builds at most one message, in this order:
1. **bajo_precio:** a listing they looked at is now cheaper than when they saw it.
2. **parecida:** a new listing the AI judge rated at least `min_score` for them. When it is like one they liked, the
   message says what the two share and, if it is cheaper, by how much.
3. **recordatorio:** the listing they liked most, if still available, or what they were looking for.

Every blank of a message is filled by code from the database; the "why" comes from the judge's line for the client,
already checked to have no numbers. An agent sends it from the panel, or it is sent on its own when the agency (or
that client's setting) is automatic, within the agency's hours and daily cap. A reply continues the chat about that
listing (conversation.py), and what happened is recorded: answered, asked for photos or a visit, opted out, or no
answer. After `max_unanswered` messages in a row with no answer, the client is marked "frío" and left alone."""
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..core.language import speaking
from ..dialogue.facts import active_criteria, filters_from_criteria, format_price
from ..dialogue.texts import texts as r
from ..models import (
    Handoff,
    Lead,
    Match,
    Opportunity,
    OutboundMessage,
    OutreachSettings,
    Property,
    PropertyInterest,
    PropertyPriceHistory,
    Visit,
)
from .events import emit
from .learning import log_sent, record_outcome
from .property_search import fold
from .ranker import is_active, order
from .taste_profile import ENGAGED, behaviour
from .units import for_sale, units_of

logger = logging.getLogger(__name__)

DEFAULTS = {"automatic": False, "silence_days": 30, "gap_days": 30, "retry_days": 60, "max_unanswered": 2,
            "answer_days": 14, "start_hour": 9, "end_hour": 20, "daily_cap": 30, "min_score": 85}
PENDING_DAYS = 7  # a message nobody sent in a week is no longer current
WAITING = ("pending", "queued")
# What the client's reply turned into (the reply's plan in the chat) -> the outcome recorded.
OUTCOME_BY_PLAN = {"fotos": "pidio_fotos", "visita_reservada": "pidio_visita", "elegir_horario": "pidio_visita",
                   "visita_a_coordinar": "pidio_visita", "no_escribir_mas": "baja"}


class Sender(Protocol):
    """A channel that can write to a client first (Telegram today; WhatsApp or a CRM later)."""

    channel: str

    async def send(self, lead: Lead, text: str) -> str: ...  # "sent" | "blocked" (they blocked us) | "failed"


async def settings_of(session: AsyncSession, tenant_id: UUID) -> OutreachSettings:
    rules = await session.get(OutreachSettings, tenant_id)
    if rules is None:
        rules = OutreachSettings(tenant_id=tenant_id, **DEFAULTS)
        session.add(rules)
        await session.flush()
    return rules


def automatic_for(lead: Lead, rules: OutreachSettings) -> bool:
    return lead.outreach_mode == "automatico" or (lead.outreach_mode == "agencia" and rules.automatic)


def local(now: datetime) -> datetime:
    return now.astimezone(ZoneInfo(settings.tenant_timezone))


# ---------- who may be written to ----------

async def last_messages(session: AsyncSession, lead_id: UUID, count: int = 5) -> list[Opportunity]:
    """The client's latest messages that were sent or decided on (newest first)."""
    return list(await session.scalars(
        select(Opportunity).where(Opportunity.lead_id == lead_id,
                                  Opportunity.status.in_(("sent", "dismissed", "failed")))
        .order_by(func.coalesce(Opportunity.sent_at, Opportunity.created_at).desc()).limit(count)))


async def why_not(session: AsyncSession, lead: Lead, rules: OutreachSettings, now: datetime) -> str | None:
    """Why this client may not be written to now, or None when they may."""
    if lead.marketing_consent != "opted_in":
        return "no aceptó que le escribamos"
    if lead.stage == "ganado" or lead.outreach_cold_at or not lead.telegram_user_id:
        return "compró, está frío o no tiene canal"
    if not lead.last_contact_at or now - lead.last_contact_at < timedelta(days=rules.silence_days):
        return "habló hace poco"
    if await session.scalar(select(Opportunity.id).where(Opportunity.lead_id == lead.id,
                                                         Opportunity.status.in_(WAITING)).limit(1)):
        return "ya tiene un mensaje esperando"
    previous = await last_messages(session, lead.id, 1)
    if previous:
        last = previous[0]
        wait = rules.retry_days if last.outcome == "sin_respuesta" else rules.gap_days
        if last.status == "sent" and last.outcome is None:
            return "el último mensaje todavía puede tener respuesta"
        if now - (last.sent_at or last.created_at) < timedelta(days=wait):
            return "le escribimos hace poco"
    if await session.scalar(select(Visit.id).where(Visit.lead_id == lead.id, Visit.starts_at >= now,
                                                   Visit.status.in_(("solicitada", "confirmada"))).limit(1)):
        return "tiene una visita por delante"
    if await session.scalar(select(Handoff.id).where(Handoff.lead_id == lead.id,
                                                     Handoff.status.in_(("open", "in_progress"))).limit(1)):
        return "lo está atendiendo un asesor"
    return None


async def quiet_clients(session: AsyncSession, tenant_id: UUID, rules: OutreachSettings, now: datetime) -> list[Lead]:
    leads = await session.scalars(select(Lead).where(
        Lead.tenant_id == tenant_id, Lead.marketing_consent == "opted_in", Lead.outreach_cold_at.is_(None),
        Lead.last_contact_at <= now - timedelta(days=rules.silence_days)))
    return [lead for lead in leads if await why_not(session, lead, rules, now) is None]


# ---------- what to say ----------

@dataclass
class Draft:
    kind: str
    listing: Property | None = None
    reference: Property | None = None
    match: Match | None = None
    follow_up: str | None = None
    facts: dict = field(default_factory=dict)


@dataclass
class Liked:
    listing: Property
    seen_at: datetime
    weight: float


async def liked_listings(session: AsyncSession, lead_id: UUID, now: datetime) -> list[Liked]:
    """Listings the client looked at (details, photos, a question, a visit…), the most interesting first."""
    liked: dict[UUID, Liked] = {}
    for item in await behaviour(session, lead_id, now, limit=1000):
        if item.property_id and item.weight > 0 and any(k in ENGAGED or k == "visita" for k in item.counts):
            liked[item.property_id] = Liked(await session.get(Property, item.property_id), item.last_at, item.weight)
    for interest in await session.scalars(select(PropertyInterest).where(  # seen before signals were recorded
            PropertyInterest.lead_id == lead_id, PropertyInterest.status.in_(("vista", "favorita")))):
        if interest.property_id not in liked:
            prop = await session.get(Property, interest.property_id)
            liked[prop.id] = Liked(prop, interest.updated_at, 0.5)
    return sorted(liked.values(), key=lambda item: item.weight, reverse=True)


async def unit_drop(session: AsyncSession, prop: Property, seen_at: datetime) -> tuple[float, Draft] | None:
    """A project's typology: the unit still for sale whose own price fell most since they saw it. Its "desde" moving
    because a unit was sold or freed is not a drop."""
    selling = {unit.code: unit for unit in for_sale(prop)}
    best: tuple[float, Draft] | None = None
    seen: set[str] = set()
    for row in await session.scalars(select(PropertyPriceHistory).where(
            PropertyPriceHistory.property_id == prop.id, PropertyPriceHistory.unit_code.is_not(None),
            PropertyPriceHistory.created_at > seen_at).order_by(PropertyPriceHistory.created_at)):
        unit = selling.get(row.unit_code)
        if row.unit_code in seen or unit is None:
            continue
        seen.add(row.unit_code)  # the first change after they saw it holds the price they saw
        if row.old_price is None or row.currency != unit.currency or unit.price >= row.old_price:
            continue
        drop = 1 - unit.price / row.old_price
        draft = Draft("bajo_precio", prop, follow_up="ofrecer_visita",
                      facts={"before": row.old_price, "price": unit.price, "seen": seen_at, "unit": unit.code})
        if best is None or drop > best[0]:
            best = (drop, draft)
    return best


async def price_drop(session: AsyncSession, liked: list[Liked]) -> Draft | None:
    """A listing they looked at that is now cheaper than when they saw it: the biggest drop."""
    best: tuple[float, Draft] | None = None
    for item in liked:
        prop = item.listing
        if prop.status != "disponible":
            continue
        if units_of(prop):
            found = await unit_drop(session, prop, item.seen_at)
            if found and (best is None or found[0] > best[0]):
                best = found
            continue
        first = await session.scalar(select(PropertyPriceHistory).where(
            PropertyPriceHistory.property_id == prop.id, PropertyPriceHistory.unit_code.is_(None),
            PropertyPriceHistory.created_at > item.seen_at)
            .order_by(PropertyPriceHistory.created_at).limit(1))
        if first is None or first.old_price is None or first.currency != prop.currency or prop.price >= first.old_price:
            continue
        drop = 1 - prop.price / first.old_price
        draft = Draft("bajo_precio", prop, follow_up="ofrecer_visita",
                      facts={"before": first.old_price, "price": prop.price, "seen": item.seen_at})
        if best is None or drop > best[0]:
            best = (drop, draft)
    return best[1] if best else None


async def offered_before(session: AsyncSession, lead_id: UUID) -> set[UUID]:
    return set(await session.scalars(select(Opportunity.property_id).where(
        Opportunity.lead_id == lead_id, Opportunity.property_id.is_not(None),
        Opportunity.status.in_(("sent", "dismissed", "pending", "queued")))))


async def similar(session: AsyncSession, lead_id: UUID, liked: list[Liked], min_score: int,
                  chance: Callable[[], float] = random.random) -> Draft | None:
    """The best new listing the judge rated for them (or an agent gave a 👍), compared with the one they liked that is
    most like it. Now and then (`outreach_explore`) the second best instead: without trying it, we would never learn
    whether the ranking is right."""
    offered = await offered_before(session, lead_id)
    tenant_id = await session.scalar(select(Lead.tenant_id).where(Lead.id == lead_id))
    ranked = order(await is_active(session, tenant_id))  # equal judge scores: the trained ranker once active (phase 5)
    rows = await session.execute(select(Match, Property).join(Property, Property.id == Match.property_id).where(
        Match.lead_id == lead_id, Property.status == "disponible",
        or_((Match.status == "suggested") & (Match.judge_score >= min_score),
            (Match.agent_label == "up") & Match.status.in_(("candidate", "suggested", "weak"))))
        .order_by((Match.agent_label == "up").desc().nulls_last(), Match.judge_score.desc().nulls_last(),
                  *ranked))
    choices = [(match, prop) for match, prop in rows if prop.id not in offered]
    if not choices:
        return None
    explore = len(choices) > 1 and chance() < settings.outreach_explore
    match, prop = choices[1] if explore else choices[0]
    draft = similar_draft(match, prop, liked)
    if explore:
        draft.facts["explore"] = True
    return draft


def similar_draft(match: Match, prop: Property, liked: list[Liked]) -> Draft:
    same_kind = [item.listing for item in liked if item.listing.id != prop.id
                 and item.listing.property_type == prop.property_type and item.listing.stage == prop.stage]
    reference = same_kind[0] if same_kind else None
    return Draft("parecida", prop, reference, match, follow_up="ofrecer_fotos")


async def reminder(session: AsyncSession, lead: Lead, liked: list[Liked]) -> Draft:
    available = [item.listing for item in liked if item.listing.status == "disponible"]
    if available:
        return Draft("recordatorio", available[0], follow_up="ofrecer_visita")
    return Draft("recordatorio")


async def best_draft(session: AsyncSession, lead: Lead, rules: OutreachSettings, now: datetime) -> Draft:
    liked = await liked_listings(session, lead.id, now)
    return (await price_drop(session, liked) or await similar(session, lead.id, liked, rules.min_score)
            or await reminder(session, lead, liked))


# ---------- the words ----------

def shared(prop: Property, reference: Property) -> list[str]:
    """What both listings have, in the client's language: rooms, amenities, city."""
    parts = []
    if prop.bedrooms and prop.bedrooms == reference.bedrooms:
        parts.append(r.BEDROOMS[1] if prop.bedrooms == 1 else r.BEDROOMS["many"].format(count=prop.bedrooms))
    theirs = {fold(a): a for a in reference.amenities or []}
    parts += [r.amenity(a) for a in prop.amenities or [] if fold(a) in theirs][:3]
    if prop.city and fold(prop.city) == fold(reference.city or ""):
        parts.append(r.IN_CITY.format(city=prop.city))
    return parts


async def write(session: AsyncSession, lead: Lead, draft: Draft) -> str:
    """The message, filled by code from the database, in the client's language."""
    with speaking(lead.language):
        name = r.name_suffix(lead.name)
        prop, reference = draft.listing, draft.reference
        if draft.kind == "bajo_precio":
            facts = draft.facts
            title = f"{prop.title}, {r.UNIT_WORD} {facts['unit']}" if facts.get("unit") else prop.title
            return r.OUTREACH_PRICE_DROP.format(
                name=name, code=prop.reference_code, title=title, seen=f"{facts['seen']:%d/%m}",
                price=format_price(facts["price"], prop.currency, prop.operation),
                before=format_price(facts["before"], prop.currency, prop.operation))
        if draft.kind == "parecida":
            price = format_price(prop.price, prop.currency, prop.operation)
            why = f"{draft.match.for_client.rstrip('.')}. " if draft.match and draft.match.for_client else ""
            together = shared(prop, reference) if reference else []
            cheaper = reference and reference.currency == prop.currency and prop.price < reference.price
            if reference and cheaper and together:
                draft.facts.update(difference=reference.price - prop.price, shared=together)
                return r.OUTREACH_SIMILAR_CHEAPER.format(
                    name=name, title=prop.title, code=prop.reference_code, ref_code=reference.reference_code,
                    shared=", ".join(together),
                    difference=format_price(reference.price - prop.price, prop.currency, prop.operation))
            if reference:
                return r.OUTREACH_SIMILAR_TO.format(name=name, ref_code=reference.reference_code, title=prop.title,
                                                    code=prop.reference_code, price=price, why=why)
            return r.OUTREACH_SIMILAR.format(name=name, title=prop.title, code=prop.reference_code, price=price, why=why)
        filters = filters_from_criteria(await active_criteria(session, lead))
        search = r.describe_search(filters) if filters else None
        if prop and search:
            return r.OUTREACH_REMINDER_LISTING.format(name=name, search=search, code=prop.reference_code,
                                                      title=prop.title)
        if prop:
            return r.OUTREACH_REMINDER_LIKED.format(name=name, code=prop.reference_code, title=prop.title)
        if search:
            return r.OUTREACH_REMINDER.format(name=name, search=search)
        return r.OUTREACH_REMINDER_GENERIC.format(name=name)


def with_footer(text: str, lead: Lead) -> str:
    """Every message says how to stop receiving them (Ley 7593, LGPD, Meta), even if an agent edited it out."""
    with speaking(lead.language):
        footer = r.OUTREACH_FOOTER
    return text if footer in text else f"{text}\n\n{footer}"


async def create(session: AsyncSession, lead: Lead, draft: Draft, now: datetime, created_by: str = "sistema") -> Opportunity:
    text = with_footer(await write(session, lead, draft), lead)
    facts = {key: value.isoformat() if isinstance(value, datetime) else value for key, value in draft.facts.items()}
    opportunity = Opportunity(
        tenant_id=lead.tenant_id, lead_id=lead.id, kind=draft.kind, property_id=draft.listing.id if draft.listing else None,
        reference_property_id=draft.reference.id if draft.reference else None,
        match_id=draft.match.id if draft.match else None, text=text, follow_up=draft.follow_up if draft.listing else None,
        facts=facts, status="pending", created_by=created_by, edited=False, created_at=now,
        expires_at=now + timedelta(days=PENDING_DAYS))
    session.add(opportunity)
    await session.flush()
    emit(session, "opportunity.created", opportunity.id, lead.tenant_id, lead_id=lead.id, kind=draft.kind,
         property_id=opportunity.property_id, created_by=created_by, text=text)
    return opportunity


async def match_draft(session: AsyncSession, match: Match, now: datetime) -> tuple[Lead, Draft]:
    lead = await session.get(Lead, match.lead_id)
    prop = await session.get(Property, match.property_id)
    return lead, similar_draft(match, prop, await liked_listings(session, lead.id, now))


async def preview(session: AsyncSession, match: Match, now: datetime) -> str:
    """The message a suggestion would send, exactly as `from_match` writes it, without saving anything."""
    lead, draft = await match_draft(session, match, now)
    return with_footer(await write(session, lead, draft), lead)


async def from_match(session: AsyncSession, match: Match, now: datetime) -> Opportunity:
    """An agent asks for a message from a suggestion ("Oportunidades", "Le puede gustar a…"); the client must have
    said yes."""
    lead, draft = await match_draft(session, match, now)
    return await create(session, lead, draft, now, created_by="asesor")


# ---------- the hourly run ----------

@dataclass
class OutreachRun:
    created: int = 0
    queued: int = 0
    expired: int = 0
    unanswered: int = 0
    cold: int = 0


async def sent_automatically_today(session: AsyncSession, tenant_id: UUID, now: datetime) -> int:
    midnight = local(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return await session.scalar(select(func.count()).select_from(Opportunity).where(
        Opportunity.tenant_id == tenant_id, Opportunity.sent_by == "automatico",
        Opportunity.sent_at >= midnight)) or 0


async def expire_and_close(session: AsyncSession, tenant_id: UUID, rules: OutreachSettings, now: datetime,
                           run: OutreachRun) -> None:
    """Messages no longer true expire; sent ones without an answer in time count as unanswered; two of those in a row
    and the client is left alone ("frío")."""
    waiting = await session.execute(select(Opportunity, Lead).join(Lead, Lead.id == Opportunity.lead_id).where(
        Opportunity.tenant_id == tenant_id, Opportunity.status.in_(WAITING)))
    for opportunity, lead in waiting:
        listing = await session.get(Property, opportunity.property_id) if opportunity.property_id else None
        stale = (lead.marketing_consent != "opted_in" or (opportunity.expires_at and now > opportunity.expires_at)
                 or (lead.last_contact_at and lead.last_contact_at > opportunity.created_at)
                 or (listing is not None and listing.status != "disponible"))
        if stale:
            opportunity.status = "expired"
            run.expired += 1
    unanswered = await session.execute(select(Opportunity, Lead).join(Lead, Lead.id == Opportunity.lead_id).where(
        Opportunity.tenant_id == tenant_id, Opportunity.status == "sent", Opportunity.outcome.is_(None),
        Opportunity.sent_at < now - timedelta(days=rules.answer_days)))
    for opportunity, lead in unanswered:
        await set_outcome(session, opportunity, "sin_respuesta", now)
        run.unanswered += 1
        recent = [o for o in await last_messages(session, lead.id, rules.max_unanswered) if o.status == "sent"]
        if len(recent) >= rules.max_unanswered and all(o.outcome == "sin_respuesta" for o in recent):
            lead.outreach_cold_at = now
            run.cold += 1


async def run_outreach(session: AsyncSession, tenant_id: UUID, now: datetime) -> OutreachRun:
    """Expire, close, then a message for each quiet client; automatic ones are queued within the hours and the cap."""
    run = OutreachRun()
    rules = await settings_of(session, tenant_id)
    await expire_and_close(session, tenant_id, rules, now, run)
    for lead in await quiet_clients(session, tenant_id, rules, now):
        await create(session, lead, await best_draft(session, lead, rules, now), now)
        run.created += 1
    hour = local(now).hour
    if rules.start_hour <= hour < rules.end_hour:
        room = rules.daily_cap - await sent_automatically_today(session, tenant_id, now)
        pending = await session.execute(select(Opportunity, Lead).join(Lead, Lead.id == Opportunity.lead_id).where(
            Opportunity.tenant_id == tenant_id, Opportunity.status == "pending").order_by(Opportunity.created_at))
        for opportunity, lead in pending:
            if room <= 0:
                break
            if automatic_for(lead, rules):
                opportunity.status, opportunity.sent_by = "queued", "automatico"
                room -= 1
                run.queued += 1
    await session.commit()
    return run


async def send_queued(session: AsyncSession, sender: Sender, tenant_id: UUID, now: datetime) -> int:
    """Sends what an agent approved or the automatic run queued (checked once more: they may have said no since)."""
    sent = 0
    queued = await session.execute(select(Opportunity, Lead).join(Lead, Lead.id == Opportunity.lead_id).where(
        Opportunity.tenant_id == tenant_id, Opportunity.status == "queued").order_by(Opportunity.created_at))
    for opportunity, lead in queued:
        if lead.marketing_consent != "opted_in" or not lead.telegram_user_id:
            opportunity.status = "expired"
            continue
        opportunity.text = with_footer(opportunity.text, lead)
        result = await sender.send(lead, opportunity.text)
        session.add(OutboundMessage(tenant_id=lead.tenant_id, lead_id=lead.id, channel=sender.channel,
                                    recipient=lead.telegram_user_id, text=opportunity.text[:4000],
                                    status="sent" if result == "sent" else "failed", attempts=1))
        opportunity.status = "sent" if result == "sent" else "failed"
        opportunity.sent_at = now if result == "sent" else None
        # Saved before anything else can fail: a message that went out is never sent again by the next run.
        await session.commit()
        if result == "sent":
            await log_sent(session, opportunity, now)  # before the match changes: the snapshot is of the decision
            if opportunity.match_id and (match := await session.get(Match, opportunity.match_id)):
                match.status = "sent"
            emit(session, "opportunity.sent", opportunity.id, lead.tenant_id, lead_id=lead.id, kind=opportunity.kind,
                 property_id=opportunity.property_id, sent_by=opportunity.sent_by, text=opportunity.text)
            sent += 1
        elif result == "blocked":  # they blocked the bot: never again
            await set_outcome(session, opportunity, "bloqueado", now)
            lead.outreach_cold_at = now
        await session.commit()
    return sent


# ---------- the client's reply ----------

async def set_outcome(session: AsyncSession, opportunity: Opportunity, outcome: str, now: datetime) -> None:
    opportunity.outcome, opportunity.outcome_at = outcome, now
    await record_outcome(session, opportunity, outcome, now)
    emit(session, "opportunity.outcome", opportunity.id, opportunity.tenant_id, lead_id=opportunity.lead_id,
         outcome=outcome)


async def answered(session: AsyncSession, lead: Lead, now: datetime) -> Opportunity | None:
    """The message this client is answering: the last one sent to them after their previous message, recently."""
    rules = await settings_of(session, lead.tenant_id)
    query = select(Opportunity).where(Opportunity.lead_id == lead.id, Opportunity.status == "sent",
                                      Opportunity.outcome.is_(None),
                                      Opportunity.sent_at >= now - timedelta(days=rules.answer_days))
    if lead.last_contact_at:
        query = query.where(Opportunity.sent_at > lead.last_contact_at)
    return await session.scalar(query.order_by(Opportunity.sent_at.desc()).limit(1))


async def record_answer(session: AsyncSession, opportunity: Opportunity, plan: str, now: datetime) -> None:
    await set_outcome(session, opportunity, OUTCOME_BY_PLAN.get(plan, "respondio"), now)

