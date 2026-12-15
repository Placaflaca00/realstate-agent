"""Moves the photos of the loaded buildings into the building (services/photo_sets.py): each typology had a copy of
the building's facade, pool and amenities. One copy is kept, on the project, and the others are deleted with their
files (the same file byte for byte). Each photo gets its sets (fachada, piscina, plano…) from what the vision model
wrote about it, and each section its cover and ⭐ main photos, where it had none. The advisor checks them in the panel.

    scripts/backup_data.sh antes-de-separar-fotos                         # always first
    PYTHONPATH=src uv run python scripts/split_building_photos.py         # shows what it would do
    PYTHONPATH=src uv run python scripts/split_building_photos.py --yes   # does it

Run again, it does nothing: the copies are gone and every photo already has its sets and its section its cover."""
import argparse
import asyncio
from collections import Counter

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Project, PropertyMedia
from app.services.photo_sets import SETS, split_project
from app.services.photos import local_file


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yes", action="store_true", help="do it (without it, only shows what it would do)")
    args = parser.parse_args()
    files = []
    async with SessionLocal() as session:
        for project in await session.scalars(select(Project).order_by(Project.name)):
            done = await split_project(session, project)
            building = list(await session.scalars(select(PropertyMedia).where(PropertyMedia.project_id == project.id)))
            sets = Counter(tag for m in building for tag in m.tags or [])
            print(f"{project.name}: {done['building']} fotos del edificio ({done['moved']} pasadas, "
                  f"{done['copies_deleted']} copias borradas)")
            print("  edificio: " + ", ".join(f"{SETS[key]} {sets[key]}" for key in SETS if sets[key]))
            for name, count in done["typologies"].items():
                print(f"  {name}: {count} fotos propias")
            files += done["files"]
        if args.yes:
            await session.commit()
        else:
            await session.rollback()
            print("\nNo cambié nada. Para hacerlo: --yes")
            return
    removed = 0
    for url in files:
        path = local_file(url)
        if path:
            path.unlink(missing_ok=True)
            removed += 1
    print(f"\nListo: {removed} archivos de copias borrados.")


if __name__ == "__main__":
    asyncio.run(main())
