"""How the recommender is doing (RECOMMENDER.md, phases 4 and 5), for the panel's Resultados: what was sent and what
clients did, what agents think of the suggestions and whether the judge agrees with them, what the work produced, what
the AI cost, and what the trained ranker learned and whether it is trusted yet."""
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..models import AiUsage, Lead, LeadNote, Match, Opportunity, RankerModel, RecommendationLog
from . import ranker
from .learning import NEGATIVE_OUTCOMES, POSITIVE_OUTCOMES
from .outreach import settings_of
from .usage import BACKGROUND, midnight, spent_since


async def ranker_status(session: AsyncSession, tenant_id: UUID) -> dict:
    """The trained ranker: which version orders the pairs (or that the hand weights still do), why, what weighs most
    in it, and how many labels it has to learn from."""
    log = RecommendationLog
    human = await session.scalar(select(func.count()).select_from(log).where(log.tenant_id == tenant_id, or_(
        and_(log.stage == "judged", log.agent_label.is_not(None)),
        and_(log.stage == "sent", log.outcome.in_((*POSITIVE_OUTCOMES, *NEGATIVE_OUTCOMES)))))) or 0
    judge = await session.scalar(select(func.count()).select_from(log).where(
        log.tenant_id == tenant_id, log.stage == "judged", log.judge_input.is_not(None),
        log.agent_label.is_(None))) or 0
    history = list(await session.scalars(select(RankerModel).where(RankerModel.tenant_id == tenant_id)
                                         .order_by(RankerModel.version.desc()).limit(5)))
    active = next((row for row in history if row.status == "active"), None)
    shadow = next((row for row in history if row.status == "shadow"), None)
    return {"enabled": settings.ranker_enabled, "ordering": "ranker" if active else "hand_weights",
            "active": ranker.summary(active), "shadow": ranker.summary(shadow),
            "history": [ranker.summary(row) for row in history],
            "labels": {"human": human, "judge": judge, "min_rows": settings.ranker_min_rows,
                       "min_test": settings.ranker_min_test}}


def rate(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


async def summary(session: AsyncSession, tenant_id: UUID, now: datetime, days: int = 30) -> dict:
    since = now - timedelta(days=days)
    sent = list(await session.scalars(select(Opportunity).where(
        Opportunity.tenant_id == tenant_id, Opportunity.status == "sent", Opportunity.sent_at >= since)))
    answered = [o for o in sent if o.outcome in POSITIVE_OUTCOMES]
    decided = [o for o in sent if o.outcome is not None]
    by_kind = {}
    for kind in ("bajo_precio", "parecida", "recordatorio"):
        of_kind = [o for o in sent if o.kind == kind]
        by_kind[kind] = {"sent": len(of_kind), "answered": len([o for o in of_kind if o.outcome in POSITIVE_OUTCOMES]),
                         "answer_rate": rate(len([o for o in of_kind if o.outcome in POSITIVE_OUTCOMES]),
                                             len([o for o in of_kind if o.outcome is not None]))}
    explored = [o for o in sent if (o.facts or {}).get("explore")]
    outcomes = {name: len([o for o in sent if o.outcome == name])
                for name in (*sorted(POSITIVE_OUTCOMES), *sorted(NEGATIVE_OUTCOMES))}

    labeled = list(await session.scalars(select(RecommendationLog).where(
        RecommendationLog.tenant_id == tenant_id, RecommendationLog.stage == "judged",
        RecommendationLog.agent_label.is_not(None), RecommendationLog.labeled_at >= since)))
    bar = (await settings_of(session, tenant_id)).min_score
    scored = [(row.agent_label, row.features.get("judge_score")) for row in labeled]
    high = [label for label, score in scored if score is not None and score >= bar]
    low = [label for label, score in scored if score is not None and score < bar]

    judged = await session.scalar(select(func.count()).select_from(RecommendationLog).where(  # by the AI, not by agents
        RecommendationLog.tenant_id == tenant_id, RecommendationLog.stage == "judged",
        RecommendationLog.judge_input.is_not(None), RecommendationLog.created_at >= since)) or 0
    suggested = await session.scalar(select(func.count()).select_from(Match).where(
        Match.tenant_id == tenant_id, Match.status == "suggested")) or 0
    notes = await session.scalar(select(func.count()).select_from(LeadNote).join(Lead, Lead.id == LeadNote.lead_id)
                                 .where(Lead.tenant_id == tenant_id, LeadNote.created_at >= since)) or 0
    waiting = await session.scalar(select(func.count()).select_from(Opportunity).where(
        Opportunity.tenant_id == tenant_id, Opportunity.status.in_(("pending", "queued")))) or 0

    costs = dict((await session.execute(select(AiUsage.purpose, func.coalesce(func.sum(AiUsage.cost_usd), 0.0))
                                        .where(AiUsage.created_at >= since).group_by(AiUsage.purpose))).all())
    today = await spent_since(session, midnight(now))
    background_today = await spent_since(session, midnight(now), BACKGROUND)
    unpriced = await session.scalar(select(func.count()).select_from(AiUsage).where(
        AiUsage.created_at >= since, AiUsage.cost_usd.is_(None))) or 0
    return {
        "days": days,
        "messages": {"sent": len(sent), "automatic": len([o for o in sent if o.sent_by == "automatico"]),
                     "waiting": waiting, "answer_rate": rate(len(answered), len(decided)),
                     "visit_rate": rate(outcomes["pidio_visita"], len(decided)),
                     "opt_out_rate": rate(outcomes["baja"], len(decided)), "outcomes": outcomes, "by_kind": by_kind,
                     "explored": {"sent": len(explored),
                                  "answered": len([o for o in explored if o.outcome in POSITIVE_OUTCOMES])}},
        "agents": {"up": len([label for label, _ in scored if label == "up"]),
                   "down": len([label for label, _ in scored if label == "down"]),
                   # Do agents agree with the judge? Share of 👍 among pairs it rated above / below the bar.
                   "up_rate_judge_high": rate(high.count("up"), len(high)),
                   "up_rate_judge_low": rate(low.count("up"), len(low)), "judge_bar": bar},
        "work": {"judged": judged, "suggested_now": suggested, "notes_taken": notes},
        "cost": {"by_purpose": {purpose: round(value, 4) for purpose, value in costs.items()},
                 "total": round(sum(costs.values()), 4), "today": round(today, 4),
                 "background_today": round(background_today, 4),
                 "background_budget": settings.recommender_daily_budget_usd, "unpriced_calls": unpriced},
        "ranker": await ranker_status(session, tenant_id),
    }
