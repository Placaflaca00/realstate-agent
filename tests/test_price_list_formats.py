"""A price list in Excel, CSV or a photo: the spreadsheet is read by the code (its numbers are exact and every one the
AI gives is checked), the photo only by the AI (its project is loaded unpublished until the advisor checks it)."""
import io
import json
from uuid import UUID

import httpx
import openpyxl
from PIL import Image
from test_brochures import FakeReader, FakeTelegram, reading, worker
from test_project_drafts import TODAY, brochure_reading
from test_project_drafts import FakeReader as ListReader

from app.ai.project_reader import PriceListReading
from app.channels.telegram import PHOTO_ID, TelegramClient
from app.models import Agent
from app.services import project_draft
from app.services.documents import decide_file, inspect_image, inspect_sheet
from app.services.project_draft import draft_project, read_price_list
from app.workers.telegram_bot import photo_price_list, receive_documents

UNITS = PriceListReading.model_validate({"unidades": [
    {"codigo": "101", "tipologia": "1 Dormitorio", "m2": 52.3, "precio": 85100},
    {"codigo": "102", "tipologia": "1 Dormitorio", "m2": 52.3, "precio": 99999}]})  # 102: not in the list


def excel() -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Lista Torre Lago"
    for row in (["Unidad", "Tipología", "m2", "Precio USD"], ["101", "1 Dormitorio", 52.3, 85100],
                ["102", "1 Dormitorio", 52.3, 86250.5]):
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def photo() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (800, 600), "white").save(buffer, "PNG")
    return buffer.getvalue()


async def test_an_excel_list_is_read_by_the_code_and_every_number_is_checked():
    facts = inspect_sheet(excel())
    assert (facts.status, facts.pages, facts.prices) == ("ok", 1, 2) and "85.100" in facts.excerpt
    assert decide_file(facts, reading("lista_precios"))[0] == "lista_precios"
    assert decide_file(facts, reading("brochure_con_precios"))[0] == "lista_precios"
    assert decide_file(facts, reading("brochure"))[0] == "sin_leer"  # two prices, "a brochure": the advisor sees it
    listed = await read_price_list(ListReader(brochure_reading(), UNITS), [excel()], ["1 Dormitorio"])
    assert [u["price"] for u in listed["units"]] == [85100, 99999]
    assert listed["problems"] == ["102: el precio 99999 no está en la lista"] and not listed["unverified"]
    csv_list = b"Unidad;m2;Precio\n101;52,30;85.100\n102;52,30;86.250,50\n"
    assert project_draft.kind_of(csv_list) == "hoja"
    assert (await read_price_list(ListReader(brochure_reading(), UNITS), [csv_list], []))["problems"] == [
        "102: el precio 99999 no está en la lista"]


async def test_a_list_in_a_photo_cannot_be_checked_and_its_project_waits_for_the_advisor(maps, tmp_path):
    assert project_draft.kind_of(photo()) == "foto"
    facts = inspect_image(photo())
    assert facts.status == "ok" and facts.cover.startswith(b"\xff\xd8")
    assert decide_file(facts, reading("lista_precios"))[0] == "lista_precios"
    assert decide_file(facts, reading("brochure"))[0] == "no_pdf"  # a brochure is asked for in PDF
    draft = await draft_project(ListReader(brochure_reading(), UNITS), maps, UUID(int=3), "Torre Lago", None,
                                [photo()], TODAY)
    assert draft["unverified"] and [u["price"] for u in draft["units"]] == [85100, 99999]


async def test_a_photo_list_is_loaded_without_publishing(session, tenant, maps, redis):
    from test_conversation import ScriptedLLM, make_service
    from test_project_drafts import drafted_offer

    from app.services import seller_offers
    from app.services.project_checklist import apply_answer

    session.add(Agent(tenant_id=tenant.id, name="Cecilia", email="ceci@test.py", is_active=True, telegram_user_id="900"))
    offer = await drafted_offer(session, tenant, make_service(ScriptedLLM(), maps, redis))
    for key, answer in (("desarrolladora", "Cresia"), ("barrio", "San Isidro"), ("entrega", "junio 2028"),
                        ("vigencia", "no vencen"), ("banos:2 Dormitorios", "2")):
        assert await apply_answer(offer.draft, key, answer, TODAY) == "ok"
    offer.draft["spec"]["location"].update(latitude=-25.51, longitude=-54.61, source="pin")
    offer.draft = {**offer.draft, "unverified": True}
    await session.commit()
    notice = await seller_offers.notice(session, offer.id)
    assert "⚠️ La lista vino en foto: no pude comparar sus precios con un texto." in notice.text
    decided, _ = await seller_offers.decide(session, tenant.id, offer.id, accept=True, via="panel")
    assert decided.draft["loaded"].startswith("Lo cargué sin publicar") and "la lista vino en foto" in decided.draft["loaded"]


async def test_the_worker_takes_excel_and_photo_lists_but_not_word_files():
    telegram = FakeTelegram({"X": excel(), "P": photo(), "W": b"word"})
    base = {"message_id": 1, "document_size": 3000, "text": "la lista"}
    sheet = {**base, "document_file_id": "X", "document_name": "Lista Torre Lago.xlsx",
             "document_mime": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
    image = {**base, "document_file_id": "P", "document_name": "lista.png", "document_mime": "image/png"}
    word = {**base, "document_file_id": "W", "document_name": "lista.docx", "document_mime": "application/msword"}
    found = await receive_documents(worker(telegram, FakeReader(reading("lista_precios"))), "7", [sheet, image, word])
    assert [(d.kind, d.suffix, d.pages) for d in found] == [("lista_precios", ".xlsx", None),
                                                             ("lista_precios", ".png", None), ("no_pdf", ".pdf", None)]
    assert found[0].data == excel() and found[2].data is None and telegram.downloaded == ["X", "P"]


async def test_a_photo_that_is_a_price_list_goes_on_as_one():
    bot = worker(FakeTelegram(), FakeReader(reading("lista_precios")))
    message = {"message_id": 3, "photo_file_id": "PH", "text": None}
    listed = await photo_price_list(bot, message, photo())
    assert (listed.kind, listed.telegram_file_id, listed.suffix) == ("lista_precios", f"{PHOTO_ID}PH", ".jpg")
    assert await photo_price_list(worker(FakeTelegram(), FakeReader(reading("otro"))), message, photo()) is None


async def test_a_photo_is_sent_on_to_the_advisor_as_a_photo():
    calls = []

    def api(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path.rsplit("/", 1)[-1], json.loads(request.content)))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    telegram = TelegramClient("t", http=httpx.AsyncClient(transport=httpx.MockTransport(api)))
    await telegram.send_document("900", f"{PHOTO_ID}PH")
    await telegram.send_document("900", "DOC")
    assert calls == [("sendPhoto", {"chat_id": "900", "photo": "PH"}), ("sendDocument", {"chat_id": "900", "document": "DOC"})]
