"""Exports the public catalog: a static website apart from this backend (no panel, no API), for GitHub Pages.

    PYTHONPATH=src uv run python scripts/build_catalog.py                      # writes ../realestate-catalog
    PYTHONPATH=src uv run python scripts/build_catalog.py --out /other/folder

The catalog folder keeps its own page (index.html, catalog.css, catalog.js); this writes only what changes with the
listings: `data.js` and `photos/`. Run it again after listings change, then publish the folder (see its README).

What it shows: published listings grouped by project (a building and its typologies), with photos, sizes, bedrooms
and how many units are left. No prices, no payment plans, no agents' notes: each typology has a button that opens
the Telegram bot on it (`?start=web-<code>`), and the bot tells the price. Shared brochure photos are exported once
(same fingerprint), in two sizes."""
import argparse
import asyncio
import json
import re
import shutil
import unicodedata
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Project, Property, PropertyMedia, Tenant
from app.services.photos import local_file
from app.services.units import area, for_sale, units_of

DEFAULT_OUT = Path(__file__).resolve().parents[2] / "realestate-catalog"
LARGE, SMALL = 1400, 520  # px of the longest side: gallery / cards
TYPE_NAMES = {"casa": "Casa", "departamento": "Departamento", "duplex": "Dúplex", "terreno": "Terreno",
              "quinta": "Quinta", "local": "Local", "oficina": "Oficina", "deposito": "Depósito", "estancia": "Estancia"}


def slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def telegram(code: str | None = None) -> str:
    return f"https://t.me/{settings.telegram_bot_username}?start=web" + (f"-{code}" if code else "")


class Photos:
    """Exports each distinct photo once, as photos/<fingerprint>.jpg and photos/<fingerprint>-s.jpg."""

    def __init__(self, folder: Path):
        self.folder, self.done = folder, {}

    def export(self, media: PropertyMedia) -> dict | None:
        key = media.phash or media.id.hex
        if key in self.done:
            return self.done[key]
        source = local_file(media.url)
        if source is None or not source.is_file():
            return None
        with Image.open(source) as image:
            image = image.convert("RGB")
            ratio = round(image.width / image.height, 3)
            for suffix, side in (("", LARGE), ("-s", SMALL)):
                copy = image.copy()
                copy.thumbnail((side, side))
                copy.save(self.folder / f"{key}{suffix}.jpg", "JPEG", quality=80, optimize=True, progressive=True)
        self.done[key] = {"src": f"photos/{key}.jpg", "thumb": f"photos/{key}-s.jpg", "ratio": ratio}
        return self.done[key]


def tidy(m2: float) -> float:
    """146,08 → 146 and 62,31 → 62, but 41,5 stays: a catalog shows sizes as brochures do."""
    return m2 if (m2 * 2).is_integer() else round(m2)


def size_range(prop: Property) -> str | None:
    """ "41,5 m²" or "36 a 48 m²" from the units for sale; the listing's own area for one without units."""
    selling = for_sale(prop) if units_of(prop) else []
    sizes = sorted({tidy(unit.area_m2) for unit in selling if unit.area_m2}) or (
        [tidy(prop.built_area_m2)] if prop.built_area_m2 else [])
    if not sizes:
        return None
    return area(sizes[0]) if len(sizes) == 1 else f"{area(sizes[0]).removesuffix(' m²')} a {area(sizes[-1])}"


def listing_json(prop: Property, pictures: list[dict], building: set[str]) -> dict:
    return {
        "code": prop.reference_code, "name": prop.typology or TYPE_NAMES.get(prop.property_type, prop.property_type),
        "title": prop.title, "type": TYPE_NAMES.get(prop.property_type, prop.property_type),
        "bedrooms": prop.bedrooms, "bathrooms": prop.bathrooms, "size": size_range(prop),
        "available": len(for_sale(prop)) if units_of(prop) else None,
        "features": [a for a in prop.amenities or [] if a not in building and "aparte" not in a],
        "description": prop.description or "", "photos": pictures, "telegram": telegram(prop.reference_code),
        "stage": prop.stage, "operation": prop.operation,
    }


async def collect(session: AsyncSession, tenant: Tenant, out: Path) -> dict:
    """What the catalog shows, read in one go; the photos are written to out/photos."""
    photos_dir = out / "photos"
    if photos_dir.exists():
        shutil.rmtree(photos_dir)
    photos_dir.mkdir(parents=True)
    exporter = Photos(photos_dir)
    listings = list(await session.scalars(select(Property).where(Property.tenant_id == tenant.id,
                                                                 Property.status == "disponible")
                                          .order_by(Property.reference_code)))
    media = defaultdict(list)
    for item in await session.scalars(select(PropertyMedia).where(
            PropertyMedia.property_id.in_([p.id for p in listings]), PropertyMedia.kind == "photo")
            .order_by(PropertyMedia.is_cover.desc(), PropertyMedia.sort_order)):
        media[item.property_id].append(item)
    projects = {p.id: p for p in await session.scalars(select(Project).where(Project.tenant_id == tenant.id))}

    grouped: dict = defaultdict(list)
    for prop in listings:
        grouped[prop.project_id].append(prop)
    result = []
    for project_id, props in grouped.items():
        if project_id is None:
            continue
        project = projects[project_id]
        # The building's photos and amenities are the ones all its typologies share.
        seen = Counter(m.phash for prop in props for m in {x.phash: x for x in media[prop.id]}.values())
        shared = {key for key, count in seen.items() if count == len(props)}
        building = set.intersection(*(set(p.amenities or []) for p in props)) if props else set()
        gallery, hero = [], None
        for prop in props:
            for item in media[prop.id]:
                picture = exporter.export(item)
                if picture and picture not in gallery:
                    gallery.append(picture)
                    if hero is None and item.phash in shared:
                        hero = picture
        gallery.sort(key=lambda pic: pic is not hero)
        typologies = []
        for prop in sorted(props, key=lambda p: (p.bedrooms if p.bedrooms is not None else 99, p.built_area_m2 or 0)):
            own = [exporter.export(m) for m in media[prop.id]]
            typologies.append(listing_json(prop, [pic for pic in own if pic], building))
        first = props[0]
        result.append({
            "id": slug(project.name), "name": project.name, "developer": project.developer,
            "description": project.description, "construction": project.construction,
            "stage": first.stage, "city": first.city, "neighborhood": first.neighborhood,
            "place": first.location_reference, "address": first.address if first.show_exact_address else None,
            "amenities": sorted((a for a in building if "aparte" not in a), key=lambda a: (len(a), a)),
            "hero": hero or (gallery[0] if gallery else None), "gallery": gallery, "typologies": typologies,
            "available": sum(t["available"] or 0 for t in typologies),
        })
    singles = [listing_json(prop, [pic for m in media[prop.id] if (pic := exporter.export(m))], set())
               | {"city": prop.city, "neighborhood": prop.neighborhood, "place": prop.location_reference}
               for prop in grouped.get(None, [])]
    return {
        "generated": datetime.now(UTC).isoformat(timespec="minutes"),
        "advisor": {"name": settings.advisor_name or settings.agency_name, "title": settings.advisor_title,
                    "short": settings.advisor_short_name},
        "telegram": telegram(), "projects": sorted(result, key=lambda p: -p["available"]), "listings": singles,
        "cities": [city for city, _ in Counter(p.city for p in listings).most_common()],
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    if not (args.out / "index.html").is_file():
        raise SystemExit(f"{args.out} no tiene el catálogo (index.html): ¿es la carpeta correcta?")
    async with SessionLocal() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == settings.default_tenant_slug))
        data = await collect(session, tenant, args.out)
    (args.out / "data.js").write_text("// Generado por scripts/build_catalog.py: no editar a mano.\nwindow.CATALOG = "
                                      + json.dumps(data, ensure_ascii=False, indent=1) + ";\n", encoding="utf-8")
    photos = len(list((args.out / "photos").glob("*-s.jpg")))
    size = sum(f.stat().st_size for f in (args.out / "photos").iterdir()) / 1e6
    print(f"{len(data['projects'])} proyectos, {sum(len(p['typologies']) for p in data['projects'])} tipologías, "
          f"{len(data['listings'])} propiedades sueltas, {photos} fotos ({size:.1f} MB) → {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
