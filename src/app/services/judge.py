"""The AI judge (RECOMMENDER.md, phase 2, step 5): the best few pairs of each client and each listing are judged by the
most detailed model, one listing per call, note by note.

Code checks what comes back before saving it:
- a verdict is kept only for a note that exists, and a "meets" / "does not meet" only with a proof that exists in the
  listing (a field it has, its description, or one of its photos); otherwise it becomes "unknown";
- a must-have or a dealbreaker the listing fails rejects the match, whatever the score;
- the agent's text may only mention numbers that are in the data the judge was given, and the client's line none at
  all; otherwise code writes the agent's text from the verdicts and the client's line is dropped.

A judgment is kept while the client's profile and the listing stay the same (matching.py resets it otherwise)."""
import json
import logging
from datetime import datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.providers import LLMProvider
from ..ai.schemas import Judgment
from ..core.config import settings
from ..dialogue.facts import details
from ..dialogue.writer import numbers
from ..models import JudgeBatch, LeadNote, LeadProfile, Match, Property, PropertyMedia
from .events import emit
from .learning import examples, log_judgment
from .ranker import is_active, order
from .usage import Backoff

logger = logging.getLogger(__name__)

PROMPT = (Path(__file__).resolve().parents[1] / "ai" / "prompts" / "judge.md").read_text(encoding="utf-8")
JUDGE_VERSION = 2  # bump when the prompt or the rules change: every match is judged again (2: agents' examples)
VETO = {"imprescindible", "excluyente"}
CLIENT_LINE_MAX = 300  # matches.for_client: a longer line is dropped, never cut in the middle of a message
NOT_FOR_THE_JUDGE = {"codigo", "titulo", "descripcion", "direccion", "distancias"}


async def in_open_batches(session: AsyncSession, tenant_id: UUID) -> set[UUID]:
    """Matches already sent to be judged in a batch that has not come back yet: not judged twice."""
    batches = await session.scalars(select(JudgeBatch).where(JudgeBatch.tenant_id == tenant_id,
                                                             JudgeBatch.purpose == "juez",
                                                             JudgeBatch.status == "in_progress"))
    return {UUID(request["match_id"]) for batch in batches for request in batch.requests.values()}


async def pending(session: AsyncSession, tenant_id: UUID, limit: int, skip: set[UUID] = frozenset()) -> list[Match]:
    """Unjudged matches that are among a client's best `judge_per_client` or a listing's best `judge_per_listing`,
    best first (leaving out those waiting in a batch, and `skip`: those that failed a moment ago). Best by the hand-set
    score, or by the trained ranker once one is active."""
    waiting = await in_open_batches(session, tenant_id) | skip
    best_first = order(await is_active(session, tenant_id))  # the trained ranker once it proved better (phase 5)
    ranked = (select(Match.id,
                     func.row_number().over(partition_by=Match.lead_id, order_by=best_first).label("c"),
                     func.row_number().over(partition_by=Match.property_id, order_by=best_first).label("l"))
              .where(Match.tenant_id == tenant_id, Match.status.in_(("candidate", "suggested", "weak", "rejected")))
              .subquery())
    return list(await session.scalars(
        select(Match).join(ranked, ranked.c.id == Match.id)
        .where(Match.status == "candidate",
               (ranked.c.c <= settings.judge_per_client) | (ranked.c.l <= settings.judge_per_listing))
        .where(Match.id.not_in(waiting) if waiting else True)
        .order_by(*best_first).limit(limit)))


async def judge_context(session: AsyncSession, match: Match) -> tuple[dict, dict[str, LeadNote], set[str]]:
    """What the judge sees, the notes by the ids it sees them with, and the proofs it may cite."""
    prop = await session.get(Property, match.property_id)
    profile = await session.get(LeadProfile, match.lead_id)
    notes = list(await session.scalars(select(LeadNote).where(LeadNote.lead_id == match.lead_id,
                                                              LeadNote.status == "activa").order_by(LeadNote.created_at)))
    labels = {f"n{number}": note for number, note in enumerate(notes, start=1)}
    photos = list(await session.scalars(select(PropertyMedia).where(
        PropertyMedia.property_id == prop.id, PropertyMedia.kind == "photo", PropertyMedia.description.is_not(None))
        .order_by(PropertyMedia.sort_order)))
    facts = details(prop)
    data = {key: value for key, value in facts.items() if key not in NOT_FOR_THE_JUDGE}
    if "unidades" in data:  # a project's typology: how many, which floors, sizes and prices; not every unit
        data["unidades"] = {key: value for key, value in data["unidades"].items() if key != "lista"}
    pictures = [{"id": f"foto{number}", "descripcion": photo.description} for number, photo in enumerate(photos, 1)]
    context = {
        "cliente": {"resumen": profile.summary if profile else "",
                    "notas": [{"id": label, "categoria": note.category, "tema": note.topic, "texto": note.text}
                              for label, note in labels.items()]},
        "propiedad": {"codigo": prop.reference_code, "titulo": prop.title, "datos": data,
                      "descripcion": facts.get("descripcion", ""), "fotos": pictures},
    }
    if shown := await examples(session, match.tenant_id, match.lead_id, prop.property_type):
        context["ejemplos_de_la_inmobiliaria"] = shown  # the agents' own 👍/👎 on other pairs, with their reasons
    proofs = set(data) | {"titulo"} | {picture["id"] for picture in pictures} | (
        {"descripcion"} if facts.get("descripcion") else set())
    return context, labels, proofs


def verdict_text(verdicts: list[dict]) -> str:
    """The agent's text written by code from the verdicts, when the judge's own cannot be used."""
    parts = []
    for meets, title in (("si", "Cumple"), ("no", "No cumple"), ("no_se", "Sin datos")):
        texts = [v["text"] for v in verdicts if v["meets"] == meets]
        if texts:
            parts.append(f"{title}: {'; '.join(texts)}.")
    return " ".join(parts)


def apply_judgment(match: Match, judgment: Judgment, labels: dict[str, LeadNote], proofs: set[str], context: dict,
                   now: datetime) -> None:
    said: dict[str, tuple[str, str | None, str | None]] = {}
    for verdict in judgment.veredictos:
        if verdict.nota not in labels or verdict.nota in said:
            continue
        proof = verdict.prueba if verdict.prueba in proofs else None
        meets = verdict.cumple if proof else "no_se"  # a yes or a no without proof is not known
        said[verdict.nota] = (meets, proof, verdict.detalle)
    verdicts = []
    for label, note in labels.items():
        meets, proof, detail = said.get(label, ("no_se", None, None))
        verdicts.append({"note_id": str(note.id), "text": note.text, "category": note.category, "meets": meets,
                         "proof": proof, "detail": detail})
    vetoed = any(v["category"] in VETO and v["meets"] == "no" for v in verdicts)
    score = min(judgment.puntaje, 30) if vetoed else judgment.puntaje
    known = numbers(json.dumps(context, ensure_ascii=False))
    agent = judgment.para_asesor
    match.for_agent = agent if agent and numbers(agent) <= known else verdict_text(verdicts)
    client = judgment.para_cliente
    match.for_client = client if client and not numbers(client) and len(client) <= CLIENT_LINE_MAX else None
    match.verdicts, match.judge_score, match.judge_version, match.judged_at = verdicts, score, JUDGE_VERSION, now
    match.status = "rejected" if vetoed else "suggested" if score >= settings.judge_min_score else "weak"


ASK = [{"role": "user", "content": "Evaluá esta propiedad para este cliente."}]


async def judge_match(session: AsyncSession, llm: LLMProvider, match: Match, now: datetime) -> None:
    context, labels, proofs = await judge_context(session, match)
    judgment = await llm.structured(PROMPT, context, ASK, Judgment)
    await save_judgment(session, match, judgment, labels, proofs, context, now)


async def save_judgment(session: AsyncSession, match: Match, judgment: Judgment, labels: dict[str, LeadNote],
                        proofs: set[str], context: dict, now: datetime) -> None:
    apply_judgment(match, judgment, labels, proofs, context, now)
    await log_judgment(session, match, context, now)
    if match.status == "suggested":
        emit(session, "match.suggested", match.id, match.tenant_id, lead_id=match.lead_id,
             property_id=match.property_id, judge_score=match.judge_score, for_agent=match.for_agent)


async def judge_pending(session: AsyncSession, llm: LLMProvider, tenant_id: UUID, now: datetime,
                        limit: int | None = None, backoff: Backoff | None = None) -> int:
    """Judges the best unjudged pairs, at most `judge_per_run` per run (each is a call to the most detailed model).
    One that fails (the AI, or a verdict the database refuses) never stops the others; with `backoff` it waits before
    it is paid for again, otherwise it is tried next run."""
    judged = 0
    skip = backoff.waiting(now) if backoff else frozenset()
    for match_id in [match.id for match in await pending(session, tenant_id, limit or settings.judge_per_run, skip)]:
        match = await session.get(Match, match_id)  # loaded again: a failure before rolled the session back
        try:
            await judge_match(session, llm, match, now)
            await session.commit()
        except Exception as error:  # the AI failing, or a verdict the database refuses: one pair never stops the rest
            await session.rollback()
            wait = backoff.failed(match_id, now) if backoff else None
            logger.exception("judge failed for match %s (%s); tried again %s", match_id, type(error).__name__,
                             f"in {wait}" if wait else "next run")
            continue
        if backoff:
            backoff.succeeded(match_id)
        judged += 1
    return judged
