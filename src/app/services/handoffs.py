"""Agent side of a handoff (the bot asks for a human): notify the agent with the context, let them take the client
personally, and close it. Visits have their own notification in visits.py."""
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Agent, Handoff, Lead, LeadSearchCriteria, Property
from .visits import AgentNotice, ButtonOutcome, _say

TAKE_PREFIX = "ht:"    # agent: "I'll handle this client" (gets the phone; the bot goes quiet)
CLOSE_PREFIX = "hc:"   # agent: done; the bot attends the client again
AWAITING_PREFIX = "h:"  # marks a handoff id (not a visit id) while waiting for the client's shared number

REASON_LABELS = {
    "pide_humano": "pidió hablar con una persona", "negociacion": "quiere negociar el precio u ofertar",
    "reclamo": "tiene un reclamo", "documentacion": "pregunta por documentación legal",
    "no_entendido": "el bot no entendió lo que necesita", "fuera_de_alcance": "consulta fuera de lo que hace el bot",
    "captacion": "quiere vender o poner en alquiler su propiedad",
    "sin_resultados": "no encontró lo que busca entre las propiedades publicadas",
}


async def _load(session: AsyncSession, handoff_id: UUID) -> tuple[Handoff, Lead, Agent | None] | None:
    handoff = await session.get(Handoff, handoff_id)
    if handoff is None:
        return None
    lead = await session.get(Lead, handoff.lead_id)
    agent = await session.get(Agent, handoff.agent_id) if handoff.agent_id else None
    if agent is None:
        # No agent assigned yet: the first active agent with Telegram connected (one agent in the demo).
        agent = await session.scalar(select(Agent).where(Agent.tenant_id == handoff.tenant_id, Agent.is_active,
                                                         Agent.telegram_user_id.is_not(None))
                                     .order_by(Agent.created_at).limit(1))
        handoff.agent_id = agent.id if agent else None
    return handoff, lead, agent


def _search_line(criteria: LeadSearchCriteria | None) -> str:
    if criteria is None:
        return ""
    parts = [criteria.operation, ", ".join(criteria.property_types or []), ", ".join(criteria.cities or []),
             ", ".join(criteria.neighborhoods or []),
             f"{criteria.min_bedrooms}+ dorm." if criteria.min_bedrooms else "",
             f"hasta {criteria.currency} {criteria.max_price:,}".replace(",", ".") if criteria.max_price else ""]
    return "Busca: " + " · ".join(p for p in parts if p) + "\n"


async def handoff_notice(session: AsyncSession, handoff_id: UUID, recent: list[dict]) -> AgentNotice | None:
    """`recent` is the end of the chat (LLM messages), so the agent sees the conversation without opening anything."""
    loaded = await _load(session, handoff_id)
    if loaded is None:
        return None
    handoff, lead, agent = loaded
    await session.commit()
    if agent is None or not agent.telegram_user_id:
        return None
    criteria = await session.scalar(select(LeadSearchCriteria).where(LeadSearchCriteria.lead_id == lead.id,
                                                                     LeadSearchCriteria.is_active.is_(True)))
    prop = await session.get(Property, handoff.property_id) if handoff.property_id else None
    lines = [f"{'Cliente' if m['role'] == 'user' else 'Bot'}: {str(m['content'])[:200]}" for m in recent[-6:]]
    text = (f"🙋 Un cliente necesita un asesor\n"
            f"Cliente: {lead.name or 'sin nombre'}{' · ' + lead.phone if lead.phone else ''}"
            f"{' · escribe en portugués' if lead.language == 'pt' else ''}\n"
            f"Motivo: {REASON_LABELS.get(handoff.reason, handoff.reason)}\n"
            + (f"Propiedad: {prop.reference_code} · {prop.title}\n" if prop else "")
            + _search_line(criteria)
            + ("\nÚltimos mensajes:\n" + "\n".join(lines) if lines else ""))
    buttons = [("📞 Atender al cliente", f"{TAKE_PREFIX}{handoff.id}"), ("✅ Cerrar", f"{CLOSE_PREFIX}{handoff.id}")]
    return AgentNotice(agent.telegram_user_id, text[:3900], buttons)


async def take(session: AsyncSession, handoff_id: UUID, pressed_by: str) -> ButtonOutcome:
    loaded = await _load(session, handoff_id)
    if loaded is None:
        return ButtonOutcome("not_found", "No encontré ese pedido.")
    handoff, lead, agent = loaded
    if agent is None or agent.telegram_user_id != pressed_by:
        return ButtonOutcome("forbidden", "Este pedido es de otro asesor.")
    if handoff.status == "in_progress":
        return ButtonOutcome("already", "Ya estás atendiendo a este cliente.")
    if handoff.status != "open":
        return ButtonOutcome("closed", "Este pedido ya está cerrado.")
    handoff.status = "in_progress"
    await session.commit()
    if lead.phone:
        return _hand_over(handoff, lead, agent, lead.phone, presser_text="📞 Te mandé el contacto abajo.")
    return ButtonOutcome(
        "asked", "Le pedí el número al cliente.",
        presser_text=f"📞 Le pedí el número a {lead.name or 'el cliente'}. Te lo paso apenas lo comparta.",
        client_chat=lead.telegram_user_id, ask_client_contact=True,
        client_language=lead.language,
        client_text=_say(lead, f"{agent.name}, asesor de la inmobiliaria, quiere ayudarte personalmente. ¿Le compartís tu "
                               "número? Tocá el botón de abajo (solo se lo paso a tu asesor).",
                         f"{agent.name}, corretor da imobiliária, quer te ajudar pessoalmente. Pode compartilhar seu "
                         "número? Toque no botão abaixo (só passo para o seu corretor)."),
        awaiting_contact=(lead.telegram_user_id, f"{AWAITING_PREFIX}{handoff.id}"))


async def contact_shared(session: AsyncSession, handoff_id: UUID, client_user: str, phone: str) -> ButtonOutcome:
    loaded = await _load(session, handoff_id)
    if loaded is None:
        return ButtonOutcome("not_found", "")
    handoff, lead, agent = loaded
    if lead.telegram_user_id != client_user or agent is None:
        return ButtonOutcome("forbidden", "")
    taken = await session.scalar(select(Lead.id).where(Lead.tenant_id == lead.tenant_id, Lead.phone == phone, Lead.id != lead.id))
    if not taken:
        lead.phone = phone  # the client chose to share it, for this purpose
    await session.commit()
    return _hand_over(handoff, lead, agent, phone)


def _hand_over(handoff: Handoff, lead: Lead, agent: Agent, phone: str, presser_text: str | None = None) -> ButtonOutcome:
    return ButtonOutcome(
        "handed_over", "Contacto enviado.", presser_text=presser_text,
        client_chat=lead.telegram_user_id,
        client_text=_say(lead, f"Gracias. {agent.name} te va a escribir para ayudarte.",
                         f"Obrigado. {agent.name} vai te escrever para te ajudar."),
        client_language=lead.language,
        agent_chat=agent.telegram_user_id,
        agent_text=(f"📞 Contacto de {lead.name or 'el cliente'}: {phone}\n\n"
                    "Mientras lo atendés vos, el bot no le responde: si le escribe al bot, el mensaje te llega acá. "
                    "Cuando terminen, tocá el botón."),
        agent_buttons=[("✅ Listo, devolver al bot", f"{CLOSE_PREFIX}{handoff.id}")],
        handover=(lead.telegram_user_id, agent.telegram_user_id))


async def close(session: AsyncSession, handoff_id: UUID, pressed_by: str) -> ButtonOutcome:
    loaded = await _load(session, handoff_id)
    if loaded is None:
        return ButtonOutcome("not_found", "No encontré ese pedido.")
    handoff, lead, agent = loaded
    if agent is None or agent.telegram_user_id != pressed_by:
        return ButtonOutcome("forbidden", "Este pedido es de otro asesor.")
    handoff.status, handoff.resolved_at = "resolved", datetime.now(UTC)
    await session.commit()
    return ButtonOutcome("closed", "Pedido cerrado.",
                         presser_text=f"✅ Pedido de {lead.name or 'el cliente'} cerrado. El bot vuelve a atenderlo.",
                         end_handover=lead.telegram_user_id)
