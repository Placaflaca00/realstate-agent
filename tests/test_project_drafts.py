"""Captaciones, brochure mode step 2: the whole project read from its PDFs (the AI fills forms, the code checks every
number against the PDF), the sender asked what is missing one thing at a time, and the project loaded and published
when the advisor accepts it. No AI is called: the readers are fakes and the PDFs are made here."""
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_brochures import ScriptedLLM, make_pdf, make_service, received, send_pdfs, talk

from app.ai.project_reader import BrochureReading, PriceListReading
from app.channels.telegram import parse_update
from app.core.config import settings
from app.dialogue import replies
from app.models import Agent, Project, Property, SellerOffer
from app.services import project_draft, seller_offers
from app.services.documents import stored_file
from app.services.google_maps import PlaceMatch
from app.services.project_checklist import apply_answer, missing, to_ask
from app.services.project_draft import (
    amounts_in,
    build_spec,
    day_of,
    doubtful_prices,
    draft_project,
    month_of,
    set_aside,
    settle_units,
    unify_typologies,
    unique_codes,
    verify_units,
)
from app.workers import telegram_bot
from app.workers.telegram_bot import Bot, prepare_draft

TODAY = date(2026, 11, 8)
LIST_LINES = ["Lista de precios - Noviembre 2026", "Unidad Tipologia m2 Precio",
              "101 1 dormitorio 52,30 USD 85.100", "102 1 dormitorio 52,30 USD 86.250,50",
              "201 2 dormitorios 74,10 USD 120.400", "202 2 dormitorios 74,10 USD 121.900"]


@pytest.fixture
async def ceci_agent(session, tenant) -> Agent:
    agent = Agent(tenant_id=tenant.id, name="María Cecilia Calcena", email="ceci@test.py", is_active=True,
                  telegram_user_id="900")
    session.add(agent)
    await session.commit()
    return agent


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "documents_dir", str(tmp_path / "documents"))
    monkeypatch.setattr(settings, "project_drafts", True)
    return tmp_path


def covered_pdf(lines: list[str], covered: set[int]) -> bytes:
    """A one-page price list whose rows `covered` have a grey box over their price, as some developers mark a sold
    unit (the price is still in the PDF's text)."""
    text = "".join(f"BT /F1 10 Tf 40 {800 - 14 * n} Td ({line}) Tj ET\n" for n, line in enumerate(lines))
    boxes = "".join(f"0.6 g 100 {800 - 14 * n - 3} 440 12 re f\n" for n in covered)
    stream = (text + boxes).encode("latin-1")
    bodies = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
              b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
              (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
               b"/Contents 5 0 R >>"),
              f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(bodies, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(bodies) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(bodies) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def unit(code, typology, area, price, status="disponible", floor=None):
    return {"code": code, "floor": floor, "typology": typology, "area_m2": area, "terrace_m2": None, "total_m2": None,
            "orientation": None, "price": price, "currency": "USD", "status": status, "payment": [], "details": {}}


def brochure_reading(**fields) -> BrochureReading:
    return BrochureReading.model_validate({
        "proyecto": "Torre Lago", "desarrolladora": None, "descripcion": "Torre frente al lago.", "etapa": "en_pozo",
        "entrega": None, "ciudad": "Ciudad del Este", "barrio": None, "direccion": "Avda. del Lago 123",
        "amenities": ["piscina", "gimnasio"], "forma_pago": [],
        "tipologias": [{"nombre": "1 Dormitorio", "tipo": "departamento", "dormitorios": 1, "banos": 1},
                       {"nombre": "2 Dormitorios", "tipo": "departamento", "dormitorios": 2, "banos": None}],
        "paginas": [{"pagina": 1, "muestra": "fachada"}]} | fields)


def listed(units, **fields) -> dict:
    return {"units": units, "problems": [], "typologies": [], "matched": {}, "settled": [], "name": "Noviembre 2026",
            "validity": None, "payment_plan": ["30% de entrega", "36 cuotas"], "conditions": [], "read_by": []} | fields


def a_draft(**brochure_fields) -> dict:
    units = [unit("101", "1 Dormitorio", 52.3, 85100), unit("201", "2 Dormitorios", 74.1, 120400)]
    spec, units = build_spec("Torre Lago", brochure_reading(**brochure_fields), listed(units), [], TODAY)
    return {"spec": spec, "units": units, "photos": [], "problems": [], "settled": [], "read_by": [],
            "brochure_read": True, "answers": {}, "unknown": [], "asked": {}}


# ---------- the code checks what the AI read ----------

def test_numbers_are_read_every_way_they_can_be_written():
    assert {85100, 85.1} <= amounts_in("USD 85.100") and 1411.73 in amounts_in("$ 1.411,73")
    assert 342160 in amounts_in("U$S 342,160.00") and 52.3 in amounts_in("52,30 m²")
    assert amounts_in("m² ²") == set()


def test_each_price_and_area_becomes_the_number_the_pdf_writes_and_invented_ones_are_problems():
    text = " ".join(LIST_LINES)
    units = [unit("101", "1 dormitorio", 52.3, 85100), unit("102", "1 dormitorio", 52.3, 86250),  # cut: 86.250,50
             unit("201", "2 dormitorios", 74.1, 999999), unit("999", "2 dormitorios", 74.1, 121900)]
    problems = verify_units(units, text)
    assert units[1]["price"] == 86250  # round(86250.5): as the official importer rounds
    assert problems == ["201: el precio 999999 no está en la lista", "999: el código no está en la lista"]


def test_a_table_per_floor_gets_codes_with_their_floor():
    units = [unit("A", "Mono", 28, 48510, floor=6), unit("A", "Mono", 28, 49000, floor=7), unit("12B", "Mono", 28, 1, floor=12)]
    unique_codes(units)
    assert [u["code"] for u in units] == ["6A", "7A", "12B"]


def test_the_lists_typologies_take_the_brochures_names_when_only_one_matches():
    units = [unit("1", "Departamento Tipo 01", 231, 1), unit("2", "2 Dormitorios", 70, 1), unit("3", "Monoambiente", 28, 1)]
    names = unify_typologies(units, ["Tipo 01 y 02", "2 Habitaciones", "Monoambiente JR.", "Monoambiente Frontal"])
    assert [u["typology"] for u in units] == ["Tipo 01 y 02", "2 Habitaciones", "Monoambiente"]  # ambiguous: kept
    assert names["Monoambiente"] is None


def test_a_covered_price_means_sold_and_a_price_the_ai_left_out_comes_from_its_visible_row():
    lines = ["Unidad Tipologia m2 Precio", "A Mono 28 USD 48.510", "B Mono 28 USD 48.510", "C Mono 31,5 USD 53.000"]
    pdf = covered_pdf(lines, {2})  # B's price is under a grey box
    units = [unit("6A", "Mono", 28, 48510, floor=6), unit("6B", "Mono", 28, 48510, floor=6),
             unit("6C", "Mono", 31.5, None, "vendida", floor=6)]  # the AI missed C's price
    changed = settle_units(pdf, units)
    assert [(u["code"], u["status"], u["price"]) for u in units] == [
        ("6A", "disponible", 48510), ("6B", "vendida", None), ("6C", "disponible", 53000)]
    assert len(changed) == 2


def test_a_price_that_is_another_figure_of_its_row_is_set_aside():
    """Written in the PDF is not enough: each price is checked against the unit's payments and its typology's price
    per m² on the floors around it, as an invoice's lines against its total."""
    def paid_up(code, floor, price):  # a list whose payments add up to the price: 30% + 10 instalments of 7%
        return unit(code, "1 dormitorio", 50, price, floor=floor) | {"payment": [
            {"concepto": "entrega", "monto": price * 3 // 10, "cantidad": 1},
            {"concepto": "cuotas", "monto": price * 7 // 100, "cantidad": 10}]}
    units = [paid_up(f"{n}01", n, 100_000 + 1000 * n) for n in range(1, 6)]
    units[2]["price"] = units[2]["payment"][0]["monto"]  # 301: the AI took its down payment for its price
    units += [unit(f"{n}02", "2 dormitorios", 80, round(80 * 1500 * 1.02 ** n), floor=n) for n in range(1, 7)]
    units[-1]["price"] = round(units[-1]["price"] * 1.3)  # 602: the top floor costs more, and it is right
    units[6]["price"] = 36_000  # 202: USD 450 the m², and about 1.600 on the floors around it
    units.append(unit("702", "2 dormitorios", 80, 1000, "vendida", floor=7))  # a sold one is not checked
    why = doubtful_prices(units)
    assert why == {"301": "sus pagos suman USD 103.000, no USD 30.900",
                   "202": "USD 450 el m², y su tipología en los pisos de al lado USD 1.592"}
    kept, doubtful = set_aside(units, why)
    assert len(kept) == len(units) - 2 and [(u["code"], u["why"]) for u in doubtful] == list(why.items())


def test_a_row_whose_total_area_was_not_read_is_not_doubtful():
    # As in 47th Tower: 150 m² of its own, 260 in total. A reading that misses one row's total must not compare that
    # unit's own area with the others' total (it would look 1.7 times dearer).
    units = [unit(f"{n}05", "Tipo 05", 150, 600_000 + 5000 * n, floor=n) | {"total_m2": 260} for n in range(1, 7)]
    units[3]["total_m2"] = None
    assert doubtful_prices(units) == {}


def test_dates_are_read_as_people_write_them():
    assert month_of("Entrega en junio de 2028") == date(2028, 6, 1) and month_of("2do semestre 2027") == date(2027, 12, 1)
    assert day_of("31/10/2026", TODAY) == date(2026, 10, 31) and day_of("hasta fin de mes", TODAY) == date(2026, 11, 30)
    assert day_of("15 de diciembre", TODAY) == date(2026, 12, 15) and month_of("pronto") is None


# ---------- what is missing, and the sender's answers ----------

def test_the_checklist_asks_the_project_first_then_each_typology():
    draft = a_draft()
    assert [m.key for m in missing(draft)] == ["desarrolladora", "barrio", "ubicacion", "entrega", "vigencia",
                                               "banos:2 Dormitorios"]
    assert draft["spec"]["payment_plan"] == ["30% de entrega", "36 cuotas"]  # the price list said it


@pytest.mark.parametrize(("key", "answer", "check"), [
    ("desarrolladora", "La desarrolladora es Cresia.", lambda d: d["spec"]["developer"] == "Cresia"),
    ("barrio", "queda en San Isidro", lambda d: d["spec"]["location"]["neighborhood"] == "San Isidro"),
    ("entrega", "para junio 2028", lambda d: d["spec"]["delivery"] == "2028-06-01"),
    ("entrega", "2029", lambda d: d["spec"]["delivery"] == "2029-12-01"),
    ("vigencia", "hasta el 30/11/2026", lambda d: d["spec"]["price_list"]["valid_until"] == "2026-11-30"),
    ("vigencia", "no vencen, hasta nuevo aviso", lambda d: "vigencia" in d["answers"]),
    ("banos:2 Dormitorios", "tiene dos baños", lambda d: d["spec"]["typologies"][1]["bathrooms"] == 2),
])
async def test_the_code_reads_each_answer(key, answer, check):
    draft = a_draft()
    assert await apply_answer(draft, key, answer, TODAY) == "ok" and check(draft)
    assert key not in [m.key for m in to_ask(draft)]


async def test_an_address_is_located_and_a_pin_is_taken_as_is(maps):
    draft = a_draft()
    maps.addresses["Avda. Monseñor Rodríguez y Pa'i Pérez, Ciudad del Este, Paraguay"] = [
        PlaceMatch("Avda", "Avda. Monseñor Rodríguez", -25.51, -54.61, "p1", ("street_address",))]
    assert await apply_answer(draft, "ubicacion", "Avda. Monseñor Rodríguez y Pa'i Pérez", TODAY, maps) == "ok"
    assert draft["spec"]["location"]["source"] == "geocoded"
    other = a_draft()
    assert await apply_answer(other, "ubicacion", "", TODAY, maps, location=(-25.5, -54.6)) == "ok"
    assert other["spec"]["location"]["latitude"] == -25.5 and other["spec"]["location"]["source"] == "pin"


async def test_not_knowing_goes_to_the_advisor_and_nonsense_is_not_taken():
    draft = a_draft()
    assert await apply_answer(draft, "desarrolladora", "ni idea, preguntale a mi socio", TODAY) == "no_sabe"
    assert await apply_answer(draft, "entrega", "más o menos pronto", TODAY) == "invalido"
    assert "desarrolladora" not in [m.key for m in to_ask(draft)] and "entrega" in [m.key for m in to_ask(draft)]


# ---------- the conversation ----------

class FakeReader:
    """The AI's forms, as the fakes of the tests give them."""

    model, careful_model = "fake", "fake-careful"

    def __init__(self, brochure: BrochureReading, price_list: PriceListReading):
        self.brochure_answer, self.price_list_answer = brochure, price_list

    async def brochure(self, pages, file_name):
        return self.brochure_answer

    async def price_list(self, pages, known, careful=False):
        return self.price_list_answer


async def test_complete_pdfs_are_read_first_and_the_advisor_gets_nothing_yet(session, tenant, maps, redis, ceci_agent):
    service = make_service(ScriptedLLM(), maps, redis)
    result = await send_pdfs(service, session, tenant, received("brochure_con_precios"))
    assert result.plan == "brochure_leyendo" and result.offer_id is None and result.draft_offer
    assert "Lo estoy leyendo para pasárselo completo a Cecilia" in result.reply
    assert (await session.get(SellerOffer, result.draft_offer)).draft_status == "leyendo"


async def test_no_price_list_also_starts_the_reading(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    asked = await send_pdfs(service, session, tenant, received())
    assert asked.plan == "pedir_lo_que_falta" and asked.draft_offer is None and asked.offer_id is None
    said = await talk(service, session, tenant, "no tengo")
    assert said.draft_offer and replies.WITHOUT_IT_READING.split(" ")[0] in said.reply


async def drafted_offer(session, tenant, service) -> SellerOffer:
    result = await send_pdfs(service, session, tenant, received("brochure_con_precios"))
    offer = await session.get(SellerOffer, result.draft_offer)
    offer.draft = a_draft()
    await session.commit()
    return offer


async def ready(service, session, tenant, offer_id, user="555"):
    return await service.handle(session, tenant, channel="telegram", conversation=user, user_ref=user, name=None,
                                texts=[], provider_message_ids=[], draft_ready=offer_id)


async def test_the_sender_is_asked_one_thing_at_a_time_until_nothing_is_missing(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)  # no AI: every answer is read by the code
    offer = await drafted_offer(session, tenant, service)
    first = await ready(service, session, tenant, offer.id)
    assert first.reply.startswith("Ya leí Torre Lago 👍 Para que Cecilia lo pueda publicar me faltan 6 datos.")
    assert first.reply.endswith(replies.PROJECT_QUESTIONS["desarrolladora"])
    second = await talk(service, session, tenant, "Cresia")
    assert second.reply == "Anotado ✅ " + replies.PROJECT_QUESTIONS["barrio"]
    third = await talk(service, session, tenant, "no sé")
    assert third.reply.startswith("No hay problema, eso lo completa Cecilia.")
    pin = await service.handle(session, tenant, channel="telegram", conversation="555", user_ref="555", name="Ana",
                               texts=["Te mando la ubicación."], provider_message_ids=["555:pin"],
                               location=(-25.51, -54.61))
    assert pin.reply.endswith(replies.PROJECT_QUESTIONS["entrega"])
    again = await talk(service, session, tenant, "cuando terminen")
    assert again.reply.startswith(replies.DRAFT_AGAIN) and again.reply.endswith(replies.PROJECT_QUESTIONS["entrega"])
    await talk(service, session, tenant, "marzo 2029")
    await talk(service, session, tenant, "31/12/2026")
    last = await talk(service, session, tenant, "1 baño")
    assert last.plan == "borrador_listo" and last.ready_offer == offer.id
    assert last.reply == "Anotado ✅ ¡Listo, ya tengo todo! 🙌 Se lo paso a Cecilia y te aviso por acá apenas lo vea."
    await session.refresh(offer)
    assert offer.draft_status == "lista" and offer.draft["unknown"] == ["barrio"]
    assert offer.draft["spec"]["developer"] == "Cresia" and offer.draft["spec"]["delivery"] == "2029-03-01"


async def test_a_question_of_their_own_is_answered_and_the_pending_one_asked_again(session, tenant, maps, redis):
    service = make_service(ScriptedLLM({"intent": "consulta", "pregunta": "¿Cuánto cobra?"}), maps, redis)
    offer = await drafted_offer(session, tenant, service)
    await ready(service, session, tenant, offer.id)
    reply = await talk(service, session, tenant, "¿Y Cecilia cuánto cobra de comisión?")
    assert reply.reply.endswith("Por cierto, para Torre Lago me falta saber: "
                                + replies.PROJECT_QUESTIONS["desarrolladora"])
    answered = await talk(service, session, tenant, "Zaramo Emprendimientos")
    assert answered.reply.startswith("Anotado ✅")


async def test_a_project_that_could_not_be_read_goes_to_the_advisor_as_it_came(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    result = await send_pdfs(service, session, tenant, received("brochure_con_precios"))
    sent = await ready(service, session, tenant, result.draft_offer)
    assert sent.ready_offer == result.draft_offer and "ya se lo pasé a Cecilia" in sent.reply


# ---------- the advisor ----------

async def test_the_advisor_reads_the_project_and_accepting_publishes_it(session, tenant, maps, redis, ceci_agent):
    service = make_service(ScriptedLLM(), maps, redis)
    offer = await drafted_offer(session, tenant, service)
    for key, answer in (("desarrolladora", "Cresia"), ("barrio", "San Isidro"), ("entrega", "junio 2028"),
                        ("vigencia", "no vencen"), ("banos:2 Dormitorios", "2")):
        assert await apply_answer(offer.draft, key, answer, TODAY) == "ok"
    offer.draft["spec"]["location"].update(latitude=-25.51, longitude=-54.61, source="pin")
    offer.draft_status = "lista"
    await session.commit()
    notice = await seller_offers.notice(session, offer.id)
    assert "Torre Lago · San Isidro, Ciudad del Este · de Cresia" in notice.text
    assert "• 1 Dormitorio: 52,3 m² · 1 de 1 disponibles · desde USD 85.100" in notice.text
    assert "Falta" not in notice.text

    decided, status = await seller_offers.decide(session, tenant.id, offer.id, accept=True, via="panel")
    await session.commit()
    assert status == "ok" and decided.draft_status == "cargada" and decided.draft["loaded"].startswith("Lo cargué y publiqué")
    listings = list(await session.scalars(select(Property).where(Property.project_id == decided.project_id)))
    assert sorted((p.typology, p.status, p.price) for p in listings) == [
        ("1 Dormitorio", "disponible", 85100), ("2 Dormitorios", "disponible", 120400)]
    project = await session.get(Project, decided.project_id)
    assert project.developer == "Cresia" and project.payment_plan == ["30% de entrega", "36 cuotas"]


async def test_a_project_already_loaded_is_never_overwritten(session, tenant, maps, redis, ceci_agent):
    session.add(Project(tenant_id=tenant.id, name="Torre Lago", developer="La oficial"))
    service = make_service(ScriptedLLM(), maps, redis)
    offer = await drafted_offer(session, tenant, service)
    decided, _ = await seller_offers.decide(session, tenant.id, offer.id, accept=True, via="panel")
    await session.commit()
    assert decided.draft_status == "fallo" and "no lo cargué de nuevo" in decided.draft["loaded"]
    assert await session.scalar(select(func.count()).select_from(Project)) == 1


async def test_declining_leaves_nothing_of_the_draft(session, tenant, maps, redis, folders):
    service = make_service(ScriptedLLM(), maps, redis)
    offer = await drafted_offer(session, tenant, service)
    folder = project_draft.drafts_folder(offer.id)
    folder.mkdir(parents=True)
    (folder / "p01-1.jpg").write_bytes(b"x")
    await seller_offers.decide(session, tenant.id, offer.id, accept=False, via="panel")
    assert not folder.exists()


async def test_a_silent_sender_does_not_hold_the_project_forever(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    offer = await drafted_offer(session, tenant, service)
    await ready(service, session, tenant, offer.id)
    await session.refresh(offer)
    later = offer.draft_updated_at.replace(year=offer.draft_updated_at.year + 1)
    ready_ids, to_read = await seller_offers.overdue_drafts(session, later, 24, 60)
    assert ready_ids == [offer.id] and to_read == []


# ---------- the worker ----------

async def test_the_worker_reads_the_project_in_the_background_and_queues_the_question(session, tenant, maps, redis,
                                                                                         engine, monkeypatch):
    monkeypatch.setattr(telegram_bot, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False))
    service = make_service(ScriptedLLM(), maps, redis)
    result = await send_pdfs(service, session, tenant, received("brochure_con_precios"))
    offer = await session.get(SellerOffer, result.draft_offer)
    documents = await seller_offers.documents_of(session, offer.id)
    stored_file(documents[0].stored_as).write_bytes(make_pdf(["Torre Lago"], LIST_LINES))  # a real PDF
    units = PriceListReading.model_validate({"unidades": [
        {"codigo": "101", "tipologia": "1 Dormitorio", "m2": 52.3, "precio": 85100},
        {"codigo": "201", "tipologia": "2 Dormitorios", "m2": 74.1, "precio": 120400}]})

    class FakeQueue:
        def __init__(self):
            self.pushed = []

        async def push(self, channel, chat, message):
            self.pushed.append((chat, message))

    queue = FakeQueue()
    bot = Bot(None, service, None, None, project_reader=FakeReader(brochure_reading(), units), queue=queue)
    await prepare_draft(bot, offer.id, "555")
    await session.refresh(offer)
    assert [u["code"] for u in offer.draft["units"]] == ["101", "201"] and offer.draft["spec"]["name"] == "Torre Lago"
    assert queue.pushed == [("555", {"event": "borrador", "offer_id": str(offer.id), "chat_id": "555",
                                     "user_id": "555", "message_id": 0, "text": None})]


def test_a_location_pin_is_read_from_telegram():
    message = parse_update({"update_id": 1, "message": {
        "message_id": 9, "chat": {"id": 555, "type": "private"}, "from": {"id": 555, "first_name": "Ana"},
        "location": {"latitude": -25.51, "longitude": -54.61}}})
    assert (message.latitude, message.longitude, message.text) == (-25.51, -54.61, None)


async def test_draft_project_puts_the_pdfs_together(tmp_path, maps):
    units = PriceListReading.model_validate({"vigencia": "hasta el 30/11/2026", "unidades": [
        {"codigo": "101", "tipologia": "1 Dormitorio", "m2": 52.3, "precio": 85100}]})
    draft = await draft_project(FakeReader(brochure_reading(), units), maps, UUID(int=1), "Proyecto",
                                ("Torre.pdf", make_pdf(["Torre Lago"])), [make_pdf(LIST_LINES)], TODAY)
    assert draft["spec"]["price_list"]["valid_until"] == "2026-11-30" and draft["photos"][0]["muestra"] == "fachada"
    assert draft["spec"]["shared_photos"] == [draft["photos"][0]["file"]]


# ---------- the panel ----------

KEY = {"X-API-Key": "test-key"}


async def test_the_panel_shows_the_project_its_photos_and_takes_what_the_advisor_fills(client, session, tenant, maps,
                                                                                      redis, monkeypatch):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    service = make_service(ScriptedLLM(), maps, redis)
    offer = await drafted_offer(session, tenant, service)
    folder = project_draft.drafts_folder(offer.id)
    folder.mkdir(parents=True)
    (folder / "p01-1.jpg").write_bytes(b"\xff\xd8 photo")
    offer.draft = {**offer.draft, "photos": [{"file": "p01-1.jpg", "page": 1, "muestra": "fachada", "tipologia": None}]}
    offer.draft_status = "lista"
    await session.commit()

    [card] = (await client.get("/api/v1/admin/offers?status=pendiente", headers=KEY)).json()
    draft = card["draft"]
    assert draft["facts"]["name"] == "Torre Lago" and draft["units"] == 2 and draft["status_text"] == "Listo para decidir"
    assert [t["name"] for t in draft["typologies"]] == ["1 Dormitorio", "2 Dormitorios"]
    assert draft["missing"][0] == {"key": "desarrolladora", "label": "Desarrolladora", "field": "desarrolladora",
                                   "why": ""}
    photo = await client.get(f"/api/v1/admin{draft['photos'][0]['url']}", headers=KEY)
    assert photo.status_code == 200 and photo.content == b"\xff\xd8 photo"
    assert (await client.get(f"/api/v1/admin{draft['photos'][0]['url']}")).status_code == 401
    assert (await client.get(f"/api/v1/admin/offers/{offer.id}/photos/..%2F..%2Fsecret", headers=KEY)).status_code == 404

    url = f"/api/v1/admin/offers/{offer.id}/draft"
    assert (await client.post(url, json={"key": "entrega", "value": "cuando se pueda"}, headers=KEY)).status_code == 422
    filled = await client.post(url, json={"key": "ubicacion", "value": "-25.512, -54.636"}, headers=KEY)
    assert filled.status_code == 200 and "ubicacion" not in [m["key"] for m in filled.json()["draft"]["missing"]]
    assert filled.json()["draft"]["facts"]["map"] == "https://www.google.com/maps?q=-25.512,-54.636"
    again = await client.post(url, json={"key": "ubicacion", "value": "-25.5, -54.6"}, headers=KEY)
    assert again.status_code == 422  # not missing anymore


async def test_a_doubtful_unit_is_loaded_only_if_the_advisor_includes_it(client, session, tenant, maps, redis,
                                                                         monkeypatch, ceci_agent):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    service = make_service(ScriptedLLM(), maps, redis)
    offer = await drafted_offer(session, tenant, service)
    offer.draft = {**offer.draft, "doubtful": [
        unit("102", "1 Dormitorio", 52.3, 25530) | {"why": "sus pagos suman USD 85.100, no USD 25.530"},
        unit("202", "2 Dormitorios", 74.1, 36000) | {"why": "USD 486 el m², y su tipología en la lista USD 1.625"}]}
    offer.draft_status = "lista"
    await session.commit()
    notice = await seller_offers.notice(session, offer.id)
    assert ("⚠️ 2 unidades con precio dudoso, no las cargo: 102 (sus pagos suman USD 85.100, no USD 25.530); 202 "
            "(USD 486 el m², y su tipología en la lista USD 1.625). Si están bien, incluilas en el panel.") in notice.text

    url = f"/api/v1/admin/offers/{offer.id}/draft"
    included = await client.post(url, json={"key": "unidad:102", "value": "incluir"}, headers=KEY)
    assert included.status_code == 200 and [u["code"] for u in included.json()["draft"]["doubtful"]] == ["202"]
    assert (await client.post(url, json={"key": "unidad:102", "value": "incluir"}, headers=KEY)).status_code == 422

    await session.refresh(offer)
    decided, _ = await seller_offers.decide(session, tenant.id, offer.id, accept=True, via="panel")
    await session.commit()
    assert decided.draft["loaded"].endswith(
        "No cargué 1 unidad con precio dudoso (202): agregala a mano si está bien.")
    listings = {p.typology: p for p in await session.scalars(select(Property).where(Property.project_id == decided.project_id))}
    assert sorted(u.code for u in listings["1 Dormitorio"].units) == ["101", "102"]
    assert [u.code for u in listings["2 Dormitorios"].units] == ["201"]


async def test_old_files_of_decided_offers_are_deleted(session, tenant, maps, redis, ceci_agent):
    service = make_service(ScriptedLLM(), maps, redis)
    offers = []
    for user in ("501", "502", "503"):
        sent = await send_pdfs(service, session, tenant, received("brochure_con_precios"), user=user)
        offer = await session.get(SellerOffer, sent.draft_offer)
        offer.draft = a_draft()
        offers.append(offer)
    await session.commit()
    old, recent, loaded = offers
    for offer, accept in ((old, False), (recent, False), (loaded, True)):
        await seller_offers.decide(session, tenant.id, offer.id, accept=accept, via="panel")
    photos = project_draft.drafts_folder(loaded.id)
    photos.mkdir(parents=True, exist_ok=True)
    (photos / "p01-1.jpg").write_bytes(b"x")
    now = datetime.now(UTC)
    old.decided_at, recent.decided_at = now - timedelta(days=31), now - timedelta(days=5)
    loaded.decided_at = now - timedelta(days=8)
    await session.commit()
    files = {o.id: stored_file((await seller_offers.documents_of(session, o.id))[0].stored_as) for o in offers}

    assert await seller_offers.forget_old_files(session, now) == (1, 1)
    assert not files[old.id].exists() and files[recent.id].exists() and files[loaded.id].exists()
    assert (await seller_offers.documents_of(session, old.id))[0].stored_as is None  # the panel: "en Telegram"
    assert not photos.exists()
    assert await seller_offers.forget_old_files(session, now) == (0, 0)
