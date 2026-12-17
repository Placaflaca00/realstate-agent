"""Captaciones, brochure mode step 2: what was read before is not read again. A new price list of a project already
loaded is compared with it unit by unit and, accepted, changes only what the list says; its brochure alone is not
read at all; the same PDFs sent by someone else have their reading copied. No AI is called: the readers are fakes."""
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_brochures import ScriptedLLM, make_pdf, make_service, received, send_pdfs, talk
from test_project_drafts import TODAY, FakeReader, a_draft, brochure_reading, image_pdf, listed, picture, ready, unit

from app.ai.project_reader import PriceListReading
from app.core.config import settings
from app.models import Agent, Project, Property, SellerOffer
from app.services import project_draft, project_import, project_update, seller_offers
from app.services.documents import stored_file
from app.workers import telegram_bot
from app.workers.telegram_bot import Bot, prepare_draft

KEY = {"X-API-Key": "test-key"}
LOADED = [("101", 1, 85100), ("102", 1, 86250), ("201", 2, 87400), ("202", 2, 88550), ("301", 3, 89700),
          ("302", 3, 90850)]
NEW_LIST = ["Torre Lago - Lista de precios Diciembre 2026", "Unidad Tipologia m2 Precio",
            "101 1 Dormitorio 52,30 USD 87.650",   # its price went up
            "102 1 Dormitorio 52,30 USD 86.250",
            "201 1 Dormitorio 52,30 VENDIDO",      # sold since
            "202 1 Dormitorio 52,30 USD 88.550",   # 301 is no longer in the list: sold
            "302 1 Dormitorio 52,30 USD 27.255",   # its down payment, not its price (USD 90.850 loaded)
            "303 1 Dormitorio 52,30 USD 91.900",   # a new one
            "901 Penthouse 210,00 USD 450.000"]    # a typology that is not loaded
NEW_READING = {"nombre_lista": "Diciembre 2026", "unidades": [
    {"codigo": "101", "piso": 1, "tipologia": "1 Dormitorio", "m2": 52.3, "precio": 87650},
    {"codigo": "102", "piso": 1, "tipologia": "1 Dormitorio", "m2": 52.3, "precio": 86250},
    {"codigo": "201", "piso": 2, "tipologia": "1 Dormitorio", "m2": 52.3, "precio": None, "estado": "vendida"},
    {"codigo": "202", "piso": 2, "tipologia": "1 Dormitorio", "m2": 52.3, "precio": 88550},
    {"codigo": "302", "piso": 3, "tipologia": "1 Dormitorio", "m2": 52.3, "precio": 27255},
    {"codigo": "303", "piso": 3, "tipologia": "1 Dormitorio", "m2": 52.3, "precio": 91900},
    {"codigo": "901", "piso": 9, "tipologia": "Penthouse", "m2": 210, "precio": 450000}]}


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "documents_dir", str(tmp_path / "documents"))
    monkeypatch.setattr(settings, "project_drafts", True)
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    return tmp_path


@pytest.fixture
async def advisor(session, tenant) -> Agent:
    agent = Agent(tenant_id=tenant.id, name="María Cecilia Calcena", email="ceci@test.py", is_active=True,
                  telegram_user_id="900")
    session.add(agent)
    await session.commit()
    return agent


@pytest.fixture
def worker_db(engine, monkeypatch):
    monkeypatch.setattr(telegram_bot, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False))


async def load_torre_lago(session, tenant) -> Project:
    """Torre Lago, loaded as the importer loads a project: 6 units of 1 dormitorio (with what the list never says:
    their orientation and parking) and 2 of 2 dormitorios."""
    units = [unit(code, "1 Dormitorio", 52.3, price, floor=floor) | {"orientation": "Norte",
                                                                     "details": {"cochera m²": 12.0}}
             for code, floor, price in LOADED]
    units += [unit("401", "2 Dormitorios", 74.1, 120400, floor=4), unit("402", "2 Dormitorios", 74.1, 121900, floor=4)]
    spec, units = build_spec_for(units)
    project, _, _ = await project_import.load(session, tenant, spec, units, Path(), publish=True, texts=True)
    await session.commit()
    return project


def build_spec_for(units):
    return project_draft.build_spec("Torre Lago", brochure_reading(), listed(units), [], TODAY)


class NoReader:
    """Nothing may be read by the AI."""

    model, careful_model = "none", "none-careful"

    async def brochure(self, pages, file_name):
        raise AssertionError("the brochure was read again")

    async def price_list(self, pages, known, careful=False):
        raise AssertionError("the price list was read again")


async def worker_reads(service, offer_id, reader, chat="555"):
    bot = Bot(None, service, None, None, project_reader=reader, queue=None)
    await prepare_draft(bot, offer_id, chat)


@pytest.mark.parametrize(("loaded", "sent", "same"), [
    ("Torre Lago", "TORRE LAGO", True), ("47th Tower", "47TH TOWER Residences", True),
    ("Boquerón Plaza", "BOQUERON PLAZA Torre Viviendas", True), ("Aires Los Lapachos", "Los Lapachos", False),
    ("Aires Los Lapachos", "Lapachos II", False), ("Torre Lago", "Torre", False)])
def test_a_loaded_project_is_found_by_the_words_of_its_name(loaded, sent, same):
    assert project_update.same_name(loaded, sent) is same


async def test_a_new_price_list_of_a_loaded_project_updates_only_what_changed(session, tenant, maps, redis, advisor,
                                                                             worker_db):
    project = await load_torre_lago(session, tenant)
    service = make_service(ScriptedLLM(), maps, redis)
    sent = await send_pdfs(service, session, tenant, received("lista_precios", name="Lista Torre Lago.pdf",
                                                              proyecto="Torre Lago"))
    assert sent.plan == "brochure_leyendo" and sent.draft_offer  # its brochure is not asked for: it is loaded
    offer = await session.get(SellerOffer, sent.draft_offer)
    [document] = await seller_offers.documents_of(session, offer.id)
    stored_file(document.stored_as).write_bytes(make_pdf(NEW_LIST))
    await worker_reads(service, offer.id, FakeReader(brochure_reading(), PriceListReading.model_validate(NEW_READING)))

    await session.refresh(offer)
    draft = offer.draft
    assert draft["mode"] == "actualizar" and draft["project_id"] == str(project.id)
    assert {k: v for k, v in draft["changes"].items() if v} == {
        "precios": [["101", 85100, 87650, "USD"]], "vendidas": ["201"], "nuevas": ["303"], "ya_no_estan": ["301"],
        "a_la_venta": 6}
    assert [(u["code"], u["why"]) for u in draft["doubtful"]] == [
        ("302", "antes USD 90.850, la lista nueva dice USD 27.255")]
    assert [u["code"] for u in draft["outside"]] == ["901"]

    done = await ready(service, session, tenant, offer.id)  # nothing to ask its sender: the advisor gets it
    assert done.plan == "borrador_listo" and done.ready_offer == offer.id
    notice = await seller_offers.notice(session, offer.id)
    for line in ("📄 Te mandaron una lista de precios nueva de un proyecto que ya tenés",
                 "• 1 precio cambió: 101 USD 85.100 → USD 87.650", "• 1 unidad se vendió: 201",
                 "• 1 unidad ya no está en la lista (queda vendida): 301", "• 1 unidad es nueva: 303",
                 "⚠️ 1 unidad de una tipología que no está cargada (Penthouse): no la agrego.",
                 "⚠️ 1 unidad con precio dudoso, no la cambio: 302 (antes USD 90.850, la lista nueva dice USD 27.255)."):
        assert line in notice.text

    decided, _ = await seller_offers.decide(session, tenant.id, offer.id, accept=True, via="panel")
    await session.commit()
    assert decided.draft_status == "cargada" and decided.draft["loaded"] == (
        "Actualicé Torre Lago: 1 precio cambió, 1 unidad se vendió, 1 unidad ya no estaba en la lista (quedó vendida), "
        "1 unidad nueva. No toqué 1 unidad con precio dudoso (302): revisala a mano. No agregué 1 unidad de una "
        "tipología que no está cargada (Penthouse).")
    listings = {p.typology: p for p in await session.scalars(select(Property).where(Property.project_id == project.id))}
    units = {u.code: u for u in listings["1 Dormitorio"].units}
    assert (units["101"].price, units["101"].orientation, units["101"].details) == (87650, "Norte", {"cochera m²": 12.0})
    assert {code: (u.status, u.price) for code, u in units.items()} == {
        "101": ("disponible", 87650), "102": ("disponible", 86250), "201": ("vendida", 87400),
        "202": ("disponible", 88550), "301": ("vendida", 89700), "302": ("disponible", 90850),
        "303": ("disponible", 91900)}
    assert [(u.code, u.price) for u in listings["2 Dormitorios"].units] == [("401", 120400), ("402", 121900)]
    await session.refresh(project)
    assert project.price_list == "Diciembre 2026" and len(listings) == 2


async def test_the_advisor_includes_a_doubtful_new_price_and_sees_the_changes_again(client, session, tenant, maps,
                                                                                   redis, worker_db):
    await load_torre_lago(session, tenant)
    service = make_service(ScriptedLLM(), maps, redis)
    sent = await send_pdfs(service, session, tenant, received("lista_precios", proyecto="Torre Lago"))
    [document] = await seller_offers.documents_of(session, sent.draft_offer)
    stored_file(document.stored_as).write_bytes(make_pdf(NEW_LIST))
    await worker_reads(service, sent.draft_offer, FakeReader(brochure_reading(), PriceListReading.model_validate(NEW_READING)))

    [card] = (await client.get("/api/v1/admin/offers?status=pendiente", headers=KEY)).json()
    assert card["draft"]["mode"] == "actualizar" and card["draft"]["lines"][1] == (
        "• 1 precio cambió: 101 USD 85.100 → USD 87.650")
    included = await client.post(f"/api/v1/admin/offers/{sent.draft_offer}/draft",
                                 json={"key": "unidad:302", "value": "incluir"}, headers=KEY)
    assert included.status_code == 200 and included.json()["draft"]["doubtful"] == []
    assert included.json()["draft"]["lines"][1].startswith("• 2 precios cambiaron: 101 USD 85.100 → USD 87.650, "
                                                           "302 USD 90.850 → USD 27.255")


async def test_the_brochure_alone_of_a_loaded_project_is_not_read(session, tenant, maps, redis, advisor, worker_db):
    await load_torre_lago(session, tenant)
    service = make_service(ScriptedLLM(), maps, redis)
    asked = await send_pdfs(service, session, tenant, received("brochure", proyecto="Torre Lago"))
    assert asked.plan == "pedir_lo_que_falta"  # a new price list would be compared with the loaded one
    without = await talk(service, session, tenant, "no tengo")
    await worker_reads(service, without.draft_offer, NoReader())
    offer = await session.get(SellerOffer, without.draft_offer)
    await session.refresh(offer)
    assert offer.draft["mode"] == "existente"
    notice = await seller_offers.notice(session, offer.id)
    assert notice.text.startswith("📄 Te mandaron el brochure de un proyecto que ya tenés")
    assert "«Torre Lago» ya está cargado: no lo leí de nuevo." in notice.text
    decided, _ = await seller_offers.decide(session, tenant.id, offer.id, accept=True, via="panel")
    assert decided.draft["loaded"] == "Ya lo tenías cargado: no cambié nada."
    assert await session.scalar(select(func.count()).select_from(Project)) == 1


async def test_the_same_pdfs_sent_by_someone_else_are_not_read_again(session, tenant, maps, redis, advisor, worker_db):
    service = make_service(ScriptedLLM(), maps, redis)
    first = await send_pdfs(service, session, tenant, received("brochure_con_precios"), user="555")
    earlier = await session.get(SellerOffer, first.draft_offer)
    draft = a_draft()
    draft["spec"]["developer"], draft["answers"] = "Cresia", {"desarrolladora": "Cresia"}
    draft["photos"] = [{"file": "p01-1.jpg", "page": 1, "muestra": "fachada", "tipologia": None}]
    draft["spec"]["shared_photos"] = ["p01-1.jpg"]
    earlier.draft, earlier.draft_status = draft, "lista"
    await session.commit()
    await seller_offers.decide(session, tenant.id, earlier.id, accept=False, via="panel")  # its photos are deleted
    await session.commit()

    second = await send_pdfs(service, session, tenant, received("brochure_con_precios"), user="777")
    [document] = await seller_offers.documents_of(session, second.draft_offer)
    stored_file(document.stored_as).write_bytes(image_pdf([picture()]))  # the brochure: its photos come out again
    await worker_reads(service, second.draft_offer, NoReader(), chat="777")

    offer = await session.get(SellerOffer, second.draft_offer)
    await session.refresh(offer)
    assert offer.draft["spec"]["developer"] == "Cresia" and offer.draft["asked"] == {}
    assert (project_draft.drafts_folder(offer.id) / "p01-1.jpg").is_file()
    assert offer.draft["spec"]["shared_photos"] == ["p01-1.jpg"]
    notice = await seller_offers.notice(session, offer.id)
    assert "🔁 Son los mismos PDF que te mandó Ana el " in notice.text
    assert "(lo rechazaste): no los leí de nuevo." in notice.text


async def test_a_reading_made_with_more_files_is_not_copied(session, tenant, maps, redis):
    service = make_service(ScriptedLLM(), maps, redis)
    brochure = received("brochure_con_precios", "Torre Lago.pdf", proyecto="Torre Lago")
    brochure.data = make_pdf(["Torre Lago"])
    other = received("lista_precios", "otra.pdf", proyecto="Torre Lago")
    other.data = make_pdf(["otra lista"])
    first = await send_pdfs(service, session, tenant, brochure, other, user="555")
    earlier = await session.get(SellerOffer, first.draft_offer)
    earlier.draft, earlier.draft_status = a_draft(), "lista"
    await session.commit()
    again = received("brochure_con_precios", "Torre Lago.pdf", proyecto="Torre Lago")
    again.data = make_pdf(["Torre Lago"])  # the same brochure alone
    second = await send_pdfs(service, session, tenant, again, user="777")
    offer = await session.get(SellerOffer, second.draft_offer)
    alone = await seller_offers.documents_of(session, offer.id)
    assert await project_update.earlier_reading(session, offer, alone, update=False) is None
    both = await seller_offers.documents_of(session, earlier.id)
    assert await project_update.earlier_reading(session, offer, both, update=False) == earlier


def test_a_list_of_another_project_with_a_similar_name_is_read_as_a_new_one():
    class Listing:
        typology, units = "1 Dormitorio", []

    class Loaded:
        id, name, price_list = "p", "Torre Lago", None

    listing = Listing()
    listing.units = [type("Unit", (), {"code": code, "status": "disponible", "price": 1, "currency": "USD"})()
                     for code in ("101", "102", "201")]
    read = {"units": [unit(code, "1 Dormitorio", 50, 90000) for code in ("A1", "A2", "101")], "name": None,
            "validity": None, "problems": [], "settled": [], "read_by": []}
    assert project_update.update_draft(Loaded(), [listing], read, TODAY) is None
