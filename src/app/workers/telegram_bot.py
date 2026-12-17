"""Telegram bot via long polling: `python -m app.workers.telegram_bot` (no public URL needed)."""
import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from uuid import UUID

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select

from ..ai.documents import DocumentReader
from ..ai.project_reader import ProjectReader
from ..ai.providers import build_llm_provider
from ..ai.vision import PhotoDescriber
from ..channels.formatting import plain
from ..channels.telegram import (
    PHOTO_ID,
    TelegramCallback,
    TelegramClient,
    TelegramError,
    parse_callback,
    parse_update,
)
from ..channels.telegram_files import LargeFileError, LargeFiles
from ..core.config import settings
from ..core.db import SessionLocal
from ..core.language import from_telegram, pick, speaking
from ..core.redis import create_redis, key
from ..dialogue.cards import Card
from ..dialogue.facts import Pin
from ..models import Lead, OutboundMessage, Property, SellerOffer, Tenant
from ..services import handoffs, knowledge, project_draft, project_update, seller_offers
from ..services.conversation import ConversationService, forget_saved_search
from ..services.documents import (
    KEPT,
    MAX_READ_BYTES,
    PDF_LINE,
    WITH_PRICES,
    ReceivedDocument,
    decide,
    decide_file,
    file_format,
    inspect,
    inspect_image,
    inspect_sheet,
    stored_file,
    suffix_for,
)
from ..services.google_calendar import GoogleCalendarClient
from ..services.google_maps import GoogleMapsClient
from ..services.guardrails import Guardrails
from ..services.handover import Handover
from ..services.history import ConversationHistory
from ..services.photos import PhotoIndex, PhotoMatch, build_index, indexed_photos, local_file
from ..services.project_checklist import carry_answers
from ..services.scheduling import VisitScheduler
from ..services.transcription import Transcriber
from ..services.usage import Meter, midnight, spent_since
from ..services.visits import (
    CONFIRM_PREFIX,
    CONTACT_PREFIX,
    RELEASE_PREFIX,
    RESCHEDULE_PREFIX,
    SLOT_PREFIX,
    ButtonOutcome,
    agent_notification,
    ask_reschedule,
    choose_slot,
    confirm_visit,
    contact_client,
    contact_shared,
    due_reminders,
    release_to_bot,
)
from .queue import ConversationBatch, ConversationQueue

logger = logging.getLogger("telegram_bot")

RESET_COMMANDS = {"/reiniciar", "/reset", "/nuevo"}
RESET_REPLY = "Listo, empezamos de nuevo. ¿Estás buscando para comprar, alquilar, o querés vender tu propiedad?"
NON_TEXT_REPLY = "Por ahora solo puedo leer mensajes de texto, fotos y audios. ¿Me lo escribís?"
PHOTO_NOT_RECOGNIZED = ("No reconozco esa foto entre nuestras propiedades. Si es de nuestra web o de un anuncio nuestro, "
                        "mandame el código (por ejemplo PROP-001) o mirá todas acá: {website}\n"
                        "Si es una casa que te gusta, contame cómo es y te busco algo parecido.")
PHOTO_UNREADABLE = "No pude abrir esa imagen. ¿Me la mandás de nuevo como foto?"
AUDIO_UNAVAILABLE = "Por ahora no puedo escuchar audios. ¿Me escribís lo que necesitás?"
AUDIO_TOO_LONG = "Tu audio es un poco largo para mí (máximo {minutes} minutos). ¿Me mandás uno más corto o me lo escribís?"
AUDIO_NOT_UNDERSTOOD = "No pude entender bien el audio. ¿Me lo repetís o me lo escribís?"
NOT_A_PROPERTY_PHOTO = ("Recibí tu foto, pero no parece de una propiedad. Si buscás una casa, departamento o terreno, "
                        "contame qué necesitás (comprar o alquilar, zona y presupuesto) y te busco opciones.")
HANDOVER_NOTICE = "Le pasé tu mensaje a tu asesor, que te está atendiendo personalmente. Te responde a la brevedad."
PHOTO_LOOKS_LIKE = "Tu foto se parece a más de una de nuestras propiedades:\n{options}\n¿Me decís cuál es?"
SHARE_NUMBER = "📱 Compartir mi número"
# The same messages for clients who write in Portuguese (core.language picks one).
RESET_REPLY_PT = "Pronto, começamos de novo. Você procura para comprar, alugar, investir, ou quer vender seu imóvel?"
NON_TEXT_REPLY_PT = "Por enquanto só consigo ler mensagens de texto, fotos e áudios. Pode me escrever?"
PHOTO_NOT_RECOGNIZED_PT = ("Não reconheço essa foto entre os nossos imóveis. Se for do nosso site ou de um anúncio nosso, "
                           "me mande o código (por exemplo PROP-001) ou veja todos aqui: {website}\n"
                           "Se for uma casa que você gosta, me conte como é e eu busco algo parecido.")
PHOTO_UNREADABLE_PT = "Não consegui abrir essa imagem. Pode me mandar de novo como foto?"
AUDIO_UNAVAILABLE_PT = "Por enquanto não consigo ouvir áudios. Pode me escrever o que você precisa?"
AUDIO_TOO_LONG_PT = ("Seu áudio é um pouco longo para mim (máximo {minutes} minutos). Pode mandar um mais curto ou me "
                     "escrever?")
AUDIO_NOT_UNDERSTOOD_PT = "Não consegui entender bem o áudio. Pode repetir ou me escrever?"
NOT_A_PROPERTY_PHOTO_PT = ("Recebi sua foto, mas não parece de um imóvel. Se você procura uma casa, apartamento ou terreno, "
                           "me conte o que precisa (comprar, alugar ou investir, região e orçamento) e te busco opções.")
HANDOVER_NOTICE_PT = "Passei sua mensagem para o seu corretor, que está te atendendo pessoalmente. Ele te responde em breve."
PHOTO_LOOKS_LIKE_PT = "Sua foto parece com mais de um dos nossos imóveis:\n{options}\nPode me dizer qual é?"
SHARE_NUMBER_PT = "📱 Compartilhar meu número"


async def poll(telegram: TelegramClient, queue: ConversationQueue, redis: Redis,
               on_callback: Callable[[TelegramCallback], Awaitable[None]] | None = None) -> None:
    offset = None
    while True:
        try:
            if offset is None:
                offset = int(await redis.get(key("telegram", "offset")) or 0)
            updates = await telegram.get_updates(offset)
            for update in updates:
                callback = parse_callback(update)
                if callback and on_callback:
                    try:
                        await on_callback(callback)
                    except Exception:  # a failing button must not stop polling
                        logger.exception("button %s failed", callback.data)
                message = parse_update(update)
                if message:
                    await queue.push("telegram", message.chat_id, message.as_dict())
                    logger.info("received message from chat %s", message.chat_id)
                # Advance only after the message is safely queued, so a Redis drop re-fetches it instead of losing it.
                offset = max(offset, update["update_id"] + 1)
                await redis.set(key("telegram", "offset"), offset)
        except (httpx.HTTPError, TelegramError, RedisError) as error:
            logger.warning("polling interrupted (%s: %s), retrying in 3s", type(error).__name__, error)
            await asyncio.sleep(3)


async def work(bot: "Bot", queue: ConversationQueue) -> None:
    while True:
        try:
            for batch in await queue.take_due():
                await handle_batch(bot, batch)
        except RedisError as error:  # Redis unreachable (seen for hours): one line, not a traceback every few seconds
            logger.warning("queue unavailable (%s: %s), retrying in 3s", type(error).__name__, error)
            await asyncio.sleep(3)
        except Exception:  # one bad conversation must not stop the bot
            logger.exception("failed to process a conversation batch")
        await asyncio.sleep(0.5)


START_PAYLOAD = re.compile(r"^/start(?:@\w+)?(?:\s+([A-Za-z0-9_-]{1,64}))?\s*$", re.IGNORECASE)
# Where a t.me/<bot>?start=… link was put: "web-PROP-001" is the website's button of that listing, "web" its general
# button. A new place (an ad, a QR on a sign) gets its own word here.
START_SOURCES = {"web"}


def parse_start(text: str) -> tuple[bool, str | None, str | None]:
    """(is it /start, where the link was, which listing). Telegram sends `/start web-PROP-001` when someone opens
    t.me/<bot>?start=web-PROP-001; links made before the source was added carry the listing alone (website)."""
    match = START_PAYLOAD.match(text.strip())
    if not match:
        return False, None, None
    payload = match.group(1)
    if not payload:
        return True, None, None
    source, _, rest = payload.partition("-")
    if source.lower() in START_SOURCES:
        return True, source.lower(), rest.upper() or None
    return True, "web", payload.upper()


def for_agent(text: str) -> str:
    """What the client did, as the agent attending them reads it: a website button is not "/start web-PROP-009"."""
    is_start, source, listing = parse_start(text)
    if not is_start:
        return text
    if listing:
        return f"🔗 Tocó «Consultar» en el catálogo, en la propiedad {listing}"
    return "🔗 Abrió el chat desde el catálogo" if source else "(volvió a abrir el chat)"


async def client_language(user_id: str, language_code: str | None) -> str:
    """What a client is answered in: the language they last wrote in, or their Telegram app's for a new client."""
    async with SessionLocal() as session:
        known = await session.scalar(select(Lead.language).where(Lead.telegram_user_id == user_id).limit(1))
    return known or from_telegram(language_code)


async def handle_batch(bot: "Bot", batch: ConversationBatch) -> None:
    last = batch.messages[-1]
    with speaking(await client_language(last.get("user_id", batch.conversation), last.get("language_code"))):
        await _handle_batch(bot, batch)


async def _handle_batch(bot: "Bot", batch: ConversationBatch) -> None:
    telegram, service, history, photo_index = bot.telegram, bot.service, bot.history, bot.photo_index
    chat = batch.conversation
    events = [m for m in batch.messages if m.get("event") == DRAFT_EVENT]
    if events:  # their project was read: the bot writes first (what it still needs), then reads what they sent
        await handle_draft_event(bot, chat, events[-1])
        batch = replace(batch, messages=[m for m in batch.messages if not m.get("event")])
        if not batch.messages:
            return
    text_messages = [m for m in batch.messages if m.get("text")]
    answer = next((m for m in reversed(text_messages) if m.get("reply_to")), None)
    if answer:  # an advisor answering a client's question by replying to its message (services/knowledge.py)
        async with SessionLocal() as session:
            outcome = await knowledge.answered(session, chat, answer["reply_to"], answer["text"], datetime.now(UTC))
        if outcome:
            logger.info("chat %s answered a client's question", chat)
            await apply_outcome(bot, outcome)
            return
    location_messages = [m for m in batch.messages if m.get("latitude") is not None]
    photo_messages = [m for m in batch.messages if m.get("photo_file_id")]
    voice_messages = [m for m in batch.messages if m.get("voice_file_id")]
    document_messages = [m for m in batch.messages if m.get("document_file_id")]
    contact = next((m for m in batch.messages if m.get("contact_phone")), None)
    if contact and (awaited := await bot.handover.pop_awaited_contact("telegram", chat)):
        # The client tapped "Compartir mi número" after the agent asked for it (for a visit or a handoff).
        async with SessionLocal() as session:
            if awaited.startswith(handoffs.AWAITING_PREFIX):
                outcome = await handoffs.contact_shared(session, UUID(awaited.removeprefix(handoffs.AWAITING_PREFIX)),
                                                        contact["user_id"], contact["contact_phone"])
            else:
                outcome = await contact_shared(session, UUID(awaited), contact["user_id"], contact["contact_phone"])
        logger.info("chat %s shared their number -> %s", chat, outcome.status)
        await apply_outcome(bot, outcome)
        return
    agent_chat = await bot.handover.agent_for("telegram", chat)
    if agent_chat:
        # An agent is handling this client personally: the bot stays silent and forwards what the client writes.
        sender_name = batch.messages[-1].get("name") or "El cliente"
        files = [m for m in batch.messages if m.get("photo_file_id") or m.get("voice_file_id")
                 or m.get("document_file_id")]
        words = [m for m in text_messages if m not in files]  # a file's caption goes with the file
        await telegram.send_message(agent_chat, f"💬 {sender_name} escribió al bot:\n"
                                    + "\n".join(for_agent(m["text"]) for m in words) if words
                                    else f"💬 {sender_name} te mandó esto por el bot:")
        for message in files:  # the photo, audio or PDF itself (a price list after she took the brochure)
            try:
                await telegram.copy_message(agent_chat, chat, message["message_id"])
            except (httpx.HTTPError, TelegramError):
                logger.warning("could not pass a file of chat %s to its agent", chat, exc_info=True)
        if await bot.handover.first_forward("telegram", chat):
            await send(telegram, chat, pick(HANDOVER_NOTICE, HANDOVER_NOTICE_PT), None)
        return
    if any(m["text"].strip().lower() in RESET_COMMANDS for m in text_messages):
        await history.clear("telegram", chat)
        async with SessionLocal() as session:
            await forget_saved_search(session, text_messages[-1]["user_id"])
        await send(telegram, chat, pick(RESET_REPLY, RESET_REPLY_PT), None)
        return
    if service.guardrails:
        signature = " ".join([m["text"] for m in text_messages] + [m["photo_file_id"] for m in photo_messages]
                             + [m["voice_file_id"] for m in voice_messages]
                             + [m["document_file_id"] for m in document_messages]) or "<sin texto>"
        check = await service.guardrails.before_turn("telegram", chat, signature)
        if not check.allowed:
            logger.info("chat %s blocked by guardrails (%s)", chat, "notice sent" if check.reply else "silent")
            if check.reply:
                await send(telegram, chat, check.reply, None)
            return

    from_listing, entry_source, photo_description, documents = None, "chat", None, []
    if document_messages:
        # A brochure or price list for the advisor (Captaciones): read on our server and by one cheap AI call.
        if service.guardrails:
            allowed = await service.guardrails.allow_document("telegram", chat)
            if not allowed.allowed:
                if allowed.reply:
                    await send(telegram, chat, allowed.reply, None)
                return
        try:
            await telegram.send_typing(chat)
        except (httpx.HTTPError, TelegramError):
            pass
        documents = await receive_documents(bot, chat, document_messages[-4:])
    elif photo_messages:
        if service.guardrails:
            allowed = await service.guardrails.allow_image("telegram", chat)
            if not allowed.allowed:
                if allowed.reply:
                    await send(telegram, chat, allowed.reply, None)
                return
        # Recognizing a client's photo is decided by code (fingerprint + keypoint matching), never by the AI.
        match, data = await recognize_photo(telegram, photo_index, chat, photo_messages[-1])
        if match.status == "none" and data and bot.describer:
            # Not one of ours: a vision model describes it and our search offers similar listings.
            description = await bot.describer.describe(data)
            if description and not description.es_propiedad:
                listed = await photo_price_list(bot, photo_messages[-1], data)  # a price list in a photo?
                if listed is None:
                    await send(telegram, chat, pick(NOT_A_PROPERTY_PHOTO, NOT_A_PROPERTY_PHOTO_PT), None)
                    return
                documents = [listed]
                logger.info("chat %s sent a photo of a price list", chat)
            elif description:
                photo_description = description.model_dump()
                logger.info("chat %s sent an unknown photo described as %s", chat, description.tipo)
        if match.status == "match":
            from_listing, entry_source = match.code, "foto"
            logger.info("chat %s sent a photo recognized as %s", chat, match.code)
        elif photo_description is None and not documents:  # (a price list goes on as the documents they send)
            await send(telegram, chat, await photo_reply(match), None)
            return
    elif not text_messages and not voice_messages and not location_messages:
        await send(telegram, chat, pick(NON_TEXT_REPLY, NON_TEXT_REPLY_PT), None)
        return

    if voice_messages:
        # Audio becomes text on our own server (Whisper); from here on it is handled like a typed message.
        heard, problem = await transcribe_voices(bot, chat, voice_messages)
        if problem:
            await send(telegram, chat, problem, None)
            return
        text_messages = sorted(text_messages + heard, key=lambda m: m["message_id"])

    try:
        await telegram.send_typing(chat)
    except (httpx.HTTPError, TelegramError):
        pass
    texts, buttons_pressed = [], []
    for message in text_messages:
        is_start, source, listing = parse_start(message["text"])
        if source and entry_source == "chat":
            entry_source = source
        if listing:
            from_listing = listing
            buttons_pressed.append(message["message_id"])
            texts.append(f"Me interesa la propiedad {listing} (la vi en el catálogo web)")
        else:
            texts.append("Hola" if is_start else message["text"])
    if entry_source == "foto" or photo_description:
        texts.insert(0, "Te mando una foto de una propiedad.")
    texts[:0] = [f"{PDF_LINE}{d.file_name}" for d in documents]
    location = None
    if location_messages:
        pin = location_messages[-1]
        location = (pin["latitude"], pin["longitude"])
        texts = texts or ["Te mando la ubicación."]
    sender = (text_messages or document_messages or photo_messages or voice_messages or location_messages)[-1]
    async with SessionLocal() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == settings.default_tenant_slug))
        result = await service.handle(session, tenant, channel="telegram", conversation=chat, user_ref=sender["user_id"],
                                      name=sender.get("name"), texts=texts,
                                      provider_message_ids=[f"{m['chat_id']}:{m['message_id']}" for m in batch.messages],
                                      from_listing=from_listing, entry_source=entry_source,
                                      photo_description=photo_description,
                                      language_hint=from_telegram(sender.get("language_code")), documents=documents,
                                      location=location)
    action = f"{result.intent or '-'} -> {result.plan}"
    logger.info("chat %s -> action=%s cards=%s photos=%s", chat, action, len(result.cards), len(result.photos))
    for message_id in buttons_pressed:  # "/start web-PROP-003" says nothing to them: the listing's card replaces it
        try:
            await telegram.delete_message(chat, message_id)
        except (httpx.HTTPError, TelegramError):
            logger.info("could not delete the /start of chat %s", chat)
    if result.reply and not (result.card_photo and await send_card(bot, chat, result.card_photo, result.reply,
                                                                   result.lead_id)):
        await send(telegram, chat, result.reply, result.lead_id)
    await send_cards(bot, chat, result.cards, result.lead_id)
    if result.closing:
        await send(telegram, chat, result.closing, result.lead_id)
    if result.photos:
        await send_listing_photos(bot, chat, result.photos)
    if result.booked_visit_id:
        await notify_agent(telegram, result.booked_visit_id)
    if result.handoff_id:
        await notify_handoff(bot, result.handoff_id, chat)
    if result.question_id:
        await ask_advisor(bot, result.question_id)
    if result.offer_id:
        await notify_offer(bot, result.offer_id)
    if result.offer_update:
        await notify_offer_documents(bot, *result.offer_update)
    for offer_id in ([result.draft_offer] if result.draft_offer else []) + result.also_read:
        start_draft(bot, offer_id, chat)
    for offer_id in ([result.ready_offer] if result.ready_offer else []) + result.also_ready:
        await notify_offer(bot, offer_id)


MAX_FILE_IDS = 5000  # photo ids kept in memory (more: forgotten, the photos are uploaded again)
DRAFT_EVENT = "borrador"   # queued by a reading that finished: the bot asks the sender what the project still needs
DRAFT_PURPOSE = "proyectos"
DRAFT_STUCK_MINUTES = 60   # a reading this old was lost (the bot restarted): the advisor gets the project as it is


def start_draft(bot: "Bot", offer_id: UUID, chat: str) -> None:
    task = asyncio.create_task(prepare_draft(bot, offer_id, chat))
    bot.tasks.add(task)
    task.add_done_callback(bot.tasks.discard)


async def prepare_draft(bot: "Bot", offer_id: UUID, chat: str) -> None:
    """Reads the whole project of a brochure offer (services/project_draft.py: 20 s to 2 min) away from the chat,
    then queues an event in the chat: the bot asks its sender what is missing, in order with what they write. Without
    the AI, over the day's budget or on any failure, the draft stays empty and the advisor gets the PDFs as they are.
    What was read before is not read again (services/project_update.py): a project already loaded only has its new
    price list read and compared, and the same PDFs read for another offer have that reading copied. A file that came
    after the reading (the price list of a brochure read without it) has the project read again with it, keeping what
    the sender had answered (project_checklist.carry_answers)."""
    try:
        async with SessionLocal() as session:
            offer = await session.get(SellerOffer, offer_id)
            if offer is None or offer.status != "pendiente":
                return
            now = datetime.now(UTC)
            spent = await spent_since(session, midnight(now), (DRAFT_PURPOSE,))
            documents = [(d, stored_file(d.stored_as)) for d in await seller_offers.documents_of(session, offer_id)]
            documents = [(d, path) for d, path in documents if path]
            brochure = next(((d.file_name, path.read_bytes()) for d, path in documents
                             if d.kind in ("brochure", "brochure_con_precios")), None)
            lists = [path.read_bytes() for d, path in documents if d.kind in WITH_PRICES]
            can_read = bot.project_reader is not None and spent < settings.draft_daily_usd
            project = await project_update.loaded_project(session, offer)
            earlier = await project_update.earlier_reading(session, offer, [d for d, _ in documents],
                                                           update=project is not None)
            sender = getattr(await session.get(Lead, earlier.lead_id), "name", None) if earlier else None
            files = sorted({d.sha256 for d, _ in documents if d.sha256})
            old, offer.draft, how = offer.draft, None, "read"
            if old is not None and set(files) <= set(old.get("files", [])):
                offer.draft, how = old, "already read with these files"
            elif project and not lists:
                offer.draft, how = project_update.known_draft(project), "already loaded"
            elif project and (earlier or can_read):
                read = earlier.draft["read"] if earlier else await project_update.read_list(
                    bot.project_reader, session, project, lists)
                offer.draft = project_update.update_draft(
                    project, await project_update.listings(session, project), read, now.date(),
                    reused=project_update.reused_from(earlier, sender) if earlier else None)
                how = "new price list of a loaded project"
            elif earlier:
                offer.draft = await asyncio.to_thread(project_update.reuse, earlier, offer.id,
                                                      brochure[1] if brochure else None, sender)
                how = f"copied from offer {earlier.id}"
            if offer.draft is None and can_read and (brochure or lists):  # new, or not the loaded project's list
                offer.draft, how = await project_draft.draft_project(
                    bot.project_reader, bot.service.manager.maps, offer.id, offer.project or "Proyecto", brochure,
                    lists, now.date()), "read"
            if offer.draft is None:
                offer.draft = old  # not read again (no AI, over the day's budget): it stays as it was
            elif offer.draft is not old:
                offer.draft["files"] = files
                if old is not None and not old.get("mode") and not offer.draft.get("mode"):
                    await carry_answers(offer.draft, old, now.date())
                    how += " again with a new file, keeping what the sender answered"
            if offer.draft is not None:
                logger.info("offer %s: project %s (%s units, %s set aside, %s photos)", offer_id, how,
                            len(offer.draft["units"]), len(offer.draft.get("doubtful", [])), len(offer.draft["photos"]))
            else:
                logger.info("offer %s: project not read (reader %s, spent today USD %.2f)", offer_id,
                            bool(bot.project_reader), spent)
            offer.draft_updated_at = now
            await session.commit()
    except Exception:
        logger.exception("could not read the project of offer %s: the advisor gets it as it came", offer_id)
    if bot.queue:
        await bot.queue.push("telegram", chat, {"event": DRAFT_EVENT, "offer_id": str(offer_id), "chat_id": chat,
                                                "user_id": chat, "message_id": 0, "text": None})


async def handle_draft_event(bot: "Bot", chat: str, event: dict) -> None:
    async with SessionLocal() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == settings.default_tenant_slug))
        result = await bot.service.handle(session, tenant, channel="telegram", conversation=chat,
                                          user_ref=event["user_id"], name=None, texts=[], provider_message_ids=[],
                                          draft_ready=UUID(event["offer_id"]))
    logger.info("chat %s: project of offer %s read -> %s", chat, event["offer_id"], result.plan)
    if result.reply:
        await send(bot.telegram, chat, result.reply, result.lead_id)
    for offer_id in ([result.ready_offer] if result.ready_offer else []) + result.also_ready:
        await notify_offer(bot, offer_id)


async def draft_deadlines(bot: "Bot", every_seconds: int = 600) -> None:
    """A sender silent for a day: the advisor gets the project with what is missing. A brochure whose price list
    never came: read as it is. A reading lost in a restart: the advisor gets the PDFs. Files of old decided offers are
    deleted (seller_offers.forget_old_files)."""
    while True:
        try:
            async with SessionLocal() as session:
                ready, to_read = await seller_offers.overdue_drafts(session, datetime.now(UTC),
                                                                    settings.draft_wait_hours, DRAFT_STUCK_MINUTES)
            for offer_id in ready:
                await notify_offer(bot, offer_id)
            for offer_id, chat in to_read:
                start_draft(bot, offer_id, chat)
            async with SessionLocal() as session:
                pdfs, folders = await seller_offers.forget_old_files(session, datetime.now(UTC))
            if pdfs or folders:
                logger.info("old offers: %s PDFs and %s photo folders deleted", pdfs, folders)
        except Exception:  # deadlines must never stop the bot
            logger.exception("draft deadlines run failed")
        await asyncio.sleep(every_seconds)


async def receive_documents(bot: "Bot", chat: str, messages: list[dict]) -> list[ReceivedDocument]:
    """Each file they sent, sorted out by the code (services/documents.py): a PDF is opened on our server and read by
    the AI (one cheap call), and kept only if it is a brochure or a price list. Up to the Bot API's 20 MB it comes
    through the Bot API; a heavier one (most brochures) through MTProto (channels/telegram_files.py). One it cannot
    download (over `document_max_mb`, or MTProto not set up) reaches the advisor unread, by its Telegram id."""
    received = []
    for message in messages:
        name, size = message.get("document_name") or "documento.pdf", message.get("document_size") or 0
        document = ReceivedDocument(file_name=name, size_bytes=size, kind="no_pdf",
                                    telegram_file_id=message["document_file_id"], caption=(message.get("text") or "")[:500])
        received.append(document)
        form = file_format(name, message.get("document_mime"))  # a PDF; a price list in Excel, CSV or a photo
        if form is None:
            continue
        document.kind, document.suffix = "sin_leer", suffix_for(name, form)
        largest = settings.document_max_mb * 1024 * 1024 if form == "pdf" else MAX_READ_BYTES
        if size > largest or (size > MAX_READ_BYTES and bot.large_files is None):
            logger.info("chat %s sent a PDF of %.1f MB: not downloaded, it goes to the advisor unread", chat, size / 2**20)
            continue
        try:
            if size > MAX_READ_BYTES:
                data = await bot.large_files.download(chat, message["message_id"], largest)
            else:
                data = await bot.telegram.download_file(message["document_file_id"], max_bytes=MAX_READ_BYTES)
        except (httpx.HTTPError, TelegramError, LargeFileError):
            logger.warning("could not download a PDF of chat %s: it goes to the advisor unread", chat, exc_info=True)
            continue
        inspector = {"pdf": inspect, "hoja": inspect_sheet, "foto": inspect_image}[form]
        facts = await asyncio.to_thread(inspector, data)  # CPU-bound; keep the event loop free
        reading = await bot.reader.read(facts, name, document.caption) if bot.reader and facts.status == "ok" else None
        document.kind, document.some_prices = decide(facts, reading) if form == "pdf" else decide_file(facts, reading)
        document.pages = (facts.pages or None) if form == "pdf" else None
        document.reading = (reading.model_dump(exclude_none=True) if reading else {}) | facts.counts()
        document.read_by = ("ia" if reading else "codigo") if facts.status == "ok" else None
        document.data = data if document.kind in KEPT else None  # anything else is never written to disk
        logger.info("chat %s sent a %s of %s pages, %s prices -> %s (read by %s)", chat, form, facts.pages,
                    facts.prices, document.kind, document.read_by)
    return received


async def photo_price_list(bot: "Bot", message: dict, data: bytes) -> ReceivedDocument | None:
    """A photo that is not of a property may be a price list (a photo or a screenshot of it): read as a document
    (one cheap AI call), it is kept only if it is one."""
    if bot.reader is None:
        return None
    facts = await asyncio.to_thread(inspect_image, data)
    caption = (message.get("text") or "")[:500]
    reading = await bot.reader.read(facts, "foto.jpg", caption) if facts.status == "ok" else None
    kind, _ = decide_file(facts, reading)
    if kind != "lista_precios":
        return None
    return ReceivedDocument(file_name="Foto de la lista de precios.jpg", size_bytes=len(data), kind=kind,
                            telegram_file_id=f"{PHOTO_ID}{message['photo_file_id']}", caption=caption,
                            reading=reading.model_dump(exclude_none=True) | facts.counts(), read_by="ia", data=data,
                            suffix=".jpg")


async def transcribe_voices(bot: "Bot", chat: str, voices: list[dict]) -> tuple[list[dict], str | None]:
    """Returns the voice notes as text messages, or a reply explaining why they could not be used."""
    if bot.transcriber is None:
        return [], pick(AUDIO_UNAVAILABLE, AUDIO_UNAVAILABLE_PT)
    if bot.service.guardrails:
        allowed = await bot.service.guardrails.allow_audio("telegram", chat)
        if not allowed.allowed:
            return [], allowed.reply or ""
    heard = []
    for message in voices[-3:]:
        if (message.get("voice_seconds") or 0) > settings.audio_max_seconds:
            return [], pick(AUDIO_TOO_LONG, AUDIO_TOO_LONG_PT).format(minutes=settings.audio_max_seconds // 60)
        try:
            data = await bot.telegram.download_file(message["voice_file_id"])
        except (httpx.HTTPError, TelegramError):
            logger.warning("could not download audio from chat %s", chat, exc_info=True)
            return [], pick(AUDIO_NOT_UNDERSTOOD, AUDIO_NOT_UNDERSTOOD_PT)
        text = await bot.transcriber.transcribe(data)
        logger.info("chat %s sent %ss of audio -> %s chars", chat, message.get("voice_seconds"), len(text))
        if not text:
            return [], pick(AUDIO_NOT_UNDERSTOOD, AUDIO_NOT_UNDERSTOOD_PT)
        heard.append({**message, "text": text})
    return heard, None


async def ask_advisor(bot: "Bot", question_id: UUID) -> None:
    """The client's question, for the advisor to answer by replying to it (services/knowledge.py)."""
    async with SessionLocal() as session:
        chat, text = await knowledge.prompt(session, question_id)
        if not chat:
            return
        try:
            sent = await bot.telegram.ask_for_reply(chat, text, "Tu respuesta para el cliente")
        except (httpx.HTTPError, TelegramError):
            logger.exception("could not ask the advisor question %s", question_id)
            return
        await knowledge.prompted(session, question_id, chat, sent["message_id"])


async def notify_handoff(bot: "Bot", handoff_id, chat: str) -> None:
    """Tell the agent a client needs a person, with the recent chat so they do not have to ask again."""
    async with SessionLocal() as session:
        notice = await handoffs.handoff_notice(session, handoff_id, await bot.history.get("telegram", chat))
    if notice is None:
        logger.info("handoff %s opened; no agent with Telegram to notify", handoff_id)
        return
    try:
        await bot.telegram.send_message(notice.chat_id, notice.text, notice.buttons)
        logger.info("agent notified about handoff %s", handoff_id)
    except (httpx.HTTPError, TelegramError):
        logger.exception("could not notify agent about handoff %s", handoff_id)


async def notify_offer(bot: "Bot", offer_id) -> None:
    """Tell the advisor an owner offered a property, with the buttons to accept or decline it. A brochure's PDFs go
    first, so the buttons stay at the bottom."""
    async with SessionLocal() as session:
        notice = await seller_offers.notice(session, offer_id)
        _, _, files = await seller_offers.files_for_advisor(session, offer_id)
    if notice is None:
        logger.info("offer %s filed; no agent with Telegram to notify (it waits in the panel)", offer_id)
        return
    for file_id, caption in files:
        try:
            await bot.telegram.send_document(notice.chat_id, file_id, caption)
        except (httpx.HTTPError, TelegramError):
            logger.warning("could not send a PDF of offer %s to the agent (it is in the panel)", offer_id, exc_info=True)
    try:
        await bot.telegram.send_message(notice.chat_id, notice.text, notice.buttons)
        logger.info("agent notified about offered property %s", offer_id)
    except (httpx.HTTPError, TelegramError):
        logger.exception("could not notify agent about offered property %s", offer_id)


async def notify_offer_documents(bot: "Bot", offer_id, document_ids: list) -> None:
    """PDFs that complete a brochure the advisor has not decided yet (the price list, after the bot asked for it)."""
    async with SessionLocal() as session:
        offer = await session.get(SellerOffer, offer_id)
        if offer is None or offer.status != "pendiente":
            return
        chat, line, files = await seller_offers.files_for_advisor(session, offer_id, document_ids)
    if not chat:
        return
    try:
        await bot.telegram.send_message(chat, line)
        for file_id, caption in files:
            await bot.telegram.send_document(chat, file_id, caption)
    except (httpx.HTTPError, TelegramError):
        logger.exception("could not send the new PDFs of offer %s to the agent (they are in the panel)", offer_id)


async def tell_offer_decisions(bot: "Bot", every_seconds: int = 5) -> None:
    """Offers decided in the panel: the owner (and the advisor, when they get the owner's number) hear it within
    seconds. Decisions taken with the Telegram buttons are told at once by the button itself."""
    while True:
        await asyncio.sleep(every_seconds)
        try:
            async with SessionLocal() as session:
                claimed = await seller_offers.claim_untold(session)
                await session.commit()
                for offer_id in claimed:
                    outcome = await seller_offers.tell(session, offer_id)
                    await session.commit()
                    if outcome:
                        await apply_outcome(bot, outcome)
                        logger.info("owner told the decision on offered property %s (%s)", offer_id, outcome.status)
        except Exception:  # the next run tries the next ones; a claimed one is not told twice
            logger.exception("telling offer decisions failed")


async def notify_agent(telegram: TelegramClient, visit_id) -> None:
    async with SessionLocal() as session:
        notice = await agent_notification(session, visit_id)
    if notice is None:
        logger.info("visit %s pre-booked; agent has no Telegram connected", visit_id)
        return
    try:
        await telegram.send_message(notice.chat_id, notice.text, notice.buttons)
        logger.info("agent notified about visit %s", visit_id)
    except (httpx.HTTPError, TelegramError):
        logger.exception("could not notify agent about visit %s", visit_id)


@dataclass
class Bot:
    telegram: TelegramClient
    service: ConversationService
    history: ConversationHistory
    handover: Handover
    photo_index: PhotoIndex | None = None
    describer: PhotoDescriber | None = None  # describes unknown client photos; None without an Anthropic key
    transcriber: Transcriber | None = None    # voice notes to text (local Whisper)
    reader: DocumentReader | None = None      # reads PDFs (brochures); None without an Anthropic key: the code alone
    large_files: LargeFiles | None = None     # PDFs over 20 MB (MTProto); None without an app id from my.telegram.org
    project_reader: ProjectReader | None = None  # brochure step 2: reads the whole project; None: the code cannot
    queue: ConversationQueue | None = None    # where a project read in the background asks its sender what is missing
    tasks: set = field(default_factory=set)   # background readings running (kept so they are not garbage collected)
    file_ids: dict[str, str] = field(default_factory=dict)  # photo URL -> its Telegram file id (sent before)


def parse_button(data: str) -> tuple[str, UUID, int | None] | None:
    """Button data: vc:<uuid> -> (vc:, uuid, None); vt:<uuid>:<minutes> -> (vt:, uuid, minutes)."""
    prefix, _, rest = data.partition(":")
    visit_part, _, extra = rest.partition(":")
    try:
        return f"{prefix}:", UUID(visit_part), int(extra) if extra else None
    except ValueError:
        return None


async def handle_button(bot: Bot, callback: TelegramCallback) -> None:
    parsed = parse_button(callback.data)
    if parsed is None:
        await bot.telegram.answer_callback(callback.id, "Botón inválido.")
        return
    prefix, visit_id, extra = parsed
    scheduler, calendar = bot.service.scheduler, bot.service.scheduler.calendar if bot.service.scheduler else None
    async with SessionLocal() as session:
        if prefix == CONFIRM_PREFIX:
            confirmed = await confirm_visit(session, calendar, visit_id, callback.user_id)
            outcome = ButtonOutcome(confirmed.status, confirmed.agent_toast, confirmed.agent_text,
                                    confirmed.client_chat, confirmed.client_text)
        elif prefix == RESCHEDULE_PREFIX and scheduler:
            outcome = await ask_reschedule(session, scheduler, visit_id, callback.user_id)
        elif prefix == SLOT_PREFIX and scheduler and extra is not None:
            outcome = await choose_slot(session, scheduler, calendar, visit_id, extra, callback.user_id)
        elif prefix == CONTACT_PREFIX:
            outcome = await contact_client(session, visit_id, callback.user_id)
        elif prefix == RELEASE_PREFIX:
            outcome = await release_to_bot(session, visit_id, callback.user_id)
        elif prefix == handoffs.TAKE_PREFIX:
            outcome = await handoffs.take(session, visit_id, callback.user_id)  # here the id is a handoff id
        elif prefix == handoffs.CLOSE_PREFIX:
            outcome = await handoffs.close(session, visit_id, callback.user_id)
        elif prefix in (seller_offers.ACCEPT_PREFIX, seller_offers.DECLINE_PREFIX):  # the id is an offered property's
            outcome = await seller_offers.decide_on_telegram(session, visit_id, prefix == seller_offers.ACCEPT_PREFIX,
                                                             callback.user_id)
        elif prefix == knowledge.SAVE_PREFIX:  # the id is a client's question the advisor answered
            outcome = await knowledge.save(session, visit_id, callback.user_id)
        elif prefix == knowledge.ONCE_PREFIX:
            outcome = await knowledge.once(session, visit_id)
        else:
            outcome = ButtonOutcome("unavailable", "Esta acción ya no está disponible.")
    logger.info("button %s on visit %s by %s -> %s", prefix, visit_id, callback.user_id, outcome.status)
    await bot.telegram.answer_callback(callback.id, outcome.toast)
    await apply_outcome(bot, outcome, callback)


async def apply_outcome(bot: Bot, outcome: ButtonOutcome, callback: TelegramCallback | None = None) -> None:
    """Carries out what the visit service decided: Telegram messages and hand-over state."""
    telegram = bot.telegram
    if outcome.presser_text and callback and callback.chat_id and callback.message_id:
        await telegram.edit_message(callback.chat_id, callback.message_id, outcome.presser_text)
    if outcome.client_chat and (outcome.client_text or outcome.client_buttons):
        text = outcome.client_text or "Elegí otro horario:"
        if outcome.ask_client_contact:
            button = SHARE_NUMBER_PT if outcome.client_language == "pt" else SHARE_NUMBER
            await telegram.ask_for_contact(outcome.client_chat, text, button)
        elif outcome.client_buttons:
            await telegram.send_message(outcome.client_chat, text, outcome.client_buttons)
        elif outcome.handover:
            await telegram.send_and_hide_keyboard(outcome.client_chat, text)
        else:
            await send(telegram, outcome.client_chat, text, None)
        await bot.history.append("telegram", outcome.client_chat, {"role": "assistant", "content": text})
    if outcome.awaiting_contact:
        await bot.handover.await_contact("telegram", *outcome.awaiting_contact)
    if outcome.agent_chat and outcome.agent_text:
        await telegram.send_message(outcome.agent_chat, outcome.agent_text, outcome.agent_buttons or None)
    if outcome.handover:
        await bot.handover.start("telegram", *outcome.handover)
    if outcome.end_handover:
        await bot.handover.end("telegram", outcome.end_handover)
    if outcome.notify_agent_visit:
        await notify_agent(telegram, outcome.notify_agent_visit)


async def recognize_photo(telegram: TelegramClient, photo_index: PhotoIndex | None, chat: str,
                          message: dict) -> tuple[PhotoMatch, bytes | None]:
    try:
        data = await telegram.download_photo(message["photo_file_id"])
    except (httpx.HTTPError, TelegramError):
        logger.warning("could not download photo from chat %s", chat, exc_info=True)
        return PhotoMatch("invalid"), None
    if photo_index is None or not len(photo_index):
        return PhotoMatch("none"), data
    return await asyncio.to_thread(photo_index.match, data), data  # CPU-bound; keep the event loop free


async def photo_reply(match: PhotoMatch) -> str:
    if match.status == "invalid":
        return pick(PHOTO_UNREADABLE, PHOTO_UNREADABLE_PT)
    if match.status == "ambiguous":
        async with SessionLocal() as session:
            titles = {code: title for code, title in await session.execute(
                select(Property.reference_code, Property.title).where(Property.reference_code.in_(match.candidates)))}
        options = "\n".join(f"• {code}: {titles.get(code, '')}" for code in match.candidates)
        return pick(PHOTO_LOOKS_LIKE, PHOTO_LOOKS_LIKE_PT).format(options=options)
    return pick(PHOTO_NOT_RECOGNIZED, PHOTO_NOT_RECOGNIZED_PT).format(website=settings.public_website_url)


async def send_album(bot: "Bot", chat: str, urls: list[str] | tuple[str, ...], caption: str | None = None) -> bool:
    """Listing photos as one album (`caption` under them). A photo sent before goes by the id Telegram gave it, not
    uploaded again. False when none of the photos is here."""
    kept, photos = [], []
    for url in list(urls)[:10]:
        if url in bot.file_ids:
            kept.append(url)
            photos.append((url, bot.file_ids[url]))
        elif (path := local_file(url)) is not None and path.is_file():
            kept.append(url)
            photos.append((path.name, path.read_bytes()))
    if not photos:
        return False
    ids = await bot.telegram.send_photos(chat, photos, caption=caption)
    if len(ids) == len(kept):
        if len(bot.file_ids) > MAX_FILE_IDS:
            bot.file_ids.clear()
        bot.file_ids.update(zip(kept, ids, strict=True))
    return True


async def send_listing_photos(bot: "Bot", chat: str, urls: list[str]) -> None:
    try:
        await send_album(bot, chat, urls)
    except (httpx.HTTPError, TelegramError):
        logger.exception("sending listing photos failed for chat %s", chat)


async def send_cards(bot: "Bot", chat: str, cards: list, lead_id) -> None:
    """Each result as its own message: its photos as an album with its card under them (the card alone without
    photos, or when it is longer than a caption), and a map pin as a venue (dialogue/cards.py)."""
    for item in cards:
        if isinstance(item, Pin):
            try:
                await bot.telegram.send_venue(chat, item.latitude, item.longitude, item.name, item.address)
            except (httpx.HTTPError, TelegramError):
                logger.exception("sending a map pin failed for chat %s", chat)
            continue
        if isinstance(item, Card) and item.photos and len(plain(item.text)) <= 1024:
            try:
                if await send_album(bot, chat, item.photos, caption=item.text):
                    await log_sent(lead_id, chat, item.text)
                    continue
            except (httpx.HTTPError, TelegramError):
                logger.exception("sending a result's photos failed for chat %s", chat)
        await send(bot.telegram, chat, item.text, lead_id)


async def send_card(bot: "Bot", chat: str, photo_url: str, text: str, lead_id) -> bool:
    """A listing's photo with the reply as its caption (what they opened on the website, at a glance). False when it
    cannot go that way (no file, a caption too long, Telegram failing): then the reply goes as a plain message."""
    if len(plain(text)) > 1024:
        return False
    try:
        if not await send_album(bot, chat, [photo_url], caption=text):
            return False
    except (httpx.HTTPError, TelegramError):
        logger.exception("sending the listing card failed for chat %s", chat)
        return False
    await log_sent(lead_id, chat, text)
    return True


async def log_sent(lead_id, chat: str, text: str, status: str = "sent") -> None:
    async with SessionLocal() as session:
        session.add(OutboundMessage(lead_id=lead_id, channel="telegram", recipient=chat, text=text[:4000],
                                    status=status, attempts=1))
        await session.commit()


async def send(telegram: TelegramClient, chat: str, text: str, lead_id) -> None:
    status = "sent"
    try:
        await telegram.send_message(chat, text)
    except (httpx.HTTPError, TelegramError):
        logger.exception("sendMessage failed for chat %s", chat)
        status = "failed"
    await log_sent(lead_id, chat, text, status)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    telegram = TelegramClient(settings.telegram_bot_token)
    if await telegram.webhook_url():
        raise SystemExit("This bot has a webhook configured; polling would conflict. Remove it with deleteWebhook first.")
    redis = create_redis()
    await redis.ping()
    async with SessionLocal() as session:
        tenant_id = await session.scalar(select(Tenant.id).where(Tenant.slug == settings.default_tenant_slug))
        if not tenant_id:
            raise SystemExit(f"Tenant '{settings.default_tenant_slug}' does not exist. Run scripts/seed_demo.py first.")
        photos = await indexed_photos(session, tenant_id)
        photo_index = await build_index(session, tenant_id, photos)
    logger.info("photo recognition ready (%s listing photos indexed)", len(photo_index))
    history = ConversationHistory(redis)
    calendar = GoogleCalendarClient.from_settings()
    llm = build_llm_provider()
    if hasattr(llm, "meter"):
        llm.meter = Meter("chat")  # what each turn costs (RECOMMENDER.md, phase 4)
    service = ConversationService(llm, GoogleMapsClient.from_settings(), history,
                                  guardrails=Guardrails(redis), scheduler=VisitScheduler(calendar) if calendar else None)
    logger.info("google calendar %s", "connected" if calendar else "not configured (visits go to agents by hand)")
    queue = ConversationQueue(redis)
    describer = PhotoDescriber.from_settings()
    if describer:
        describer.meter = Meter("fotos_cliente")
    logger.info("unknown photos: %s", f"described by {settings.anthropic_vision_model}" if describer else "not described")
    transcriber = Transcriber()
    async with SessionLocal() as session:
        places = await session.execute(select(Property.city, Property.neighborhood)
                                       .where(Property.tenant_id == tenant_id, Property.status == "disponible").distinct())
        transcriber.set_places([name for row in places for name in row])
    await asyncio.to_thread(transcriber.warm_up)  # loads Whisper now, so the first audio is not slow
    logger.info("voice notes: whisper %s", settings.whisper_model)
    reader = DocumentReader.from_settings()
    if reader:
        reader.meter = Meter("documentos")
    logger.info("PDFs (brochures): %s", f"read by {settings.document_model}" if reader else "sorted out by the code alone")
    large_files = LargeFiles.from_settings()
    logger.info("PDFs over 20 MB: %s", f"downloaded up to {settings.document_max_mb} MB (MTProto)" if large_files
                else "not downloaded (no TELEGRAM_API_ID): they reach the advisor unread")
    project_reader = ProjectReader.from_settings()
    if project_reader:
        project_reader.meter = Meter(DRAFT_PURPOSE)
    logger.info("brochure projects: %s", f"read by {settings.document_model}, checked by the code" if project_reader
                and settings.project_drafts else "not read (the advisor gets the PDFs as they come)")
    bot = Bot(telegram, service, history, Handover(redis), photo_index, describer, transcriber, reader, large_files,
              project_reader, queue)
    logger.info("bot running (llm=%s model=%s, replies %s)", type(llm).__name__, getattr(llm, "model", "-"),
                "reworded by the AI and checked" if settings.reply_rewording else "from templates only")

    async def on_button(callback: TelegramCallback) -> None:
        await handle_button(bot, callback)

    await asyncio.gather(poll(telegram, queue, redis, on_button), work(bot, queue), reminders(telegram),
                         refresh_photo_index(bot, tenant_id, photos), tell_offer_decisions(bot), draft_deadlines(bot))


async def refresh_photo_index(bot: Bot, tenant_id, photos: list[tuple[str, str]], every_seconds: int = 60) -> None:
    """Photos uploaded in the panel, or listings sold/withdrawn there, reach photo recognition within a minute."""
    while True:
        await asyncio.sleep(every_seconds)
        try:
            async with SessionLocal() as session:
                current = await indexed_photos(session, tenant_id)
                if current == photos:
                    continue
                bot.photo_index = await build_index(session, tenant_id, current)
            photos = current
            logger.info("photo index rebuilt (%s listing photos)", len(bot.photo_index))
        except Exception:  # a failed rebuild keeps the previous index
            logger.exception("photo index rebuild failed")


async def reminders(telegram: TelegramClient, every_seconds: int = 300) -> None:
    """Day-before reminders: to client and agent for confirmed visits, to the agent for still-unconfirmed ones."""
    while True:
        try:
            async with SessionLocal() as session:
                due = await due_reminders(session)
            for reminder in due:
                await send(telegram, reminder.chat_id, reminder.text, None)
            if due:
                logger.info("sent %s visit reminders", len(due))
        except Exception:  # reminders must never stop the bot
            logger.exception("reminder run failed")
        await asyncio.sleep(every_seconds)


if __name__ == "__main__":
    asyncio.run(main())
