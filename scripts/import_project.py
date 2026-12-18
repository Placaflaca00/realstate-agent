"""Loads the developers' projects sold by units (towers en pozo) from a spec and their price lists: one listing per
typology, each with its table of units, grouped under its project.

    PYTHONPATH=src uv run --extra import python scripts/import_project.py OficialData/proyectos.json --dry-run
    PYTHONPATH=src uv run --extra import python scripts/import_project.py OficialData/proyectos.json
    ... --publish   new typologies go out at once (otherwise they wait as "borrador" until an agent publishes them)
    ... --texts     writes the spec's texts, location and amenities again over the agents' edits
    ... --photos    puts the photos as the spec says (whose each one is, order, cover, sets) without loading any twice

Run it again with each new price list (point the spec's "files" to the new PDF): units are matched by their code, a
changed price is kept as that unit's price history, a unit missing from the new list is marked sold, and each
listing's "desde" price, area and status follow its units (services/units.py). Texts, location and photos are only
written when a typology is created, so what agents changed in the panel stays. The spec format is in
OficialData/proyectos.json; the readers are in scripts/price_lists.py."""
import argparse
import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent))
from price_lists import READERS

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import PropertyMedia, Tenant
from app.services.photos import local_file
from app.services.project_import import load


def read_units(spec: dict, root: Path) -> list[dict]:
    price_list = spec["price_list"]
    units = [unit for name in price_list["files"] for unit in READERS[price_list["reader"]](root / name)]
    codes = [unit["code"] for unit in units]
    if len(codes) != len(set(codes)):
        raise ValueError(f"{spec['name']}: la lista repite códigos de unidad")
    return units


async def load_project(session, tenant: Tenant, spec: dict, root: Path, args, written: list[Path],
                       gone: list[str]) -> list[str]:
    _, _, report = await load(session, tenant, spec, read_units(spec, root), root / spec["photos_dir"],
                              publish=args.publish, texts=args.texts, dry_run=args.dry_run, written=written,
                              place=args.photos, gone=gone)
    return report


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="reads and shows everything, saves nothing")
    parser.add_argument("--publish", action="store_true", help="new typologies are published at once")
    parser.add_argument("--texts", action="store_true", help="writes the spec's texts over the agents' edits")
    parser.add_argument("--photos", action="store_true", help="puts the loaded photos as the spec says")
    parser.add_argument("--only", help="loads only the project with this name")
    args = parser.parse_args()
    specs = json.loads(args.spec.read_text(encoding="utf-8"))["projects"]
    if args.only:
        specs = [spec for spec in specs if spec["name"] == args.only]
    async with SessionLocal() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == settings.default_tenant_slug))
        if tenant is None:
            raise SystemExit(f"No existe la inmobiliaria '{settings.default_tenant_slug}'")
        written: list[Path] = []  # photo files saved so far: removed again if nothing is saved
        gone: list[str] = []  # photos deleted: their files go once it is saved, when no other photo uses them
        try:
            for spec in specs:
                for line in await load_project(session, tenant, spec, args.spec.parent, args, written, gone):
                    print(line)
            if args.dry_run:
                await session.rollback()
                print("Prueba: no se guardó nada.")
            else:
                await session.commit()
                print("Guardado.")
                used = set(await session.scalars(select(PropertyMedia.url).where(PropertyMedia.url.in_(gone))))
                for url in set(gone) - used:
                    if path := local_file(url):
                        path.unlink(missing_ok=True)
        except BaseException:
            await session.rollback()
            for path in written:
                path.unlink(missing_ok=True)
            raise


if __name__ == "__main__":
    asyncio.run(main())
