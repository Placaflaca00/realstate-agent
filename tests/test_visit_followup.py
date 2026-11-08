from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.channels.telegram import parse_update
from app.models import Agent, Lead, Property, Visit
from app.services.handover import Handover
from app.services.scheduling import VisitScheduler
from app.services.visits import (
    MAX_RESCHEDULES,
    SLOT_PREFIX,
    agent_notification,
    ask_reschedule,
    choose_slot,
    contact_client,
    contact_shared,
    due_reminders,
    release_to_bot,
)
from app.workers.telegram_bot import parse_button

TZ = ZoneInfo("America/Asuncion")
NOW = datetime(2026, 10, 4, 10, 0, tzinfo=TZ)  # Sunday


class FakeCalendar:
    def __init__(self, busy=()):
        self.busy_intervals, self.moved = list(busy), []

    async def busy(self, calendar_id, start, end):
        return [(s, e) for s, e in self.busy_intervals if s < end and start < e]

    async def move_event(self, calendar_id, event_id, *, start, end, timezone):
        self.moved.append((event_id, start))

    async def confirm_event(self, calendar_id, event_id, summary):
        pass


async def setup(session, tenant, *, phone=None, starts=datetime(2026, 10, 7, 16, 0, tzinfo=TZ), status="solicitada"):
    agent = Agent(tenant_id=tenant.id, name="Asesor Demo", email="a@x.com", telegram_user_id="111", calendar_id="a@x.com")
    session.add(agent)
    await session.flush()
    prop = Property(tenant_id=tenant.id, reference_code="DEMO-001", slug="d1", title="Casa con vista al lago", operation="venta",
                    property_type="casa", price=1, city="San Bernardino", status="disponible", listing_agent_id=agent.id)
    lead = Lead(tenant_id=tenant.id, telegram_user_id="222", name="Moha", phone=phone)
    session.add_all([prop, lead])
    await session.flush()
    visit = Visit(tenant_id=tenant.id, property_id=prop.id, lead_id=lead.id, agent_id=agent.id, starts_at=starts,
                  ends_at=starts + timedelta(minutes=45), status=status, calendar_event_id="evt1")
    session.add(visit)
    await session.commit()
    return visit, lead


# ---------- 🕒 Otro horario ----------

async def test_agent_asks_for_another_time_and_client_gets_three_slot_buttons(session, tenant):
    visit, _ = await setup(session, tenant)
    scheduler = VisitScheduler(FakeCalendar())

    outcome = await ask_reschedule(session, scheduler, visit.id, pressed_by="111", now=NOW)

    assert outcome.status == "asked" and outcome.client_chat == "222"
    assert outcome.client_text.startswith("El asesor no puede el miércoles 07/10 a las 16:00")
    assert [label for label, _ in outcome.client_buttons] == ["lunes 05/10 a las 09:00", "lunes 05/10 a las 10:00", "lunes 05/10 a las 11:00"]
    assert all(data.startswith(f"{SLOT_PREFIX}{visit.id}:") and len(data) <= 64 for _, data in outcome.client_buttons)
    assert (await ask_reschedule(session, scheduler, visit.id, pressed_by="222", now=NOW)).status == "forbidden"


async def test_client_picks_a_slot_the_visit_moves_and_the_agent_is_asked_again(session, tenant):
    visit, _ = await setup(session, tenant)
    calendar = FakeCalendar()
    scheduler = VisitScheduler(calendar)
    slot = datetime(2026, 10, 5, 14, 0, tzinfo=TZ)

    outcome = await choose_slot(session, scheduler, calendar, visit.id, int(slot.timestamp() // 60), pressed_by="222", now=NOW)

    assert outcome.status == "moved" and outcome.notify_agent_visit == visit.id
    assert calendar.moved == [("evt1", slot)]
    await session.refresh(visit)
    assert (visit.starts_at, visit.reschedule_count, visit.status) == (slot, 1, "solicitada")
    notice = await agent_notification(session, visit.id)
    assert "vuelta 1" in notice.text and "lunes 05/10 a las 14:00" in notice.text


async def test_someone_else_cannot_pick_and_a_taken_slot_offers_fresh_ones(session, tenant):
    visit, _ = await setup(session, tenant)
    slot = datetime(2026, 10, 5, 14, 0, tzinfo=TZ)
    calendar = FakeCalendar(busy=[(slot, slot + timedelta(hours=1))])
    scheduler = VisitScheduler(calendar)
    minutes = int(slot.timestamp() // 60)

    assert (await choose_slot(session, scheduler, calendar, visit.id, minutes, pressed_by="999", now=NOW)).status == "forbidden"
    taken = await choose_slot(session, scheduler, calendar, visit.id, minutes, pressed_by="222", now=NOW)
    assert taken.status == "taken" and calendar.moved == []
    assert "lunes 05/10 a las 14:00" not in [label for label, _ in taken.client_buttons]


async def test_after_two_reschedules_only_confirm_and_contact_remain(session, tenant):
    visit, _ = await setup(session, tenant)
    visit.reschedule_count = MAX_RESCHEDULES
    await session.commit()

    notice = await agent_notification(session, visit.id)
    assert [label for label, _ in notice.buttons] == ["✅ Confirmar visita", "📞 Contactar al cliente"]
    assert (await ask_reschedule(session, VisitScheduler(FakeCalendar()), visit.id, "111", now=NOW)).status == "limit"


# ---------- 📞 Contactar al cliente ----------

async def test_contact_asks_the_client_for_consent_when_there_is_no_number(session, tenant):
    visit, _ = await setup(session, tenant)

    outcome = await contact_client(session, visit.id, pressed_by="111")

    assert outcome.status == "asked" and outcome.ask_client_contact and outcome.client_chat == "222"
    assert outcome.awaiting_contact == ("222", str(visit.id)) and outcome.handover is None
    assert (await contact_client(session, visit.id, pressed_by="222")).status == "forbidden"


async def test_shared_number_goes_to_the_agent_and_the_agent_takes_over(session, tenant):
    visit, lead = await setup(session, tenant)

    assert (await contact_shared(session, visit.id, "999", "+595981000000")).status == "forbidden"
    outcome = await contact_shared(session, visit.id, "222", "+595981000000")

    await session.refresh(lead)
    assert lead.phone == "+595981000000"
    assert outcome.status == "handed_over" and outcome.handover == ("222", "111")
    assert "+595981000000" in outcome.agent_text
    assert outcome.agent_buttons == [("✅ Confirmar visita", f"vc:{visit.id}"), ("🤖 Devolver al bot", f"hb:{visit.id}")]


async def test_known_number_is_handed_over_directly_and_released_later(session, tenant):
    visit, _ = await setup(session, tenant, phone="+595982111111")

    outcome = await contact_client(session, visit.id, pressed_by="111")
    released = await release_to_bot(session, visit.id, pressed_by="111")

    assert outcome.status == "handed_over" and "+595982111111" in outcome.agent_text and not outcome.ask_client_contact
    assert released.end_handover == "222"


async def test_handover_state_in_redis(redis):
    handover = Handover(redis, ttl_seconds=60)
    await handover.start("telegram", "222", "111")
    assert await handover.agent_for("telegram", "222") == "111"
    assert [await handover.first_forward("telegram", "222") for _ in range(2)] == [True, False]
    await handover.end("telegram", "222")
    assert await handover.agent_for("telegram", "222") is None

    await handover.await_contact("telegram", "222", "visit-1")
    assert await handover.pop_awaited_contact("telegram", "222") == "visit-1"
    assert await handover.pop_awaited_contact("telegram", "222") is None


def test_only_the_senders_own_number_is_accepted():
    def update(contact_user):
        return {"update_id": 1, "message": {"message_id": 1, "chat": {"id": 222, "type": "private"}, "from": {"id": 222},
                                            "contact": {"phone_number": "+595981000000", "user_id": contact_user}}}
    assert parse_update(update(222)).contact_phone == "+595981000000"
    assert parse_update(update(333)).contact_phone is None  # a forwarded contact card


def test_button_data_parsing():
    visit_id = "0b3a6f7e-1111-4222-8333-944455556666"
    assert parse_button(f"vc:{visit_id}")[0] == "vc:"
    assert parse_button(f"vt:{visit_id}:29321040")[2] == 29321040
    assert parse_button("vc:not-a-uuid") is None


# ---------- Reminders ----------

async def test_day_before_reminders_go_out_once(session, tenant):
    await setup(session, tenant, starts=datetime(2026, 10, 5, 9, 0, tzinfo=TZ), status="confirmada")
    now = datetime(2026, 10, 4, 12, 0, tzinfo=TZ).astimezone(UTC)  # 21 h before

    first = await due_reminders(session, now)
    second = await due_reminders(session, now + timedelta(minutes=5))

    assert sorted(r.chat_id for r in first) == ["111", "222"]
    assert any("Recordatorio: tu visita a Casa con vista al lago es el lunes 05/10 a las 09:00" in r.text for r in first)
    assert second == []
    assert (await session.scalar(select(Visit))).reminder_sent_at is not None


async def test_unconfirmed_visit_only_nudges_the_agent_and_far_visits_wait(session, tenant):
    await setup(session, tenant, starts=datetime(2026, 10, 5, 9, 0, tzinfo=TZ), status="solicitada")
    far_now = datetime(2026, 10, 3, 12, 0, tzinfo=TZ).astimezone(UTC)  # 45 h before
    assert await due_reminders(session, far_now) == []

    reminders = await due_reminders(session, far_now + timedelta(hours=24))
    assert [r.chat_id for r in reminders] == ["111"] and "NO está confirmada" in reminders[0].text
