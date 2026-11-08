import json
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select

from app.channels.telegram import TelegramClient, parse_callback
from app.models import Agent, Handoff, Lead, Property, Visit, VisitStatusHistory
from app.services.google_calendar import CalendarError
from app.services.visits import CONFIRM_PREFIX, agent_notification, confirm_visit


class FakeCalendar:
    def __init__(self, fail: bool = False):
        self.fail, self.confirmed = fail, []

    async def confirm_event(self, calendar_id, event_id, summary):
        if self.fail:
            raise CalendarError("boom")
        self.confirmed.append((calendar_id, event_id, summary))


async def pre_booked_visit(session, tenant, agent_telegram="111"):
    agent = Agent(tenant_id=tenant.id, name="Asesor Demo", email="a@x.com", telegram_user_id=agent_telegram, calendar_id="a@x.com")
    session.add(agent)
    await session.flush()
    prop = Property(tenant_id=tenant.id, reference_code="DEMO-001", slug="d1", title="Casa con vista al lago", operation="venta",
                    property_type="casa", price=1, city="San Bernardino", status="disponible", listing_agent_id=agent.id)
    lead = Lead(tenant_id=tenant.id, telegram_user_id="222", name="Moha")
    session.add_all([prop, lead])
    await session.flush()
    start = datetime(2026, 10, 7, 19, 0, tzinfo=UTC)  # 16:00 in Asunción
    visit = Visit(tenant_id=tenant.id, property_id=prop.id, lead_id=lead.id, agent_id=agent.id, starts_at=start,
                  ends_at=start + timedelta(minutes=45), status="solicitada", calendar_event_id="evt1")
    session.add_all([visit, Handoff(tenant_id=tenant.id, lead_id=lead.id, reason="coordinar_visita", summary="x")])
    await session.commit()
    return visit


async def test_agent_gets_a_notification_with_a_confirm_button(session, tenant):
    visit = await pre_booked_visit(session, tenant)
    notice = await agent_notification(session, visit.id)
    assert notice.chat_id == "111"
    assert "POR CONFIRMAR" in notice.text and "DEMO-001" in notice.text and "miércoles 07/10 a las 16:00" in notice.text
    assert notice.buttons == [("✅ Confirmar visita", f"{CONFIRM_PREFIX}{visit.id}"),
                              ("🕒 Otro horario", f"vr:{visit.id}"), ("📞 Contactar al cliente", f"vk:{visit.id}")]
    assert all(len(data.encode()) <= 64 for _, data in notice.buttons)  # Telegram callback_data limit


async def test_agent_without_telegram_is_not_notified(session, tenant):
    visit = await pre_booked_visit(session, tenant, agent_telegram=None)
    assert await agent_notification(session, visit.id) is None


async def test_the_visit_agent_confirms_and_everything_follows(session, tenant):
    visit = await pre_booked_visit(session, tenant)
    calendar = FakeCalendar()

    outcome = await confirm_visit(session, calendar, visit.id, pressed_by="111")

    assert outcome.status == "confirmed"
    assert calendar.confirmed == [("a@x.com", "evt1", "Visita DEMO-001 · Moha")]
    await session.refresh(visit)
    assert visit.status == "confirmada"
    assert (await session.scalar(select(VisitStatusHistory))).to_status == "confirmada"
    assert (await session.scalar(select(Handoff))).status == "resolved"
    assert outcome.client_chat == "222" and "CONFIRMADA" in outcome.client_text and "16:00" in outcome.client_text
    assert outcome.agent_text.startswith("✅ Visita CONFIRMADA")

    again = await confirm_visit(session, calendar, visit.id, pressed_by="111")
    assert again.status == "already" and len(calendar.confirmed) == 1


async def test_someone_else_cannot_confirm(session, tenant):
    visit = await pre_booked_visit(session, tenant)
    outcome = await confirm_visit(session, FakeCalendar(), visit.id, pressed_by="999")
    await session.refresh(visit)
    assert outcome.status == "forbidden" and visit.status == "solicitada" and outcome.client_text is None


async def test_calendar_failure_leaves_the_visit_unconfirmed(session, tenant):
    visit = await pre_booked_visit(session, tenant)
    outcome = await confirm_visit(session, FakeCalendar(fail=True), visit.id, pressed_by="111")
    await session.refresh(visit)
    assert outcome.status == "calendar_error" and visit.status == "solicitada" and outcome.client_text is None


def test_button_press_is_parsed():
    update = {"update_id": 5, "callback_query": {"id": "cb1", "from": {"id": 111}, "data": "vc:abc",
                                                 "message": {"message_id": 77, "chat": {"id": 111}}}}
    callback = parse_callback(update)
    assert (callback.id, callback.user_id, callback.chat_id, callback.message_id, callback.data) == ("cb1", "111", "111", 77, "vc:abc")
    assert parse_callback({"update_id": 6, "message": {}}) is None


async def test_message_with_buttons_is_sent_as_inline_keyboard():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {}})

    client = TelegramClient("t0k", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await client.send_message("111", "hola", [("✅ Confirmar visita", "vc:1")])
    assert sent[0]["reply_markup"] == {"inline_keyboard": [[{"text": "✅ Confirmar visita", "callback_data": "vc:1"}]]}
