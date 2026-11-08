"""Checks every external piece the demo depends on, before starting. Exit code 1 if something critical fails."""
import asyncio
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select, text

from app.ai.embeddings import build_embedder
from app.ai.image_embeddings import build_image_embedder
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.redis import create_redis
from app.models import Agent, ListingEmbedding, Property, PropertyMedia, RankerModel
from app.services.google_calendar import GoogleCalendarClient
from app.services.google_maps import GoogleMapsClient

results: list[tuple[bool, bool, str]] = []  # (ok, critical, message)


def report(ok: bool, message: str, critical: bool = True) -> None:
    results.append((ok, critical, message))
    print(f"  {'✓' if ok else ('✗' if critical else '!')} {message}", flush=True)


async def check(name: str, coro, critical: bool = True) -> None:
    try:
        ok, detail = await coro
        report(ok, f"{name}: {detail}", critical)
    except Exception as error:  # noqa: BLE001 - every failure must be shown, not crash the check
        report(False, f"{name}: {type(error).__name__} {str(error)[:120]}", critical)


async def database():
    async with SessionLocal() as session:
        await session.execute(text("SELECT 1"))
    return True, "reachable"


async def catalog():
    async with SessionLocal() as session:
        listings = await session.scalar(select(func.count()).select_from(Property).where(Property.status == "disponible"))
        photos = await session.scalar(select(func.count()).select_from(PropertyMedia))
    if not listings:
        return False, "0 listings: load them in the panel (the bot will answer that there is nothing yet)"
    return bool(photos), f"{listings} listings, {photos} photos"


async def recommender():
    """pgvector, the embedding models, how many listing pieces and photos are embedded, and what orders the
    suggestions (RECOMMENDER.md)."""
    async with SessionLocal() as session:
        vector = await session.scalar(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
        if not vector:
            return False, "pgvector missing: brew install pgvector, then as superuser CREATE EXTENSION vector"
        embedder = build_embedder()
        if embedder is None:
            return False, f"pgvector {vector}; embeddings off (set EMBEDDING_PROVIDER)"
        pieces = await session.scalar(select(func.count()).select_from(ListingEmbedding)
                                      .where(ListingEmbedding.model == embedder.name))
        images = build_image_embedder()
        photos = await session.scalar(select(func.count()).select_from(ListingEmbedding)
                                      .where(ListingEmbedding.model == images.name)) if images else 0
        active = await session.scalar(select(RankerModel.version).where(RankerModel.status == "active").limit(1))
    pictures = f"{images.name}, {photos} photos embedded" if images else "photos as vectors off"
    order = f"trained ranker v{active}" if active else "hand weights"
    return True, f"pgvector {vector}, {embedder.name}, {pieces} listing pieces embedded; {pictures}; ordered by {order}"


async def demo_agent():
    async with SessionLocal() as session:
        agent = await session.scalar(select(Agent).where(Agent.is_active.is_(True)))
    if agent is None:
        return False, "no agent; run scripts/seed_demo.py"
    missing = [label for label, value in (("Telegram", agent.telegram_user_id), ("calendar", agent.calendar_id)) if not value]
    return not missing, "Telegram + calendar connected" if not missing else f"missing {', '.join(missing)}"


async def redis():
    client = create_redis()
    try:
        return bool(await client.ping()), "reachable on the Raspberry Pi (Tailscale)"
    finally:
        await client.aclose()


async def groq():
    async with httpx.AsyncClient(timeout=15) as http:
        response = await http.get(f"{settings.groq_base_url}/models", headers={"Authorization": f"Bearer {settings.groq_api_key}"})
    if response.status_code != 200:
        return False, f"HTTP {response.status_code} (check GROQ_API_KEY)"
    models = {m["id"] for m in response.json()["data"]}
    missing = [m for m in (settings.llm_model, settings.llm_fallback_model) if m and m not in models]
    return not missing, f"{settings.llm_model} + fallback {settings.llm_fallback_model}" if not missing else f"model not available: {missing}"


async def claude():
    if not settings.anthropic_api_key:
        return False, "ANTHROPIC_API_KEY missing (the bot falls back to Groq)"
    async with httpx.AsyncClient(timeout=15) as http:
        response = await http.get("https://api.anthropic.com/v1/models?limit=100",
                                  headers={"x-api-key": settings.anthropic_api_key, "anthropic-version": "2023-06-01"})
    if response.status_code != 200:
        return False, f"HTTP {response.status_code} (check ANTHROPIC_API_KEY)"
    models = {m["id"] for m in response.json()["data"]}
    wanted = (settings.anthropic_model, settings.anthropic_vision_model)
    missing = [m for m in wanted if m not in models]
    return not missing, f"chat {wanted[0]} + photos {wanted[1]}" if not missing else f"model not available: {missing}"


def whisper():
    from huggingface_hub import try_to_load_from_cache
    cached = try_to_load_from_cache(f"Systran/faster-whisper-{settings.whisper_model}", "model.bin")
    return isinstance(cached, str), (f"model {settings.whisper_model} downloaded" if isinstance(cached, str)
                                     else f"model {settings.whisper_model} not downloaded yet (first start downloads it)")


async def telegram():
    base = f"https://api.telegram.org/bot{settings.telegram_bot_token}"
    async with httpx.AsyncClient(timeout=15) as http:
        me = (await http.get(f"{base}/getMe")).json()
        webhook = (await http.get(f"{base}/getWebhookInfo")).json()
    if not me.get("ok"):
        return False, "token rejected"
    if webhook.get("result", {}).get("url"):
        return False, "a webhook is set; polling would conflict"
    return True, f"@{me['result']['username']}"


async def maps():
    if not settings.google_maps_api_key:
        return False, "GOOGLE_MAPS_API_KEY missing ('cerca de…' searches will fail)"
    matches = await GoogleMapsClient.from_settings().geocode_address("Asunción")
    return bool(matches), "geocoding works" if matches else "no result for Asunción"


async def calendar():
    client = GoogleCalendarClient.from_settings()
    if client is None:
        return False, "no service-account key; visits will go to agents by hand"
    now = datetime.now(ZoneInfo(settings.tenant_timezone))
    busy = await client.busy(settings.google_calendar_id, now, now + timedelta(days=7))
    return True, f"{settings.google_calendar_id} readable ({len(busy)} busy blocks next 7 days)"


async def main() -> int:
    print("Pre-flight check", flush=True)
    await check("PostgreSQL", database())
    await check("Demo agent", demo_agent())
    await check("Listings", catalog(), critical=False)
    await check("Recommender", recommender(), critical=False)
    await check("Redis", redis())
    if settings.llm_provider == "anthropic" and settings.anthropic_api_key:
        await check("Claude (AI)", claude())
    else:
        await check("Groq (AI)", groq())
    await check("Telegram", telegram())
    await check("Google Maps", maps(), critical=False)
    await check("Google Calendar", calendar(), critical=False)
    await check("Whisper (audios)", asyncio.to_thread(whisper), critical=False)
    failed = [message for ok, critical, message in results if not ok and critical]
    if failed:
        print(f"\n{len(failed)} critical problem(s): fix them before the demo.")
        return 1
    print("\nAll critical checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
