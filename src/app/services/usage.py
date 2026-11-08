"""What the AI costs (RECOMMENDER.md, phase 4): every call is recorded with its purpose, model and tokens, priced at
the provider's list prices (half for batches). The background work (photo descriptions, the note taker, the judge) has
a daily budget: over it, that work pauses until the next day and the agent is told; the chat never pauses."""
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..core.db import SessionLocal
from ..models import AiUsage

logger = logging.getLogger(__name__)

# USD per million tokens: input, output, cache read, cache write. Anthropic list prices, October 2026; update with them.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00, 0.20, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
BACKGROUND = ("fotos", "notas", "juez", "revisor")  # what the recommender worker does on its own: the daily budget is for this


def tokens(usage: dict) -> tuple[int, int, int, int]:
    """(input, output, cache read, cache write) from an Anthropic or an OpenAI-style (Groq) usage block."""
    if "prompt_tokens" in usage:
        return usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0, 0, 0
    return (usage.get("input_tokens") or 0, usage.get("output_tokens") or 0,
            usage.get("cache_read_input_tokens") or 0, usage.get("cache_creation_input_tokens") or 0)


def cost(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0,
         batch: bool = False) -> float | None:
    prices = PRICES.get(model)
    if prices is None:
        return None
    total = (input_tokens * prices[0] + output_tokens * prices[1] + cache_read * prices[2]
             + cache_write * prices[3]) / 1_000_000
    return round(total / 2 if batch else total, 6)


class Meter:
    """Records the AI calls of one purpose. Recording never breaks the call it measures."""

    def __init__(self, purpose: str, session_factory: Callable = SessionLocal):
        self.purpose, self.session_factory = purpose, session_factory

    async def __call__(self, model: str, usage: dict, batch: bool = False) -> None:
        try:
            spent = tokens(usage or {})
            async with self.session_factory() as session:
                session.add(AiUsage(purpose=self.purpose, model=model, input_tokens=spent[0], output_tokens=spent[1],
                                    cache_read_tokens=spent[2], cache_write_tokens=spent[3],
                                    cost_usd=cost(model, *spent, batch=batch), batch=batch))
                await session.commit()
        except Exception:  # measuring must never stop the bot
            logger.exception("could not record AI usage for %s", self.purpose)


def midnight(now: datetime) -> datetime:
    return now.astimezone(ZoneInfo(settings.tenant_timezone)).replace(hour=0, minute=0, second=0, microsecond=0)


async def spent_since(session: AsyncSession, since: datetime, purposes: tuple[str, ...] | None = None) -> float:
    query = select(func.coalesce(func.sum(AiUsage.cost_usd), 0.0)).where(AiUsage.created_at >= since)
    if purposes:
        query = query.where(AiUsage.purpose.in_(purposes))
    return float(await session.scalar(query))


class Backoff:
    """Paid background work that failed (a client's notes, a pair for the judge, a listing photo) waits before it is
    tried again, longer each time: a failure that repeats is not paid for again every minute, and it does not hold back
    the rest. Kept in the worker's memory, so after a restart each one gets one more try."""

    WAITS = (timedelta(minutes=10), timedelta(hours=1), timedelta(hours=6), timedelta(days=1))

    def __init__(self):
        self.failures: dict[UUID, tuple[int, datetime]] = {}  # what failed: (times in a row, not before)

    def waiting(self, now: datetime) -> set[UUID]:
        return {key for key, (_, until) in self.failures.items() if until > now}

    def failed(self, key: UUID, now: datetime) -> timedelta:
        """Records a failure; returns how long it waits now."""
        times = self.failures.get(key, (0, now))[0] + 1
        wait = self.WAITS[min(times, len(self.WAITS)) - 1]
        self.failures[key] = (times, now + wait)
        return wait

    def succeeded(self, key: UUID) -> None:
        self.failures.pop(key, None)


async def background_over_budget(session: AsyncSession, now: datetime) -> tuple[bool, float]:
    """Whether today's background work already spent the daily budget (0 = no limit), and how much it spent."""
    spent = await spent_since(session, midnight(now), BACKGROUND)
    budget = settings.recommender_daily_budget_usd
    return budget > 0 and spent >= budget, spent
