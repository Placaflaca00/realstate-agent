import json
from datetime import datetime, timedelta
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select
from test_conversation import first_reply

from app.dialogue import replies
from app.models import Agent, Handoff, Lead, Property, Visit
from app.services.conversation import ConversationService
from app.services.google_calendar import CalendarError, CalendarEvent, GoogleCalendarClient
from app.services.history import ConversationHistory
from app.services.scheduling import VisitScheduler

TZ = ZoneInfo("America/Asuncion")
SUNDAY_10AM = datetime(2026, 10, 4, 10, 0, tzinfo=TZ)
AGENT_CALENDAR = "asesor@example.com"


# ---------- Google Calendar client ----------

@pytest.fixture(scope="module")
def key_pair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    return pem, private.public_key()


def calendar_client(key_pair, handler) -> tuple[GoogleCalendarClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request):
        seen.append(request)
        return handler(request)

    credentials = {"client_email": "bot@proj.iam.gserviceaccount.com", "private_key": key_pair[0],
                   "token_uri": "https://oauth2.googleapis.com/token"}
    return GoogleCalendarClient(credentials, http=httpx.AsyncClient(transport=httpx.MockTransport(record))), seen


def google(request: httpx.Request) -> httpx.Response:
    if request.url.host == "oauth2.googleapis.com":
        return httpx.Response(200, json={"access_token": "ya29.test", "expires_in": 3600})
    if request.url.path.endswith("/freeBusy"):
        return httpx.Response(200, json={"calendars": {AGENT_CALENDAR: {"busy": [
            {"start": "2026-10-10T13:00:00Z", "end": "2026-10-10T14:00:00Z"}]}}})
    return httpx.Response(200, json={"id": "evt123", "htmlLink": "https://calendar.google.com/event?eid=x"})


async def test_service_account_token_is_signed_and_reused(key_pair):
    client, seen = calendar_client(key_pair, google)

    await client.busy(AGENT_CALENDAR, SUNDAY_10AM, SUNDAY_10AM + timedelta(days=1))
    await client.busy(AGENT_CALENDAR, SUNDAY_10AM, SUNDAY_10AM + timedelta(days=1))

    token_requests = [r for r in seen if r.url.host == "oauth2.googleapis.com"]
    assert len(token_requests) == 1
    assertion = parse_qs(token_requests[0].content.decode())["assertion"][0]
    claims = jwt.decode(assertion, key_pair[1], algorithms=["RS256"], audience="https://oauth2.googleapis.com/token")
    assert claims["iss"] == "bot@proj.iam.gserviceaccount.com" and claims["scope"].endswith("/auth/calendar")
    assert seen[-1].headers["Authorization"] == "Bearer ya29.test"


async def test_busy_and_event_creation(key_pair):
    client, seen = calendar_client(key_pair, google)

    busy = await client.busy(AGENT_CALENDAR, SUNDAY_10AM, SUNDAY_10AM + timedelta(days=7))
    event = await client.create_event(AGENT_CALENDAR, summary="Visita", description="d", start=SUNDAY_10AM,
                                      end=SUNDAY_10AM + timedelta(minutes=45), timezone="America/Asuncion")

    assert busy == [(datetime(2026, 10, 10, 13, tzinfo=ZoneInfo("UTC")), datetime(2026, 10, 10, 14, tzinfo=ZoneInfo("UTC")))]
    assert event == CalendarEvent("evt123", "https://calendar.google.com/event?eid=x")
    created = seen[-1]
    assert created.url.raw_path.decode().endswith("/calendars/asesor%40example.com/events")
    assert json.loads(created.content)["status"] == "tentative"


async def test_calendar_not_shared_is_an_error(key_pair):
    def not_shared(request):
        if request.url.host == "oauth2.googleapis.com":
            return google(request)
        return httpx.Response(200, json={"calendars": {AGENT_CALENDAR: {"errors": [{"reason": "notFound"}]}}})

    client, _ = calendar_client(key_pair, not_shared)
    with pytest.raises(CalendarError, match="not accessible"):
        await client.busy(AGENT_CALENDAR, SUNDAY_10AM, SUNDAY_10AM + timedelta(days=1))


# ---------- Scheduler ----------

class FakeCalendar:
    def __init__(self, busy=()):
        self.busy_intervals = list(busy)
        self.created: list[dict] = []

    async def busy(self, calendar_id, start, end):
        return [(s, e) for s, e in self.busy_intervals if s < end and start < e]

    async def create_event(self, calendar_id, **event):
        self.created.append({"calendar_id": calendar_id, **event})
        return CalendarEvent(f"evt{len(self.created)}", "")


async def setup(session, tenant, calendar_id=AGENT_CALENDAR):
    agent = Agent(tenant_id=tenant.id, name="Ana", email="ana@x.com", calendar_id=calendar_id)
    session.add(agent)
    await session.flush()
    prop = Property(tenant_id=tenant.id, reference_code="DEMO-001", slug="d1", title="Casa", operation="venta",
                    property_type="casa", price=1, city="San Bernardino", status="disponible", listing_agent_id=agent.id)
    lead = Lead(tenant_id=tenant.id, telegram_user_id="5", name="Moha")
    session.add_all([prop, lead])
    await session.flush()
    return agent, prop, lead


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=TZ)


async def test_free_slot_is_pre_booked(session, tenant):
    agent, prop, lead = await setup(session, tenant)
    calendar = FakeCalendar()

    result = await VisitScheduler(calendar).schedule(session, tenant.id, lead, prop, "2026-10-10T10:00", now=SUNDAY_10AM)

    assert result.status == "reservada"
    assert result.for_ai()["horario_pedido"] == "sábado 10/10 a las 10:00"
    (event,) = calendar.created
    assert event["calendar_id"] == AGENT_CALENDAR and event["summary"].startswith("POR CONFIRMAR · Visita DEMO-001")
    visit = await session.scalar(select(Visit))
    assert (visit.status, visit.calendar_event_id, visit.agent_id) == ("solicitada", "evt1", agent.id)


async def test_taken_slot_offers_the_next_free_ones(session, tenant):
    _, prop, lead = await setup(session, tenant)
    calendar = FakeCalendar(busy=[(at(10, 10), at(10, 11)), (at(10, 11), at(10, 12))])

    result = await VisitScheduler(calendar).schedule(session, tenant.id, lead, prop, "2026-10-10T10:00", now=SUNDAY_10AM)

    assert result.status == "ocupado" and calendar.created == []
    assert result.alternatives[:2] == [at(10, 12), at(10, 13)]


async def test_sunday_and_late_requests_are_outside_working_hours(session, tenant):
    _, prop, lead = await setup(session, tenant)
    scheduler = VisitScheduler(FakeCalendar())

    sunday = await scheduler.schedule(session, tenant.id, lead, prop, "2026-10-11T10:00", now=SUNDAY_10AM)
    late = await scheduler.schedule(session, tenant.id, lead, prop, "2026-10-09T17:30", now=SUNDAY_10AM)

    assert sunday.status == late.status == "fuera_de_horario"
    assert sunday.alternatives[0] == at(12, 9)  # Monday 9:00


async def test_too_soon_and_no_time_offer_slots_respecting_notice(session, tenant):
    _, prop, lead = await setup(session, tenant)
    scheduler = VisitScheduler(FakeCalendar())

    soon = await scheduler.schedule(session, tenant.id, lead, prop, "2026-10-05T09:00", now=at(5, 8))
    no_time = await scheduler.schedule(session, tenant.id, lead, prop, None, now=SUNDAY_10AM)

    assert soon.status == "muy_pronto" and soon.alternatives[0] == at(5, 11)
    assert no_time.status == "sin_horario" and no_time.alternatives == [at(5, 9), at(5, 10), at(5, 11)]


async def test_existing_visit_in_the_database_blocks_the_slot(session, tenant):
    agent, prop, lead = await setup(session, tenant)
    session.add(Visit(tenant_id=tenant.id, property_id=prop.id, lead_id=lead.id, agent_id=agent.id,
                      starts_at=at(10, 10), ends_at=at(10, 10, 45)))
    await session.flush()

    result = await VisitScheduler(FakeCalendar()).schedule(session, tenant.id, lead, prop, "2026-10-10T10:00", now=SUNDAY_10AM)

    assert result.status == "ocupado"


async def test_without_a_connected_calendar_there_is_no_agenda(session, tenant):
    _, prop, lead = await setup(session, tenant, calendar_id=None)
    result = await VisitScheduler(FakeCalendar()).schedule(session, tenant.id, lead, prop, "2026-10-10T10:00", now=SUNDAY_10AM)
    assert result.status == "sin_agenda"


# ---------- Conversation ----------

class ScriptedLLM:
    def __init__(self, *forms):
        self.forms, self.calls = list(forms), []

    async def structured(self, system, context, history, schema):
        self.calls.append(context)
        return schema.model_validate(self.forms.pop(0))


def chat_service(llm, maps, redis, calendar=None) -> ConversationService:
    return ConversationService(llm, maps, ConversationHistory(redis), reword=False,
                               scheduler=VisitScheduler(calendar) if calendar else None)


async def say(service, session, tenant, text, number):
    return await service.handle(session, tenant, channel="telegram", conversation="5", user_ref="5", name="Moha",
                                texts=[text], provider_message_ids=[f"5:{number}"])


async def test_visit_request_in_chat_is_booked_and_the_agent_is_asked_to_confirm(session, tenant, maps, redis):
    await setup(session, tenant)
    await session.commit()
    calendar = FakeCalendar()
    llm = ScriptedLLM({"intent": "agendar_visita", "codigo": "DEMO-001", "horario": "2027-03-06T10:00"})

    result = await say(chat_service(llm, maps, redis, calendar), session, tenant, "quiero ver la DEMO-001 el sábado 6/3 a las 10", 1)

    assert result.plan == "visita_reservada"
    # A booked visit is a natural pause: the client is also asked, once, whether we may write later (RECOMMENDER.md).
    assert first_reply(result.reply, "Moha") == (
        "¡Listo! Te pre-reservé la visita a Casa (DEMO-001) para el sábado 06/03 a las 10:00. Un asesor te va a escribir "
        "para confirmarla. " + replies.ASK_RECOMMENDATIONS)
    assert result.booked_visit_id == (await session.scalar(select(Visit))).id  # the bot notifies the agent
    assert result.handoff_id is None  # the visit notification is the agent's message; no second one
    assert len(calendar.created) == 1
    handoff = await session.scalar(select(Handoff))
    assert handoff.reason == "coordinar_visita" and "PRE-RESERVADA" in handoff.summary
    assert (await session.scalar(select(Lead).where(Lead.telegram_user_id == "5"))).stage == "visita_agendada"


async def test_offered_times_are_kept_and_a_number_books_one(session, tenant, maps, redis):
    """Seen live: "voy a agendar para el martes" got "miro la agenda y te aviso" twice, and nothing happened."""
    await setup(session, tenant)
    await session.commit()
    calendar = FakeCalendar()
    llm = ScriptedLLM({"intent": "agendar_visita", "codigo": "DEMO-001"}, {"intent": "agendar_visita"})
    service = chat_service(llm, maps, redis, calendar)

    offered = await say(service, session, tenant, "quiero visitar la DEMO-001", 1)
    again = await say(service, session, tenant, "a qué hora?", 2)
    booked = await say(service, session, tenant, "2", 3)  # a plain number needs no AI

    assert offered.plan == "elegir_horario" and "1. " in offered.reply and "3. " in offered.reply
    slots = [line.split(". ", 1)[1] for line in offered.reply.splitlines() if line[:2] in {"1.", "2.", "3."}]
    assert again.plan == "elegir_horario" and all(slot in again.reply for slot in slots)  # the same times, not new ones
    assert booked.plan == "visita_reservada" and slots[1] in booked.reply
    assert len(llm.calls) == 2 and len(calendar.created) == 1


async def test_without_a_calendar_an_agent_coordinates_and_is_told(session, tenant, maps, redis):
    await setup(session, tenant)
    await session.commit()
    llm = ScriptedLLM({"intent": "agendar_visita", "codigo": "DEMO-001", "horario": "2027-03-06T17:00"})

    result = await say(chat_service(llm, maps, redis), session, tenant, "quiero verla el sábado 6/3 a las 17", 1)

    assert result.plan == "visita_a_coordinar" and "(preferís el sábado 06/03 a las 17:00)" in result.reply
    handoff = await session.get(Handoff, result.handoff_id)  # notified: nobody else would tell the agent
    assert handoff.reason == "coordinar_visita" and "17:00" in handoff.summary and handoff.property_id is not None


async def test_asking_the_time_again_with_the_listing_code_keeps_the_same_times(session, tenant, maps, redis):
    """Seen in testing: the AI repeated the listing code with "¿a qué hora?", and new times were offered."""
    await setup(session, tenant)
    await session.commit()
    llm = ScriptedLLM({"intent": "agendar_visita", "codigo": "DEMO-001"}, {"intent": "agendar_visita", "codigo": "DEMO-001"})
    service = chat_service(llm, maps, redis, FakeCalendar())

    offered = await say(service, session, tenant, "quiero visitar la DEMO-001", 1)
    again = await say(service, session, tenant, "a qué hora?", 2)

    slots = [line.split(". ", 1)[1] for line in offered.reply.splitlines() if line[:2] in {"1.", "2.", "3."}]
    assert all(slot in again.reply for slot in slots)
