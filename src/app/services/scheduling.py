"""Turns "el sábado a las 10" into a pre-booked visit in the agent's Google Calendar, or real alternatives."""
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..core.language import language
from ..models import Agent, Lead, Property, Visit
from .google_calendar import CalendarError, CalendarEvent

logger = logging.getLogger(__name__)
WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
WEEKDAYS_PT = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")


class Calendar(Protocol):
    async def busy(self, calendar_id: str, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]: ...
    async def create_event(self, calendar_id: str, *, summary: str, description: str, start: datetime, end: datetime,
                           timezone: str) -> CalendarEvent: ...
    async def confirm_event(self, calendar_id: str, event_id: str, summary: str) -> None: ...
    async def move_event(self, calendar_id: str, event_id: str, *, start: datetime, end: datetime, timezone: str) -> None: ...


@dataclass
class ScheduleResult:
    status: str  # reservada | ocupado | fuera_de_horario | muy_pronto | sin_horario | sin_agenda | error_agenda
    requested: datetime | None = None
    alternatives: list[datetime] = field(default_factory=list)
    visit: Visit | None = None

    def for_ai(self) -> dict:
        return {"estado": self.status,
                "horario_pedido": human(self.requested) if self.requested else None,
                "horarios_disponibles": [human(slot) for slot in self.alternatives]}


def human(moment: datetime, lang: str | None = None) -> str:
    """"sábado 17/10 a las 10:00" in the conversation's language (`lang` forces one: agents read Spanish)."""
    if (lang or language()) == "pt":
        return f"{WEEKDAYS_PT[moment.weekday()]} {moment:%d/%m} às {moment:%H:%M}"
    return f"{WEEKDAYS[moment.weekday()]} {moment:%d/%m} a las {moment:%H:%M}"


class VisitScheduler:
    def __init__(self, calendar: Calendar, timezone: str = settings.tenant_timezone,
                 duration_minutes: int = settings.visit_default_minutes, start_hour: int = settings.visit_start_hour,
                 end_hour: int = settings.visit_end_hour, weekdays: str = settings.visit_weekdays,
                 min_notice_hours: int = settings.visit_min_notice_hours):
        self.calendar, self.tz = calendar, ZoneInfo(timezone)
        self.duration = timedelta(minutes=duration_minutes)
        self.start_hour, self.end_hour = start_hour, end_hour
        self.weekdays = {int(day) for day in weekdays.split(",") if day.strip()}
        self.notice = timedelta(hours=min_notice_hours)

    def parse(self, value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
        return moment.replace(tzinfo=self.tz) if moment.tzinfo is None else moment.astimezone(self.tz)

    def within_hours(self, start: datetime) -> bool:
        end = start + self.duration
        return (start.weekday() in self.weekdays and start.hour >= self.start_hour
                and (end.hour, end.minute) <= (self.end_hour, 0) and end.date() == start.date())

    async def schedule(self, session: AsyncSession, tenant_id, lead: Lead, prop: Property, requested_iso: str | None,
                       now: datetime | None = None, day: date | None = None) -> ScheduleResult:
        """`day` without a time ("el martes"): free times from that day on."""
        now = (now or datetime.now(self.tz)).astimezone(self.tz)
        agent = await pick_agent(session, tenant_id, prop)
        if agent is None:
            return ScheduleResult("sin_agenda")
        requested = self.parse(requested_iso)
        try:
            if requested is None:
                after = now + self.notice
                if day:
                    after = max(after, datetime.combine(day, time(self.start_hour), tzinfo=self.tz))
                return ScheduleResult("sin_horario", None, await self.free_slots(session, agent, after, now))
            if requested < now + self.notice:
                return ScheduleResult("muy_pronto", requested, await self.free_slots(session, agent, now + self.notice, now))
            if not self.within_hours(requested):
                return ScheduleResult("fuera_de_horario", requested, await self.free_slots(session, agent, requested, now))
            if await self.taken(session, agent, requested, requested + self.duration):
                return ScheduleResult("ocupado", requested, await self.free_slots(session, agent, requested, now))
            name = lead.name or "cliente"
            event = await self.calendar.create_event(
                agent.calendar_id, summary=f"POR CONFIRMAR · Visita {prop.reference_code} · {name}",
                description=(f"Visita pedida por el asistente.\nPropiedad: {prop.reference_code} - {prop.title}\n"
                             f"Referencia: {prop.location_reference or prop.city}\nCliente: {name} "
                             f"(Telegram {lead.telegram_user_id or '-'}, tel. {lead.phone or '-'})\n"
                             "Confirmá con el cliente y quitá 'POR CONFIRMAR' del título."),
                start=requested, end=requested + self.duration, timezone=str(self.tz))
        except CalendarError:
            logger.exception("Calendar unavailable for agent %s", agent.id)
            return ScheduleResult("error_agenda", requested)
        visit = Visit(tenant_id=tenant_id, property_id=prop.id, lead_id=lead.id, agent_id=agent.id, starts_at=requested,
                      ends_at=requested + self.duration, status="solicitada", calendar_event_id=event.id)
        session.add(visit)
        await session.flush()
        return ScheduleResult("reservada", requested, visit=visit)

    async def free_slots(self, session: AsyncSession, agent: Agent, after: datetime, now: datetime,
                         count: int = 3, days: int = 7) -> list[datetime]:
        earliest = max(after, now + self.notice)
        window_end = earliest + timedelta(days=days)
        busy = await self.calendar.busy(agent.calendar_id, earliest, window_end) + await visits_of(session, agent, earliest, window_end)
        slots: list[datetime] = []
        day = earliest.replace(hour=self.start_hour, minute=0, second=0, microsecond=0)
        while day < window_end and len(slots) < count:
            for hour in range(self.start_hour, self.end_hour):
                start = day.replace(hour=hour)
                end = start + self.duration
                if start >= earliest and self.within_hours(start) and not overlaps(start, end, busy):
                    slots.append(start)
                    if len(slots) == count:
                        break
            day += timedelta(days=1)
        return slots

    async def taken(self, session: AsyncSession, agent: Agent, start: datetime, end: datetime) -> bool:
        busy = await self.calendar.busy(agent.calendar_id, start, end) + await visits_of(session, agent, start, end)
        return overlaps(start, end, busy)


def overlaps(start: datetime, end: datetime, intervals: list[tuple[datetime, datetime]]) -> bool:
    return any(start < busy_end and busy_start < end for busy_start, busy_end in intervals)


async def visits_of(session: AsyncSession, agent: Agent, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    rows = await session.execute(select(Visit.starts_at, Visit.ends_at).where(
        Visit.agent_id == agent.id, Visit.status.notin_(("cancelada", "no_asistio")),
        Visit.starts_at < end, Visit.ends_at > start))
    return [(row.starts_at, row.ends_at) for row in rows]


async def pick_agent(session: AsyncSession, tenant_id, prop: Property) -> Agent | None:
    """The listing agent if their calendar is connected, otherwise any active agent with a calendar."""
    if prop.listing_agent_id:
        agent = await session.get(Agent, prop.listing_agent_id)
        if agent and agent.is_active and agent.calendar_id:
            return agent
    return await session.scalar(select(Agent).where(Agent.tenant_id == tenant_id, Agent.is_active.is_(True),
                                                    Agent.calendar_id.is_not(None)).order_by(Agent.created_at))
