"""The price list reader's exam: price lists whose units are known for certain, read as a price list someone sends is
read (services/project_draft.py, `read_price_list`), and compared unit by unit: its code, price, area and status. No
unit may be set aside as doubtful either (`doubtful_prices`): on a right reading that is a false alarm.

- The 3 official projects: what their hand-written readers take out of the same PDFs (scripts/price_lists.py) is
  the answer. 524 units; about USD 0.07 and 3 minutes with Haiku.
- A project loaded from a brochure (Captaciones) joins with --add, as the advisor left it in the panel: its price
  lists are copied to OficialData/eval/ with its units.

    PYTHONPATH=src uv run --extra import python scripts/brochure_eval.py
    ... --only "Boquerón Plaza"
    ... --add "Torre Lago"

It ends with an error when anything differs. Run it after any change to the reader, its prompts, its model or its
checks, and do not use the change with clients until it passes. Everything stays in OficialData/ (git-ignored: price
lists are for agents only)."""
import argparse
import asyncio
import json
import re
import shutil
import sys
import time
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent))
from price_lists import READERS

from app.ai.project_reader import ProjectReader
from app.core.db import SessionLocal
from app.models import OfferDocument, Project, Property, SellerOffer
from app.services.documents import WITH_PRICES, stored_file
from app.services.project_draft import doubtful_prices, read_price_list
from app.services.property_search import fold
from app.services.usage import PRICES

ROOT = Path(__file__).resolve().parents[1] / "OficialData"
ADDED = ROOT / "eval"
AREA_TOLERANCE = 0.02


def official() -> list[dict]:
    """The official projects: their lists and the units their hand-written readers read."""
    exams = []
    for spec in json.loads((ROOT / "proyectos.json").read_text())["projects"]:
        price_list = spec["price_list"]
        units = [u for name in price_list["files"] for u in READERS[price_list["reader"]](ROOT / name)]
        exams.append({"name": spec["name"], "files": [ROOT / name for name in price_list["files"]],
                      "typologies": [t["name"] for t in spec["typologies"]], "units": units})
    return exams


def added() -> list[dict]:
    exams = []
    for path in sorted(ADDED.glob("*.json")):
        exam = json.loads(path.read_text())
        exams.append(exam | {"files": [ADDED / name for name in exam["files"]]})
    return exams


def compare(expected: list[dict], read: list[dict]) -> dict:
    want = {u["code"].upper(): u for u in expected}
    got = {u["code"].upper(): u for u in read}
    both = sorted(set(want) & set(got))
    wrong = {  # a price as the importer keeps it (whole); a unit without one in the answer (sold) is not compared
        "precio": [(c, got[c]["price"], round(want[c]["price"])) for c in both
                   if want[c]["price"] is not None and got[c]["price"] != round(want[c]["price"])],
        "m2": [(c, got[c]["area_m2"], want[c]["area_m2"]) for c in both
               if abs((got[c]["area_m2"] or 0) - (want[c]["area_m2"] or 0)) > AREA_TOLERANCE],
        "estado": [(c, got[c]["status"], want[c]["status"]) for c in both if got[c]["status"] != want[c]["status"]],
        "faltan": sorted(set(want) - set(got)), "sobran": sorted(set(got) - set(want))}
    return {"units": len(want), "right": len(both) - len({c for key in ("precio", "m2", "estado")
                                                           for c, *_ in wrong[key]}), "wrong": wrong}


async def run(only: str | None) -> bool:
    reader = ProjectReader.from_settings()
    if reader is None:
        print("Sin ANTHROPIC_API_KEY: no hay lector.")
        return False
    spent = {"usd": 0.0}

    async def meter(model, usage, batch=False):
        price = PRICES[model]
        spent["usd"] += usage.get("input_tokens", 0) / 1e6 * price[0] + usage.get("output_tokens", 0) / 1e6 * price[1]

    reader.meter = meter
    passed = True
    for exam in official() + added():
        if only and fold(only) != fold(exam["name"]):
            continue
        before, started = spent["usd"], time.monotonic()
        listed = await read_price_list(reader, [path.read_bytes() for path in exam["files"]], exam["typologies"])
        result = compare(exam["units"], listed["units"])
        doubtful = doubtful_prices(listed["units"])
        ok = result["right"] == result["units"] and not result["wrong"]["sobran"] and not doubtful
        passed &= ok
        print(f"{'✅' if ok else '❌'} {exam['name']}: {result['right']} de {result['units']} unidades exactas · "
              f"{len(doubtful)} dudosas · USD {spent['usd'] - before:.3f} · {time.monotonic() - started:.0f} s · "
              f"{', '.join(listed['read_by'])}")
        for key, items in result["wrong"].items():
            if items:
                print(f"   {key}: {items[:10]}{' …' if len(items) > 10 else ''}")
        for code, why in list(doubtful.items())[:10]:
            print(f"   dudosa {code}: {why}")
    print(f"{'Pasó' if passed else 'NO pasó'} · USD {spent['usd']:.3f}")
    return passed


async def add(name: str) -> None:
    """A project loaded from a brochure joins the exam, with its units as they are loaded now."""
    async with SessionLocal() as session:
        project = await session.scalar(select(Project).where(Project.name == name))
        if project is None:
            raise SystemExit(f"No hay un proyecto «{name}».")
        offer = await session.scalar(select(SellerOffer).where(SellerOffer.project_id == project.id)
                                     .order_by(SellerOffer.decided_at.desc()).limit(1))
        documents = list(await session.scalars(select(OfferDocument).where(
            OfferDocument.offer_id == offer.id, OfferDocument.kind.in_(WITH_PRICES)))) if offer else []
        files = [(d, stored_file(d.stored_as)) for d in documents]
        if not files or any(path is None for _, path in files):
            raise SystemExit(f"«{name}» no tiene su lista de precios guardada (solo los cargados desde un brochure).")
        listings = list(await session.scalars(select(Property).where(Property.project_id == project.id)))
        slug = re.sub(r"[^a-z0-9]+", "-", fold(name)).strip("-")
        folder = ADDED / slug
        folder.mkdir(parents=True, exist_ok=True)
        names = []
        for document, path in files:
            shutil.copyfile(path, folder / path.name)
            names.append(f"{slug}/{path.name}")
        units = [{"code": u.code, "typology": p.typology, "price": u.price, "area_m2": u.area_m2, "status": u.status}
                 for p in listings for u in p.units]
        (ADDED / f"{slug}.json").write_text(json.dumps(
            {"name": project.name, "files": names, "typologies": [p.typology for p in listings], "units": units},
            ensure_ascii=False, indent=1))
    print(f"«{name}» entra al examen con {len(units)} unidades ({len(names)} listas).")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", help="un proyecto solo")
    parser.add_argument("--add", help="suma al examen un proyecto cargado desde un brochure")
    args = parser.parse_args()
    if args.add:
        asyncio.run(add(args.add))
        return
    sys.exit(0 if asyncio.run(run(args.only)) else 1)


if __name__ == "__main__":
    main()
