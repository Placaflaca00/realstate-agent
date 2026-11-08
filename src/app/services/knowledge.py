"""What the bot learns from the advisor, with her approving every answer it keeps.

A client asks something the data does not answer (a question about a listing, or about the agency with no answer
written yet) and accepts to have it asked: the advisor gets the question on Telegram and may answer it by replying to
that message (`prompt`, `answered`). The bot passes her answer to the client as hers ("📩 Cecilia te responde…") and
offers to keep it: with one tap it is saved (`save`) and answers the same question next time.
- About a listing: kept for its whole project (or the listing alone), and given to the reply writer as data with the
  listing's (dialogue/writer.py checks it says nothing else): it answers when the client asks the same.
- About the agency (the commission, the requirements to rent…): kept for that topic and sent as is, like the
  agency's own answers (agency_faq.json).

Nothing is kept without her tap. An answer with sensitive data (a card number, a password, an account) is passed to
the client but not offered for keeping. The panel's "Calidad" tab lists what was kept, to change or remove it."""
import re
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..models import Agent, AgentQuestion, Handoff, Lead, LearnedAnswer, Project, Property
from .visits import ButtonOutcome, _say

SAVE_PREFIX = "kq:"   # advisor: keep this answer for the next time
ONCE_PREFIX = "kn:"   # advisor: this time only
TOPIC_NAMES = {"comision": "la comisión", "requisitos_alquiler": "los requisitos para alquilar",
               "proceso_compra": "el proceso de compra", "documentos": "los documentos", "reserva": "la reserva",
               "gastos": "los gastos", "formas_pago": "las formas de pago", "financiacion": "la financiación",
               "permuta": "la permuta", "horario": "el horario de atención", "oficina": "la oficina",
               "contacto": "cómo contactarnos"}  # the topics an answer can be kept for ("otro" is too vague)
ANSWERS_FOR_WRITER = 15

CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
SECRET = re.compile(r"\b(contraseñas?|claves?|password|passwords|pin|token|cvv|c[oó]digo de seguridad)\b", re.IGNORECASE)
ACCOUNT = re.compile(r"\b(cuenta|cta\.?|cbu|iban|alias)\b[^\n]{0,25}?\d{6,}", re.IGNORECASE)
GREETING = re.compile(r"^\s*(hola|buenas|buen d[ií]a|buenas tardes|buenas noches|oi|ol[aá])\b[\s,!.]*", re.IGNORECASE)


def _luhn(digits: str) -> bool:
    total = 0
    for index, digit in enumerate(reversed(digits)):
        value = int(digit) * (2 if index % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def sensitive(text: str) -> str | None:
    """What sensitive data an answer has, if any: it is never kept to be sent to other clients."""
    for match in CARD.finditer(text or ""):
        if _luhn(re.sub(r"\D", "", match.group())):
            return "un número de tarjeta"
    if SECRET.search(text or ""):
        return "una contraseña o clave"
    if ACCOUNT.search(text or ""):
        return "un número de cuenta"
    return None


def clean_answer(text: str, client_name: str | None) -> str:
    """Her answer without its greeting to that client ("Hola Ana, sí…" -> "Sí…"): it is kept for everyone."""
    answer = GREETING.sub("", text.strip())
    if client_name:
        answer = re.sub(rf"^{re.escape(client_name.split()[0])}\b[\s,!.:]*", "", answer, flags=re.IGNORECASE)
    answer = answer.strip()
    return answer[:1].upper() + answer[1:] if answer else text.strip()


def advisor_name(lead: Lead) -> str:
    return settings.advisor_short_name or _say(lead, "el asesor", "o corretor")


async def ask(session: AsyncSession, tenant_id: UUID, lead: Lead, question: str, prop: Property | None = None,
              topic: str | None = None, handoff: Handoff | None = None) -> AgentQuestion:
    """A question for the advisor: she gets it on Telegram after the turn (the worker sends `prompt`)."""
    asked = AgentQuestion(tenant_id=tenant_id, lead_id=lead.id, handoff_id=handoff.id if handoff else None,
                          property_id=prop.id if prop else None, project_id=prop.project_id if prop else None,
                          topic=None if prop else topic, question=question.strip()[:500], status="abierta")
    session.add(asked)
    await session.flush()
    return asked


async def _about(session: AsyncSession, asked: AgentQuestion) -> str:
    """ " sobre 47th Tower (PROP-002)", " sobre la comisión", or nothing."""
    prop = await session.get(Property, asked.property_id) if asked.property_id else None
    project = await session.get(Project, asked.project_id) if asked.project_id else None
    if prop:
        return f" sobre {project.name if project else prop.title} ({prop.reference_code})"
    return f" sobre {TOPIC_NAMES[asked.topic]}" if asked.topic in TOPIC_NAMES else ""


async def _advisor(session: AsyncSession, asked: AgentQuestion) -> Agent | None:
    handoff = await session.get(Handoff, asked.handoff_id) if asked.handoff_id else None
    agent = await session.get(Agent, handoff.agent_id) if handoff and handoff.agent_id else None
    return agent or await session.scalar(select(Agent).where(
        Agent.tenant_id == asked.tenant_id, Agent.is_active, Agent.telegram_user_id.is_not(None))
        .order_by(Agent.created_at).limit(1))


async def prompt(session: AsyncSession, question_id: UUID) -> tuple[str | None, str]:
    """(the advisor's chat, the message she can answer by replying to it)."""
    asked = await session.get(AgentQuestion, question_id)
    agent = await _advisor(session, asked) if asked else None
    if asked is None or agent is None or not agent.telegram_user_id:
        return None, ""
    lead = await session.get(Lead, asked.lead_id)
    return agent.telegram_user_id, (
        f"❓ {lead.name or 'Un cliente'} pregunta{await _about(session, asked)}:\n«{asked.question}»\n\n"
        "✍️ Si sabés la respuesta, respondé a este mensaje (deslizalo a la izquierda) y se la paso. Si preferís "
        "hablarle vos, tocá «Lo atiendo yo» en el aviso de arriba.")


async def prompted(session: AsyncSession, question_id: UUID, chat: str, message_id: int) -> None:
    asked = await session.get(AgentQuestion, question_id)
    asked.prompt_chat, asked.prompt_message_id = chat, message_id
    await session.commit()


def _keepable(asked: AgentQuestion) -> bool:
    return bool(asked.property_id or asked.project_id or asked.topic in TOPIC_NAMES)


async def answered(session: AsyncSession, chat: str, reply_to: int, text: str, now: datetime) -> ButtonOutcome | None:
    """The advisor replied to a question's message: her answer goes to the client, and she is offered to keep it.
    None when the message she replied to is not a question of ours."""
    asked = await session.scalar(select(AgentQuestion).where(AgentQuestion.prompt_chat == chat,
                                                             AgentQuestion.prompt_message_id == reply_to))
    if asked is None or not text.strip():
        return None
    lead = await session.get(Lead, asked.lead_id)
    about = await _about(session, asked)
    asked.answer, asked.answered_at, asked.status = text.strip()[:2000], now, "respondida"
    client = (lead.name or "el cliente").split()[0]
    agent_text, buttons = f"✅ Se la pasé a {client}.", []
    if not lead.telegram_user_id:
        agent_text = f"No se la pude pasar: {client} no escribe por Telegram. Contestale vos por su teléfono."
    if _keepable(asked):
        if reason := sensitive(text):
            agent_text += f" No te ofrezco guardarla para otros clientes porque tiene {reason}."
        else:
            agent_text += f"\n¿La guardo para contestarla yo la próxima vez que pregunten esto{about}?"
            buttons = [("💾 Guardar", f"{SAVE_PREFIX}{asked.id}"), ("Solo esta vez", f"{ONCE_PREFIX}{asked.id}")]
    await session.commit()
    advisor = advisor_name(lead)
    return ButtonOutcome("answered", "", client_chat=lead.telegram_user_id, client_language=lead.language,
                         client_text=_say(lead, f"📩 {advisor} te responde{about}:\n{asked.answer}",
                                          f"📩 {advisor} te responde{about}:\n{asked.answer}"),
                         agent_chat=chat, agent_text=agent_text, agent_buttons=buttons)


async def save(session: AsyncSession, question_id: UUID, pressed_by: str) -> ButtonOutcome:
    """The advisor keeps her answer: from now on it answers the same question."""
    asked = await session.get(AgentQuestion, question_id)
    if asked is None or not asked.answer:
        return ButtonOutcome("not_found", "No encontré esa respuesta.")
    agent = await session.scalar(select(Agent).where(Agent.tenant_id == asked.tenant_id,
                                                     Agent.telegram_user_id == pressed_by, Agent.is_active))
    if agent is None:
        return ButtonOutcome("forbidden", "Solo un asesor puede guardarla.")
    lead = await session.get(Lead, asked.lead_id)
    client = (lead.name or "el cliente").split()[0]
    about = await _about(session, asked)
    if await session.scalar(select(LearnedAnswer.id).where(LearnedAnswer.question_id == asked.id)):
        return ButtonOutcome("already", "Ya estaba guardada.")
    if not _keepable(asked) or sensitive(asked.answer):
        return ButtonOutcome("refused", "Esa no se puede guardar.")
    session.add(LearnedAnswer(tenant_id=asked.tenant_id, project_id=asked.project_id,
                              property_id=None if asked.project_id else asked.property_id,
                              topic=None if asked.property_id or asked.project_id else asked.topic,
                              question=asked.question, answer=clean_answer(asked.answer, lead.name)[:2000],
                              status="activa", agent_id=agent.id, question_id=asked.id))
    await session.commit()
    return ButtonOutcome("saved", "Guardada.", presser_text=(
        f"✅ Se la pasé a {client}.\n💾 Guardada: la próxima vez que pregunten esto{about} contesto yo. La podés "
        "cambiar o borrar en el panel, en Calidad."))


async def once(session: AsyncSession, question_id: UUID) -> ButtonOutcome:
    asked = await session.get(AgentQuestion, question_id)
    lead = await session.get(Lead, asked.lead_id) if asked else None
    client = ((lead.name if lead else None) or "el cliente").split()[0]
    return ButtonOutcome("once", "Listo.", presser_text=f"✅ Se la pasé a {client}. No la guardé.")


async def answers_for(session: AsyncSession, prop: Property) -> list[dict]:
    """The answers kept for a listing or its project, newest first: data for the reply writer."""
    scope = [LearnedAnswer.property_id == prop.id]
    if prop.project_id:
        scope.append(LearnedAnswer.project_id == prop.project_id)
    rows = await session.scalars(select(LearnedAnswer).where(LearnedAnswer.status == "activa", or_(*scope))
                                 .order_by(LearnedAnswer.created_at.desc()).limit(ANSWERS_FOR_WRITER))
    return [{"pregunta": row.question, "respuesta": row.answer} for row in rows]


async def topic_answer(session: AsyncSession, tenant_id: UUID, topic: str) -> str | None:
    """The newest answer kept for an agency topic."""
    if topic not in TOPIC_NAMES:
        return None
    return await session.scalar(select(LearnedAnswer.answer).where(
        LearnedAnswer.tenant_id == tenant_id, LearnedAnswer.topic == topic, LearnedAnswer.status == "activa")
        .order_by(LearnedAnswer.created_at.desc()).limit(1))


async def overview(session: AsyncSession, tenant_id: UUID, now: datetime) -> dict:
    """For the panel: what the bot learned, and the questions still waiting for the advisor's answer (30 days)."""
    learned = []
    for row in await session.scalars(select(LearnedAnswer).where(LearnedAnswer.tenant_id == tenant_id,
                                                                 LearnedAnswer.status == "activa")
                                     .order_by(LearnedAnswer.created_at.desc())):
        project = await session.get(Project, row.project_id) if row.project_id else None
        prop = await session.get(Property, row.property_id) if row.property_id else None
        scope = (project.name if project else f"{prop.title} ({prop.reference_code})" if prop
                 else TOPIC_NAMES.get(row.topic or "", "la inmobiliaria").capitalize())
        learned.append({"id": str(row.id), "scope": scope, "question": row.question, "answer": row.answer,
                        "at": row.created_at})
    waiting = []
    for asked, lead in (await session.execute(
            select(AgentQuestion, Lead).join(Lead, Lead.id == AgentQuestion.lead_id)
            .where(AgentQuestion.tenant_id == tenant_id, AgentQuestion.status == "abierta",
                   AgentQuestion.created_at >= now - timedelta(days=30))
            .order_by(AgentQuestion.created_at.desc()))).all():
        waiting.append({"id": str(asked.id), "client": lead.name, "lead_id": str(lead.id),
                        "about": (await _about(session, asked)).removeprefix(" sobre "), "question": asked.question,
                        "at": asked.created_at})
    return {"learned": learned, "waiting": waiting}
