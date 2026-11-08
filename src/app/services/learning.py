"""What the recommender learns from (RECOMMENDER.md, phase 4).

Every decision is written down with a snapshot of what it used, taken at that moment (the match itself changes
later): when the AI judge rates a pair, and when a message is sent. Two kinds of label are added later:
- an agent's 👍 / 👎 on a suggestion, with a reason if they give one. A 👎 never offers that listing to that client
  again, and its reason becomes an agent's note in the client's profile, so similar listings are judged with it;
- what the client did with a message: answered, asked for photos or a visit, opted out, no answer, blocked.

The labels are used four ways: as examples the judge is shown (the agency's own criteria), as the exam a new prompt
or model must pass (scripts/judge_exam.py), to calibrate weights and thresholds (scripts/calibrate_matching.py), and to
train the ranker that replaces the hand weights once it proves better (services/ranker.py, phase 5)."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..models import Lead, LeadNote, LeadProfile, Match, Opportunity, Property, RecommendationLog
from .taste_profile import agent_note

POSITIVE_OUTCOMES = {"respondio", "pidio_fotos", "pidio_visita"}
NEGATIVE_OUTCOMES = {"sin_respuesta", "baja", "bloqueado"}


async def snapshot(session: AsyncSession, match: Match | None, prop: Property | None, lead_id: UUID) -> dict:
    """Everything a decision depended on, as plain values: the score's parts, the judge's verdicts counted by kind of
    note, the listing and the client."""
    features: dict = {}
    if match is not None:
        features.update((match.details or {}).get("parts", {}))
        features.update((match.details or {}).get("features") or {})  # the trained ranker's inputs (phase 5)
        features |= {"code_score": match.code_score, "judge_score": match.judge_score, "status": match.status,
                     "agent_label": match.agent_label, "rank_score": match.rank_score, "rank_model": match.rank_model}
        for verdict in match.verdicts or []:
            name = f"{verdict['category']}_{verdict['meets']}"
            features[name] = features.get(name, 0) + 1
    if prop is not None:
        features |= {"type": prop.property_type, "operation": prop.operation, "stage": prop.stage, "price": prop.price,
                     "currency": prop.currency, "city": prop.city, "bedrooms": prop.bedrooms,
                     "amenities": len(prop.amenities or [])}
    lead = await session.get(Lead, lead_id)
    profile = await session.get(LeadProfile, lead_id)
    notes = list(await session.scalars(select(LeadNote.category).where(LeadNote.lead_id == lead_id,
                                                                       LeadNote.status == "activa")))
    features |= {"notes": len(notes), "musts": notes.count("imprescindible"), "language": lead.language,
                 "profile_version": profile.version if profile else 0}
    return features


async def log_judgment(session: AsyncSession, match: Match, judge_input: dict, now: datetime) -> RecommendationLog:
    prop = await session.get(Property, match.property_id)
    row = RecommendationLog(tenant_id=match.tenant_id, lead_id=match.lead_id, property_id=match.property_id,
                            match_id=match.id, stage="judged", features=await snapshot(session, match, prop, match.lead_id),
                            judge_input=judge_input, created_at=now)
    session.add(row)
    return row


async def log_sent(session: AsyncSession, opportunity: Opportunity, now: datetime) -> RecommendationLog:
    match = await session.get(Match, opportunity.match_id) if opportunity.match_id else None
    prop = await session.get(Property, opportunity.property_id) if opportunity.property_id else None
    features = await snapshot(session, match, prop, opportunity.lead_id)
    lead = await session.get(Lead, opportunity.lead_id)
    features |= {"kind": opportunity.kind, "sent_by": opportunity.sent_by, "edited": opportunity.edited,
                 "explore": bool((opportunity.facts or {}).get("explore")),
                 "days_quiet": (now - lead.last_contact_at).days if lead.last_contact_at else None}
    row = RecommendationLog(tenant_id=opportunity.tenant_id, lead_id=opportunity.lead_id,
                            property_id=opportunity.property_id, match_id=opportunity.match_id,
                            opportunity_id=opportunity.id, stage="sent", features=features, created_at=now)
    session.add(row)
    return row


async def record_outcome(session: AsyncSession, opportunity: Opportunity, outcome: str, now: datetime) -> None:
    await session.execute(update(RecommendationLog).where(RecommendationLog.opportunity_id == opportunity.id)
                          .values(outcome=outcome, labeled_at=now))


async def label_match(session: AsyncSession, match: Match, label: str, reason: str | None, now: datetime) -> None:
    """An agent's 👍 (may be offered to the client even below the judge's bar) or 👎 (never). The reason of a 👎
    becomes an agent's note, so the next judgments of this client already know it."""
    reason = (reason or "").strip()[:300] or None
    match.agent_label, match.agent_reason = label, reason
    if label == "down":
        match.status = "dismissed"
    latest = await session.scalar(select(RecommendationLog).where(
        RecommendationLog.match_id == match.id, RecommendationLog.stage == "judged")
        .order_by(RecommendationLog.created_at.desc()).limit(1))
    if latest is None:  # an agent can rate a pair the judge has not seen yet
        prop = await session.get(Property, match.property_id)
        latest = RecommendationLog(tenant_id=match.tenant_id, lead_id=match.lead_id, property_id=match.property_id,
                                   match_id=match.id, stage="judged", created_at=now,
                                   features=await snapshot(session, match, prop, match.lead_id))
        session.add(latest)
    latest.agent_label, latest.agent_reason, latest.labeled_at = label, reason, now
    if label == "down" and reason:
        prop = await session.get(Property, match.property_id)
        await agent_note(session, match.lead_id, "no_le_gusta", "otro", f"{reason} (sobre {prop.reference_code})", now)


async def examples(session: AsyncSession, tenant_id: UUID, lead_id: UUID, property_type: str | None,
                   limit: int | None = None) -> list[dict]:
    """The agents' latest 👍/👎 on other pairs, the same kind of listing first: what the judge is shown as this
    agency's own criteria."""
    limit = settings.judge_examples if limit is None else limit
    if limit <= 0:
        return []
    rows = list(await session.scalars(select(RecommendationLog).where(
        RecommendationLog.tenant_id == tenant_id, RecommendationLog.stage == "judged",
        RecommendationLog.agent_label.is_not(None), RecommendationLog.judge_input.is_not(None),
        RecommendationLog.lead_id != lead_id).order_by(RecommendationLog.labeled_at.desc()).limit(50)))
    rows.sort(key=lambda row: (row.features.get("type") != property_type))  # same type first, newest within
    found = []
    for row in rows[:limit]:
        listing = row.judge_input["propiedad"]
        data = listing.get("datos", {})
        found.append({
            "cliente": row.judge_input["cliente"].get("resumen", ""),
            "propiedad": f"{listing['codigo']} {listing['titulo']} ({', '.join(str(data[k]) for k in ('tipo', 'ciudad', 'precio') if data.get(k))})",
            "asesor": "le sirve" if row.agent_label == "up" else "no le sirve",
            "motivo": row.agent_reason or "",
        })
    return found

