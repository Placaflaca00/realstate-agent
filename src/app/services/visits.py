"""Agent side of a visit: notify the agent of a pre-booked visit and let them confirm it with one button."""
import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..models import Agent, Handoff, Lead, Property, Visit, VisitStatusHistory
from .google_calendar import CalendarError
from .scheduling import Calendar, VisitScheduler, human

logger = logging.getLogger(__name__)

# Button callback data "<prefix><visit uuid>[:<extra>]" stays within Telegram's 64-byte limit.
CONFIRM_PREFIX = "vc:"      # agent: confirm
RESCHEDULE_PREFIX = "vr:"   # agent: ask the client for another time
CONTACT_PREFIX = "vk:"      # agent: get the client's contact and handle it personally
SLOT_PREFIX = "vt:"         # client: picks one of the offered times ("vt:<uuid>:<epoch minutes>")
RELEASE_PREFIX = "hb:"      # agent: hand the chat back to the bot
MAX_RESCHEDULES = 2


@dataclass(frozen=True)
class AgentNotice:
    chat_id: str
    text: str
    buttons: list[tuple[str, str]]


@dataclass(frozen=True)
class ConfirmOutcome:
    status: str  # confirmed | already | forbidden | not_found | calendar_error
    agent_toast: str
    agent_text: str | None = None      # replaces the notification (buttons removed)
    client_chat: str | None = None
    client_text: str | None = None


async def _load(session: AsyncSession, visit_id: UUID) -> tuple[Visit, Property, Lead, Agent] | None:
    visit = await session.get(Visit, visit_id)
    if visit is None:
        return None
    return visit, await session.get(Property, visit.property_id), await session.get(Lead, visit.lead_id), await session.get(Agent, visit.agent_id)


def _when(visit: Visit, lang: str = "es") -> str:
    """When the visit is, for an agent ("es") or for the client in their language (`lead.language`)."""
    return human(visit.starts_at.astimezone(ZoneInfo(settings.tenant_timezone)), lang)


def _say(lead: Lead, es: str, pt: str) -> str:
    """A message to the client, in the language they write in."""
    return pt if lead.language == "pt" else es


async def agent_notification(session: AsyncSession, visit_id: UUID) -> AgentNotice | None:
    loaded = await _load(session, visit_id)
    if loaded is None:
        return None
    visit, prop, lead, agent = loaded
    if not agent.telegram_user_id:
        return None  # agent has not connected Telegram; the calendar event and the handoff remain
    rescheduled = f" (horario elegido de nuevo por el cliente, vuelta {visit.reschedule_count})" if visit.reschedule_count else ""
    text = (f"Nueva visita POR CONFIRMAR{rescheduled}\n"
            f"Propiedad: {prop.reference_code} · {prop.title}\n"
            f"Cliente: {lead.name or 'sin nombre'}\n"
            f"Cuándo: {_when(visit)}\n\n"
            "Coordiná con el propietario y confirmá cuando esté todo listo.")
    buttons = [("✅ Confirmar visita", f"{CONFIRM_PREFIX}{visit.id}")]
    if visit.reschedule_count < MAX_RESCHEDULES:
        buttons.append(("🕒 Otro horario", f"{RESCHEDULE_PREFIX}{visit.id}"))
    buttons.append(("📞 Contactar al cliente", f"{CONTACT_PREFIX}{visit.id}"))
    return AgentNotice(agent.telegram_user_id, text, buttons)


async def confirm_visit(session: AsyncSession, calendar: Calendar | None, visit_id: UUID, pressed_by: str) -> ConfirmOutcome:
    loaded = await _load(session, visit_id)
    if loaded is None:
        return ConfirmOutcome("not_found", "No encontré esa visita.")
    visit, prop, lead, agent = loaded
    if agent.telegram_user_id != pressed_by:
        return ConfirmOutcome("forbidden", "Solo el asesor de esta visita puede confirmarla.")
    if visit.status == "confirmada":
        return ConfirmOutcome("already", "Esta visita ya estaba confirmada.")
    if visit.status != "solicitada":
        return ConfirmOutcome("already", f"Esta visita está {visit.status}; no se puede confirmar.")

    summary = f"Visita {prop.reference_code} · {lead.name or 'cliente'}"
    if calendar and agent.calendar_id and visit.calendar_event_id:
        try:
            await calendar.confirm_event(agent.calendar_id, visit.calendar_event_id, summary)
        except CalendarError:
            logger.exception("Could not confirm calendar event for visit %s", visit.id)
            return ConfirmOutcome("calendar_error", "No pude actualizar el calendario. Probá de nuevo en un momento.")

    session.add(VisitStatusHistory(visit_id=visit.id, from_status=visit.status, to_status="confirmada", actor=f"agent:{agent.id}"))
    visit.status, visit.version = "confirmada", visit.version + 1
    handoffs = await session.scalars(select(Handoff).where(Handoff.lead_id == lead.id, Handoff.reason == "coordinar_visita",
                                                           Handoff.status == "open"))
    for handoff in handoffs:
        handoff.status, handoff.resolved_at = "resolved", datetime.now(UTC)
    await session.commit()

    when = _when(visit)
    client_when = _when(visit, lead.language)
    client_text = _say(lead,
                       f"¡Listo! Tu visita a {prop.title} quedó CONFIRMADA para el {client_when}. "
                       f"{agent.name} te espera. Si necesitás cambiar el horario, escribime por acá.",
                       f"Pronto! Sua visita a {prop.title} está CONFIRMADA para {client_when}. "
                       f"{agent.name} te espera. Se precisar mudar o horário, me escreva por aqui.")
    agent_text = (f"✅ Visita CONFIRMADA\nPropiedad: {prop.reference_code} · {prop.title}\n"
                  f"Cliente: {lead.name or 'sin nombre'}\nCuándo: {when}\nYa le avisé al cliente.")
    return ConfirmOutcome("confirmed", "Visita confirmada ✅", agent_text, lead.telegram_user_id, client_text)


@dataclass(frozen=True)
class ButtonOutcome:
    """What the bot must do after a button press. Plain data, so the logic can be tested without Telegram."""

    status: str
    toast: str
    presser_text: str | None = None                      # replaces the message whose button was pressed
    client_chat: str | None = None
    client_text: str | None = None
    client_buttons: list[tuple[str, str]] = field(default_factory=list)
    ask_client_contact: bool = False                     # show Telegram's "share my number" button
    agent_chat: str | None = None
    agent_text: str | None = None
    agent_buttons: list[tuple[str, str]] = field(default_factory=list)
    notify_agent_visit: UUID | None = None               # send the agent a fresh confirm request for this visit
    handover: tuple[str, str] | None = None              # (client chat, agent chat): the agent takes over
    end_handover: str | None = None                      # client chat handed back to the bot
    awaiting_contact: tuple[str, str] | None = None      # (client chat, visit id) waiting for the shared number
    client_language: str = "es"                          # what the client reads (texts above are already in it)


def _slot_buttons(visit: Visit, slots: list[datetime], lang: str = "es") -> list[tuple[str, str]]:
    return [(human(slot, lang), f"{SLOT_PREFIX}{visit.id}:{int(slot.timestamp() // 60)}") for slot in slots]


async def ask_reschedule(session: AsyncSession, scheduler: VisitScheduler, visit_id: UUID, pressed_by: str,
                         now: datetime | None = None) -> ButtonOutcome:
    loaded = await _load(session, visit_id)
    if loaded is None:
        return ButtonOutcome("not_found", "No encontré esa visita.")
    visit, prop, lead, agent = loaded
    if agent.telegram_user_id != pressed_by:
        return ButtonOutcome("forbidden", "Solo el asesor de esta visita puede cambiarla.")
    if visit.status != "solicitada":
        return ButtonOutcome("already", f"Esta visita está {visit.status}.")
    if visit.reschedule_count >= MAX_RESCHEDULES:
        return ButtonOutcome("limit", "Ya se cambió el horario 2 veces: usá 📞 Contactar al cliente.")
    now = (now or datetime.now(scheduler.tz)).astimezone(scheduler.tz)
    slots = await scheduler.free_slots(session, agent, now + scheduler.notice, now)
    who = lead.name or "el cliente"
    if not slots:
        return ButtonOutcome("no_slots", "No hay horarios libres en los próximos días.",
                             presser_text=f"🕒 No encontré horarios libres en tu agenda para {prop.reference_code}. Usá 📞 Contactar al cliente.")
    return ButtonOutcome(
        "asked", "Le pedí otro horario al cliente.",
        presser_text=f"🕒 Le pedí a {who} que elija otro horario para {prop.reference_code}. Te aviso cuando elija.",
        client_chat=lead.telegram_user_id,
        client_text=_say(lead, f"El asesor no puede el {_when(visit, 'es')}. Elegí otro horario para visitar {prop.title}:",
                         f"O corretor não pode {_when(visit, 'pt')}. Escolha outro horário para visitar {prop.title}:"),
        client_buttons=_slot_buttons(visit, slots, lead.language), client_language=lead.language)


async def choose_slot(session: AsyncSession, scheduler: VisitScheduler, calendar: Calendar | None, visit_id: UUID,
                      epoch_minutes: int, pressed_by: str, now: datetime | None = None) -> ButtonOutcome:
    loaded = await _load(session, visit_id)
    if loaded is None:
        return ButtonOutcome("not_found", "No encontré esa visita.")
    visit, _, lead, agent = loaded
    if lead.telegram_user_id != pressed_by:
        return ButtonOutcome("forbidden", "Este horario no es para vos.")
    if visit.status != "solicitada":
        return ButtonOutcome("already", _say(lead, f"Esta visita ya está {visit.status}.", f"Esta visita já está {visit.status}."))
    now = (now or datetime.now(scheduler.tz)).astimezone(scheduler.tz)
    start = datetime.fromtimestamp(epoch_minutes * 60, tz=scheduler.tz)
    end = start + scheduler.duration
    if start < now + scheduler.notice or not scheduler.within_hours(start) or await scheduler.taken(session, agent, start, end):
        slots = await scheduler.free_slots(session, agent, now + scheduler.notice, now)
        return ButtonOutcome("taken", _say(lead, "Ese horario ya no está libre.", "Esse horário não está mais livre."),
                             presser_text=_say(lead, "Ese horario ya no está libre. Elegí otro:",
                                               "Esse horário não está mais livre. Escolha outro:"),
                             client_chat=lead.telegram_user_id,
                             client_text=_say(lead, "Elegí otro horario:", "Escolha outro horário:"),
                             client_buttons=_slot_buttons(visit, slots, lead.language), client_language=lead.language)
    if calendar and agent.calendar_id and visit.calendar_event_id:
        try:
            await calendar.move_event(agent.calendar_id, visit.calendar_event_id, start=start, end=end, timezone=str(scheduler.tz))
        except CalendarError:
            logger.exception("Could not move calendar event for visit %s", visit.id)
            return ButtonOutcome("calendar_error", _say(lead, "No pude cambiar el horario. Probá de nuevo en un momento.",
                                                        "Não consegui mudar o horário. Tente de novo daqui a pouco."))
    session.add(VisitStatusHistory(visit_id=visit.id, from_status=visit.status, to_status=visit.status, actor=f"lead:{lead.id}"))
    visit.starts_at, visit.ends_at = start, end
    visit.reschedule_count, visit.version = visit.reschedule_count + 1, visit.version + 1
    await session.commit()
    return ButtonOutcome("moved", _say(lead, "Horario elegido.", "Horário escolhido."),
                         presser_text=_say(lead, f"Elegiste el {human(start, 'es')}. Le pido al asesor que lo confirme y te aviso.",
                                           f"Você escolheu {human(start, 'pt')}. Vou pedir ao corretor para confirmar e te aviso."),
                         notify_agent_visit=visit.id)


async def contact_client(session: AsyncSession, visit_id: UUID, pressed_by: str) -> ButtonOutcome:
    loaded = await _load(session, visit_id)
    if loaded is None:
        return ButtonOutcome("not_found", "No encontré esa visita.")
    visit, prop, lead, agent = loaded
    if agent.telegram_user_id != pressed_by:
        return ButtonOutcome("forbidden", "Solo el asesor de esta visita puede pedir el contacto.")
    if lead.phone:
        return replace(_hand_over(visit, prop, lead, agent, lead.phone), presser_text="📞 Te mandé el contacto abajo.")
    return ButtonOutcome(
        "asked", "Le pedí el número al cliente.",
        presser_text=f"📞 Le pedí el número a {lead.name or 'el cliente'} para {prop.reference_code}. Te lo paso apenas lo comparta.",
        client_chat=lead.telegram_user_id, ask_client_contact=True,
        client_text=_say(lead, f"{agent.name}, tu asesor, quiere coordinar la visita a {prop.title} con vos directamente. "
                               "¿Le compartís tu número? Tocá el botón de abajo (solo se lo paso a tu asesor).",
                         f"{agent.name}, seu corretor, quer combinar a visita a {prop.title} diretamente com você. "
                         "Pode compartilhar seu número? Toque no botão abaixo (só passo para o seu corretor)."),
        awaiting_contact=(lead.telegram_user_id, str(visit.id)), client_language=lead.language)


async def contact_shared(session: AsyncSession, visit_id: UUID, client_user: str, phone: str) -> ButtonOutcome:
    loaded = await _load(session, visit_id)
    if loaded is None:
        return ButtonOutcome("not_found", "")
    visit, prop, lead, agent = loaded
    if lead.telegram_user_id != client_user:
        return ButtonOutcome("forbidden", "")
    taken = await session.scalar(select(Lead.id).where(Lead.tenant_id == lead.tenant_id, Lead.phone == phone, Lead.id != lead.id))
    if not taken:
        lead.phone = phone  # the client chose to share it, for this purpose
        await session.commit()
    return _hand_over(visit, prop, lead, agent, phone)


def _hand_over(visit: Visit, prop: Property, lead: Lead, agent: Agent, phone: str) -> ButtonOutcome:
    name = lead.name or "el cliente"
    return ButtonOutcome(
        "handed_over", "Contacto enviado.",
        client_chat=lead.telegram_user_id,
        client_text=_say(lead, f"Gracias. {agent.name} te va a escribir para coordinar la visita a {prop.title}.",
                         f"Obrigado. {agent.name} vai te escrever para combinar a visita a {prop.title}."),
        client_language=lead.language,
        agent_chat=agent.telegram_user_id,
        agent_text=(f"📞 Contacto de {name}: {phone}\nVisita: {prop.reference_code} · {_when(visit)}\n\n"
                    "Mientras lo atendés vos, el bot no le responde: si le escribe al bot, el mensaje te llega acá. "
                    "Cuando terminen, tocá el botón."),
        agent_buttons=[("✅ Confirmar visita", f"{CONFIRM_PREFIX}{visit.id}"), ("🤖 Devolver al bot", f"{RELEASE_PREFIX}{visit.id}")],
        handover=(lead.telegram_user_id, agent.telegram_user_id))


async def release_to_bot(session: AsyncSession, visit_id: UUID, pressed_by: str) -> ButtonOutcome:
    loaded = await _load(session, visit_id)
    if loaded is None:
        return ButtonOutcome("not_found", "No encontré esa visita.")
    _, _, lead, agent = loaded
    if agent.telegram_user_id != pressed_by:
        return ButtonOutcome("forbidden", "Solo el asesor de esta visita puede hacer esto.")
    return ButtonOutcome("released", "El bot vuelve a atender.", presser_text=f"🤖 El bot vuelve a atender a {lead.name or 'el cliente'}.",
                         end_handover=lead.telegram_user_id)


@dataclass(frozen=True)
class Reminder:
    chat_id: str
    text: str


async def due_reminders(session: AsyncSession, now: datetime | None = None) -> list[Reminder]:
    """Visits starting within 24 h that were not reminded yet. Marks them as reminded."""
    now = now or datetime.now(UTC)
    visits = list(await session.scalars(select(Visit).where(
        Visit.status.in_(("confirmada", "solicitada")), Visit.reminder_sent_at.is_(None),
        Visit.starts_at > now, Visit.starts_at <= now + timedelta(hours=24))))
    reminders: list[Reminder] = []
    for visit in visits:
        _, prop, lead, agent = await _load(session, visit.id)
        when = _when(visit)
        if visit.status == "confirmada":
            if lead.telegram_user_id:
                client_when = _when(visit, lead.language)
                reminders.append(Reminder(lead.telegram_user_id, _say(
                    lead, f"Recordatorio: tu visita a {prop.title} es el {client_when}. {agent.name} te espera. "
                          "Si no podés ir, avisame por acá.",
                    f"Lembrete: sua visita a {prop.title} é {client_when}. {agent.name} te espera. "
                    "Se não puder ir, me avise por aqui.")))
            if agent.telegram_user_id:
                reminders.append(Reminder(agent.telegram_user_id, f"Recordatorio: visita {prop.reference_code} con "
                                                                  f"{lead.name or 'cliente'} el {when}."))
        elif agent.telegram_user_id:
            reminders.append(Reminder(agent.telegram_user_id, f"Atención: la visita {prop.reference_code} con {lead.name or 'cliente'} "
                                                              f"es el {when} y todavía NO está confirmada."))
        visit.reminder_sent_at = now
    await session.commit()
    return reminders
