"""Messages to quiet clients (RECOMMENDER.md, phase 3): who may be written to, what to say, automatic or by an agent,
sending, the client's reply, what happened, and the CRM events left for a connector."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_conversation import ScriptedLLM, seed

from app.dialogue import replies, replies_pt
from app.models import (
    Handoff,
    Lead,
    LeadSignal,
    Match,
    Opportunity,
    OutboundMessage,
    OutboxEvent,
    OutreachSettings,
    Property,
    PropertyMedia,
    PropertyPriceHistory,
    Visit,
)
from app.services import events, outreach
from app.services.conversation import ConversationService
from app.services.history import ConversationHistory

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)  # 12:00 in Asunción: within the default hours
KEY = {"X-API-Key": "test-key"}


class FakeSender:
    channel = "telegram"

    def __init__(self, result="sent"):
        self.result, self.sent = result, []

    async def send(self, lead, text):
        self.sent.append((lead.telegram_user_id, text))
        return self.result


async def quiet(session, tenant, user="7", days=40, consent="opted_in", **fields) -> Lead:
    lead = Lead(tenant_id=tenant.id, telegram_user_id=user, name="Ana", source_channel="telegram",
                marketing_consent=consent, last_contact_at=NOW - timedelta(days=days), **({"stage": "contactado"} | fields))
    session.add(lead)
    await session.commit()
    return lead


async def listings(session, tenant) -> dict[str, Property]:
    await seed(session, tenant)
    return {p.reference_code: p for p in await session.scalars(select(Property))}


async def rules(session, tenant, **changes) -> OutreachSettings:
    found = await outreach.settings_of(session, tenant.id)
    for name, value in changes.items():
        setattr(found, name, value)
    await session.commit()
    return found


def looked_at(session, lead, prop, days_ago=45, kind="fotos"):
    session.add(LeadSignal(lead_id=lead.id, property_id=prop.id, kind=kind, created_at=NOW - timedelta(days=days_ago)))


# ---------- who may be written to ----------

async def test_only_quiet_clients_who_said_yes_and_are_not_busy_are_written_to(session, tenant):
    await listings(session, tenant)
    found = await rules(session, tenant)
    ok = await quiet(session, tenant, "1")
    reasons = {
        "no aceptó que le escribamos": await quiet(session, tenant, "2", consent="unknown"),
        "habló hace poco": await quiet(session, tenant, "3", days=10),
        "compró, está frío o no tiene canal": await quiet(session, tenant, "4", stage="ganado"),
    }
    visiting = await quiet(session, tenant, "5")
    prop = await session.scalar(select(Property))
    session.add(Visit(tenant_id=tenant.id, property_id=prop.id, lead_id=visiting.id, agent_id=await agent_id(session, tenant),
                      starts_at=NOW + timedelta(days=2), ends_at=NOW + timedelta(days=2, hours=1), status="confirmada"))
    handled = await quiet(session, tenant, "6")
    session.add(Handoff(tenant_id=tenant.id, lead_id=handled.id, reason="pide_humano", summary="x", status="open"))
    recently = await quiet(session, tenant, "8")
    session.add(Opportunity(tenant_id=tenant.id, lead_id=recently.id, kind="recordatorio", text="x", facts={},
                            status="sent", created_by="sistema", edited=False, created_at=NOW - timedelta(days=10),
                            sent_at=NOW - timedelta(days=10), outcome="respondio"))
    await session.commit()

    assert [lead.id for lead in await outreach.quiet_clients(session, tenant.id, found, NOW)] == [ok.id]
    for reason, lead in reasons.items():
        assert await outreach.why_not(session, lead, found, NOW) == reason
    assert await outreach.why_not(session, visiting, found, NOW) == "tiene una visita por delante"
    assert await outreach.why_not(session, handled, found, NOW) == "lo está atendiendo un asesor"
    assert await outreach.why_not(session, recently, found, NOW) == "le escribimos hace poco"


async def agent_id(session, tenant):
    from app.models import Agent

    agent = Agent(tenant_id=tenant.id, name="Asesor", email="asesor@test.py", is_active=True)
    session.add(agent)
    await session.flush()
    return agent.id


# ---------- what to say ----------

async def test_a_price_drop_on_a_listing_they_looked_at_comes_first(session, tenant):
    props = await listings(session, tenant)
    lead = await quiet(session, tenant)
    looked_at(session, lead, props["DEMO-001"])
    session.add(PropertyPriceHistory(property_id=props["DEMO-001"].id, old_price=180_000, new_price=165_000,
                                     currency="USD", created_at=NOW - timedelta(days=5)))
    props["DEMO-001"].price = 165_000
    await session.commit()

    draft = await outreach.best_draft(session, lead, await rules(session, tenant), NOW)
    text = await outreach.write(session, lead, draft)

    assert (draft.kind, draft.listing.reference_code, draft.follow_up) == ("bajo_precio", "DEMO-001", "ofrecer_visita")
    assert text == ("¡Hola, Ana! 👋 Te escribo porque la DEMO-001 (Casa con vista al lago) que viste el 26/09 bajó de "
                    "precio: ahora está a USD 165.000 (antes USD 180.000). ¿Querés que coordinemos una visita?")


async def suggested(session, tenant, lead, prop, score=90, for_client="Tiene vista al lago, como buscabas"):
    match = Match(tenant_id=tenant.id, lead_id=lead.id, property_id=prop.id, status="suggested", judge_score=score,
                  for_client=for_client, details={}, profile_version=1, listing_version="x")
    session.add(match)
    await session.commit()
    return match


async def test_a_new_listing_like_one_they_liked_says_what_they_share_and_how_much_less_it_costs(session, tenant):
    props = await listings(session, tenant)
    lead = await quiet(session, tenant)
    props["DEMO-002"].amenities, props["DEMO-002"].bedrooms = ["piscina"], 3
    props["DEMO-001"].price = 200_000
    looked_at(session, lead, props["DEMO-001"], kind="visita")
    await suggested(session, tenant, lead, props["DEMO-002"])

    draft = await outreach.best_draft(session, lead, await rules(session, tenant), NOW)
    text = await outreach.write(session, lead, draft)

    assert (draft.kind, draft.listing.reference_code, draft.reference.reference_code) == ("parecida", "DEMO-002", "DEMO-001")
    assert text == ("¡Hola, Ana! 👋 Entró una propiedad que me hizo acordar a vos: Casa chica (DEMO-002). Tiene lo que te "
                    "gustó de la DEMO-001 (3 dormitorios, piscina, en San Bernardino) y cuesta USD 110.000 menos. "
                    "¿Querés que te pase las fotos?")
    assert draft.facts == {"difference": 110_000, "shared": ["3 dormitorios", "piscina", "en San Bernardino"]}


async def test_without_a_cheaper_twin_it_says_why_it_fits_and_never_offers_the_same_twice(session, tenant):
    props = await listings(session, tenant)
    lead = await quiet(session, tenant, language="pt")
    await suggested(session, tenant, lead, props["DEMO-003"], for_client="Tem vista para o lago, como você buscava")
    await suggested(session, tenant, lead, props["DEMO-002"], score=60)  # below the agency's 85
    found = await rules(session, tenant)

    first = await outreach.best_draft(session, lead, found, NOW)
    await outreach.create(session, lead, first, NOW)
    first_text = (await session.scalar(select(Opportunity))).text
    (await session.scalar(select(Opportunity))).status = "sent"
    second = await outreach.best_draft(session, lead, found, NOW)

    assert first_text == ("Oi, Ana! 👋 Entrou um imóvel que combina com o que você procura: Casa en Asunción (DEMO-003), "
                          "USD 150.000. Tem vista para o lago, como você buscava. Quer que eu te mande as fotos?\n\n"
                          + replies_pt.OUTREACH_FOOTER)
    assert second.kind == "recordatorio"  # DEMO-003 was offered already, DEMO-002 is not good enough


async def test_a_reminder_names_what_they_liked_or_what_they_were_looking_for(session, tenant):
    from app.models import LeadSearchCriteria

    props = await listings(session, tenant)
    liked = await quiet(session, tenant, "1")
    looked_at(session, liked, props["DEMO-001"])
    searching = await quiet(session, tenant, "2")
    session.add(LeadSearchCriteria(lead_id=searching.id, is_active=True, operation="venta", property_types=["casa"],
                                   cities=["Luque"]))
    nothing = await quiet(session, tenant, "3")
    await session.commit()
    found = await rules(session, tenant)

    texts = [await outreach.write(session, lead, await outreach.best_draft(session, lead, found, NOW))
             for lead in (liked, searching, nothing)]

    assert texts[0] == ("¡Hola, Ana! 👋 La DEMO-001 (Casa con vista al lago) que te gustó sigue disponible. ¿Querés "
                        "que coordinemos una visita?")
    assert texts[1].startswith("¡Hola, Ana! 👋 ¿Seguís buscando casas en venta en Luque?")
    assert texts[2] == replies.OUTREACH_REMINDER_GENERIC.format(name=", Ana")


# ---------- automatic or by an agent ----------

async def test_automatic_messages_are_queued_within_the_hours_and_the_daily_cap(session, tenant):
    await listings(session, tenant)
    found = await rules(session, tenant, automatic=True, daily_cap=2)
    agency = [await quiet(session, tenant, str(n)) for n in range(3)]
    never = await quiet(session, tenant, "9", outreach_mode="manual")

    run = await outreach.run_outreach(session, tenant.id, NOW)

    statuses = {o.lead_id: o.status for o in await session.scalars(select(Opportunity))}
    assert (run.created, run.queued) == (4, 2)
    assert [statuses[lead.id] for lead in agency].count("queued") == 2  # the cap
    assert statuses[never.id] == "pending"  # this client's messages always go through an agent
    found.automatic = False
    await session.commit()
    night = NOW.replace(hour=2)  # 23:00 in Asunción
    always = await quiet(session, tenant, "10", outreach_mode="automatico")
    await outreach.run_outreach(session, tenant.id, night)
    assert (await session.scalar(select(Opportunity).where(Opportunity.lead_id == always.id))).status == "pending"
    await outreach.run_outreach(session, tenant.id, NOW + timedelta(days=1))
    assert (await session.scalar(select(Opportunity).where(Opportunity.lead_id == always.id))).status == "queued"


async def test_sending_checks_consent_again_records_everything_and_respects_a_block(session, tenant):
    props = await listings(session, tenant)
    ok, changed_mind, blocker = (await quiet(session, tenant, "1"), await quiet(session, tenant, "2"),
                                 await quiet(session, tenant, "3"))
    match = await suggested(session, tenant, ok, props["DEMO-003"])
    for lead in (ok, changed_mind, blocker):
        draft = await outreach.best_draft(session, lead, await rules(session, tenant), NOW)
        (await outreach.create(session, lead, draft, NOW)).status = "queued"
    changed_mind.marketing_consent = "opted_out"
    await session.commit()

    sender = FakeSender()
    sent = await outreach.send_queued(session, sender, tenant.id, NOW)
    by_lead = {o.lead_id: o for o in await session.scalars(select(Opportunity))}

    assert sent == 2 and [chat for chat, _ in sender.sent] == ["1", "3"]
    assert by_lead[ok.id].status == "sent" and by_lead[ok.id].sent_at == NOW
    assert by_lead[changed_mind.id].status == "expired"
    assert (await session.get(Match, match.id)).status == "sent"
    assert sender.sent[0][1].endswith(replies.OUTREACH_FOOTER)
    assert len(list(await session.scalars(select(OutboundMessage)))) == 2

    by_lead[blocker.id].status = "queued"
    await outreach.send_queued(session, FakeSender("blocked"), tenant.id, NOW)
    assert (by_lead[blocker.id].status, by_lead[blocker.id].outcome) == ("failed", "bloqueado")
    assert (await session.get(Lead, blocker.id)).outreach_cold_at == NOW


async def test_a_message_that_went_out_is_never_sent_again_even_if_what_follows_fails(engine, session, tenant,
                                                                                      monkeypatch):
    await listings(session, tenant)
    lead = await quiet(session, tenant, "1")
    draft = await outreach.best_draft(session, lead, await rules(session, tenant), NOW)
    (await outreach.create(session, lead, draft, NOW)).status = "queued"
    await session.commit()

    async def broken(*args, **kwargs):
        raise RuntimeError("the bookkeeping after the send failed")

    monkeypatch.setattr(outreach, "log_sent", broken)
    sender, worker_session = FakeSender(), async_sessionmaker(engine, expire_on_commit=False)
    async with worker_session() as run:
        with pytest.raises(RuntimeError):
            await outreach.send_queued(run, sender, tenant.id, NOW)
    for _ in range(2):  # the worker's next runs, a minute apart, each with its own session
        async with worker_session() as run:
            assert await outreach.send_queued(run, sender, tenant.id, NOW) == 0

    assert len(sender.sent) == 1
    assert await session.scalar(select(Opportunity.status)) == "sent"


async def test_stale_messages_expire_and_two_unanswered_leave_the_client_alone(session, tenant):
    props = await listings(session, tenant)
    lead = await quiet(session, tenant)
    found = await rules(session, tenant)

    def message(**fields):
        data = {"tenant_id": tenant.id, "lead_id": lead.id, "kind": "recordatorio", "text": "x", "facts": {},
                "created_by": "sistema", "edited": False}
        session.add(Opportunity(**(data | fields)))

    message(status="sent", sent_at=NOW - timedelta(days=100), created_at=NOW - timedelta(days=100),
            outcome="sin_respuesta")
    message(status="sent", sent_at=NOW - timedelta(days=20), created_at=NOW - timedelta(days=20))
    message(status="pending", created_at=NOW - timedelta(days=1), property_id=props["DEMO-001"].id)
    props["DEMO-001"].status = "vendida"
    await session.commit()

    run = outreach.OutreachRun()
    await outreach.expire_and_close(session, tenant.id, found, NOW, run)

    assert (run.expired, run.unanswered, run.cold) == (1, 1, 1)
    assert (await session.get(Lead, lead.id)).outreach_cold_at == NOW
    assert await outreach.why_not(session, lead, found, NOW) == "compró, está frío o no tiene canal"


# ---------- the client's reply ----------

async def test_a_yes_to_our_message_sends_the_photos_and_is_recorded(session, tenant, maps, redis):
    props = await listings(session, tenant)
    session.add(PropertyMedia(property_id=props["DEMO-001"].id, url="/photos/DEMO-001.jpg"))
    lead = await quiet(session, tenant, "555")
    sent = datetime.now(UTC) - timedelta(days=1)  # the service reads the real clock: a reply counts within answer_days
    opportunity = Opportunity(tenant_id=tenant.id, lead_id=lead.id, kind="parecida", property_id=props["DEMO-001"].id,
                              text="¡Hola, Ana! Entró una casa con vista al lago. ¿Querés que te pase las fotos?",
                              follow_up="ofrecer_fotos", facts={}, status="sent", created_by="sistema", edited=False,
                              created_at=sent, sent_at=sent)
    session.add(opportunity)
    await session.commit()
    history = ConversationHistory(redis)
    service = ConversationService(ScriptedLLM(), maps, history, reword=False)

    result = await service.handle(session, tenant, channel="telegram", conversation="555", user_ref="555", name="Ana",
                                  texts=["sí, dale"], provider_message_ids=["555:1"])

    assert result.plan == "fotos" and result.photos == ["/photos/DEMO-001.jpg"]
    await session.refresh(opportunity)
    assert opportunity.outcome == "pidio_fotos"
    assert (await history.get("telegram", "555"))[0] == {"role": "assistant", "content": opportunity.text}
    events_written = [e.event_type for e in await session.scalars(select(OutboxEvent))]
    assert "opportunity.outcome" in events_written


async def test_no_me_escriban_mas_in_reply_stops_everything(session, tenant, maps, redis):
    await listings(session, tenant)
    lead = await quiet(session, tenant, "555")
    sent = datetime.now(UTC) - timedelta(days=2)  # the service reads the real clock: a reply counts within answer_days
    session.add(Opportunity(tenant_id=tenant.id, lead_id=lead.id, kind="recordatorio", text="¿Seguís buscando?",
                            facts={}, status="sent", created_by="sistema", edited=False,
                            created_at=sent, sent_at=sent))
    await session.commit()
    service = ConversationService(ScriptedLLM({"intent": "no_escribir_mas"}), maps, ConversationHistory(redis),
                                  reword=False)

    await service.handle(session, tenant, channel="telegram", conversation="555", user_ref="555", name="Ana",
                         texts=["no me escriban más"], provider_message_ids=["555:1"])

    await session.refresh(lead)
    assert lead.marketing_consent == "opted_out"
    assert (await session.scalar(select(Opportunity))).outcome == "baja"


# ---------- the panel ----------

async def test_agents_review_edit_send_and_dismiss_messages(client, session, tenant, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    props = await listings(session, tenant)
    lead = await quiet(session, tenant)
    stranger = await quiet(session, tenant, "2", consent="unknown")
    match = await suggested(session, tenant, lead, props["DEMO-003"])
    their_match = await suggested(session, tenant, stranger, props["DEMO-003"])
    api = "/api/v1/admin"

    rules_saved = (await client.put(f"{api}/outreach/settings", headers=KEY, json=(
        await client.get(f"{api}/outreach/settings", headers=KEY)).json() | {"automatic": True, "silence_days": 20})).json()
    bad_hours = await client.put(f"{api}/outreach/settings", headers=KEY, json=rules_saved | {"start_hour": 21})
    created = await client.post(f"{api}/matches/{match.id}/opportunity", headers=KEY)
    twice = await client.post(f"{api}/matches/{match.id}/opportunity", headers=KEY)
    refused = await client.post(f"{api}/matches/{their_match.id}/opportunity", headers=KEY)
    opportunity_id = created.json()["id"]
    edited = await client.put(f"{api}/opportunities/{opportunity_id}", headers=KEY, json={"text": "Hola Ana, mirá esta casa."})
    queued = await client.post(f"{api}/opportunities/{opportunity_id}/send", headers=KEY)
    waiting = (await client.get(f"{api}/opportunities", headers=KEY)).json()
    mode = await client.put(f"{api}/leads/{lead.id}/outreach", headers=KEY, json={"mode": "manual"})
    history = (await client.get(f"{api}/leads/{lead.id}/opportunities", headers=KEY)).json()

    assert (rules_saved["automatic"], rules_saved["silence_days"]) == (True, 20)
    assert bad_hours.status_code == 422
    assert created.status_code == 201 and created.json()["created_by"] == "asesor"
    assert twice.status_code == 409 and refused.status_code == 409
    assert edited.json()["text"] == "Hola Ana, mirá esta casa.\n\n" + replies.OUTREACH_FOOTER  # how to stop stays
    assert queued.json() == {"status": "queued"}
    assert waiting[0]["status"] == "queued" and waiting[0]["listing"]["code"] == "DEMO-003"
    assert mode.json()["mode"] == "manual" and history[0]["id"] == opportunity_id


async def test_suggestions_are_one_row_per_client_and_a_sent_one_leaves_the_table(client, session, tenant, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    props = await listings(session, tenant)
    talked = await quiet(session, tenant, "1")
    gone = await quiet(session, tenant, "2", days=90)   # quiet long enough
    talked.name, gone.name = "Mohammed", "Rosa"
    talked.last_contact_at = datetime.now(UTC)  # wrote today: the panel counts from the real clock, not from NOW
    looked_at(session, talked, props["DEMO-001"], days_ago=0, kind="fotos")
    await suggested(session, tenant, talked, props["DEMO-003"], score=80)
    await suggested(session, tenant, talked, props["DEMO-002"], score=60)
    await suggested(session, tenant, talked, props["DEMO-001"], score=30)  # below the floor: not worth a message
    await suggested(session, tenant, gone, props["DEMO-003"], score=90)
    await rules(session, tenant, silence_days=30, min_score=85)
    api = "/api/v1/admin"

    rows = {row["lead"]["name"]: row for row in (await client.get(f"{api}/suggestions", headers=KEY)).json()}
    mohammed = rows["Mohammed"]
    assert [s["code"] for s in mohammed["suggestions"]] == ["DEMO-003", "DEMO-002"]  # best first
    assert mohammed["last_seen"]["code"] == "DEMO-001" and mohammed["last_seen"]["did"] == "pidió las fotos"
    assert (mohammed["waiting_for"], mohammed["min_score"]) == ("habló hace poco", 85)
    assert rows["Rosa"]["waiting_for"] is None and rows["Rosa"]["suggestions"][0]["reaches_score"]

    pick = mohammed["suggestions"][0]["match_id"]
    preview = (await client.get(f"{api}/matches/{pick}/preview", headers=KEY)).json()
    assert preview["property"]["code"] == "DEMO-003" and preview["text"].startswith("¡Hola, Mohammed! 👋")
    assert preview["text"].endswith(replies.OUTREACH_FOOTER)  # how to stop, as it will be sent
    assert await session.scalar(select(Opportunity)) is None  # looking creates nothing

    sent = await client.post(f"{api}/matches/{pick}/send", headers=KEY, json={"text": "Hola Mohammed, mirá esta."})
    assert sent.json()["status"] == "queued"  # the worker sends it within a minute
    opportunity = await session.scalar(select(Opportunity))
    assert opportunity.text == "Hola Mohammed, mirá esta.\n\n" + replies.OUTREACH_FOOTER and opportunity.edited
    after = {row["lead"]["name"]: row for row in (await client.get(f"{api}/suggestions", headers=KEY)).json()}
    assert [s["code"] for s in after["Mohammed"]["suggestions"]] == ["DEMO-002"]  # the sent one is gone
    again = await client.post(f"{api}/matches/{after['Mohammed']['suggestions'][0]['match_id']}/send", headers=KEY)
    assert again.status_code == 409  # one message on its way at a time


# ---------- events for a CRM connected later ----------

async def test_events_are_from_the_catalog_and_old_ones_are_pruned(session, tenant):
    lead = await quiet(session, tenant)
    with pytest.raises(ValueError):
        events.emit(session, "lead.deleted", lead.id, tenant.id)
    events.emit(session, "lead.consent", lead.id, tenant.id, consent="opted_in", at=NOW, words="dale")
    session.add(OutboxEvent(event_type="lead.created", aggregate_id=lead.id, payload={},
                            created_at=NOW - timedelta(days=100)))
    await session.commit()

    pruned = await events.prune(session, NOW)
    await session.commit()

    left = list(await session.scalars(select(OutboxEvent)))
    assert pruned == 1 and len(left) == 1
    assert left[0].payload == {"tenant_id": str(tenant.id), "consent": "opted_in", "at": NOW.isoformat(), "words": "dale"}
