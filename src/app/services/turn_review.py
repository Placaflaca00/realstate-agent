"""The night reviewer: a cheap model reads each chat turn of the last days once, with the turns before it and the
client's next message (the best hint that something went wrong: they correct the bot, complain or ask again), and
says whether the bot's reply was right (bien), doubtful (dudosa) or wrong (mala), of what kind, and why. Its verdict
joins the quality report (services/quality.py): a doubtful or wrong reply is one more thing to look at.

It runs through the Message Batches API during the agency's night hours, at half price, like the judge's night
batches (services/judge_batch.py, `purpose` "revisor" in the same table). About USD 0.0001 a turn with Haiku.
A turn is reviewed once it is a few hours old (its next message had time to come)."""
import json
import logging
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.providers import NETWORK_ERRORS, AnthropicProvider, json_object
from ..core.config import settings
from ..models import ConversationTurn, JudgeBatch

logger = logging.getLogger(__name__)

PURPOSE = "revisor"
QUIET_HOURS = 2          # a turn younger than this may still get its next message
NEXT_WITHIN_HOURS = 12   # the client's next message counts as their reaction within this time
EARLIER_TURNS = 3
MAX_REQUESTS = 1000
RESUBMIT_HOURS = 6       # one batch a night: turns of the small hours wait for the next one

PROMPT = """Revisás respuestas de un bot de WhatsApp/Telegram de una inmobiliaria de Paraguay (habla en voseo). El bot
no inventa: el código decide qué responder y saca los datos (propiedades, precios, horarios) de la base de datos; la
IA solo entiende al cliente y a veces redacta. Te paso un turno: lo que el cliente escribió, lo que contestó el bot,
los turnos de antes, y lo que el cliente escribió DESPUÉS (si escribió en las 12 horas siguientes).

Decidí si la respuesta del bot estuvo bien:
- "bien": respondió lo que el cliente pidió, o pidió con claridad lo que le faltaba saber.
- "dudosa": puede estar mal, pero no es claro.
- "mala": claramente no respondió lo pedido, entendió otra cosa, se trabó repitiendo lo mismo, o el mensaje
  siguiente del cliente lo corrige, se queja o repite la pregunta.

Reglas:
- El estilo, el largo o el tono no son fallas.
- Que el bot diga que no tiene un dato y ofrezca preguntárselo a un asesor es correcto, no es falla.
- No juzgues propiedades, precios ni datos con tu memoria: el bot solo conoce las propiedades de la inmobiliaria.
- El mensaje siguiente del cliente es la mejor pista: si corrige al bot, se queja o vuelve a preguntar lo mismo,
  la respuesta fue mala. Si sigue la conversación con normalidad, probablemente estuvo bien.
- Ante la duda razonable, "dudosa"; "mala" solo si el problema es claro.

Respondé solo este JSON:
{"veredicto": "bien"|"dudosa"|"mala",
 "categoria": "ninguna"|"no_entendio"|"no_respondio_lo_pedido"|"respuesta_incorrecta"|"el_cliente_corrigio"|"se_trabo"|"otra",
 "motivo": "una o dos frases, en castellano (vacío si está bien)"}"""
ASK = [{"role": "user", "content": "Revisá este turno."}]


class TurnReview(BaseModel):
    veredicto: Literal["bien", "dudosa", "mala"]
    categoria: Literal["ninguna", "no_entendio", "no_respondio_lo_pedido", "respuesta_incorrecta",
                       "el_cliente_corrigio", "se_trabo", "otra"] = "otra"
    motivo: str = Field(default="", max_length=400)

    @field_validator("categoria", mode="before")
    @classmethod
    def known(cls, value):
        allowed = cls.model_fields["categoria"].annotation.__args__
        return value if value in allowed else "otra"


async def context_of(session: AsyncSession, turn: ConversationTurn) -> dict:
    """The turn, the turns before it, and the client's next message (what they did after the reply)."""
    same = (ConversationTurn.lead_id == turn.lead_id, ConversationTurn.conversation == turn.conversation)
    earlier = list(await session.scalars(select(ConversationTurn).where(
        *same, ConversationTurn.created_at < turn.created_at).order_by(ConversationTurn.created_at.desc())
        .limit(EARLIER_TURNS)))
    after = await session.scalar(select(ConversationTurn).where(
        *same, ConversationTurn.created_at > turn.created_at, ConversationTurn.client_text != "",
        ConversationTurn.created_at <= turn.created_at + timedelta(hours=NEXT_WITHIN_HOURS))
        .order_by(ConversationTurn.created_at).limit(1))
    return {"turnos_anteriores": [{"cliente": t.client_text or "(el bot escribió por su cuenta)", "bot": t.reply}
                                  for t in reversed(earlier)],
            "cliente": turn.client_text, "bot": turn.reply, "lo_que_decidio_el_codigo": turn.plan,
            "problemas_que_vio_el_codigo": turn.signals or [],
            "mensaje_siguiente_del_cliente": after.client_text if after else None}


async def in_open_batches(session: AsyncSession, tenant_id: UUID) -> set[str]:
    batches = await session.scalars(select(JudgeBatch).where(JudgeBatch.tenant_id == tenant_id,
                                                             JudgeBatch.purpose == PURPOSE,
                                                             JudgeBatch.status == "in_progress"))
    return {sent["turn_id"] for batch in batches for sent in batch.requests.values()}


async def pending(session: AsyncSession, tenant_id: UUID, now: datetime) -> list[ConversationTurn]:
    """The client turns of the last `review_days` not reviewed yet, old enough, and not waiting in a batch."""
    waiting = await in_open_batches(session, tenant_id)
    turns = await session.scalars(select(ConversationTurn).where(
        ConversationTurn.tenant_id == tenant_id, ConversationTurn.review.is_(None), ConversationTurn.client_text != "",
        ConversationTurn.created_at >= now - timedelta(days=settings.review_days),
        ConversationTurn.created_at <= now - timedelta(hours=QUIET_HOURS))
        .order_by(ConversationTurn.created_at).limit(MAX_REQUESTS))
    return [turn for turn in turns if str(turn.id) not in waiting]


async def submit(session: AsyncSession, reviewer: AnthropicProvider, tenant_id: UUID, now: datetime) -> JudgeBatch | None:
    """Sends the turns to review in one batch, once a night. None when there is nothing to send."""
    recent = await session.scalar(select(JudgeBatch.id).where(
        JudgeBatch.tenant_id == tenant_id, JudgeBatch.purpose == PURPOSE,
        JudgeBatch.submitted_at >= now - timedelta(hours=RESUBMIT_HOURS)).limit(1))
    turns = [] if recent else await pending(session, tenant_id, now)
    if not turns:
        return None
    requests, recorded = [], {}
    for number, turn in enumerate(turns, start=1):
        custom_id = f"t{number}"
        requests.append({"custom_id": custom_id, "params": reviewer.request(PROMPT, await context_of(session, turn), ASK)})
        recorded[custom_id] = {"turn_id": str(turn.id)}
    try:
        response = await reviewer.http.post(f"{reviewer.base_url}/v1/messages/batches", json={"requests": requests},
                                            headers=reviewer.headers)
    except NETWORK_ERRORS:
        logger.exception("review batch not sent; tried again next run")
        return None
    if response.status_code != 200:
        logger.warning("review batch refused: %s %s", response.status_code, response.text[:300])
        return None
    batch = JudgeBatch(tenant_id=tenant_id, batch_id=response.json()["id"], status="in_progress", requests=recorded,
                       submitted_at=now, purpose=PURPOSE)
    session.add(batch)
    await session.commit()
    logger.info("review batch %s sent with %s turns", batch.batch_id, len(requests))
    return batch


async def collect(session: AsyncSession, reviewer: AnthropicProvider, tenant_id: UUID, now: datetime) -> int:
    """Saves the verdicts of every review batch that came back. Returns how many turns were reviewed. A batch is closed
    before its verdicts are saved, so it is never read (nor its cost counted) twice."""
    reviewed = 0
    for row_id in list(await session.scalars(select(JudgeBatch.id).where(
            JudgeBatch.tenant_id == tenant_id, JudgeBatch.purpose == PURPOSE, JudgeBatch.status == "in_progress"))):
        batch = await session.get(JudgeBatch, row_id)
        try:
            status = await reviewer.http.get(f"{reviewer.base_url}/v1/messages/batches/{batch.batch_id}",
                                             headers=reviewer.headers)
            if status.status_code != 200 or status.json().get("processing_status") != "ended":
                continue
            results = await reviewer.http.get(status.json().get("results_url")
                                              or f"{reviewer.base_url}/v1/messages/batches/{batch.batch_id}/results",
                                              headers=reviewer.headers)
        except NETWORK_ERRORS:
            logger.warning("review batch %s not checked; tried again next run", batch.batch_id)
            continue
        if results.status_code != 200:
            continue
        requests = batch.requests
        batch.status, batch.ended_at = "ended", now
        await session.commit()
        for line in results.text.splitlines():
            if line.strip():
                reviewed += await _apply(session, reviewer, requests, json.loads(line), now)
        await session.commit()
    return reviewed


async def _apply(session: AsyncSession, reviewer: AnthropicProvider, requests: dict, result: dict,
                 now: datetime) -> int:
    sent = requests.get(result.get("custom_id"))
    outcome = result.get("result", {})
    if sent is None or outcome.get("type") != "succeeded":
        return 0  # not reviewed: it goes in the next night's batch
    message = outcome["message"]
    if reviewer.meter:
        await reviewer.meter(reviewer.model, message.get("usage") or {}, batch=True)
    turn = await session.get(ConversationTurn, UUID(sent["turn_id"]))
    try:
        verdict = TurnReview.model_validate_json(json_object(reviewer.text_of(message)))
    except (ValidationError, ValueError):
        logger.warning("review of turn %s unreadable", sent["turn_id"])
        return 0
    if turn is None:
        return 0
    turn.review = verdict.model_dump() | {"modelo": reviewer.model}
    turn.reviewed_at = now
    return 1


def build_reviewer() -> AnthropicProvider | None:
    if not settings.anthropic_api_key or not settings.review_model:
        return None
    return AnthropicProvider(settings.anthropic_api_key, settings.review_model, settings.anthropic_base_url,
                             http=httpx.AsyncClient(timeout=120), max_tokens=600)


async def review_step(session: AsyncSession, reviewer: AnthropicProvider, tenant_id: UUID, now: datetime,
                      night: bool) -> int:
    """What came back is saved; at night, the day's turns are sent."""
    reviewed = await collect(session, reviewer, tenant_id, now)
    if night:
        await submit(session, reviewer, tenant_id, now)
    return reviewed
