"""Pull the photos and text out of property brochures (PDF) so a person can choose what to publish.

    uv run --extra import python scripts/extract_pdf_listings.py /path/to/pdfs [output_dir]

For each PDF it writes <output>/<pdf name>/:
    fotos/      every embedded photo at its original quality (small icons/logos and duplicates skipped)
    texto.txt   all the text in the PDF
    ficha.json  a DRAFT of the listing data found in the text (price, m², rooms...). Check it by hand.
Brochures exported as one flat image per page have no text; their ficha.json says so.
"""

import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

import pymupdf as fitz

MIN_SIDE_PX = 500  # smaller images are icons, logos or decorations


def slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()


def number(text: str) -> float:
    """'1.411,73' -> 1411.73, '790.000' -> 790000."""
    text = text.replace(".", "").replace(",", ".")
    return float(text)


def first(pattern: str, text: str):
    match = re.search(pattern, text, re.IGNORECASE)
    return match.group(1) if match else None


def draft_listing(text: str) -> dict:
    flat = unicodedata.normalize("NFKC", text)  # turns styled letters like 𝐔𝐒𝐃 into USD
    flat = re.sub(r"\s+", " ", flat)
    sale = first(r"venta\s*(?:USD|U\$S|US\$)\s*([\d.]+)", flat) \
        or first(r"desde\s*(?:USD|U\$S|US\$)\s*([\d.]+)", flat) or first(r"(?:USD|U\$S|US\$)\s*([\d.]{6,})", flat)
    rent = first(r"alquiler\s*(?:USD|U\$S|US\$)\s*([\d.]+)", flat)
    land = first(r"([\d.,]+)\s*m[²2]\s*(?:de\s*)?(?:superficie\s*de\s*)?terreno", flat) \
        or first(r"terreno\s*(?:de\s*)?([\d.,]+)\s*m[²2]", flat)
    built = first(r"([\d.,]+)\s*m[²2]\s*(?:superficie\s*)?constru", flat) \
        or first(r"superficie de la casa\s*([\d.,]+)\s*m", flat)
    bedrooms = first(r"(\d+)\s*(?:habitaciones|dormitorios|suites)", flat) or first(r"total de habitaciones\s*(\d+)", flat)
    bathrooms = first(r"total de baños\s*(\d+)", flat) or first(r"(\d+)\s*(?:\+\s*\d+\s*)?baños", flat)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return {
        "titulo": lines[0] if lines else None,
        "precio_venta_usd": number(sale) if sale else None,
        "precio_alquiler_usd": number(rent) if rent else None,
        "m2_terreno": number(land) if land else None,
        "m2_construidos": number(built) if built else None,
        "dormitorios": int(bedrooms) if bedrooms else None,
        "banos": int(bathrooms) if bathrooms else None,
        "aviso": "Borrador automático: revisar todos los datos contra el PDF antes de publicar.",
    }


def extract(pdf_path: Path, output: Path) -> dict:
    target = output / slug(pdf_path.stem)
    photos = target / "fotos"
    photos.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(pdf_path)
    seen: set[str] = set()
    saved = 0
    for page_number, page in enumerate(doc, start=1):
        for index, info in enumerate(page.get_images(full=True), start=1):
            xref = info[0]
            image = doc.extract_image(xref)
            if not image or min(image["width"], image["height"]) < MIN_SIDE_PX:
                continue
            digest = hashlib.sha1(image["image"]).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            if image.get("smask"):  # images with transparency: flatten through a Pixmap to keep them viewable
                pixmap = fitz.Pixmap(doc, xref)
                if pixmap.alpha:
                    pixmap = fitz.Pixmap(pixmap, 0)
                if pixmap.n > 3:
                    pixmap = fitz.Pixmap(fitz.csRGB, pixmap)
                pixmap.save(photos / f"p{page_number:02d}-{index}.png")
            else:
                (photos / f"p{page_number:02d}-{index}.{image['ext']}").write_bytes(image["image"])
            saved += 1

    text = "\n".join(page.get_text() for page in doc).strip()
    (target / "texto.txt").write_text(text, encoding="utf-8")
    listing = draft_listing(text) if text else {
        "aviso": "Este PDF no tiene texto (cada página es una imagen). Los datos hay que cargarlos a mano "
                 "mirando las páginas en fotos/.",
    }
    listing["archivo"] = pdf_path.name
    listing["paginas"] = doc.page_count
    listing["fotos_extraidas"] = saved
    (target / "ficha.json").write_text(json.dumps(listing, ensure_ascii=False, indent=2), encoding="utf-8")
    return listing


def main() -> None:
    source = Path(sys.argv[1]).expanduser()
    output = Path(sys.argv[2]).expanduser() if len(sys.argv) > 2 else source / "extraido"
    for pdf_path in sorted(source.glob("*.pdf")):
        listing = extract(pdf_path, output)
        print(f"{pdf_path.name}: {listing['fotos_extraidas']} fotos, {listing['paginas']} páginas")
    print(f"\nListo: {output}")


if __name__ == "__main__":
    main()
