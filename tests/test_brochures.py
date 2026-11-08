"""Captaciones, brochure mode (07/11/2026): someone sends a project's brochure and/or price list in PDF. The code opens
it and the AI only reads what it is; the code decides: a brochure without prices gets "¿tenés la lista de precios?",
anything else than a brochure is not kept, and the advisor gets the PDFs on Telegram and in the panel."""
import json

import httpx
import pytest
from sqlalchemy import func, select
from test_conversation import SIGNED, ScriptedLLM, make_service

from app.ai.documents import DocumentReader, DocumentReading
from app.channels.telegram import parse_update
from app.channels.telegram_files import LargeFileError, LargeFiles
from app.core.config import settings
from app.dialogue import replies
from app.dialogue.understanding import shortcut
from app.models import Agent, Lead, OfferDocument, SellerOffer
from app.services import seller_offers
from app.services.documents import ReceivedDocument, decide, inspect, stored_file
from app.services.guardrails import TOO_MANY_DOCUMENTS, Guardrails
from app.workers.queue import ConversationBatch
from app.workers.telegram_bot import Bot, _handle_batch, receive_documents

KEY = {"X-API-Key": "test-key"}
BROCHURE_TEXT = ["Boqueron Plaza", "Viviendas + Oficinas en Ciudad del Este", "Una torre residencial de 123 unidades",
                 "Amenities: piscina, gimnasio, quincho y lobby", "Ubicacion: calle Fortin Pirizal", "Entrega 2028"]
PRICE_LIST_TEXT = ["BOQUERON PLAZA - Lista de precios para agentes", "Piso Unidad Tipologia Sup. m2 Precio USD Estado",
                   *[f"{floor} {floor}0{n} 1 dormitorio 58,60 USD {80 + floor}.{n}00 Disponible"
                     for floor in range(2, 5) for n in range(1, 4)]]


def make_pdf(*pages: list[str]) -> bytes:
    """A real PDF with these lines of text on each page (a page without lines is like a scanned image)."""
    def escape(line: str) -> str:
        return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    bodies: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>",
                           f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(len(pages)))}] "
                           f"/Count {len(pages)} >>".encode(),
                           b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    for index, lines in enumerate(pages):
        stream = "".join(f"BT /F1 10 Tf 40 {800 - 14 * n} Td ({escape(line)}) Tj ET\n"
                         for n, line in enumerate(lines)).encode("latin-1")
        bodies.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
                      f"/Contents {5 + 2 * index} 0 R >>".encode())
        bodies.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream")
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(bodies, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(bodies) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(bodies) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def reading(tipo="brochure", **fields) -> DocumentReading:
    return DocumentReading(tipo=tipo, **({"proyecto": "Boquerón Plaza", "ciudad": "Ciudad del Este",
                                          "tipos": ["departamento", "oficina"], "unidades": 223,
                                          "resumen": "Torre de viviendas y oficinas frente a la plaza."} | fields))


def received(kind="brochure", name="Brochure Boqueron.pdf", **fields) -> ReceivedDocument:
    """A PDF already sorted out by the code, as the Telegram worker hands it to the conversation."""
    defaults = {"proyecto": "Boquerón Plaza", "ciudad": "Ciudad del Este", "tipos": ["departamento"],
                "resumen": "Torre de viviendas."} if kind != "otro" else {"que_es": "un contrato de alquiler"}
    return ReceivedDocument(file_name=name, size_bytes=2_400_000, kind=kind, telegram_file_id=f"FILE-{name}",
                            pages=19, reading=defaults | fields, read_by="ia",
                            data=None if kind in ("otro", "sin_leer") else b"%PDF-1.4 test")


@pytest.fixture(autouse=True)
def documents_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "documents_dir", str(tmp_path / "documents"))
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    monkeypatch.setattr(settings, "project_drafts", False)  # step 1 alone: step 2 is in test_project_drafts.py
    return tmp_path / "documents"


async def send_pdfs(service, session, tenant, *documents, user="555", caption=""):
    texts = [f"Te mando un PDF: {d.file_name}" for d in documents] + ([caption] if caption else [])
    return await service.handle(session, tenant, channel="telegram", conversation=user, user_ref=user, name="Ana",
                                texts=texts, provider_message_ids=[f"{user}:{d.file_name}" for d in documents],
                                documents=list(documents))


async def talk(service, session, tenant, text, user="555"):
    return await service.handle(session, tenant, channel="telegram", conversation=user, user_ref=user, name="Ana",
                                texts=[text], provider_message_ids=[f"{user}:{text}"])


# ---------- What the code reads in a PDF ----------

def test_the_code_counts_the_prices_of_a_price_list_and_finds_none_in_a_brochure():
    brochure = inspect(make_pdf(BROCHURE_TEXT, BROCHURE_TEXT[2:]))
    price_list = inspect(make_pdf(PRICE_LIST_TEXT))
    assert (brochure.status, brochure.pages, brochure.text_pages, brochure.prices) == ("ok", 2, 2, 0)
    assert "[página 1] Boqueron Plaza" in brochure.excerpt and brochure.cover.startswith(b"\xff\xd8")  # a JPEG
    assert price_list.prices == 9 and price_list.price_list
    # A list that writes the currency only in its header ("Precio USD") still counts; m² are not prices.
    bare = inspect(make_pdf(["Unidad Precio", *[f"{n}0{n} 1.20{n} m2 {n}5.{n}00" for n in range(1, 7)]]))
    assert bare.prices == 6


def test_a_pdf_whose_pages_are_images_goes_to_the_ai_as_small_pictures():
    scanned = inspect(make_pdf(["Los Lapachos, departamentos en Ciudad del Este"], [], [], []))  # an exported brochure: one image per page
    assert scanned.text_pages == 1 and [number for number, _ in scanned.page_images] == [2, 3, 4]
    assert inspect(b"not a pdf").status == "danado"


def test_the_ai_says_what_kind_of_pdf_it_is_and_the_code_decides_about_the_prices():
    brochure, price_list = inspect(make_pdf(BROCHURE_TEXT)), inspect(make_pdf(PRICE_LIST_TEXT))
    assert decide(brochure, reading()) == ("brochure", False)
    assert decide(brochure, reading(precios="algunos")) == ("brochure", True)  # "desde USD 85.000": still asked
    assert decide(price_list, reading()) == ("brochure_con_precios", False)  # the prices are counted, not guessed
    assert decide(brochure, reading(precios="lista")) == ("brochure_con_precios", False)  # seen in a page image
    assert decide(price_list, reading("lista_precios")) == ("lista_precios", False)
    assert decide(brochure, reading("otro", que_es="una factura")) == ("otro", False)
    # Without the AI: the code alone, from the text; what it cannot tell goes to the advisor unread.
    assert decide(brochure, None)[0] == "brochure" and decide(price_list, None)[0] == "lista_precios"
    assert decide(inspect(make_pdf(["Hola"], [])), None)[0] == "sin_leer"
    assert decide(inspect(b"x"), reading())[0] == "danado"


def test_what_the_ai_answers_is_cleaned_not_trusted():
    read = DocumentReading.model_validate({"tipo": "brochure", "precio_desde": "85.100", "precio_hasta": 342160.0,
                                           "tipos": ["departamento", "castillo"], "proyecto": "  " + "x" * 300})
    assert (read.precio_desde, read.precio_hasta, read.tipos, len(read.proyecto)) == (85100, 342160, ["departamento"], 120)


async def test_the_reader_sends_the_text_and_page_images_and_records_the_cost():
    sent, metered = [], []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps(
            {"tipo": "lista_precios", "precios": "lista", "proyecto": "Boquerón Plaza"})}],
            "usage": {"input_tokens": 4000, "output_tokens": 120}})

    async def meter(model, usage):
        metered.append((model, usage["input_tokens"]))

    reader = DocumentReader("key", "claude-haiku-5-5", http=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    reader.meter = meter
    read = await reader.read(inspect(make_pdf(PRICE_LIST_TEXT, [])), "lista.pdf", "te paso los precios")
    blocks = sent[0]["messages"][0]["content"]
    assert read.tipo == "lista_precios" and metered == [("claude-haiku-5-5", 4000)]
    assert "BOQUERON PLAZA - Lista de precios" in blocks[0]["text"] and "te paso los precios" in blocks[0]["text"]
    assert [b["type"] for b in blocks].count("image") == 2  # the cover and the page without text


# ---------- The conversation ----------

async def test_a_brochure_without_prices_goes_to_the_advisor_and_the_sender_is_asked_for_the_price_list(
        session, tenant, maps, redis, documents_dir):
    service = make_service(ScriptedLLM(), maps, redis)  # no AI turn: the code answers
    result = await send_pdfs(service, session, tenant, received(), caption="Hola, soy de la desarrolladora")

    assert result.plan == "pedir_lo_que_falta" and result.offer_id
    assert result.reply == ("¡Hola, Ana! Gracias por contactarme ✨ Recibí el brochure de Boquerón Plaza 👍 No encontré "
                            "los precios. ¿Tenés la lista de precios? Si es otro PDF, mandámelo por acá; si no la tenés, "
                            "decime «no tengo»." + SIGNED + f"\n🏠 Todas las propiedades: {settings.public_website_url}")
    offer = await session.get(SellerOffer, result.offer_id)
    assert (offer.kind, offer.project, offer.city, offer.asked_for, offer.status) == (
        "brochure", "Boquerón Plaza", "Ciudad del Este", "precios", "pendiente")
    assert offer.details == "Hola, soy de la desarrolladora" and offer.summary == "el brochure de Boquerón Plaza"
    document = await session.scalar(select(OfferDocument))
    assert stored_file(document.stored_as).read_bytes() == b"%PDF-1.4 test"  # kept for the advisor, privately
    assert (await session.scalar(select(Lead))).intent == "vender"

    # The price list comes a minute later: it joins the same offer, and the advisor gets it on Telegram.
    later = await send_pdfs(service, session, tenant, received("lista_precios", "Lista de precios.pdf"))
    assert later.offer_id is None and later.offer_update[0] == offer.id and len(later.offer_update[1]) == 1
    assert later.reply == ("¡Gracias! Le sumo la lista de precios de Boquerón Plaza a lo que ya le pasé a Cecilia. Te "
                           "aviso por acá apenas me responda.")
    documents = await seller_offers.documents_of(session, offer.id)
    assert seller_offers.material_lines(offer, documents) == ["✅ Con lista de precios"]


async def test_no_tengo_sends_the_brochure_as_it_is_without_asking_the_ai(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)  # no AI turn: "no tengo" is read by code
    first = await send_pdfs(service, session, tenant, received())
    answer = await talk(service, session, tenant, "no la tengo todavía")
    offer = await session.get(SellerOffer, first.offer_id)
    assert answer.reply == "Perfecto, se lo paso así a Cecilia. Te aviso por acá apenas me responda."
    assert offer.has_none and seller_offers.material_lines(offer, await seller_offers.documents_of(session, offer.id)) == [
        "⚠️ Sin lista de precios: dice que no la tiene"]


async def test_a_brochure_with_its_prices_needs_no_question(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    loose = received()
    loose.some_prices = True  # "desde USD 85.000": the code saw a loose price, not a list
    result = await send_pdfs(service, session, tenant, received("brochure_con_precios"), user="777")
    assert result.plan == "brochure_recibido"
    assert "Recibí el brochure de Boquerón Plaza, con su lista de precios. Se lo paso a Cecilia" in result.reply

    asked = await send_pdfs(service, session, tenant, loose, user="888")
    assert "Trae algún precio suelto, pero no la lista. ¿Tenés la lista de precios?" in asked.reply


async def test_a_price_list_alone_asks_for_the_brochure_once(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    result = await send_pdfs(service, session, tenant, received("lista_precios", "precios.pdf"))
    assert "Recibí la lista de precios de Boquerón Plaza 👍 ¿Tenés también el brochure" in result.reply
    yes = await talk(service, session, tenant, "sí")
    assert yes.reply == "¡Dale! Mandame el brochure por acá cuando lo tengas."
    brochure = await send_pdfs(service, session, tenant, received())
    assert brochure.reply.startswith("¡Gracias! Le sumo el brochure de Boquerón Plaza")  # asked once, not again


async def test_a_pdf_that_is_not_a_brochure_is_not_kept(session, tenant, maps, redis, documents_dir):
    service = make_service(ScriptedLLM(), maps, redis)
    result = await send_pdfs(service, session, tenant, received("otro", "contrato.pdf"))
    assert "Recibí tu PDF, pero parece un contrato de alquiler, no un brochure." in result.reply
    assert result.offer_id is None and await session.scalar(select(func.count()).select_from(SellerOffer)) == 0
    assert not documents_dir.exists()  # never written to disk

    both = await send_pdfs(service, session, tenant, received(), received("otro", "cedula.pdf", que_es="una cédula"),
                           user="777")
    assert "El PDF «cedula.pdf» parece una cédula, no un brochure, así que ese no se lo pasé." in both.reply
    assert len(await seller_offers.documents_of(session, both.offer_id)) == 1


async def test_locked_broken_and_word_files_get_a_clear_answer(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    locked = await send_pdfs(service, session, tenant, received("protegido"), user="1")
    broken = await send_pdfs(service, session, tenant, received("danado"), user="2")
    word = await send_pdfs(service, session, tenant, received("no_pdf", "brochure.docx"), user="3")
    assert replies.PDF_LOCKED in locked.reply and replies.PDF_BROKEN in broken.reply and replies.NOT_A_PDF in word.reply


async def test_a_pdf_too_heavy_to_read_still_reaches_the_advisor(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    heavy = ReceivedDocument(file_name="Book 47th Tower.pdf", size_bytes=42_000_000, kind="sin_leer",
                             telegram_file_id="BIG")
    result = await send_pdfs(service, session, tenant, heavy)
    offer = await session.get(SellerOffer, result.offer_id)
    assert "No lo pude abrir yo, pero se lo paso así a Cecilia." in result.reply
    documents = await seller_offers.documents_of(session, offer.id)
    assert documents[0].stored_as is None and offer.summary == "un brochure"
    assert seller_offers.material_lines(offer, documents) == [
        "❔ No lo pude abrir: fijate vos si trae precios"]


async def test_a_pdf_of_another_project_is_a_new_offer(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    first = await send_pdfs(service, session, tenant, received())
    other = await send_pdfs(service, session, tenant, received("brochure_con_precios", "47th.pdf",
                                                               proyecto="47th Tower Residential"))
    assert other.offer_id and other.offer_id != first.offer_id
    unnamed = await send_pdfs(service, session, tenant, received("lista_precios", "precios.pdf", proyecto=None))
    assert unnamed.offer_update[0] == other.offer_id  # no name: it completes the latest brochure


def test_saying_you_have_a_brochure_or_not_is_read_by_code():
    assert shortcut("no tengo", "lista_precios").intent == "negacion"
    assert shortcut("No, no la tenemos todavía", "lista_precios").intent == "negacion"
    assert shortcut("não tenho", "brochure").intent == "negacion"
    assert shortcut("dale", "lista_precios").intent == "afirmacion"
    assert shortcut("no tengo", "elegir_horario") is None  # only after asking for a PDF


async def test_saying_you_have_a_brochure_asks_for_the_pdf(session, tenant, maps, redis):
    service = make_service(ScriptedLLM({"intent": "vender"}), maps, redis)
    result = await talk(service, session, tenant, "Hola, tengo el brochure de un edificio para que lo vendan")
    assert result.reply.startswith("¡Hola, Ana! Gracias por contactarme ✨ ¡Dale! Mandame el brochure en PDF por acá")


# ---------- The advisor ----------

async def ceci_agent(session, tenant) -> Agent:
    agent = Agent(tenant_id=tenant.id, name="María Cecilia Calcena", email="ceci@test.py", is_active=True,
                  telegram_user_id="900")
    session.add(agent)
    await session.commit()
    return agent


async def test_the_advisor_gets_the_pdfs_then_the_notice_with_two_buttons(session, tenant, maps, redis):
    agent = await ceci_agent(session, tenant)
    service = make_service(ScriptedLLM(), maps, redis)
    result = await send_pdfs(service, session, tenant, received(), received("lista_precios", "precios.pdf"),
                             caption="Somos la desarrolladora")
    notice = await seller_offers.notice(session, result.offer_id)
    chat, _, files = await seller_offers.files_for_advisor(session, result.offer_id)
    assert chat == notice.chat_id == agent.telegram_user_id
    assert [file_id for file_id, _ in files] == ["FILE-Brochure Boqueron.pdf", "FILE-precios.pdf"]
    assert notice.text.startswith("📄 Te mandaron un brochure para que lo vendas\nDe: Ana\n"
                                  "Boquerón Plaza · Ciudad del Este\nDepartamentos\nTorre de viviendas.\n"
                                  "Escribió: Somos la desarrolladora\n✅ Con lista de precios\n"
                                  "PDF: Brochure · 19 págs · 2,3 MB | Lista de precios · 19 págs · 2,3 MB")
    assert notice.buttons == [("✅ Me interesa", f"oa:{result.offer_id}"), ("✖️ No, gracias", f"od:{result.offer_id}")]


async def test_accepting_or_declining_a_brochure_is_told_in_its_own_words(session, tenant, maps, redis):
    agent = await ceci_agent(session, tenant)
    service = make_service(ScriptedLLM(), maps, redis)
    accepted = await send_pdfs(service, session, tenant, received("brochure_con_precios"), user="555")
    declined = await send_pdfs(service, session, tenant, received("brochure_con_precios"), user="556")

    yes = await seller_offers.decide_on_telegram(session, accepted.offer_id, True, agent.telegram_user_id)
    assert yes.client_text.startswith("¡Buenas noticias, Ana! ✨ A Cecilia le interesó vender Boquerón Plaza y se va a "
                                      "comunicar con vos.")
    assert yes.presser_text.startswith("✅ Te interesó Boquerón Plaza, de Ana. Le avisé y le pedí su número")
    no = await seller_offers.decide_on_telegram(session, declined.offer_id, False, agent.telegram_user_id)
    assert no.client_text.startswith("¡Gracias por pasarle el brochure de Boquerón Plaza a Cecilia, Ana! 🙏 Por ahora "
                                     "no lo va a poder tomar.")
    assert no.presser_text == "✖️ No te interesó Boquerón Plaza, de Ana. Ya le agradecí de tu parte."


async def test_the_panel_shows_the_brochure_and_opens_its_pdf_only_with_the_key(client, session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    result = await send_pdfs(service, session, tenant, received(),
                             ReceivedDocument(file_name="Book.pdf", size_bytes=42_000_000, kind="sin_leer",
                                              telegram_file_id="BIG"))
    [card] = (await client.get("/api/v1/admin/offers?status=pendiente", headers=KEY)).json()
    assert (card["kind"], card["project"], card["material"]) == (
        "brochure", "Boquerón Plaza", ["⏳ Sin lista de precios todavía: se la pedí"])
    assert card["project_lines"][0] == "Boquerón Plaza · Ciudad del Este"
    readable, heavy = card["documents"]
    assert (readable["downloadable"], heavy["downloadable"], readable["read_by"]) == (True, False, "ia")

    url = f"/api/v1/admin/offers/{result.offer_id}/documents/{readable['id']}"
    pdf = await client.get(url, headers=KEY)
    assert pdf.status_code == 200 and pdf.content == b"%PDF-1.4 test" and pdf.headers["content-type"] == "application/pdf"
    assert (await client.get(url)).status_code == 401
    assert (await client.get(f"/api/v1/admin/offers/{result.offer_id}/documents/{heavy['id']}",
                             headers=KEY)).status_code == 404
    assert stored_file("../../etc/passwd") is None


# ---------- Telegram ----------

def test_a_document_is_parsed_with_its_name_type_and_size():
    update = {"update_id": 1, "message": {"message_id": 5, "chat": {"id": 7, "type": "private"}, "from": {"id": 7},
                                          "caption": "el brochure", "document": {
                                              "file_id": "DOC", "file_name": "Boqueron.pdf",
                                              "mime_type": "application/pdf", "file_size": 11_999_690}}}
    message = parse_update(update)
    assert (message.document_file_id, message.document_name, message.document_mime, message.document_size,
            message.text) == ("DOC", "Boqueron.pdf", "application/pdf", 11_999_690, "el brochure")


class FakeTelegram:
    def __init__(self, files: dict[str, bytes] | None = None):
        self.files, self.downloaded, self.sent, self.copied = files or {}, [], [], []

    async def download_file(self, file_id, max_bytes=0):
        self.downloaded.append(file_id)
        return self.files[file_id]

    async def send_message(self, chat_id, text, buttons=None):
        self.sent.append((chat_id, text))

    async def copy_message(self, chat_id, from_chat_id, message_id):
        self.copied.append((chat_id, from_chat_id, message_id))


class FakeReader:
    def __init__(self, answer: DocumentReading | None):
        self.answer, self.calls = answer, []

    async def read(self, facts, file_name, caption):
        self.calls.append((file_name, caption, facts.pages))
        return self.answer


class FakeLargeFiles:
    """MTProto for PDFs over 20 MB: files by (chat, message id)."""

    def __init__(self, files: dict | None = None):
        self.files, self.downloaded = files or {}, []

    async def download(self, chat_id, message_id, max_bytes):
        self.downloaded.append((chat_id, message_id))
        if (chat_id, message_id) not in self.files:
            raise LargeFileError("not found")
        return self.files[(chat_id, message_id)]


def worker(telegram, reader=None, large_files=None) -> Bot:
    return Bot(telegram, None, None, None, reader=reader, large_files=large_files)


async def test_the_worker_reads_a_pdf_and_keeps_it_only_if_it_is_a_brochure():
    telegram = FakeTelegram({"B": make_pdf(BROCHURE_TEXT), "C": make_pdf(["Contrato de alquiler"])})
    message = {"message_id": 1, "document_file_id": "B", "document_name": "Boqueron.pdf",
               "document_mime": "application/pdf", "document_size": 3000, "text": "te paso el brochure"}
    [brochure] = await receive_documents(worker(telegram, FakeReader(reading())), "7", [message])
    assert (brochure.kind, brochure.read_by, brochure.pages, brochure.caption) == ("brochure", "ia", 1, "te paso el brochure")
    assert brochure.data.startswith(b"%PDF") and brochure.reading["proyecto"] == "Boquerón Plaza"
    assert brochure.reading["precios_contados"] == 0

    contract = {**message, "document_file_id": "C", "document_name": "contrato.pdf"}
    [other] = await receive_documents(worker(telegram, FakeReader(reading("otro", que_es="un contrato"))), "7", [contract])
    assert other.kind == "otro" and other.data is None  # nothing of it is kept


async def test_the_worker_does_not_download_what_telegram_would_refuse_nor_word_files():
    telegram, reader = FakeTelegram(), FakeReader(reading())
    heavy = {"message_id": 1, "document_file_id": "BIG", "document_name": "Book.pdf", "document_mime": "application/pdf",
             "document_size": 42_000_000}
    word = {"message_id": 2, "document_file_id": "W", "document_name": "brochure.docx", "document_mime":
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "document_size": 3000}
    kinds = [d.kind for d in await receive_documents(worker(telegram, reader), "7", [heavy, word])]
    assert kinds == ["sin_leer", "no_pdf"] and telegram.downloaded == [] and reader.calls == []


async def test_a_pdf_over_20_mb_comes_through_mtproto_and_is_read_like_any_other(monkeypatch):
    telegram, reader = FakeTelegram(), FakeReader(reading())
    large = FakeLargeFiles({("7", 5): make_pdf(BROCHURE_TEXT)})
    heavy = {"message_id": 5, "document_file_id": "BIG", "document_name": "Book 47th.pdf",
             "document_mime": "application/pdf", "document_size": 42_000_000}
    [brochure] = await receive_documents(worker(telegram, reader, large), "7", [heavy])
    assert (brochure.kind, brochure.read_by) == ("brochure", "ia") and brochure.data.startswith(b"%PDF")
    assert large.downloaded == [("7", 5)] and telegram.downloaded == []  # never asked to the Bot API

    monkeypatch.setattr(settings, "document_max_mb", 40)  # over the limit: not even downloaded
    [skipped] = await receive_documents(worker(telegram, reader, large), "7", [{**heavy, "message_id": 6}])
    assert skipped.kind == "sin_leer" and large.downloaded == [("7", 5)]

    monkeypatch.setattr(settings, "document_max_mb", 100)  # a failed download: it reaches the advisor unread
    [failed] = await receive_documents(worker(telegram, reader, large), "7", [{**heavy, "message_id": 7}])
    assert failed.kind == "sin_leer" and failed.data is None


def test_mtproto_is_off_without_an_app_id(monkeypatch):
    monkeypatch.setattr(settings, "telegram_api_id", "")
    assert LargeFiles.from_settings() is None
    monkeypatch.setattr(settings, "telegram_api_id", "1234567")
    monkeypatch.setattr(settings, "telegram_api_hash", "0" * 32)
    monkeypatch.setattr(settings, "telegram_bot_token", "1:abc")
    assert LargeFiles.from_settings().api_id == 1234567


async def test_while_the_advisor_handles_the_sender_their_pdfs_reach_her_as_they_are():
    class FakeHandover:
        async def agent_for(self, channel, chat):
            return "900"

        async def first_forward(self, channel, chat):
            return False

    telegram = FakeTelegram()
    bot = Bot(telegram, None, None, FakeHandover())
    batch = ConversationBatch("telegram", "7", [{"message_id": 11, "chat_id": "7", "user_id": "7", "name": "Ana",
                                     "text": "acá la lista", "document_file_id": "L", "document_name": "lista.pdf"}])
    await _handle_batch(bot, batch)
    assert telegram.sent == [("900", "💬 Ana te mandó esto por el bot:")] and telegram.copied == [("900", "7", 11)]


async def test_pdfs_a_day_are_limited(redis, monkeypatch):
    monkeypatch.setattr(settings, "guard_documents_per_day", 2)
    guard = Guardrails(redis)
    results = [await guard.allow_document("telegram", "7") for _ in range(4)]
    assert [r.allowed for r in results] == [True, True, False, False]
    assert results[2].reply == TOO_MANY_DOCUMENTS and results[3].reply is None
