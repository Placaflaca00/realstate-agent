"""What went wrong in the chats, found without reading them all. Every turn is kept (ConversationTurn) with the
signals the code sees in it at once and for free: the AI failed, nothing was found, the bot did not understand or
did not have the data, the client repeated themselves or complained, the reply was slow. At night a cheap model reviews
each turn with the message that came after it (services/turn_review.py); a doubtful or bad verdict is one more signal.

The panel's "Calidad" tab lists the turns with signals not marked fixed, and how many of each kind. Marking a kind
fixed (after the code is changed) hides the turns that had it; a new turn with the same signal shows again, so a
problem that comes back is seen."""
import re
from collections import Counter
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import ConversationTurn, Lead
from .property_search import fold

SIGNALS = {
    "ia_fallo": "La IA no respondió: salió la respuesta fija",
    "sin_resultados": "No encontró lo que buscaba",
    "no_entendio": "No entendió al cliente",
    "sin_dato": "No tenía el dato que le preguntaron",
    "repite": "El cliente repitió lo mismo",
    "queja": "El cliente se quejó o no entendió al bot",
    "pide_persona": "Pidió hablar con una persona",
    "lenta": "Tardó más de 30 segundos",
    "pdf_no_leido": "No pudo leer un PDF que le mandaron",
    "revision": "El revisor de la noche la marcó dudosa o mala",
}
SLOW_SECONDS = 30
NO_RESULTS = {"sin_resultados", "sin_parecidas", "solo_en_descartadas", "lugar_no_encontrado"}
NOT_UNDERSTOOD = {"no_entendido"}
PDF_NOT_READ = {"pdf_sin_leer", "borrador_enviado"}
COMPLAINT = re.compile(
    r"\b(no (me )?entend(e|é|i|í)s|no me entendiste|no entendiste|no entiendo|ya te (lo )?dije|te dije que|otra vez lo mismo|"
    r"no sirv(e|es|ís)|in[uú]til|p[eé]simo|mal[ií]simo|no es lo que (te )?ped[ií]|eso no (es|te ped)|"
    r"no (me )?(respondiste|contestaste)|no respond[eé]s|(sos|eres) un robot|"
    r"n[aã]o (me )?entend|j[aá] te disse|n[aã]o serve|p[eé]ssimo)", re.IGNORECASE)
DOUBTFUL_VERDICTS = ("dudosa", "mala")
REPORT_ITEMS = 100


def signals_of(*, client_text: str, previous: str | None, plan: str, intent: str | None, written: str,
               unanswered: bool, seconds: float) -> list[str]:
    """What the code sees go wrong in one turn, by rules alone."""
    found = []
    if plan == "error" or written == "plantilla: la IA no respondió":
        found.append("ia_fallo")
    if plan in NO_RESULTS:
        found.append("sin_resultados")
    if plan in NOT_UNDERSTOOD or intent == "no_entendido":
        found.append("no_entendio")
    if unanswered:
        found.append("sin_dato")
    said = fold(client_text).strip(" .!?¿¡")
    if previous and len(said) >= 3 and said == fold(previous).strip(" .!?¿¡"):
        found.append("repite")
    if COMPLAINT.search(client_text):
        found.append("queja")
    if intent == "hablar_con_asesor":
        found.append("pide_persona")
    if seconds > SLOW_SECONDS:
        found.append("lenta")
    if plan in PDF_NOT_READ:
        found.append("pdf_no_leido")
    return found


def record(session: AsyncSession, tenant_id: UUID, lead_id: UUID, channel: str, conversation: str, client_text: str,
           reply: str, intent: str | None, plan: str, written: str, signals: list[str], seconds: float) -> None:
    session.add(ConversationTurn(tenant_id=tenant_id, lead_id=lead_id, channel=channel, conversation=conversation,
                                 client_text=client_text[:4000], reply=reply[:4000], intent=intent, plan=plan[:40],
                                 written=written[:300], signals=signals, resolved=[], seconds=round(seconds, 2)))


def open_signals(turn: ConversationTurn) -> list[str]:
    """Its signals not marked fixed, the reviewer's doubtful or bad verdict among them."""
    found = list(turn.signals or [])
    if turn.review and turn.review.get("veredicto") in DOUBTFUL_VERDICTS:
        found.append("revision")
    return [signal for signal in found if signal not in (turn.resolved or [])]


async def _turns(session: AsyncSession, tenant_id: UUID, since: datetime) -> list[tuple[ConversationTurn, Lead]]:
    return list((await session.execute(select(ConversationTurn, Lead).join(Lead, Lead.id == ConversationTurn.lead_id)
                                       .where(ConversationTurn.tenant_id == tenant_id,
                                              ConversationTurn.created_at >= since)
                                       .order_by(ConversationTurn.created_at.desc()))).all())


def turn_json(turn: ConversationTurn) -> dict:
    return {"id": str(turn.id), "at": turn.created_at, "client_text": turn.client_text, "reply": turn.reply,
            "plan": turn.plan, "intent": turn.intent, "written": turn.written, "seconds": turn.seconds,
            "signals": [{"key": key, "label": SIGNALS[key]} for key in open_signals(turn) if key in SIGNALS],
            "review": turn.review}


async def report(session: AsyncSession, tenant_id: UUID, now: datetime, days: int = 7) -> dict:
    """The last `days`: how many turns, each signal not marked fixed (and in all), the reviewer's verdicts, and the
    turns to look at (newest first)."""
    rows = await _turns(session, tenant_id, now - timedelta(days=days))
    open_counts, all_counts, verdicts = Counter(), Counter(), Counter()
    items = []
    for turn, lead in rows:
        signals = open_signals(turn)
        open_counts.update(signals)
        all_counts.update(turn.signals or [])
        if turn.review:
            all_counts["revision"] += turn.review.get("veredicto") in DOUBTFUL_VERDICTS
            verdicts[turn.review.get("veredicto")] += 1
        elif turn.client_text:
            verdicts["sin_revisar"] += 1
        if signals and len(items) < REPORT_ITEMS:
            items.append(turn_json(turn) | {"lead": {"id": str(lead.id), "name": lead.name}})
    return {"days": days, "turns": len(rows), "with_signals": sum(bool(open_signals(t)) for t, _ in rows),
            "signals": [{"key": key, "label": label, "open": open_counts[key], "total": all_counts[key]}
                        for key, label in SIGNALS.items() if all_counts[key]],
            "reviews": dict(verdicts), "items": items}


async def resolve(session: AsyncSession, tenant_id: UUID, signal: str, now: datetime, days: int = 30) -> int:
    """Marks one kind of signal fixed in the turns of the last `days` that have it. Returns how many turns."""
    marked = 0
    for turn, _ in await _turns(session, tenant_id, now - timedelta(days=days)):
        if signal in open_signals(turn):
            turn.resolved = [*(turn.resolved or []), signal]
            marked += 1
    await session.commit()
    return marked


async def chat_of(session: AsyncSession, tenant_id: UUID, lead_id: UUID, limit: int = 60) -> list[dict]:
    """A client's last turns, oldest first: the chat as it went."""
    turns = list(await session.scalars(select(ConversationTurn).where(
        ConversationTurn.tenant_id == tenant_id, ConversationTurn.lead_id == lead_id)
        .order_by(ConversationTurn.created_at.desc()).limit(limit)))
    return [turn_json(turn) for turn in reversed(turns)]
