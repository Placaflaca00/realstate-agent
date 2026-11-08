"""Wipe all conversation/test data so the demo starts clean. Keeps the agency, the agent and the listings.

    PYTHONPATH=src:scripts uv run python scripts/reset_demo.py --yes

Deletes: visits (and the calendar events the bot created for them), handoffs, leads and everything hanging off them,
messages, and the bot's conversation state in Redis. Your own calendar events are never touched: only event ids
stored on visits are deleted."""
import asyncio
import sys

from sqlalchemy import delete, select

from app.core.db import SessionLocal
from app.core.redis import create_redis
from app.models import (
    Agent,
    ChannelStatusEvent,
    Handoff,
    IdempotencyKey,
    InboundMessage,
    Lead,
    LeadNote,
    LeadProfile,
    LeadSearchCriteria,
    LeadSignal,
    Offer,
    OutboundMessage,
    OutboxEvent,
    PropertyInterest,
    Visit,
    VisitStatusHistory,
)
from app.services.google_calendar import CalendarError, GoogleCalendarClient

# Redis keys holding conversation state. The Telegram offset is kept on purpose: it marks updates already processed.
CONVERSATION_KEYS = ("hist", "current", "results", "buf", "ver", "due", "guard", "handover", "handover_notice", "await_contact")


async def delete_bot_calendar_events(session) -> tuple[int, int]:
    calendar = GoogleCalendarClient.from_settings()
    rows = (await session.execute(select(Visit.calendar_event_id, Agent.calendar_id).join(Agent, Agent.id == Visit.agent_id)
                                  .where(Visit.calendar_event_id.is_not(None), Agent.calendar_id.is_not(None)))).all()
    if calendar is None:
        return 0, len(rows)
    deleted = already_gone = 0
    for event_id, calendar_id in rows:
        try:
            if await calendar.delete_event(calendar_id, event_id):
                deleted += 1
            else:
                already_gone += 1
        except CalendarError as error:
            print(f"  could not delete calendar event {event_id}: {error}")
    return deleted, already_gone


async def main() -> None:
    async with SessionLocal() as session:
        deleted, gone = await delete_bot_calendar_events(session)
        print(f"Google Calendar: {deleted} bot events deleted, {gone} were already gone")
        counts = {}
        for model in (VisitStatusHistory, Visit, Offer, Handoff, PropertyInterest, LeadSearchCriteria, LeadNote,
                      LeadSignal, LeadProfile, InboundMessage, OutboundMessage, ChannelStatusEvent, OutboxEvent,
                      IdempotencyKey, Lead):
            counts[model.__tablename__] = (await session.execute(delete(model))).rowcount
        await session.commit()
        print("Database:", ", ".join(f"{table} {n}" for table, n in counts.items() if n) or "nothing to delete")

    redis = create_redis()
    removed = 0
    for prefix in CONVERSATION_KEYS:
        async for name in redis.scan_iter(match=f"inmo:{prefix}:*"):
            removed += await redis.delete(name)
        removed += await redis.delete(f"inmo:{prefix}")
    await redis.aclose()
    print(f"Redis: {removed} conversation keys removed (Telegram offset kept)")



if __name__ == "__main__":
    if "--yes" not in sys.argv:
        raise SystemExit("This deletes all leads, visits and conversations. Run again with --yes to confirm.")
    asyncio.run(main())
