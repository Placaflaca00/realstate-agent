"""Talk to the real bot brain (Groq + Google + Postgres + Redis) from the terminal, without Telegram.

    PYTHONPATH=src uv run python scripts/chat.py "hola" "busco casa cerca del lago Ypacaraí"
Each argument is one turn. Uses its own test conversation and clears it first.
"""
import asyncio
import os
import sys

from sqlalchemy import select

from app.ai.providers import build_llm_provider
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.redis import create_redis
from app.dialogue.facts import Pin
from app.models import Tenant
from app.services.conversation import ConversationService
from app.services.google_calendar import GoogleCalendarClient
from app.services.google_maps import GoogleMapsClient
from app.services.history import ConversationHistory
from app.services.scheduling import VisitScheduler

CONVERSATION = "cli-test"


async def main(turns: list[str]) -> None:
    from_listing = None
    if turns and turns[0].startswith("--from="):
        # Simulates tapping "Consultar por Telegram" on the website for that listing.
        from_listing = turns.pop(0).removeprefix("--from=").upper()
        turns.insert(0, f"Hola, vengo de la página web y me interesa la propiedad {from_listing}")
    redis = create_redis()
    history = ConversationHistory(redis)
    await history.clear("cli", CONVERSATION)
    calendar = GoogleCalendarClient.from_settings()
    service = ConversationService(build_llm_provider(), GoogleMapsClient.from_settings(), history,
                                  scheduler=VisitScheduler(calendar) if calendar else None)
    async with SessionLocal() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == settings.default_tenant_slug))
        for number, text in enumerate(turns, start=1):
            result = await service.handle(session, tenant, channel="cli", conversation=CONVERSATION, user_ref=CONVERSATION,
                                          name=None, texts=[text], provider_message_ids=[f"{CONVERSATION}:{number}:{text[:20]}"],
                                          from_listing=from_listing if number == 1 else None)
            action = f"{result.intent or '-'} -> {result.plan} · {result.written}"
            print(f"\nCliente: {text}\nBot [{action}]: {result.reply}", flush=True)
            for card in result.cards:  # one message each (dialogue/cards.py)
                if isinstance(card, Pin):
                    print(f"Bot envía el mapa: {card.name}, {card.address} ({card.latitude}, {card.longitude})")
                else:
                    print(f"Bot envía [{', '.join(card.photos) or 'sin fotos'}]:\n{card.text}")
            if result.closing:
                print(f"Bot: {result.closing}", flush=True)
            if result.photos:
                print(f"Bot envía fotos: {', '.join(result.photos)}", flush=True)
            await asyncio.sleep(float(os.environ.get("CHAT_PAUSE", "0")))  # seconds between turns, like a person typing
    await redis.aclose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["hola"]))
