"""Starts the bot from zero and keeps the listings: deletes clients, conversations, visits, handoffs, owners' offers,
messages, and what the recommender learned about clients, in the database and in Redis.

    scripts/backup_data.sh antes-de-reiniciar                       # always first: this cannot be undone otherwise
    PYTHONPATH=src uv run python scripts/reset_bot_data.py          # shows what it would delete
    PYTHONPATH=src uv run python scripts/reset_bot_data.py --yes    # deletes it

Kept: the agency, its agents (with their Telegram), outreach rules, and every listing with its projects, units, photos,
price and status history and vectors. In Redis only this bot's keys go (`<REDIS_PREFIX>:*`), except where Telegram
polling stopped reading, so old messages are not answered again."""
import argparse
import asyncio

from sqlalchemy import delete, func, select, update

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.redis import create_redis, key
from app.models import Base, Property

KEEP = {"tenants", "offices", "agents", "agent_availability", "agent_time_off", "outreach_settings",
        "properties", "projects", "property_units", "property_media", "property_price_history",
        "property_status_history", "listing_embeddings"}
KEEP_KEYS = {key("telegram", "offset")}


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yes", action="store_true", help="delete (without it, only counts)")
    args = parser.parse_args()
    tables = [t for t in reversed(Base.metadata.sorted_tables) if t.name not in KEEP]  # children before parents
    async with SessionLocal() as session:
        counts = {t.name: await session.scalar(select(func.count()).select_from(t)) for t in tables}
        for name, count in sorted(counts.items()):
            if count:
                print(f"  {name}: {count}")
        if args.yes:
            # A sold listing keeps being sold; only who bought it (a client) goes.
            await session.execute(update(Property).where(Property.buyer_lead_id.is_not(None)).values(buyer_lead_id=None))
            for table in tables:
                await session.execute(delete(table))
            await session.commit()
    redis = create_redis()
    names = [name async for name in redis.scan_iter(match=f"{settings.redis_prefix}:*", count=500)
             if name not in KEEP_KEYS]
    print(f"  redis: {len(names)} claves {settings.redis_prefix}:*")
    if args.yes and names:
        for start in range(0, len(names), 500):
            await redis.delete(*names[start:start + 500])
    await redis.aclose()
    print("Borrado." if args.yes else "Nada borrado: agregá --yes para borrar.")


if __name__ == "__main__":
    asyncio.run(main())
