"""What the conversation writes to the database: the client (lead), what they looked at, their search, their answer
about recommendations, and requests for an agent. Only code writes here; the AI never does."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.schemas import SearchFilters
from ..models import Handoff, Lead, LeadSearchCriteria, LeadSignal, Property, PropertyInterest
from ..services.events import emit


async def get_or_create_lead(session: AsyncSession, tenant_id: UUID, channel: str, user_ref: str, name: str | None,
                             language: str = "es") -> Lead:
    """`language`: what a new client is answered in until they write something clear (their Telegram app's language)."""
    lead = await session.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.telegram_user_id == user_ref))
    if lead is None:
        lead = Lead(tenant_id=tenant_id, telegram_user_id=user_ref, name=name, source_channel=channel, language=language)
        session.add(lead)
        await session.flush()
        emit(session, "lead.created", lead.id, tenant_id, channel=channel, name=name, language=language)
    return lead


async def save_criteria(session: AsyncSession, lead: Lead, filters: SearchFilters) -> None:
    criteria = await session.scalar(select(LeadSearchCriteria).where(LeadSearchCriteria.lead_id == lead.id,
                                                                     LeadSearchCriteria.is_active.is_(True)))
    if criteria is None:
        criteria = LeadSearchCriteria(lead_id=lead.id)
        session.add(criteria)
    criteria.operation = filters.operation
    criteria.property_types = list(filters.property_types)
    criteria.cities, criteria.neighborhoods = list(filters.cities), list(filters.neighborhoods)
    criteria.min_price, criteria.max_price, criteria.currency = filters.min_price, filters.max_price, filters.currency
    criteria.min_bedrooms, criteria.must_have = filters.min_bedrooms, list(filters.must_have)
    criteria.max_bedrooms, criteria.stage = filters.max_bedrooms, filters.stage
    criteria.min_bathrooms, criteria.min_built_area_m2 = filters.min_bathrooms, filters.min_built_m2
    criteria.min_land_area_m2 = filters.min_land_m2
    criteria.excluded_zones = list(filters.exclude_zones)
    criteria.excluded_property_types = list(filters.exclude_property_types)
    criteria.source = "conversation"


async def forget_saved_search(session: AsyncSession, user_ref: str) -> None:
    """/reiniciar must also drop the saved filters, or the next search silently reuses them (seen live)."""
    await session.execute(update(LeadSearchCriteria).where(
        LeadSearchCriteria.is_active.is_(True),
        LeadSearchCriteria.lead_id.in_(select(Lead.id).where(Lead.telegram_user_id == user_ref))).values(is_active=False))
    await session.commit()


def record_signals(session: AsyncSession, lead: Lead, properties: list[Property], kind: str,
                   detail: str | None = None) -> None:
    """What the client did with these listings, one row each time (RECOMMENDER.md, behaviour signals): the profile
    counts them, recent ones weighing more."""
    session.add_all(LeadSignal(lead_id=lead.id, property_id=prop.id, kind=kind, detail=detail[:300] if detail else None)
                    for prop in properties)


def record_consent(session: AsyncSession, lead: Lead, consent: str, when: datetime, words: str) -> None:
    """The client's answer about being written to later ("opted_in" / "opted_out"), when, and their own words: the
    proof the law (Ley 7593, LGPD) and WhatsApp ask for. An opt-out always wins, whenever it is said."""
    lead.marketing_consent, lead.consent_at, lead.consent_evidence = consent, when, words.strip()[:300]
    lead.consent_asked_at = lead.consent_asked_at or when
    emit(session, "lead.consent", lead.id, lead.tenant_id, consent=consent, at=when, words=lead.consent_evidence)


async def mark_interest(session: AsyncSession, lead: Lead, properties: list[Property], status: str,
                        source: str = "conversation") -> None:
    """ "sugerida" when shown in a list; "vista" when they looked at it (details, photos, from the website). A listing
    first shown in a list and then looked at becomes "vista"; a discarded one stays discarded."""
    for prop in properties:
        statement = insert(PropertyInterest).values(lead_id=lead.id, property_id=prop.id, status=status, source=source)
        if status == "vista":
            statement = statement.on_conflict_do_update(
                index_elements=["lead_id", "property_id"], set_={"status": status, "updated_at": func.now()},
                where=PropertyInterest.status == "sugerida")
        else:
            statement = statement.on_conflict_do_nothing()
        await session.execute(statement)


async def discard(session: AsyncSession, lead: Lead, prop: Property) -> None:
    """The client does not like this listing: searches stop offering it (see property_search.filter_conditions)."""
    await session.execute(insert(PropertyInterest).values(lead_id=lead.id, property_id=prop.id, status="descartada",
                                                          source="conversation")
                          .on_conflict_do_update(index_elements=["lead_id", "property_id"],
                                                 set_={"status": "descartada", "updated_at": func.now()}))


async def open_handoff(session: AsyncSession, tenant_id: UUID, lead: Lead, reason: str, summary: str,
                       prop: Property | None = None, append: bool = False) -> Handoff | None:
    """Opens a request for an agent. Returns it only when it is new, so the agent is notified once per request.
    `append`: a request already open keeps what it had and adds this (several questions for the same agent)."""
    existing = await session.scalar(select(Handoff).where(Handoff.lead_id == lead.id, Handoff.reason == reason,
                                                          Handoff.status.in_(("open", "in_progress"))))
    if existing:
        joined = f"{existing.summary}\n{summary}" if append and summary not in existing.summary else summary
        existing.summary = joined[-2000:]
        existing.property_id = prop.id if prop else existing.property_id
        return None
    handoff = Handoff(tenant_id=tenant_id, lead_id=lead.id, reason=reason, summary=summary[:2000],
                      property_id=prop.id if prop else None, agent_id=lead.assigned_agent_id)
    session.add(handoff)
    await session.flush()
    return handoff
