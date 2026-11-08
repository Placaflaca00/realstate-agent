"""Domain events for systems outside the bot, such as a CRM (GoHighLevel or another) connected later.

Each event is written to `outbox_events` in the same transaction as the change it describes, so a connector can follow
everything that happens without touching this code: read pending events in order, push them to the CRM, mark them
done. Nothing reads them yet (INTEGRATIONS.md); they are kept `EVENTS_RETENTION_DAYS` and then pruned. A connector
added later first copies what already exists (clients, notes, matches), then follows the events from then on."""
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import OutboxEvent

EVENTS_RETENTION_DAYS = 90
# What is emitted, and with which fields (besides tenant_id), kept in one place for the connector to rely on.
CATALOG = {
    "lead.created": "channel, name, language",
    "lead.consent": "consent (opted_in | opted_out), at, words",
    "profile.updated": "version, summary",
    "match.suggested": "lead_id, property_id, judge_score, for_agent",
    "opportunity.created": "lead_id, kind, property_id, created_by, text",
    "opportunity.sent": "lead_id, kind, property_id, sent_by, text",
    "opportunity.outcome": "lead_id, outcome",
}


def _plain(value):
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def emit(session: AsyncSession, event_type: str, aggregate_id: UUID, tenant_id: UUID, **payload) -> None:
    """Records that something happened, in the caller's transaction (it is saved only if the change is)."""
    if event_type not in CATALOG:
        raise ValueError(f"unknown event {event_type!r}: add it to events.CATALOG")
    session.add(OutboxEvent(event_type=event_type, aggregate_id=aggregate_id,
                            payload=_plain({"tenant_id": tenant_id, **payload})))


async def prune(session: AsyncSession, now: datetime, days: int = EVENTS_RETENTION_DAYS) -> int:
    result = await session.execute(delete(OutboxEvent).where(OutboxEvent.created_at < now - timedelta(days=days)))
    return result.rowcount or 0
