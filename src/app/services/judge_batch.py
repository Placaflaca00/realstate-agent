"""Judgments at night through the Message Batches API (RECOMMENDER.md, phase 4): half the price of judging one by one,
back within hours (usually minutes). During the agency's night hours the worker sends every pending judgment in one
batch instead of judging a few per run; each later run checks whether it came back. A match that changed while it
waited (a new profile or listing version) does not get the old verdict: it is judged again."""
import json
import logging
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.providers import NETWORK_ERRORS, AnthropicProvider, json_object
from ..ai.schemas import Judgment
from ..core.config import settings
from ..models import JudgeBatch, Match
from .judge import ASK, PROMPT, judge_context, pending, save_judgment
from .usage import Backoff

logger = logging.getLogger(__name__)

MAX_REQUESTS = 2000


def in_batch_hours(now: datetime) -> bool:
    hour = now.astimezone(ZoneInfo(settings.tenant_timezone)).hour
    return settings.judge_batch_start_hour <= hour < settings.judge_batch_end_hour


async def submit(session: AsyncSession, judge: AnthropicProvider, tenant_id: UUID, now: datetime,
                 backoff: Backoff | None = None) -> JudgeBatch | None:
    """Sends every pending judgment in one batch (not those whose verdict failed a moment ago). None when there is
    nothing to judge or the API refused it."""
    matches = await pending(session, tenant_id, MAX_REQUESTS, backoff.waiting(now) if backoff else frozenset())
    if not matches:
        return None
    requests, recorded = [], {}
    for number, match in enumerate(matches, start=1):
        context, _, _ = await judge_context(session, match)
        custom_id = f"m{number}"
        requests.append({"custom_id": custom_id, "params": judge.request(PROMPT, context, ASK)})
        recorded[custom_id] = {"match_id": str(match.id), "profile_version": match.profile_version,
                               "listing_version": match.listing_version}
    try:
        response = await judge.http.post(f"{judge.base_url}/v1/messages/batches", json={"requests": requests},
                                         headers=judge.headers)
    except NETWORK_ERRORS:
        logger.exception("judge batch not sent; tried again next run")
        return None
    if response.status_code != 200:
        logger.warning("judge batch refused: %s %s", response.status_code, response.text[:300])
        return None
    batch = JudgeBatch(tenant_id=tenant_id, batch_id=response.json()["id"], status="in_progress", requests=recorded,
                       submitted_at=now)
    session.add(batch)
    await session.commit()
    logger.info("judge batch %s sent with %s pairs", batch.batch_id, len(requests))
    return batch


async def collect(session: AsyncSession, judge: AnthropicProvider, tenant_id: UUID, now: datetime,
                  backoff: Backoff | None = None) -> int:
    """Applies the verdicts of every batch that came back. Returns how many matches were judged. A batch is closed
    before its verdicts are applied: one that fails is judged again later, and a batch is never read (nor its cost
    counted) twice."""
    judged = 0
    for row_id in list(await session.scalars(select(JudgeBatch.id).where(JudgeBatch.tenant_id == tenant_id,
                                                                         JudgeBatch.purpose == "juez",
                                                                         JudgeBatch.status == "in_progress"))):
        batch = await session.get(JudgeBatch, row_id)  # loaded on its own: a verdict that failed rolled the session back
        try:
            status = await judge.http.get(f"{judge.base_url}/v1/messages/batches/{batch.batch_id}",
                                          headers=judge.headers)
            if status.status_code != 200 or status.json().get("processing_status") != "ended":
                continue
            results = await judge.http.get(status.json().get("results_url")
                                           or f"{judge.base_url}/v1/messages/batches/{batch.batch_id}/results",
                                           headers=judge.headers)
        except NETWORK_ERRORS:
            logger.warning("judge batch %s not checked; tried again next run", batch.batch_id)
            continue
        if results.status_code != 200:
            continue
        batch_id, requests = batch.batch_id, batch.requests
        batch.status, batch.ended_at = "ended", now
        await session.commit()
        for line in results.text.splitlines():
            if not line.strip():
                continue
            try:
                judged += await _apply(session, judge, batch_id, requests, json.loads(line), now, backoff)
                await session.commit()
            except Exception:  # a verdict the database refuses: that match stays a candidate, the others are saved
                await session.rollback()
                logger.exception("judge batch %s: a verdict could not be saved", batch_id)
    return judged


async def _apply(session: AsyncSession, judge: AnthropicProvider, batch_id: str, requests: dict, result: dict,
                 now: datetime, backoff: Backoff | None) -> int:
    sent = requests.get(result.get("custom_id"))
    if sent is None:
        return 0
    outcome = result.get("result", {})
    if outcome.get("type") != "succeeded":
        return 0  # still a candidate: judged again by the next batch or run
    message = outcome["message"]
    if judge.meter:
        await judge.meter(judge.model, message.get("usage") or {}, batch=True)
    match = await session.get(Match, UUID(sent["match_id"]))
    if (match is None or match.status != "candidate" or match.profile_version != sent["profile_version"]
            or match.listing_version != sent["listing_version"]):
        return 0  # it changed while waiting: the old verdict no longer applies
    try:
        judgment = Judgment.model_validate_json(json_object(judge.text_of(message)))
    except (ValidationError, ValueError):
        logger.warning("judge batch %s: unreadable verdict for match %s", batch_id, match.id)
        if backoff:
            backoff.failed(match.id, now)  # not sent in the next batch right away: it was paid for already
        return 0
    context, labels, proofs = await judge_context(session, match)
    await save_judgment(session, match, judgment, labels, proofs, context, now)
    return 1

