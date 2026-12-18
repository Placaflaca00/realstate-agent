from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_conversation import ScriptedLLM, make_service, seed, talk

from app.channels.telegram import parse_update
from app.dialogue import replies
from app.dialogue.understanding import shortcut
from app.models import Agent, Handoff, Lead, Property
from app.services import handoffs
from app.services.conversation import ConversationService
from app.workers.telegram_bot import AUDIO_NOT_UNDERSTOOD, AUDIO_TOO_LONG, Bot, transcribe_voices

SEARCH_NOTHING = {"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["estancia"], "cities": ["Pilar"]}}


# ---------- Client who comes back ----------

async def test_client_back_after_a_pause_is_welcomed_with_facts_from_the_database(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "ver_propiedad", "codigo": "DEMO-001"})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "me gustó la DEMO-001, contame")
    lead = await session.scalar(select(Lead))
    prop = await session.scalar(select(Property).where(Property.reference_code == "DEMO-001"))
    prop.status = "vendida"
    lead.last_contact_at = datetime.now(UTC) - timedelta(days=2)
    await session.commit()

    result = await talk(service, session, tenant, "hola!")

    assert result.plan == "bienvenida_de_nuevo" and len(llm.calls) == 1  # a greeting needs no AI
    assert result.text.startswith("¡Hola de nuevo, Ana! 😊 ¡Qué alegría leerte otra vez!")
    assert "Casa con vista al lago (DEMO-001) ya no está disponible." in result.text  # status read now, not remembered
    assert "te quedaste viendo" not in result.text  # a sold one is not offered to continue with
    assert result.text.endswith("Acá tenés todo el catálogo, por si querés mirar: https://catalogo.test/\n\n"
                                "Cecilia está para ayudarte en lo que necesites ✨")
    assert await service.history.get("telegram", "555") == [{"role": "user", "content": "hola!"},
                                                            {"role": "assistant", "content": result.text}]


async def test_client_back_with_a_request_gets_it_answered_with_a_short_welcome(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["Asunción"]}})
    service = make_service(llm, maps, redis)
    lead = Lead(tenant_id=tenant.id, telegram_user_id="555", name="Ana", source_channel="telegram",
                last_contact_at=datetime.now(UTC) - timedelta(days=3))
    session.add(lead)
    await session.commit()

    result = await talk(service, session, tenant, "¿qué tenés en Asunción?")

    assert result.text.startswith("¡Hola de nuevo, Ana! 😊 ¡Qué alegría leerte otra vez! Encontré 1 opción")
    assert "DEMO-003" in result.text


async def test_client_back_after_weeks_is_offered_the_listing_they_opened_the_catalog_and_the_advisor(
        session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "ver_propiedad", "codigo": "DEMO-001"})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "me gustó la DEMO-001, contame")
    lead = await session.scalar(select(Lead))
    lead.last_contact_at = datetime.now(UTC) - timedelta(days=18)
    await session.commit()

    back = await talk(service, session, tenant, "Hola")
    catalog = await talk(service, session, tenant, "Quiero ver el catálogo")

    assert back.plan == "bienvenida_de_nuevo" and len(llm.calls) == 1  # both read by code: no AI
    assert back.text == (
        "¡Hola de nuevo, Ana! 😊 ¡Qué alegría leerte otra vez!\n\n"
        "La última vez (hace 18 días) te quedaste viendo **Casa con vista al lago** (DEMO-001). ¿Querés que sigamos con "
        "esa?\n\nSi preferís ver otra cosa, acá tenés todo el catálogo: https://catalogo.test/\n\n"
        "Cecilia está para ayudarte en lo que necesites ✨")
    assert catalog.text.startswith("Acá tenés todo el catálogo: https://catalogo.test/ ✨")


async def test_a_listing_only_shown_in_a_list_is_not_where_they_left_off(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["San Bernardino"]}})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "casas en San Bernardino")
    lead = await session.scalar(select(Lead))
    lead.last_contact_at = datetime.now(UTC) - timedelta(days=15)
    await session.commit()

    back = await talk(service, session, tenant, "buenas")

    assert "te quedaste viendo" not in back.text  # they never opened one: their search instead
    assert "La última vez (hace 15 días) buscabas propiedades en San Bernardino. ¿Seguimos con eso?" in back.text


async def test_a_known_client_who_starts_a_chat_with_hello_gets_the_advisors_whole_welcome(session, tenant, maps, redis):
    lead = Lead(tenant_id=tenant.id, telegram_user_id="555", name="Ana", source_channel="telegram",
                last_contact_at=datetime.now(UTC) - timedelta(hours=1))  # no chat going on (its state is gone)
    session.add(lead)
    await session.commit()
    service = make_service(ScriptedLLM(), maps, redis)

    result = await talk(service, session, tenant, "hola")

    assert result.text == (
        "¡Hola, Ana! Gracias por contactarme ✨ Va a ser un gusto ayudarte en tu consulta inmobiliaria.\n\n"
        "Si buscás una propiedad, contame qué tenés en mente (zona, presupuesto, para vivir o para invertir) y te muestro "
        "opciones. Si te gustaría vender la tuya, mandame toda la info y en breve te respondo.\n\n"
        "María Cecilia Calcena\nReal Estate Advisor\n🏠 Todas las propiedades: https://catalogo.test/")


async def test_a_new_client_who_asks_for_the_catalog_gets_it_once(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)

    result = await talk(service, session, tenant, "hola, mostrame el catálogo")

    assert result.text.count("https://catalogo.test/") == 1  # the signature does not repeat it
    assert result.text.startswith("¡Hola, Ana! Gracias por contactarme ✨ Acá tenés todo el catálogo")


async def test_client_back_after_a_short_pause_continues_the_same_chat(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"cities": ["San Bernardino"]}}, {"intent": "ver_propiedad", "posicion": 2})
    service = make_service(llm, maps, redis)
    await talk(service, session, tenant, "casas en San Bernardino")
    lead = await session.scalar(select(Lead))
    lead.last_contact_at = datetime.now(UTC) - timedelta(hours=1)
    await session.commit()

    result = await talk(service, session, tenant, "contame de la segunda")

    assert result.plan == "detalle"  # the list from an hour ago still counts
    assert "cliente_que_vuelve" not in llm.calls[1]["context"]


# ---------- Offer an agent after searches without results ----------

async def test_after_two_empty_searches_the_bot_offers_an_agent_and_a_yes_opens_the_handoff(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM(SEARCH_NOTHING, SEARCH_NOTHING)
    service = make_service(llm, maps, redis)

    first = await talk(service, session, tenant, "busco una estancia en Pilar")
    second = await talk(service, session, tenant, "y alguna estancia en Pilar más barata?")
    accepted = await talk(service, session, tenant, "sí, dale")

    assert replies.OFFER_AGENT not in first.text and second.text.endswith(replies.OFFER_AGENT)
    assert len(llm.calls) == 2  # the "sí" did not need the AI
    assert accepted.text == replies.AGENT_COMING
    handoff = await session.get(Handoff, accepted.handoff_id)
    assert (handoff.reason, handoff.status) == ("sin_resultados", "open") and "estancias" in handoff.summary


async def test_no_to_the_agent_offer_keeps_searching(session, tenant, maps, redis):
    llm = ScriptedLLM(SEARCH_NOTHING, SEARCH_NOTHING)
    service = make_service(llm, maps, redis)
    for text in ("estancia en Pilar", "otra estancia en Pilar"):
        await talk(service, session, tenant, text)

    declined = await talk(service, session, tenant, "no gracias")

    assert declined.text == replies.KEEP_SEARCHING and not list(await session.scalars(select(Handoff)))


async def test_a_search_with_results_resets_the_count(session, tenant, maps, redis):
    await seed(session, tenant)
    found = {"intent": "buscar", "filtros": {"cities": ["Asunción"]}, "quitar": ["tipo"]}
    llm = ScriptedLLM(SEARCH_NOTHING, found, SEARCH_NOTHING)
    service = make_service(llm, maps, redis)

    answers = [(await talk(service, session, tenant, text)).text
               for text in ("estancia en Pilar", "cualquier cosa en Asunción", "estancia")]

    assert not any(replies.OFFER_AGENT in answer for answer in answers)


async def test_asking_for_a_person_notifies_the_agent_once(session, tenant, maps, redis):
    person = {"intent": "hablar_con_asesor", "motivo_asesor": "pide_humano"}
    service = make_service(ScriptedLLM(person, person), maps, redis)

    first = await talk(service, session, tenant, "quiero hablar con una persona")
    again = await talk(service, session, tenant, "hola? una persona por favor")

    assert first.handoff_id is not None and again.handoff_id is None
    assert again.text == replies.AGENT_ALREADY


# ---------- Agent buttons ----------

async def make_handoff(session, tenant, phone=None):
    agent = Agent(tenant_id=tenant.id, name="Asesor Demo", email="a@x.com", telegram_user_id="111")
    lead = Lead(tenant_id=tenant.id, telegram_user_id="222", name="Joaquín", phone=phone)
    session.add_all([agent, lead])
    await session.flush()
    handoff = Handoff(tenant_id=tenant.id, lead_id=lead.id, reason="sin_resultados", summary="estancia en Pilar")
    session.add(handoff)
    await session.commit()
    return handoff


async def test_agent_gets_the_context_and_can_take_the_client(session, tenant):
    handoff = await make_handoff(session, tenant)
    notice = await handoffs.handoff_notice(session, handoff.id, [{"role": "user", "content": "busco estancia en Pilar"},
                                                                 {"role": "assistant", "content": "No encontré."}])
    assert notice.chat_id == "111" and "no encontró lo que busca" in notice.text
    assert "Cliente: busco estancia en Pilar" in notice.text

    asked = await handoffs.take(session, handoff.id, "111")
    assert asked.ask_client_contact and asked.awaiting_contact == ("222", f"h:{handoff.id}")
    shared = await handoffs.contact_shared(session, handoff.id, "222", "+595981000000")
    assert shared.handover == ("222", "111") and "+595981000000" in shared.agent_text

    closed = await handoffs.close(session, handoff.id, "111")
    assert closed.end_handover == "222" and (await session.get(Handoff, handoff.id)).status == "resolved"


async def test_only_the_assigned_agent_can_take_it(session, tenant):
    handoff = await make_handoff(session, tenant, phone="+595981000000")
    assert (await handoffs.take(session, handoff.id, "999")).status == "forbidden"
    taken = await handoffs.take(session, handoff.id, "111")
    assert taken.status == "handed_over"  # number already known: no need to ask the client
    assert (await handoffs.take(session, handoff.id, "111")).status == "already"


# ---------- Voice notes ----------

def test_voice_notes_are_parsed():
    update = {"update_id": 1, "message": {"message_id": 5, "chat": {"id": 7, "type": "private"}, "from": {"id": 7},
                                          "voice": {"file_id": "VOICE", "duration": 9}}}
    message = parse_update(update)
    assert (message.voice_file_id, message.voice_seconds, message.text) == ("VOICE", 9, None)


class FakeTelegramFiles:
    async def download_file(self, file_id):
        return b"audio-" + file_id.encode()


class FakeTranscriber:
    def __init__(self, text):
        self.text = text

    async def transcribe(self, data):
        return self.text


def voice_bot(text):
    return Bot(FakeTelegramFiles(), ConversationService(None, None, None, reword=False), None, None, transcriber=FakeTranscriber(text))


async def test_voice_becomes_a_text_message():
    heard, problem = await transcribe_voices(voice_bot("busco casa en Luque"), "7",
                                             [{"message_id": 5, "voice_file_id": "V", "voice_seconds": 4}])
    assert problem is None and heard[0]["text"] == "busco casa en Luque" and heard[0]["message_id"] == 5


async def test_long_or_silent_audio_gets_a_clear_answer():
    _, too_long = await transcribe_voices(voice_bot("x"), "7", [{"message_id": 1, "voice_file_id": "V", "voice_seconds": 600}])
    _, silent = await transcribe_voices(voice_bot(""), "7", [{"message_id": 1, "voice_file_id": "V", "voice_seconds": 3}])
    assert too_long == AUDIO_TOO_LONG.format(minutes=2) and silent == AUDIO_NOT_UNDERSTOOD


@pytest.mark.parametrize("text", [
    "Dame el catálogo", "Dame nomás el catálogo", "dame nomas tu catalogo porfa", "Quiero el catálogo", "me das el link?",
    "Hola que tal, pasame el catálogo", "Buenas tardes! me pasás la página web?", "otra vez el catálogo", "Catálogo",
    "¿Podés mandarme el catálogo completo, por favor?", "necesito ver el catálogo", "mandame de nuevo el link, gracias",
    "quero o catálogo", "me manda o catálogo por favor", "preciso do catálogo", "você tem catálogo?"])
def test_asking_for_the_catalog_is_read_by_code(text):
    read = shortcut(text, None)
    assert read and (read.intent, read.tema) == ("consulta", "sitio_web")


@pytest.mark.parametrize("text", [
    "el catálogo de Lapachos", "dame los precios", "dame fotos", "quiero ver casas", "dame la dirección", "necesito una casa",
    "me das el precio del catálogo?", "hay departamentos?", "ver"])
def test_other_requests_are_not_the_catalog(text):
    assert shortcut(text, None) is None


async def test_the_catalog_asked_in_other_words_is_sent_even_if_the_ai_reads_a_search(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar"}, {"intent": "buscar", "filtros": {"cities": ["San Bernardino"]}})
    service = make_service(llm, maps, redis)
    sent = await talk(service, session, tenant, "che, me gustaría que me compartas tu catálogo así miro tranquilo")
    assert "https://catalogo.test/" in sent.text and sent.plan == "consulta"
    searched = await talk(service, session, tenant, "del catálogo, mostrame lo que hay en San Bernardino")
    assert searched.plan != "consulta"  # they said what to search by
