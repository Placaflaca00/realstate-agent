"""The recommender's own process (RECOMMENDER.md), apart from the chat so the bot never gets slower.

Every minute it:
- describes new listing photos and keeps every listing's vectors up to date (phase 0);
- reads the chats that ended and updates each client's taste notes (phase 1, the note taker);
- keeps the notes' vectors, matches clients whose notes changed and listings that changed, and has the AI judge the
  best few pairs (phase 2);
- once an hour, prepares a message for each client who went quiet, and sends what an agent approved or the automatic
  mode queued (phase 3);
- records what every AI call cost, and pauses its own paid work (photos, notes, judge) for the rest of the day when
  the daily budget is spent, telling the agent once; at night the judge works through the Batch API at half price
  (phase 4);
- turns listing photos into vectors, and once a day scores every client again (what similar clients did changes
  without their own notes changing); retrains the ranker when there are new labels, and it takes over from the hand
  weights only if it proves better (phase 5);
- at night, has a cheap model review each chat turn of the day with the client's next message, for the panel's
  "Calidad" tab (services/turn_review.py).

    PYTHONPATH=src python -m app.workers.recommender"""
import asyncio
import logging
import time
from datetime import UTC, datetime

import httpx
from sqlalchemy import select

from ..ai.embeddings import Embedder, build_embedder
from ..ai.image_embeddings import ImageEmbedder, build_image_embedder
from ..ai.providers import AnthropicProvider
from ..ai.vision import PhotoDescriber
from ..channels.telegram import TelegramClient, TelegramError
from ..core.config import settings
from ..core.db import SessionLocal
from ..models import Agent, Lead, Tenant
from ..services import events, ranker, turn_review
from ..services.judge import judge_pending
from ..services.judge_batch import collect, in_batch_hours, submit
from ..services.listing_images import sync_images
from ..services.listing_vectors import describe_photos, sync_listings
from ..services.matching import run_matching, sync_note_vectors
from ..services.outreach import run_outreach, send_queued
from ..services.taste_profile import leads_to_update, update_profile
from ..services.usage import Backoff, Meter, background_over_budget

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 24 * 3600  # every client scored again once a day


async def run_once(embedder: Embedder | None, describer: PhotoDescriber | None,
                   images: ImageEmbedder | None = None, backoff: Backoff | None = None) -> tuple[int, int, int]:
    """Returns (photos described, listing pieces embedded, photos embedded). Photos are described first, so their
    descriptions get embedded too."""
    described = embedded = pictured = 0
    async with SessionLocal() as session:
        for tenant_id in list(await session.scalars(select(Tenant.id))):
            if describer:
                described += await describe_photos(session, describer, tenant_id, backoff=backoff)
            if embedder:
                embedded += await sync_listings(session, embedder, tenant_id)
            if images:
                pictured += await sync_images(session, images, tenant_id)
    return described, embedded, pictured


class TelegramSender:
    """Writes to a client first on Telegram: the bot can, to anyone who started a chat with it."""

    channel = "telegram"

    def __init__(self, client: TelegramClient):
        self.client = client

    async def send(self, lead: Lead, text: str) -> str:
        try:
            await self.client.send_message(lead.telegram_user_id, text)
        except TelegramError as error:
            logger.warning("message to lead %s refused: %s", lead.id, error)
            return "blocked" if "403" in str(error) else "failed"
        except (httpx.HTTPError, OSError):
            logger.exception("message to lead %s failed", lead.id)
            return "failed"
        return "sent"


def build_sender() -> TelegramSender | None:
    return TelegramSender(TelegramClient(settings.telegram_bot_token)) if settings.telegram_bot_token else None


async def outreach_step(sender: TelegramSender | None, scan: bool) -> None:
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        for tenant_id in list(await session.scalars(select(Tenant.id))):
            if scan:
                run = await run_outreach(session, tenant_id, now)
                if run.created or run.queued or run.expired or run.unanswered:
                    logger.info("outreach: %s prepared, %s queued, %s expired, %s unanswered, %s now cold",
                                run.created, run.queued, run.expired, run.unanswered, run.cold)
            if sender:
                sent = await send_queued(session, sender, tenant_id, now)
                if sent:
                    logger.info("outreach: %s messages sent", sent)
        if scan and (pruned := await events.prune(session, now)):
            await session.commit()
            logger.info("pruned %s old events", pruned)


def build_judge() -> AnthropicProvider | None:
    """The same most detailed model, judging one listing for one client per call."""
    if not settings.anthropic_api_key or not settings.judge_model:
        return None
    return AnthropicProvider(settings.anthropic_api_key, settings.judge_model, settings.anthropic_base_url,
                             http=httpx.AsyncClient(timeout=300), max_tokens=16000, effort=settings.judge_effort)


async def match_and_judge(embedder: Embedder, judge: AnthropicProvider | None, images: ImageEmbedder | None = None,
                          everyone: bool = False, backoff: Backoff | None = None) -> None:
    """`judge` is None when there is no key or the day's budget is spent: matches are still scored by code.
    `everyone`: score every client again, not only those whose notes changed."""
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        for tenant_id in list(await session.scalars(select(Tenant.id))):
            notes = await sync_note_vectors(session, embedder, tenant_id)
            if images:
                await sync_note_vectors(session, images, tenant_id)  # the notes against the photos themselves
            run = await run_matching(session, embedder, tenant_id, now, images, everyone)
            judged = 0
            if judge:
                judged = await collect(session, judge, tenant_id, now, backoff)  # batches that came back
                if in_batch_hours(now):
                    await submit(session, judge, tenant_id, now, backoff)  # half price, back within hours
                else:
                    judged += await judge_pending(session, judge, tenant_id, now, backoff=backoff)
            if notes or run.clients or run.listings or judged:
                logger.info("matching: %s notes embedded, %s clients and %s listings matched (%s pairs), %s judged",
                            notes, run.clients, run.listings, run.matches, judged)


async def review_chats(reviewer: AnthropicProvider, send: bool) -> None:
    """The night reviewer: verdicts that came back are saved; in the night hours (`send`), the day's turns go."""
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        for tenant_id in list(await session.scalars(select(Tenant.id))):
            reviewed = await turn_review.review_step(session, reviewer, tenant_id, now, send and in_batch_hours(now))
            if reviewed:
                logger.info("night reviewer: %s chat turns reviewed", reviewed)


async def learn_step() -> bool:
    """Retrains the ranker of each agency that has new labels. True when a new version was trained (every client is
    then scored again with it)."""
    if not settings.ranker_enabled:
        return False
    now, trained = datetime.now(UTC), False
    async with SessionLocal() as session:
        for tenant_id in list(await session.scalars(select(Tenant.id))):
            if await ranker.due(session, tenant_id, now):
                trained |= await ranker.train(session, tenant_id, now) is not None
    return trained


BUDGET_ALERT = ("⚠️ La IA del recomendador ya gastó USD {spent:.2f} hoy (el presupuesto diario es USD {budget:.2f}). "
                "Pausé su trabajo de fondo (describir fotos, anotar gustos y evaluar sugerencias) hasta mañana. El chat "
                "con los clientes sigue funcionando. El presupuesto se cambia con RECOMMENDER_DAILY_BUDGET_USD.")


async def over_budget(sender: "TelegramSender | None", alerted_on: list) -> bool:
    """Whether today's background work spent its budget. The agent is told once a day."""
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        over, spent = await background_over_budget(session, now)
        if not over:
            return False
        today = now.date()
        if alerted_on[0] != today:
            alerted_on[0] = today
            logger.warning("background AI budget spent (USD %.2f): paused until tomorrow", spent)
            chat = await session.scalar(select(Agent.telegram_user_id).where(
                Agent.is_active.is_(True), Agent.telegram_user_id.is_not(None)).limit(1)) or settings.demo_agent_telegram_id
            if sender and chat:
                try:
                    await sender.client.send_message(chat, BUDGET_ALERT.format(
                        spent=spent, budget=settings.recommender_daily_budget_usd))
                except (TelegramError, httpx.HTTPError, OSError):
                    logger.exception("budget alert not sent")
    return True


def build_note_taker() -> AnthropicProvider | None:
    """The most detailed model, thinking hard: it runs after the chat, so it can take its time (up to 5 minutes)."""
    if not settings.anthropic_api_key or not settings.profile_model:
        return None
    return AnthropicProvider(settings.anthropic_api_key, settings.profile_model, settings.anthropic_base_url,
                             http=httpx.AsyncClient(timeout=300), max_tokens=16000, effort=settings.profile_effort)


async def update_profiles(note_taker: AnthropicProvider, backoff: Backoff) -> int:
    """Profiles of the clients whose chat ended since last time. One failing client never stops the others; its
    messages are read again after a wait that grows each time it fails (each try is a paid call)."""
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        lead_ids = await leads_to_update(session, now, settings.profile_quiet_minutes,
                                         settings.profile_max_unprocessed, settings.profile_leads_per_run,
                                         backoff.waiting(now))
    updated = 0
    for lead_id in lead_ids:
        async with SessionLocal() as session:
            try:
                applied = await update_profile(session, note_taker, lead_id, now, settings.profile_model)
            except Exception:  # the AI failing, or notes the database refuses: nothing saved, the others go on
                logger.exception("note taker failed for lead %s; tried again in %s", lead_id,
                                 backoff.failed(lead_id, now))
                continue
        backoff.succeeded(lead_id)
        if applied is not None:
            updated += 1
            logger.info("profile %s: +%s notes, %s reinforced, %s replaced, %s removed, %s not proven", lead_id,
                        applied.added, applied.reinforced, applied.replaced, applied.removed, len(applied.rejected))
    return updated


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    embedder, images = build_embedder(), build_image_embedder()
    describer = PhotoDescriber.from_settings() if settings.describe_listing_photos else None
    note_taker, judge, reviewer = build_note_taker(), build_judge(), turn_review.build_reviewer()
    for client, purpose in ((describer, "fotos"), (note_taker, "notas"), (judge, "juez"), (reviewer, "revisor")):
        if client:
            client.meter = Meter(purpose)
    logger.info("recommender running (embeddings: %s, photos as vectors: %s, listing photos described by: %s, "
                "note taker: %s, judge: %s, ranker: %s, night reviewer of chats: %s)",
                embedder.name if embedder else "off (EMBEDDING_PROVIDER empty)", images.name if images else "off",
                describer.model if describer else "off",
                f"{note_taker.model} ({note_taker.effort})" if note_taker else "off (ANTHROPIC_API_KEY empty)",
                f"{judge.model} ({judge.effort})" if judge else "off", "on" if settings.ranker_enabled else "off",
                reviewer.model if reviewer else "off")
    releases = [release for release in (getattr(embedder, "release_if_idle", None),
                                        getattr(images, "release_if_idle", None)) if release]
    sender, last_scan, last_refresh, alerted_on = build_sender(), 0.0, None, [None]
    backoff = Backoff()  # paid work that failed waits before it is tried (and paid for) again
    while True:
        try:
            paused = await over_budget(sender, alerted_on)  # the paid steps wait until tomorrow; the rest goes on
            described, embedded, pictured = await run_once(embedder, None if paused else describer, images, backoff)
            if described or embedded or pictured:
                logger.info("described %s photos, embedded %s listing pieces and %s photos", described, embedded,
                            pictured)
            if note_taker and not paused:
                await update_profiles(note_taker, backoff)
            scan = time.monotonic() - last_scan >= settings.outreach_scan_minutes * 60
            if embedder:
                refresh = last_refresh is None or time.monotonic() - last_refresh >= REFRESH_SECONDS
                if scan and await learn_step():
                    refresh = True  # a new ranker: every pair scored with it
                await match_and_judge(embedder, None if paused else judge, images, everyone=refresh, backoff=backoff)
                if refresh:
                    last_refresh = time.monotonic()
            await outreach_step(sender, scan)
            if reviewer:
                await review_chats(reviewer, send=not paused)
            if scan:
                last_scan = time.monotonic()
            released = [release(settings.embedding_idle_release_seconds) for release in releases]  # each one
            if any(released):
                logger.info("embedding model released from memory (idle)")
        except Exception:  # a failed run is retried on the next one; the process must keep going
            logger.exception("recommender run failed")
        await asyncio.sleep(settings.recommender_every_seconds)


if __name__ == "__main__":
    asyncio.run(main())
