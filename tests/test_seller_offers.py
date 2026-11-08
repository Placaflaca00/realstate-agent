"""Properties owners offer through the bot (29/10/2026): the advisor gets them on Telegram and in the panel, accepts or
declines, and the owner is told once, in their language."""
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models import Agent, Handoff, Lead, SellerOffer
from app.services import seller_offers
from app.services.handoffs import AWAITING_PREFIX

KEY = {"X-API-Key": "test-key"}
INFO = {"operacion": "venta", "tipo": "casa", "ciudad": "Luque", "dormitorios": 3, "m2": 450, "precio": 150_000}


@pytest.fixture(autouse=True)
def panel(monkeypatch):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")


async def owner_offer(session, tenant, phone=None, language="es") -> tuple[SellerOffer, Lead, Agent]:
    agent = Agent(tenant_id=tenant.id, name="María Cecilia Calcena", email="ceci@test.py", is_active=True,
                  telegram_user_id="900")
    lead = Lead(tenant_id=tenant.id, telegram_user_id="77", name="Rosa Benítez", phone=phone, language=language,
                source_channel="telegram")
    session.add_all([agent, lead])
    await session.flush()
    offer = await seller_offers.file(session, tenant.id, lead, INFO | {"detalles": "Tiene piscina y título al día"},
                                     "una casa, para vender, en Luque, 3 dormitorios, 450 m², USD 150.000")
    await session.commit()
    return offer, lead, agent


async def test_the_advisor_gets_the_offer_on_telegram_with_two_buttons(session, tenant):
    offer, _, agent = await owner_offer(session, tenant, phone="+595981111111")
    notice = await seller_offers.notice(session, offer.id)
    assert notice.chat_id == agent.telegram_user_id
    assert notice.text.startswith("🏠 Te ofrecen una propiedad\nDueño: Rosa Benítez · +595981111111\nUna casa, para vender")
    assert "Detalles: Tiene piscina y título al día" in notice.text
    assert notice.buttons == [("✅ Me interesa", f"oa:{offer.id}"), ("✖️ No, gracias", f"od:{offer.id}")]
    assert (offer.status, offer.price, offer.currency) == ("pendiente", 150_000, "USD")


async def test_accepting_on_telegram_tells_the_owner_and_asks_for_their_number(session, tenant):
    offer, _, agent = await owner_offer(session, tenant)
    outcome = await seller_offers.decide_on_telegram(session, offer.id, True, agent.telegram_user_id)

    assert outcome.client_chat == "77" and outcome.ask_client_contact
    assert outcome.client_text.startswith("¡Buenas noticias, Rosa! ✨ A Cecilia le interesó tu propiedad (una casa, para "
                                          "vender, en Luque")
    assert "¿Le compartís tu número?" in outcome.client_text
    assert outcome.presser_text.startswith("✅ Te interesó la propiedad de Rosa Benítez")
    assert outcome.agent_text is None  # the message with the buttons is replaced instead
    await session.refresh(offer)
    handoff = await session.get(Handoff, offer.handoff_id)
    assert (offer.status, offer.decided_via, handoff.reason, handoff.status) == ("aceptada", "telegram", "captacion",
                                                                                 "in_progress")
    assert outcome.awaiting_contact == ("77", f"{AWAITING_PREFIX}{handoff.id}")  # the shared number goes to the advisor
    assert offer.client_told_at is not None and await seller_offers.claim_untold(session) == []

    again = await seller_offers.decide_on_telegram(session, offer.id, False, agent.telegram_user_id)
    assert again.status == "already"
    stranger = await seller_offers.decide_on_telegram(session, offer.id, True, "123")
    assert stranger.status == "forbidden"


async def test_accepting_in_the_panel_puts_them_in_touch_when_the_number_is_known(client, session, tenant):
    offer, _, _ = await owner_offer(session, tenant, phone="+595981111111", language="pt")
    listed = (await client.get("/api/v1/admin/offers?status=pendiente", headers=KEY)).json()
    assert [o["owner"]["name"] for o in listed] == ["Rosa Benítez"] and listed[0]["owner_told"] is False

    decided = await client.post(f"/api/v1/admin/offers/{offer.id}/decision", headers=KEY, json={"accept": True})
    assert decided.status_code == 200 and decided.json()["status"] == "aceptada"
    twice = await client.post(f"/api/v1/admin/offers/{offer.id}/decision", headers=KEY, json={"accept": False})
    assert twice.status_code == 409

    claimed = await seller_offers.claim_untold(session)  # the Telegram worker, a few seconds later
    await session.commit()
    assert claimed == [offer.id] and await seller_offers.claim_untold(session) == []
    outcome = await seller_offers.tell(session, offer.id)
    assert outcome.client_text == ("Boas notícias, Rosa! ✨ Cecilia se interessou pelo seu imóvel (una casa, para vender, "
                                   "en Luque, 3 dormitorios, 450 m², USD 150.000) e vai entrar em contato com você. "
                                   "Logo te escreve.")
    assert outcome.agent_chat == "900" and "+595981111111" in outcome.agent_text
    assert outcome.handover == ("77", "900")  # the bot stays quiet and forwards to the advisor until she is done
    assert outcome.presser_text is None


async def test_declining_thanks_the_owner_once(client, session, tenant):
    offer, _, _ = await owner_offer(session, tenant)
    assert (await client.post("/api/v1/admin/offers/00000000-0000-0000-0000-000000000000/decision", headers=KEY,
                              json={"accept": False})).status_code == 404
    await client.post(f"/api/v1/admin/offers/{offer.id}/decision", headers=KEY, json={"accept": False})
    claimed = await seller_offers.claim_untold(session)
    await session.commit()
    outcome = await seller_offers.tell(session, claimed[0])
    assert outcome.client_text.startswith("¡Gracias por ofrecerle tu propiedad a Cecilia, Rosa! 🙏 Por ahora no la va a "
                                          "poder tomar.")
    assert outcome.handover is None and outcome.agent_text is None
    assert await session.scalar(select(Handoff)) is None
    declined = (await client.get("/api/v1/admin/offers?status=rechazada", headers=KEY)).json()
    assert declined[0]["owner_told"] is True and declined[0]["decided_via"] == "panel"
