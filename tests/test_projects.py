"""Projects sold by units (official listings, 28/10/2026): a typology's price, area and status follow its units; a
unit's own price change is a price drop and its "desde" moving is not; what the bot says about units and the
project; the panel's projects and units; and the importer that loads the developers' price lists."""
import random
import sys
from argparse import Namespace
from datetime import date
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select
from test_outreach import NOW, looked_at, quiet, rules

from app.core.config import settings
from app.dialogue import facts, replies, replies_pt
from app.models import (
    Project,
    Property,
    PropertyMedia,
    PropertyPriceHistory,
    PropertyStatusHistory,
    PropertyUnit,
)
from app.services import outreach, photo_sets, photos
from app.services.units import refresh_listing, set_price, summary

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import import_project

KEY = {"X-API-Key": "test-key"}
PLAN = [{"concepto": "entrega", "monto": 7956, "cantidad": 1}, {"concepto": "cuotas", "monto": 692, "cantidad": 46}]


@pytest.fixture(autouse=True)
def panel(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    monkeypatch.setattr(photos, "PHOTOS_DIR", tmp_path)


def unit(code, price, status="disponible", floor=None, area=28.0, payment=None) -> PropertyUnit:
    return PropertyUnit(code=code, floor=floor or int(code[:-1]), area_m2=area, price=price, currency="USD",
                        status=status, payment=payment or [], details={})


async def typology(session, tenant, units, *, code="PROP-001", name="Monoambiente", valid_until=None, project=None):
    if project is None:
        project = Project(tenant_id=tenant.id, name="Torre Lapacho", developer="Desarrolladora Test",
                          payment_plan=["Entrega del 15%", "El saldo en 46 cuotas"], conditions=["Precios con IVA"],
                          extras=["Cocheras: USD 15.000"], price_list="Preventa octubre", price_valid_until=valid_until)
        session.add(project)
        await session.flush()
    prop = Property(tenant_id=tenant.id, reference_code=code, slug=code.lower(), title=f"{name} en Torre Lapacho",
                    operation="venta", property_type="departamento", status="disponible", price=0, currency="USD",
                    city="Ciudad del Este", stage="en_pozo", project=project, typology=name, version=1,
                    bedrooms=0, units=units)
    session.add(prop)
    await session.flush()
    refresh_listing(session, prop)
    await session.commit()
    return prop


# ---------- the listing follows its units ----------

async def test_a_typology_is_priced_from_its_cheapest_unit_for_sale_and_its_status_follows_them(session, tenant):
    prop = await typology(session, tenant, [unit("12A", 53_043), unit("13A", 53_839, area=31.5), unit("6A", None, "vendida")])
    assert (prop.price, prop.built_area_m2, prop.status) == (53_043, 31.5, "disponible")

    prop.units[0].status = "vendida"  # the cheapest one is sold: the "desde" goes up, which is not a price change
    refresh_listing(session, prop)
    assert prop.price == 53_839
    prop.units[1].status = "reservada"
    refresh_listing(session, prop)
    assert prop.status == "reservada"
    prop.units[1].status = "vendida"
    refresh_listing(session, prop)
    assert prop.status == "vendida"
    await session.commit()
    assert await session.scalar(select(PropertyPriceHistory)) is None
    moves = list(await session.scalars(select(PropertyStatusHistory.to_status).order_by(PropertyStatusHistory.created_at)))
    assert moves[-2:] == ["reservada", "vendida"]

    prop.status = "retirada"  # an agent's withdrawal stays, whatever the units do
    prop.units[1].status = "disponible"
    refresh_listing(session, prop)
    assert prop.status == "retirada"


async def test_a_units_own_price_change_is_written_down_for_that_unit(session, tenant):
    prop = await typology(session, tenant, [unit("12A", 53_043), unit("13A", 53_839)])
    set_price(session, prop, prop.units[1], 50_000, "USD")
    set_price(session, prop, prop.units[0], 53_043, "USD")  # the same price: nothing to write
    await session.commit()
    rows = list(await session.scalars(select(PropertyPriceHistory)))
    assert [(r.unit_code, r.old_price, r.new_price) for r in rows] == [("13A", 53_839, 50_000)]


async def test_only_a_units_own_drop_is_a_price_drop_for_a_client_who_saw_it(session, tenant):
    prop = await typology(session, tenant, [unit("12A", 53_043, payment=PLAN), unit("13A", 53_839)])
    lead = await quiet(session, tenant)
    looked_at(session, lead, prop)
    prop.units[0].status = "vendida"  # "desde" rises and falls back when the reservation falls through: no drop
    refresh_listing(session, prop)
    prop.units[0].status = "disponible"
    refresh_listing(session, prop)
    await session.commit()
    found = await rules(session, tenant)
    assert (await outreach.best_draft(session, lead, found, NOW)).kind != "bajo_precio"

    set_price(session, prop, prop.units[1], 49_900, "USD")
    refresh_listing(session, prop)
    await session.commit()
    draft = await outreach.best_draft(session, lead, found, NOW)
    text = await outreach.write(session, lead, draft)
    assert (draft.kind, draft.facts["unit"]) == ("bajo_precio", "13A")
    assert "unidad 13A" in text and "USD 49.900" in text and "USD 53.839" in text


# ---------- what the bot says ----------

async def test_the_bot_tells_the_units_left_the_payment_plan_and_the_other_typologies(session, tenant):
    prop = await typology(session, tenant, [unit("12A", 53_043, payment=PLAN), unit("14A", 55_000), unit("6A", None, "vendida")])
    other = await typology(session, tenant, [unit("12H", 80_993, area=41.5), unit("13H", 81_500, area=41.5)],
                           code="PROP-002", name="1 dormitorio", project=prop.project)
    data = facts.details(prop, await facts.siblings_of(session, prop))

    assert data["precio"] == "desde USD 53.043" and data["proyecto"] == "Torre Lapacho"
    assert data["unidades"]["disponibles"] == 2 and data["unidades"]["pisos"] == "12, 14"
    assert data["unidades"]["lista"][0] == ("12A: piso 12, 28 m², USD 53.043 (entrega USD 7.956 y 46 cuotas de "
                                            "USD 692)")
    assert data["plan_de_pago"] == ["Entrega del 15%", "El saldo en 46 cuotas"]
    assert data["otras_tipologias"] == [f"{other.title} (PROP-002): desde USD 80.993"]
    text = replies.detail(data)  # "más datos": short, the rest is answered when asked
    assert text.startswith("**Monoambiente en Torre Lapacho** (PROP-001)\n\n💰 **Desde USD 53.043** · en pozo\n"
                           "📐 **28 m²**\n📍 Ciudad del Este\n🔑 Quedan **2 unidades** (pisos 12, 14)\n"
                           "💳 Con plan de pago en cuotas\n🏢 En el mismo edificio: 1 dormitorio (PROP-002)")
    assert "Cocheras" not in text and "46 cuotas" not in text
    full = replies.question_fallback(data)  # what a question the AI could not answer falls back to: everything
    assert "• Quedan 2 unidades: pisos 12, 14, 28 m², de USD 53.043 a USD 55.000" in full
    assert "• Forma de pago: Entrega del 15%, El saldo en 46 cuotas" in full and "• Aparte: Cocheras: USD 15.000" in full
    assert "Así se paga" in replies.payment_plan(data) and "la unidad 12A" in replies.payment_plan(data)


async def test_a_list_with_one_row_per_floor_never_says_how_many_units_are_left(session, tenant):
    rows = [unit(f"PISO {n} (28 M²)", 50_000 + n, floor=n, payment=[{"concepto": "entrega", "monto": 10_000},
                                                                  {"concepto": "cuotas", "monto": 1_111, "cantidad": 36}])
            for n in (5, 7)]
    for row in rows:
        row.details = {"24 cuotas": 1_667, "48 cuotas": 847, "60 cuotas": 699, "unidades por piso": 6}
    prop = await typology(session, tenant, rows)
    other = await typology(session, tenant, [unit("12H", 80_993)], code="PROP-002", name="1 dormitorio", project=prop.project)

    assert "unidades_disponibles" not in facts.card(prop) and facts.card(other)["unidades_disponibles"] == 1
    assert "unidades_disponibles" not in facts.building([prop, other])  # part of it is not known
    data = facts.details(prop)
    assert "disponibles" not in data["unidades"]
    assert data["unidades"]["lista"][0] == ("piso 5, 28 m², USD 50.005 (entrega USD 10.000 y 36 cuotas de USD 1.111; "
                                            "o 24 de USD 1.667, 48 de USD 847, 60 de USD 699)")
    assert "🔑 Hay en los pisos 5, 7 (un asesor te confirma cuáles quedan)" in replies.detail(data)
    assert "• Hay por piso (un asesor te confirma cuáles quedan): pisos 5, 7, 28 m²" in replies.question_fallback(data)
    assert "Por ejemplo, piso 5, 28 m²" in replies.payment_plan(data)
    assert "🔑 Tem nos andares 5, 7 (um assessor te confirma quais restam)" in replies_pt.detail(data)
    assert "• Tem por andar (um assessor te confirma quais restam): andares 5, 7" in replies_pt.question_fallback(data)
    assert "Por exemplo, piso 5, 28 m²" in replies_pt.payment_plan(data)


async def test_after_the_price_list_expires_an_agent_confirms_the_prices(session, tenant):
    prop = await typology(session, tenant, [unit("12A", 53_043)], valid_until=date(2026, 10, 31))
    assert "aviso" not in summary(prop, date(2026, 10, 31))
    expired = summary(prop, date(2026, 11, 1))
    assert expired["aviso"] == "La lista de precios venció el 31/10/2026: un asesor confirma los precios actuales."


# ---------- the panel ----------

async def test_agents_create_a_project_and_its_typology_and_sell_unit_by_unit(client, session):
    project = await client.post("/api/v1/admin/projects", headers=KEY, json={
        "name": "Torre Lapacho", "developer": "Desarrolladora", "payment_plan": ["Entrega del 15%", " "],
        "price_valid_until": "2026-10-31"})
    assert project.status_code == 201 and project.json()["payment_plan"] == ["Entrega del 15%"]
    assert (await client.post("/api/v1/admin/projects", headers=KEY, json={"name": "Torre Lapacho"})).status_code == 409
    listing = (await client.post("/api/v1/admin/properties", headers=KEY, json={
        "title": "Monoambiente en Torre Lapacho", "operation": "venta", "property_type": "departamento", "price": 0,
        "stage": "en_pozo", "city": "Ciudad del Este", "project_id": project.json()["id"],
        "typology": "Monoambiente"})).json()
    path = f"/api/v1/admin/properties/{listing['id']}/units"

    no_price = await client.post(path, headers=KEY, json={"code": "12a", "version": listing["version"]})
    assert no_price.status_code == 422
    first = (await client.post(path, headers=KEY, json={"code": "12a", "floor": 12, "area_m2": 28, "price": 53043,
                                                        "payment": PLAN, "version": listing["version"]})).json()
    second = (await client.post(path, headers=KEY, json={"code": "13A", "floor": 13, "area_m2": 31.5, "price": 53839,
                                                         "version": first["version"]})).json()
    assert [u["code"] for u in second["units"]] == ["12A", "13A"]
    assert (second["price"], second["units_available"], second["units_total"]) == (53043, 2, 2)
    stale = await client.post(path, headers=KEY, json={"code": "14A", "price": 1, "version": first["version"]})
    assert stale.status_code == 409

    cheapest = second["units"][0]
    sold = (await client.put(f"{path}/{cheapest['id']}", headers=KEY, json={
        **{k: cheapest[k] for k in ("code", "floor", "area_m2", "price", "currency", "payment")},
        "status": "vendida", "version": second["version"]})).json()
    assert (sold["price"], sold["units_available"]) == (53839, 1)
    edited = (await client.put(f"/api/v1/admin/properties/{listing['id']}", headers=KEY, json={
        "title": "Monoambiente en Torre Lapacho", "operation": "venta", "property_type": "departamento",
        "price": 1, "stage": "en_pozo", "city": "Ciudad del Este", "project_id": project.json()["id"],
        "typology": "Monoambiente", "version": sold["version"]})).json()
    assert edited["price"] == 53839  # the form's price is ignored: it comes from the units

    status = f"/api/v1/admin/properties/{listing['id']}/status"
    refused = await client.post(status, headers=KEY, json={"status": "vendida", "version": edited["version"]})
    assert refused.status_code == 409 and "unidades" in refused.json()["message"]
    withdrawn = (await client.post(status, headers=KEY, json={"status": "retirada", "version": edited["version"]})).json()
    assert withdrawn["status"] == "retirada"
    remaining = withdrawn["units"][1]
    sold_all = (await client.put(f"{path}/{remaining['id']}", headers=KEY, json={
        "code": "13A", "status": "vendida", "version": withdrawn["version"]})).json()
    assert sold_all["status"] == "retirada"  # an agent's withdrawal is kept
    published = (await client.post(status, headers=KEY, json={"status": "disponible", "version": sold_all["version"]})).json()
    assert published["status"] == "vendida"  # published again, it shows what its units say

    projects = (await client.get("/api/v1/admin/projects", headers=KEY)).json()
    assert projects[0]["typologies"][0]["units_total"] == 2
    found = (await client.get("/api/v1/admin/properties?q=lapacho", headers=KEY)).json()
    assert [p["typology"] for p in found] == ["Monoambiente"] and found[0]["project"] == "Torre Lapacho"
    gone = await client.delete(f"{path}/{remaining['id']}?version={published['version']}", headers=KEY)
    assert [u["code"] for u in gone.json()["units"]] == ["12A"]
    history = list(await session.scalars(select(PropertyPriceHistory.unit_code)))
    assert history == []  # no unit changed its own price


# ---------- the importer ----------

def brochure(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for seed, name in enumerate(("tower.png", "studio.jpg", "page.png")):
        noise = Image.frombytes("L", (9, 6), random.Random(seed).randbytes(54))  # each with a fingerprint of its own
        noise.resize((900, 600)).convert("RGB").save(folder / name)


def spec_for(tmp_path: Path) -> dict:
    brochure(tmp_path / "fotos")
    return {
        "name": "Torre Lapacho", "developer": "Desarrolladora", "description": "Torre de 23 niveles.",
        "payment_plan": ["Entrega del 15%"], "conditions": [], "extras": ["Cocheras: USD 15.000"],
        "construction": None, "agent_notes": "Rentabilidad prometida por la desarrolladora: no prometerla.",
        "price_list": {"reader": "test", "files": ["lista.pdf"], "name": "Preventa", "valid_until": "2026-10-31"},
        "location": {"city": "Ciudad del Este", "neighborhood": "San Isidro", "address": "Avda. Los Lapachos",
                     "show_exact_address": True, "reference": "Avda. Los Lapachos", "latitude": -25.5128,
                     "longitude": -54.6363, "source": "import"},
        "amenities": ["Piscina", "gimnasio"], "photos_dir": "fotos", "shared_photos": ["tower.png"],
        "typologies": [
            {"list": ["Monoambiente"], "name": "Monoambiente", "title": "Monoambiente en Torre Lapacho",
             "property_type": "departamento", "bedrooms": 0, "bathrooms": 1, "amenities": ["balcón"],
             "description": "Monoambiente de 28 m².",
             "photos": ["studio.jpg", {"file": "page.png", "crop": [0, 0, 900, 400]}]},
            {"list": ["1 Dormitorio"], "name": "1 dormitorio", "title": "1 dormitorio en Torre Lapacho",
             "property_type": "departamento", "bedrooms": 1, "bathrooms": 1, "description": "41,5 m².",
             "photos": ["tower.png"]},
        ],
    }


def listed(code, typology, price, status="disponible", area=28.0) -> dict:
    return {"code": code, "floor": int(code[:-1]), "typology": typology, "area_m2": area, "terrace_m2": None,
            "total_m2": None, "orientation": "Contrafrente", "price": price, "currency": "USD", "status": status,
            "payment": PLAN if status == "disponible" else [], "details": {}}


async def run_import(session, tenant, tmp_path, monkeypatch, units, spec=None, **flags) -> list[str]:
    monkeypatch.setattr(import_project, "READERS", {"test": lambda path: units})
    args = Namespace(**({"publish": False, "texts": False, "dry_run": False, "photos": False} | flags))
    report = await import_project.load_project(session, tenant, spec or spec_for(tmp_path), tmp_path, args, [], [])
    if args.dry_run:
        await session.rollback()
        await session.refresh(tenant)
    else:
        await session.commit()
    return report


async def test_the_importer_loads_each_typology_with_its_units_and_photos_and_waits_for_an_agent(
        session, tenant, tmp_path, monkeypatch):
    report = await run_import(session, tenant, tmp_path, monkeypatch, [
        listed("12A", "Monoambiente", 53_043), listed("13A", "Monoambiente", 53_839), listed("6A", "Monoambiente", None, "vendida"),
        listed("12H", "1 Dormitorio", 80_993, area=41.5)])
    props = {p.typology: p for p in await session.scalars(select(Property).order_by(Property.reference_code))}
    studio = props["Monoambiente"]
    assert (studio.reference_code, studio.status, studio.price, len(studio.units)) == ("PROP-001", "borrador", 53_043, 3)
    assert studio.stage == "en_pozo" and studio.operation == "venta" and studio.public_latitude is not None
    assert studio.amenities == ["balcón", "piscina", "gimnasio"] and studio.project.payment_plan == ["Entrega del 15%"]
    assert studio.project.price_valid_until == date(2026, 10, 31)
    pictures = list(await session.scalars(select(PropertyMedia).where(PropertyMedia.property_id == studio.id)
                                          .order_by(PropertyMedia.sort_order)))
    assert [p.is_cover for p in pictures] == [True, False]  # its own; the tower is the building's, kept once
    building = list(await session.scalars(select(PropertyMedia).where(PropertyMedia.project_id == studio.project_id)))
    assert len(building) == 1 and building[0].is_cover and building[0].url.startswith("/photos/EDIF-")
    shown = await photo_sets.listing_photos(session, [p.id for p in props.values()])
    assert [m.id for m in shown[studio.id]] == [building[0].id, *(p.id for p in pictures)]
    assert [m.id for m in shown[props["1 dormitorio"].id]] == [building[0].id]
    assert report[0].endswith("4 unidades en la lista, 1 foto del edificio")
    assert report[1].startswith("  PROP-001 Monoambiente: 2 de 3 disponibles, desde USD 53.043, borrador (nueva), 2 fotos")

    studio.title = "Editado por un asesor"
    await session.commit()
    await run_import(session, tenant, tmp_path, monkeypatch, [
        listed("12A", "Monoambiente", 50_000), listed("6A", "Monoambiente", None, "vendida"),
        listed("12H", "1 Dormitorio", 80_993, area=41.5), listed("14H", "1 Dormitorio", 82_000, area=41.5)])
    await session.refresh(studio)
    units = {u.code: u for u in studio.units}
    assert studio.title == "Editado por un asesor" and studio.price == 50_000
    assert units["13A"].status == "vendida" and units["13A"].price == 53_839  # not on the new list: sold
    history = list(await session.scalars(select(PropertyPriceHistory)))
    assert [(h.unit_code, h.old_price, h.new_price) for h in history] == [("12A", 53_043, 50_000)]
    assert len(list(await session.scalars(select(PropertyMedia)))) == 1 + 2  # no photos added again
    one = props["1 dormitorio"]
    await session.refresh(one)
    assert [u.code for u in one.units] == ["12H", "14H"]


async def test_the_photos_are_put_as_the_spec_says_without_loading_any_twice(session, tenant, tmp_path, monkeypatch):
    units = [listed("12A", "Monoambiente", 53_043), listed("12H", "1 Dormitorio", 80_993, area=41.5)]
    await run_import(session, tenant, tmp_path, monkeypatch, units)
    props = {p.typology: p for p in await session.scalars(select(Property))}
    studio, one = props["Monoambiente"], props["1 dormitorio"]
    tower = await session.scalar(select(PropertyMedia).where(PropertyMedia.project_id == studio.project_id))
    plan = await session.scalar(select(PropertyMedia).where(PropertyMedia.property_id == studio.id,
                                                            PropertyMedia.sort_order == 2))
    project_id, studio_id, one_id, plan_id = studio.project_id, studio.id, one.id, plan.id
    look, url = tower.phash, tower.url
    # As an old load left them: the tower copied into each typology, and one photo an agent uploaded.
    tower.project_id, tower.property_id = None, studio.id
    session.add_all([PropertyMedia(property_id=one.id, url=url, phash=look, is_cover=True),
                     PropertyMedia(property_id=one.id, url="/photos/agent.jpg", phash="00ff00ff00ff00ff", sort_order=9)])
    plan.hidden = True
    await session.commit()

    spec = spec_for(tmp_path)
    spec["shared_photos"] = [{"file": "tower.png", "what": "Fachada: la torre de día."}]
    page = {"file": "page.png", "crop": [0, 0, 900, 400], "what": "Plano: el monoambiente."}
    spec["typologies"][0]["photos"] = [page, "studio.jpg"]
    spec["typologies"][1]["photos"] = []
    dry = await run_import(session, tenant, tmp_path, monkeypatch, units, spec, photos=True, dry_run=True)
    report = await run_import(session, tenant, tmp_path, monkeypatch, units, spec, photos=True)
    assert report[-1] == "  fotos: 5 cargadas, 1 cambian de lugar, 0 nuevas, 1 copias de más borradas" == dry[-1]

    [building] = await session.scalars(select(PropertyMedia).where(PropertyMedia.project_id == project_id))
    assert (building.phash, building.url, building.is_cover, building.tags) == (look, url, True, ["fachada"])
    own = list(await session.scalars(select(PropertyMedia).where(PropertyMedia.property_id == studio_id)
                                     .order_by(PropertyMedia.sort_order)))
    assert [(m.id == plan_id, m.is_cover, m.tags, m.hidden) for m in own] == [
        (True, True, ["plano"], True), (False, False, [], False)]  # the agent had hidden it: it stays hidden
    [agents] = await session.scalars(select(PropertyMedia).where(PropertyMedia.property_id == one_id))
    assert agents.url == "/photos/agent.jpg" and agents.is_cover

    again = await run_import(session, tenant, tmp_path, monkeypatch, units, spec, photos=True)
    assert again[-1] == "  fotos: 4 cargadas, 0 cambian de lugar, 0 nuevas, 0 copias de más borradas"


async def test_the_importer_refuses_a_list_with_a_typology_it_does_not_know(session, tenant, tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="no conoce"):
        await run_import(session, tenant, tmp_path, monkeypatch, [listed("12A", "Penthouse", 300_000)])


# ---------- the public catalog (a static site apart from the backend) ----------

async def test_the_public_catalog_groups_typologies_by_building_and_never_shows_a_price(session, tenant, tmp_path):
    import json

    import build_catalog

    prop = await typology(session, tenant, [unit("12A", 53_043, payment=PLAN, area=28.04), unit("13A", 61_558, area=31.5),
                                            unit("6A", None, "vendida")])
    prop.amenities = ["piscina", "balcón", "cochera (se vende aparte)"]
    hidden = await typology(session, tenant, [unit("12H", 80_993, area=41.5)], code="PROP-002", name="1 dormitorio",
                            project=prop.project)
    hidden.amenities = ["piscina", "parrilla"]
    hidden.status = "borrador"  # not published: not in the catalog
    await session.commit()

    data = await build_catalog.collect(session, tenant, tmp_path)
    text = json.dumps(data, ensure_ascii=False)

    [building] = data["projects"]
    [studio] = building["typologies"]
    assert (building["name"], building["available"], studio["code"], studio["available"]) == ("Torre Lapacho", 2, "PROP-001", 2)
    assert studio["size"] == "28 a 31,5 m²" and studio["telegram"].endswith("?start=web-PROP-001")
    assert "aparte" not in text and "53043" not in text and "USD" not in text and "cuotas" not in text
    assert "price" not in text and "Preventa octubre" not in text  # no prices, no price lists


async def test_each_typology_of_a_building_is_seen_by_its_own_photos(client, session, tenant, tmp_path, monkeypatch):
    import build_catalog

    await run_import(session, tenant, tmp_path, monkeypatch, [
        listed("12A", "Monoambiente", 53_043), listed("12H", "1 Dormitorio", 80_993, area=41.5)], publish=True)
    media = {m.id: m for m in await session.scalars(select(PropertyMedia))}
    [tower] = [m for m in media.values() if m.project_id]
    studio = [m for m in sorted(media.values(), key=lambda m: m.sort_order) if m.property_id]
    monkeypatch.setattr(build_catalog.Photos, "export", lambda self, item: {"src": item.url})

    data = await build_catalog.collect(session, tenant, tmp_path / "web")
    [building] = data["projects"]
    shown = {t["name"]: [p["src"] for p in t["photos"]] for t in building["typologies"]}
    assert shown == {"Monoambiente": [m.url for m in studio], "1 dormitorio": [tower.url]}  # none of its own: the tower
    assert building["hero"]["src"] == tower.url
    assert [p["src"] for p in building["gallery"]] == [tower.url, *(m.url for m in studio)]  # the building's first

    panel = {p["typology"]: p["cover"] for p in (await client.get("/api/v1/admin/properties", headers=KEY)).json()}
    assert panel == {"Monoambiente": studio[0].url, "1 dormitorio": tower.url}


def test_the_readers_exam_fails_on_any_unit_that_differs():
    import brochure_eval

    def unit(code, price, area=52.3, status="disponible"):
        return {"code": code, "price": price, "area_m2": area, "status": status}
    answer = [unit("101", 85100.4), unit("102", 86250), unit("103", None, status="vendida")]
    right = brochure_eval.compare(answer, [unit("101", 85100), unit("102", 86250), unit("103", None, status="vendida")])
    assert right["right"] == right["units"] == 3
    wrong = brochure_eval.compare(answer, [unit("101", 25530), unit("102", 86250, area=53.3), unit("104", 1)])
    assert right["right"] == 3 and wrong["right"] == 0
    assert wrong["wrong"] == {"precio": [("101", 25530, 85100)], "m2": [("102", 53.3, 52.3)], "estado": [],
                              "faltan": ["103"], "sobran": ["104"]}


def test_an_excel_inventory_is_read_row_by_row_and_parking_stays_out(tmp_path):
    import openpyxl
    import price_lists

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["TORRE DE PRUEBA"])
    sheet.append(list(price_lists.MODENA_HEADER))
    sheet.append(["6A", "Monoambiente", 6, 37.5, "Libre", 61234.56, 15308.64, 1275.72])
    sheet.append(["6B", "Monoambiente", 6, 37.5, "VENDIDO", None, 0, 0])
    sheet.append(["6C", "1 Dormitorio", 6, 51, "RESERVADO", None, 0, 0])
    sheet.append([None])
    sheet.append(["E1", "Cochera auto", "PB", 12.5, "Libre", 9000, 2250, 187.5])
    sheet.append(["B1", "Baulera A", None, 5, "Libre", 4000, 1000, 83.33])
    book.save(tmp_path / "inventario.xlsx")

    units = price_lists.modena(tmp_path / "inventario.xlsx")
    assert [(u["code"], u["floor"], u["typology"], u["area_m2"], u["price"], u["status"]) for u in units] == [
        ("6A", 6, "Monoambiente", 37.5, 61235, "disponible"), ("6B", 6, "Monoambiente", 37.5, None, "vendida"),
        ("6C", 6, "1 Dormitorio", 51.0, None, "reservada")]
    assert units[0]["payment"] == [{"concepto": "entrega", "monto": 15309, "cantidad": 1},
                                   {"concepto": "cuotas", "monto": 1276, "cantidad": 36}]
    assert units[1]["payment"] == units[2]["payment"] == []

    sheet["H2"] = "Cuotas (48)"  # a new plan: the reader says so instead of reading it wrong
    book.save(tmp_path / "inventario.xlsx")
    with pytest.raises(ValueError, match="columnas"):
        price_lists.modena(tmp_path / "inventario.xlsx")


def test_a_list_with_sold_rows_covered_by_a_word_is_read_and_its_arithmetic_checked(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    import price_lists

    columns = (169, 200, 235, 278, 309, 348, 381, 422, 463)
    free = ["70,00", "110,00", "126.000,00", "1.800,00", "141.000,00", "15.000,00"]
    rows = [["A", "401", *free, "N3-01"], ["D", "402", "VENDIDO", "N3-02"], ["C", "403", "RESERVADO", "N3-03"],
            ["C", "404", "41,00", "66,00", "74.927,50", "1.827,50", "74.927,50"],  # no parking space left for it
            *([["B", f"40{n}", "VENDIDO", f"SS-{n}"] for n in range(5, 9)])]

    def save(rows):
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((169, 80), " ".join(price_lists.VERONA_HEADER), fontsize=6)
        for i, row in enumerate(rows):
            at = columns if len(row) != 4 else (169, 200, 324, 463)
            for x, text in zip(at, row, strict=False):
                page.insert_text((x, 100 + i * 9.5), text, fontsize=7)
        doc.save(tmp_path / "planilla.pdf")
        return tmp_path / "planilla.pdf"

    units = price_lists.verona(save(rows))
    assert [(u["code"], u["floor"], u["typology"], u["area_m2"], u["total_m2"], u["price"], u["status"]) for u in units[:4]] == [
        ("401", 4, "A", 70.0, 110.0, 126000, "disponible"), ("402", 4, "D", None, None, None, "vendida"),
        ("403", 4, "C", None, None, None, "reservada"), ("404", 4, "C", 41.0, 66.0, 74928, "disponible")]
    assert units[0]["details"] == {"cochera asignada": "N3-01"} and units[3]["details"] == {}

    with pytest.raises(ValueError, match="no cierran"):
        price_lists.verona(save([["A", "401", "70,00", "110,00", "162.000,00", *free[3:], "N3-01"], *rows[1:]]))
    with pytest.raises(ValueError, match="piso 4"):
        price_lists.verona(save(rows[:-1]))


def test_a_list_with_one_row_per_floor_and_size_is_read_with_its_four_plans(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    import price_lists

    columns = (40, 80, 130, 180, 240, 280, 340, 390, 440, 490)
    parking = ["1. 2. 3.", "EST", "", "9,000.0", "20%", "1,800.0", "300.0", "200.0", "152.0", "126.0"]
    for_sale = ["5", "28.00", "1,000", "28,000.0", "20%", "5,600.0", "933.3", "622.2", "474.0", "391.5"]
    homes = [parking, ["MONOAMBIENTE"], for_sale, ["6", "28.00", "1,010", "VENDIDO"], ["2 HABITACIONES, 2 BANOS"],
             ["5", "54.81", "1,000", "54,810.0", "20%", "10,962.0", "1,827.0", "1,218.0", "928.0", "766.5"]]
    offices = [["61,25 M2"], ["4", "61.25", "1,000", "61,250.0", "20%", "12,250.0", "2,041.7", "1,361.1", "1,037.0", "856.5"],
               ["86,06 M2"], ["4", "86.06", "1,000", "86,060.0", "20%", "17,212.0", "2,868.7", "1,912.4", "1,457.0", "1,203.4"],
               ["9", "86.06", "1,050", "20%", "0.0", "0.0", "0.0", "0.0", "0.0"]]

    def save(rows):
        doc = pymupdf.open()
        page = doc.new_page()
        for i, row in enumerate(rows):
            for x, text in zip(columns, row, strict=False):
                page.insert_text((x, 80 + i * 12), text, fontsize=7)
        doc.save(tmp_path / "lista.pdf")
        return tmp_path / "lista.pdf"

    units = price_lists.oliva(save(homes))
    assert [(u["code"], u["floor"], u["typology"], u["price"], u["status"]) for u in units] == [
        ("PISO 5 (28 M²)", 5, "MONOAMBIENTE", 28000, "disponible"), ("PISO 6 (28 M²)", 6, "MONOAMBIENTE", None, "vendida"),
        ("PISO 5 (54,81 M²)", 5, "2 HABITACIONES", 54810, "disponible")]
    assert units[0]["payment"] == [{"concepto": "entrega", "monto": 5600, "cantidad": 1},
                                   {"concepto": "cuotas", "monto": 622, "cantidad": 36}]
    assert units[0]["details"] == {"24 cuotas": 933, "48 cuotas": 474, "60 cuotas": 392, "unidades por piso": 6}
    # an office the plans do not have on that level, and one with no total, are not for sale
    assert [(u["code"], u["details"]["unidades por piso"]) for u in price_lists.oliva(save(offices))] == [("PISO 4 (61,25 M²)", 2)]
    with pytest.raises(ValueError, match="no cierran"):
        price_lists.oliva(save([["MONOAMBIENTE"], [*for_sale[:3], "29,000.0", *for_sale[4:]]]))
