"""What the bot learns from the advisor: a client's question the data does not answer goes to her on Telegram, she
answers it by replying, the client gets her answer, and with one tap it answers the same question next time."""
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_conversation import ScriptedLLM, make_service

from app.core.config import settings
from app.models import Agent, AgentQuestion, LearnedAnswer, Project, Property
from app.services import knowledge
from app.services.conversation import ConversationService
from app.services.history import ConversationHistory
from app.workers import telegram_bot
from app.workers.queue import ConversationBatch
from app.workers.telegram_bot import Bot

KEY = {"X-API-Key": "test-key"}
NOW = datetime(2026, 11, 8, 15, tzinfo=UTC)


def test_sensitive_answers_are_not_kept_and_the_greeting_to_one_client_is_dropped():
    assert knowledge.sensitive("Pagás con la tarjeta 4111 1111 1111 1111") == "un número de tarjeta"
    assert knowledge.sensitive("El código es 1234 5678 9012 3456") is None  # not a card number (Luhn)
    assert knowledge.sensitive("La clave del portón es 4455") == "una contraseña o clave"
    assert knowledge.sensitive("Transferí a la cuenta 4401234567 del Itaú") == "un número de cuenta"
    assert knowledge.sensitive("La comisión es del 3%, USD 85.100, llamá al 0981 123 456") is None
    assert knowledge.clean_answer("Hola Moha, sí, se aceptan mascotas pequeñas.", "Moha Gómez") == (
        "Sí, se aceptan mascotas pequeñas.")
    assert knowledge.clean_answer("Buenas! La comisión es del 3%.", None) == "La comisión es del 3%."


async def advisor(session, tenant) -> Agent:
    agent = Agent(tenant_id=tenant.id, name="María Cecilia Calcena", email="ceci@test.py", is_active=True,
                  telegram_user_id="900")
    session.add(agent)
    return agent


async def torre_lago(session, tenant) -> tuple[Property, Property]:
    project = Project(tenant_id=tenant.id, name="Torre Lago")
    session.add(project)
    await session.flush()
    listings = [Property(tenant_id=tenant.id, reference_code=code, slug=code.lower(), title=title, operation="venta",
                         status="disponible", property_type="departamento", price=price, currency="USD",
                         city="Ciudad del Este", bedrooms=bedrooms, project_id=project.id, typology=title)
                for code, title, price, bedrooms in (("DEMO-010", "1 Dormitorio", 85100, 1),
                                                     ("DEMO-011", "2 Dormitorios", 120400, 2))]
    session.add_all(listings)
    await advisor(session, tenant)
    await session.commit()
    return listings[0], listings[1]


async def say(service, session, tenant, text, user="77", number=0):
    return await service.handle(session, tenant, channel="telegram", conversation=user, user_ref=user, name="Moha",
                                texts=[text], provider_message_ids=[f"{user}:{number}:{text}"])


async def test_the_advisor_answers_a_question_about_a_listing_and_the_bot_answers_it_next_time(session, tenant, maps,
                                                                                            redis):
    one, _ = await torre_lago(session, tenant)
    question = {"intent": "pregunta_propiedad", "codigo": "DEMO-010", "pregunta": "¿Aceptan mascotas?"}
    service = make_service(ScriptedLLM(question), maps, redis)  # no rewording: the data does not answer it
    asked = await say(service, session, tenant, "¿aceptan mascotas en el DEMO-010?")
    assert "¿Querés que se lo consulte a un asesor?" in asked.reply
    yes = await say(service, session, tenant, "sí", number=1)
    assert yes.handoff_id and yes.question_id

    chat, prompt = await knowledge.prompt(session, yes.question_id)
    assert chat == "900" and "Moha pregunta sobre Torre Lago (DEMO-010):\n«¿Aceptan mascotas?»" in prompt
    await knowledge.prompted(session, yes.question_id, chat, 501)
    assert await knowledge.answered(session, "900", 999, "otra cosa", NOW) is None  # not a reply to a question
    outcome = await knowledge.answered(session, "900", 501, "Hola Moha, sí, se aceptan mascotas pequeñas.", NOW)
    assert outcome.client_chat == "77" and outcome.client_text == (
        "📩 Cecilia te responde sobre Torre Lago (DEMO-010):\nHola Moha, sí, se aceptan mascotas pequeñas.")
    assert outcome.agent_text.startswith("✅ Se la pasé a Moha.\n¿La guardo para contestarla yo la próxima vez")
    assert [label for label, _ in outcome.agent_buttons] == ["💾 Guardar", "Solo esta vez"]

    assert (await knowledge.save(session, yes.question_id, "123")).status == "forbidden"  # not an advisor
    saved = await knowledge.save(session, yes.question_id, "900")
    assert saved.status == "saved" and "💾 Guardada" in saved.presser_text
    assert (await knowledge.save(session, yes.question_id, "900")).status == "already"
    learned = await session.scalar(select(LearnedAnswer))
    assert (learned.project_id, learned.property_id, learned.answer) == (
        one.project_id, None, "Sí, se aceptan mascotas pequeñas.")

    # Another client asks the same about the project's other typology: the writer gets her answer as data.
    again = {"intent": "pregunta_propiedad", "codigo": "DEMO-011", "pregunta": "¿se puede tener perro?"}
    written = {"texto": "Sí, se aceptan mascotas pequeñas.", "sin_dato": False}
    llm = ScriptedLLM(again, written)
    service = ConversationService(llm, maps, ConversationHistory(redis), reword=True)
    reply = await say(service, session, tenant, "¿se puede tener perro en el DEMO-011?", user="78")
    assert "Sí, se aceptan mascotas pequeñas." in reply.reply and "asesor?" not in reply.reply
    assert llm.calls[-1]["context"]["datos"]["respuestas_de_la_asesora"] == [
        {"pregunta": "¿Aceptan mascotas?", "respuesta": "Sí, se aceptan mascotas pequeñas."}]


async def test_an_agency_question_answered_once_is_answered_by_the_bot_next_time(session, tenant, maps, redis):
    await advisor(session, tenant)
    await session.commit()
    commission = {"intent": "consulta", "tema": "comision"}
    first = await say(make_service(ScriptedLLM(commission), maps, redis), session, tenant, "¿cuánto cobran de comisión?")
    assert first.plan == "consulta_asesor" and first.question_id
    await knowledge.prompted(session, first.question_id, "900", 601)
    outcome = await knowledge.answered(session, "900", 601, "La comisión es del 3% del precio, la paga el vendedor.", NOW)
    assert "sobre la comisión" in outcome.client_text
    await knowledge.save(session, first.question_id, "900")

    later = await say(make_service(ScriptedLLM(commission), maps, redis), session, tenant, "¿y la comisión?", user="79")
    assert later.plan == "consulta" and "✨ La comisión es del 3% del precio, la paga el vendedor.\n" in later.reply
    assert later.question_id is None and later.handoff_id is None


async def test_an_answer_with_sensitive_data_is_passed_but_never_kept(session, tenant, maps, redis):
    await advisor(session, tenant)
    await session.commit()
    first = await say(make_service(ScriptedLLM({"intent": "consulta", "tema": "reserva"}), maps, redis), session,
                      tenant, "¿cómo reservo?")
    await knowledge.prompted(session, first.question_id, "900", 701)
    outcome = await knowledge.answered(session, "900", 701, "Transferí la seña a la cuenta 4401234567 y listo.", NOW)
    assert outcome.client_text and outcome.agent_buttons == []
    assert "porque tiene un número de cuenta" in outcome.agent_text
    assert (await knowledge.save(session, first.question_id, "900")).status == "refused"


class FakeTelegram:
    def __init__(self):
        self.sent, self.asked = [], []

    async def send_message(self, chat_id, text, buttons=None):
        self.sent.append((chat_id, text, buttons))
        return {"message_id": len(self.sent)}

    async def ask_for_reply(self, chat_id, text, placeholder=""):
        self.asked.append((chat_id, text))
        return {"message_id": 801}


async def test_the_worker_asks_the_advisor_and_takes_her_reply_to_the_client(session, tenant, maps, redis, engine,
                                                                            monkeypatch):
    monkeypatch.setattr(telegram_bot, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False))
    await torre_lago(session, tenant)
    service = make_service(ScriptedLLM({"intent": "consulta", "tema": "permuta"}), maps, redis)
    first = await say(service, session, tenant, "¿aceptan permuta?")
    telegram = FakeTelegram()
    bot = Bot(telegram, service, ConversationHistory(redis), None)
    await telegram_bot.ask_advisor(bot, first.question_id)
    assert telegram.asked[0][0] == "900" and "«¿aceptan permuta?»" in telegram.asked[0][1]

    reply = {"chat_id": "900", "message_id": 9, "user_id": "900", "text": "Sí, aceptamos autos como parte de pago.",
             "reply_to": 801}
    await telegram_bot._handle_batch(bot, ConversationBatch("telegram", "900", [reply]))
    assert telegram.sent[0][:2] == ("77", "📩 Cecilia te responde sobre la permuta:\nSí, aceptamos autos como parte de pago.")
    assert telegram.sent[1][0] == "900" and telegram.sent[1][2][0][1].startswith(knowledge.SAVE_PREFIX)
    question = await session.scalar(select(AgentQuestion))
    await session.refresh(question)
    assert question.status == "respondida"
    assert (await ConversationHistory(redis).get("telegram", "77"))[-1]["content"].startswith("📩 Cecilia")


async def test_the_panel_lists_what_the_bot_learned_to_change_or_remove_it(client, session, tenant, maps, redis,
                                                                         monkeypatch):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    await advisor(session, tenant)
    await session.commit()
    asked = await say(make_service(ScriptedLLM({"intent": "consulta", "tema": "horario"}, {"intent": "consulta",
                                                                                         "tema": "oficina"}),
                                   maps, redis), session, tenant, "¿en qué horario atienden?")
    waiting = await say(make_service(ScriptedLLM({"intent": "consulta", "tema": "oficina"}), maps, redis), session,
                        tenant, "¿dónde queda la oficina?", number=1)
    await knowledge.prompted(session, asked.question_id, "900", 901)
    await knowledge.answered(session, "900", 901, "De lunes a viernes de 8 a 18.", NOW)
    await knowledge.save(session, asked.question_id, "900")

    page = (await client.get("/api/v1/admin/learned", headers=KEY)).json()
    [learned] = page["learned"]
    assert (learned["scope"], learned["answer"]) == ("El horario de atención", "De lunes a viernes de 8 a 18.")
    assert [w["question"] for w in page["waiting"]] == ["¿dónde queda la oficina?"] and waiting.question_id
    url = f"/api/v1/admin/learned/{learned['id']}"
    changed = await client.put(url, json={"answer": "De lunes a sábado de 8 a 18."}, headers=KEY)
    assert changed.json()["learned"][0]["answer"] == "De lunes a sábado de 8 a 18."
    assert (await client.put(url, json={"answer": "La clave del wifi es 1234"}, headers=KEY)).status_code == 422
    assert (await client.delete(url, headers=KEY)).status_code == 204
    assert (await client.get("/api/v1/admin/learned", headers=KEY)).json()["learned"] == []
