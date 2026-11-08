"""Step 2 of brochure mode: a project's brochure and price list become a draft of the project, in the same form the
official projects were loaded with (`spec`, see services/project_import.py), saved and published only when the advisor
accepts it.

The code does the hard part: it opens the PDFs, takes their photos out, checks what the AI read (ai/project_reader.py)
against the PDF and builds the listings. Every price, area and unit code the AI gives must be written in the PDF; a
part of the price list that does not pass is read again, once, by a careful model. A price written in the PDF may still
be another figure of its row (the down payment): each one is checked against the unit's payments and its typology's
price per m², and a doubtful unit is left out for the advisor to check (`doubtful_prices`). What is still missing is
asked to the sender (services/project_checklist.py)."""
import asyncio
import bisect
import io
import logging
import re
import shutil
import statistics
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

from ..core.config import settings
from .documents import ROOT, ROWS_PER_PAGE, sheet_rows
from .photos import fingerprint
from .property_search import fold
from .units import money

logger = logging.getLogger(__name__)

BROCHURE_PX, LIST_PX = 640, 1400   # page images the AI sees: a brochure page, a price list page (its rows readable)
MAX_BROCHURE_PAGES = 80            # spread over the brochure when it has more
PAGE_TEXT_CHARS = 1500
LIST_CHUNK_CHARS = 3500            # pages of a price list read together (the AI's answer stays short and exact)
PHOTO_MIN_PX, PHOTO_MAX_PX = 450, 1600
MAX_SHARED_PHOTOS, MAX_OWN_PHOTOS = 8, 4
CAREFUL_WHEN_WRONG = 0.1           # a part with more than this share of units not found in the PDF is read again
NUMBER = re.compile(r"\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?")
MONTHS = {"enero": 1, "ene": 1, "janeiro": 1, "jan": 1, "febrero": 2, "feb": 2, "fevereiro": 2, "fev": 2,
          "marzo": 3, "mar": 3, "marco": 3, "abril": 4, "abr": 4, "mayo": 5, "may": 5, "maio": 5, "mai": 5,
          "junio": 6, "jun": 6, "junho": 6, "julio": 7, "jul": 7, "julho": 7, "agosto": 8, "ago": 8,
          "septiembre": 9, "setiembre": 9, "sep": 9, "set": 9, "setembro": 9, "octubre": 10, "oct": 10,
          "outubro": 10, "out": 10, "noviembre": 11, "nov": 11, "novembro": 11, "diciembre": 12, "dic": 12,
          "dezembro": 12, "dez": 12}
PHOTO_KINDS = ("tapa", "fachada", "interior", "amenity", "planta")


@dataclass
class Page:
    number: int
    text: str
    image: bytes | None
    # Each line with a visible price: (its largest price, the numbers on it). A unit's row has its area too.
    rows: list[tuple[float, set[float]]] = field(default_factory=list)


def drafts_folder(offer_id) -> Path:
    path = Path(settings.documents_dir)
    return (path if path.is_absolute() else ROOT / path).parent / "drafts" / str(offer_id)


def discard(offer_id) -> None:
    """A declined offer keeps nothing of its draft (its photos)."""
    shutil.rmtree(drafts_folder(offer_id), ignore_errors=True)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip()  # 𝐔𝐒𝐃 -> USD


def _jpeg(image: Image.Image, longest_px: int, quality: int = 70) -> bytes:
    image = image.convert("RGB")
    image.thumbnail((longest_px, longest_px))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


def _render(page, longest_px: int) -> bytes:
    width, height = page.get_size()
    return _jpeg(page.render(scale=longest_px / max(width, height, 1)).to_pil(), longest_px)


def read_pages(data: bytes, longest_px: int, most: int | None = None, text_chars: int | None = None,
               prices: bool = False) -> list[Page]:
    """Each page's text and image (CPU-bound: run it in a thread). `most`: pages spread over the whole PDF.
    `prices`: a price list, whose lines' visible prices are kept to find rows the AI skipped."""
    document = pdfium.PdfDocument(data)
    try:
        numbers = list(range(len(document)))
        if most and len(numbers) > most:
            numbers = [numbers[int(i * len(numbers) / most)] for i in range(most)]
        pages = []
        for index in numbers:
            page = document[index]
            text = _clean(page.get_textpage().get_text_bounded())
            pages.append(Page(index + 1, text[:text_chars] if text_chars else text, _render(page, longest_px),
                              price_rows(page) if prices else []))
        return pages
    finally:
        document.close()


def kind_of(data: bytes) -> str:
    """What a price list came as, by its first bytes: "pdf", "foto" (a photo or screenshot) or "hoja" (an Excel or a
    CSV: services/documents.py)."""
    if data[:4] == b"%PDF":
        return "pdf"
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:4] == b"RIFF":
        return "foto"
    return "hoja"


def list_pages(data: bytes, longest_px: int) -> list[Page]:
    """A price list's pages, whatever it came as: a PDF's pages; a spreadsheet's rows (text the code read from its
    cells), ROWS_PER_PAGE at a time; a photo as one page with no text (CPU-bound: run it in a thread)."""
    kind = kind_of(data)
    if kind == "pdf":
        return read_pages(data, longest_px, prices=True)
    if kind == "foto":
        with Image.open(io.BytesIO(data)) as image:
            return [Page(1, "", _jpeg(image, longest_px, quality=85))]
    lines = [f"[hoja {name}] {row}" if index == 0 else row
             for name, rows in sheet_rows(data) for index, row in enumerate(rows)]
    return [Page(number, "\n".join(lines[start:start + ROWS_PER_PAGE]), None)
            for number, start in enumerate(range(0, len(lines), ROWS_PER_PAGE), start=1)]


def extract_photos(data: bytes, folder: Path, pages: dict[int, dict]) -> list[dict]:
    """The photos inside the brochure, from the pages that show the project (`pages`: number -> {"muestra",
    "tipologia"} as the AI read them), largest first on each page. A page that is one big image (an exported brochure)
    is rendered whole. Logos, icons and repeated images are left out (CPU-bound: run it in a thread)."""
    folder.mkdir(parents=True, exist_ok=True)
    document = pdfium.PdfDocument(data)
    photos, seen = [], set()
    try:
        for number, label in sorted(pages.items()):
            if label["muestra"] not in PHOTO_KINDS or not 0 < number <= len(document):
                continue
            page = document[number - 1]
            images = []
            for obj in page.get_objects(filter=(pdfium.raw.FPDF_PAGEOBJ_IMAGE,), max_depth=3):
                try:
                    image = obj.get_bitmap(render=True).to_pil()
                except pdfium.PdfiumError:
                    continue
                if min(image.size) >= PHOTO_MIN_PX:
                    images.append(image)
            if not images:
                images = [page.render(scale=PHOTO_MAX_PX / max(page.get_size())).to_pil()]
            for image in sorted(images, key=lambda i: -i.size[0] * i.size[1])[:2]:
                image = image.convert("RGB")
                mark = fingerprint(image)
                if mark in seen:
                    continue
                seen.add(mark)
                name = f"p{number:02d}-{len(photos) + 1}.jpg"
                (folder / name).write_bytes(_jpeg(image, PHOTO_MAX_PX, quality=85))
                photos.append({"file": name, "page": number, "muestra": label["muestra"],
                               "tipologia": label.get("tipologia")})
        return photos
    finally:
        document.close()


def _readings(token: str) -> set[float]:
    """Every value a written number can mean: "85.100" -> {85100, 85.1}; "1.411,73" -> {1411.73}; "52,3" -> {52.3}."""
    if not re.fullmatch(r"[0-9][0-9.,]*", token):  # "²".isdigit() is true: only ASCII digits
        return set()
    values = {float(token)} if token.isdecimal() else set()
    for thousands, decimal in ((".", ","), (",", ".")):
        whole, _, decimals = token.partition(decimal) if token.count(decimal) == 1 else (token, "", "")
        groups = whole.split(thousands)
        grouped = all(g.isdecimal() for g in groups) and all(len(g) == 3 for g in groups[1:])
        if decimal not in whole and grouped and (not decimals or decimals.isdecimal()):
            values.add(float("".join(groups) + (f".{decimals}" if decimals else "")))
    if re.fullmatch(r"\d+[.,]\d{1,2}", token):
        values.add(float(token.replace(",", ".")))
    return values


def amounts_in(text: str) -> set[float]:
    """Every number written in the text, read every way it can mean."""
    found = set().union(*(_readings(token) for token in NUMBER.findall(text))) if text else set()
    found.discard(0)
    return found


def snap(value: float | None, numbers: list[float], tolerance: float = 1) -> tuple[float | None, bool]:
    """The number as the PDF writes it (the AI may round or cut a price: 348.309,50 -> 348309): (value, found in the
    PDF). An area must be the one written (`tolerance` 0.01): next to it there are often others less than 1 m² apart."""
    if value is None:
        return None, True
    index = bisect.bisect_left(numbers, value - tolerance)
    close = [n for n in numbers[index:index + 6] if abs(n - value) <= tolerance + 1e-9]
    return (min(close, key=lambda n: abs(n - value)), True) if close else (value, False)


def code_written(code: str, floor: int | None, words: set[str]) -> bool:
    """ "10A" is written when the list has it, or its floor and "A" apart (a table per floor)."""
    code = code.upper()
    if code in words:
        return True
    parts = re.fullmatch(r"(\d+)[-\s]?([A-Z]+\d*)", code)
    return bool(parts and parts.group(2) in words and (floor is None or int(parts.group(1)) == floor))


def verify_units(units: list[dict], text: str) -> list[str]:
    """Each unit against the price list's text: its price and areas become the numbers written there, and what is not
    written there (a code, a price, an area the AI gave) is a problem. Nothing to compare with when the list has no
    text (a scanned list: the AI read its image)."""
    if len(text) < 40:
        return []
    numbers, words = sorted(amounts_in(text)), {w.upper() for w in re.findall(r"[\w-]+", text)}
    problems = []
    for unit in units:
        if not code_written(unit["code"], unit["floor"], words):
            problems.append(f"{unit['code']}: el código no está en la lista")
            continue
        price, found = snap(unit["price"], numbers)
        unit["price"] = round(price) if price is not None else None
        if not found:
            problems.append(f"{unit['code']}: el precio {unit['price']} no está en la lista")
        for key in ("area_m2", "terrace_m2", "total_m2"):
            area, found = snap(unit[key], numbers, tolerance=0.01)
            unit[key] = round(area, 2) if area is not None else None
            if not found:
                problems.append(f"{unit['code']}: {unit[key]} m² no está en la lista")
                break
        for payment in unit["payment"]:
            amount, found = snap(payment["monto"], numbers)
            payment["monto"] = round(amount)
            if not found:
                problems.append(f"{unit['code']}: el pago {payment['concepto']} de {payment['monto']} no está en la lista")
                break
    return problems


WRITTEN_MONEY = re.compile(r"(?:USD|U\$S|US\$|R\$|\$|Gs\.?|₲)\s?(\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?)", re.IGNORECASE)


def skipped_amounts(units: list[dict], rows: list[tuple[float, set[float]]]) -> tuple[int, int]:
    """(rows of the list whose price no unit has, as its price or a payment; rows): rows the AI skipped. A row is a
    line with a price and a unit's area (a note like "Cocheras USD 16.000" is not one)."""
    given = sorted({float(u["price"]) for u in units if u["price"]}
                   | {float(p["monto"]) * k for u in units for p in u["payment"] for k in (1, p.get("cantidad") or 1)})
    areas = {round(u["area_m2"], 2) for u in units if u["area_m2"]}
    written = {price for price, numbers in rows if numbers & areas}
    return sum(not snap(amount, given)[1] for amount in written), len(written)


def unique_codes(units: list[dict]) -> None:
    """A list that writes the floor and the unit apart ("10", "A") leaves the same code on every floor: 10A."""
    counts = Counter(unit["code"] for unit in units)
    for unit in units:
        if counts[unit["code"]] > 1 and unit["floor"] is not None and not unit["code"].startswith(str(unit["floor"])):
            unit["code"] = f"{unit['floor']}{unit['code']}"


COVER_SCALE = 2          # page render to look at a number's pixels (144 dpi)
COVER_CONTRAST = 60      # a written number shows dark strokes; covered by a box, its pixels are all alike
LINE_GAP = 1.5           # points between the middles of two words on the same line


def _tokens(page) -> list[tuple[str, float, float, float, float, float]]:
    """The words of a page: (text, left, bottom, right, top, middle), in PDF points. The box is the glyphs' own (to
    look at their pixels); `middle` is the line's (the font's full height, the same for "g", "," and "A")."""
    textpage = page.get_textpage()
    words, text, box, middle, end = [], "", None, 0.0, 0.0
    for index in range(textpage.count_chars()):
        char = textpage.get_text_range(index, 1)
        left, bottom, right, top = textpage.get_charbox(index)
        start, low, stop, high = textpage.get_charbox(index, loose=True)  # the glyph's whole advance and line height
        if char.strip() and box and (start - end > 1 or abs((low + high) / 2 - middle) > 2):
            words.append((text, *box, middle))
            text, box = "", None
        if not char.strip():
            if text:
                words.append((text, *box, middle))
            text, box = "", None
            continue
        if box is None:
            middle = (low + high) / 2
        text += char
        box = (left, bottom, right, top) if box is None else (box[0], min(box[1], bottom), right, max(box[3], top))
        end = stop
    return words + ([(text, *box, middle)] if text else [])


def visible_lines(page) -> list[list[tuple[str, bool]]]:
    """The page's lines, left to right, each word with whether it can be seen: a word under a box (a grey band
    over a sold unit, as some developers mark them) is in the text but not on the page."""
    height = page.get_size()[1]
    image = page.render(scale=COVER_SCALE).to_pil().convert("L")
    words = []
    for text, left, bottom, right, top, middle in _tokens(page):
        crop = image.crop((int(left * COVER_SCALE), int((height - top) * COVER_SCALE),
                           int(right * COVER_SCALE) + 1, int((height - bottom) * COVER_SCALE) + 1))
        low, high = crop.getextrema()
        words.append((middle, left, text, high - low >= COVER_CONTRAST))
    lines: list[tuple[float, list]] = []
    for middle, left, text, seen in sorted(words, key=lambda w: -w[0]):  # top of the page first
        if lines and lines[-1][0] - middle <= LINE_GAP:
            lines[-1][1].append((left, text, seen))
        else:
            lines.append((middle, [(left, text, seen)]))
    return [[(text, seen) for _, text, seen in sorted(line)] for _, line in lines]


def _line_prices(line: list[tuple[str, bool]], seen_only: bool) -> list[float]:
    text = " ".join(word for word, seen in line if seen or not seen_only)
    return [max(_readings(m.group(1))) for m in WRITTEN_MONEY.finditer(unicodedata.normalize("NFKC", text))]


def price_rows(page) -> list[tuple[float, set[float]]]:
    """Each line with a visible price: its largest one (a row's price) and every number on it."""
    rows = []
    for line in visible_lines(page):
        if prices := _line_prices(line, seen_only=True):
            rows.append((max(prices), {round(v, 2) for word, _ in line for v in _readings(word)}))
    return rows


UNIT_CODE = re.compile(r"(\d+)[-\s]?([A-Z]+\d*)")
SOLD_WORDS = {"VENDIDO", "VENDIDA", "RESERVADO", "RESERVADA", "VENDIDO.", "RESERVADO."}


def unit_rows(data: bytes, units: list[dict], pages: list[int] | None = None) -> dict[str, tuple[int, bool, bool]]:
    """Each unit's row in the list: {code: (the row's price, covered on the page, the row says sold or reserved)}.
    A row is a line with a price; its unit is the one whose code it writes, or, in a table per floor that writes
    only the letter, the next unit with that letter and that area, in the list's order (CPU-bound: run it in a
    thread). `pages`: only these page numbers (the part of the list these units were read from)."""
    by_code = {unit["code"].upper(): unit for unit in units}
    waiting: dict[tuple, list[str]] = {}
    for unit in units:
        parts = UNIT_CODE.fullmatch(unit["code"].upper())
        if parts and unit["area_m2"]:
            waiting.setdefault((parts.group(2), round(unit["area_m2"], 2)), []).append(unit["code"].upper())
    rows: dict[str, tuple[int, bool, bool]] = {}
    document = pdfium.PdfDocument(data)
    try:
        for number, page in enumerate(document, start=1):
            if pages is not None and number not in pages:
                continue
            for line in visible_lines(page):
                written = _line_prices(line, seen_only=False)
                if not written:
                    continue
                words = [word.upper() for word, _ in line]
                areas = {round(v, 2) for word in words for v in _readings(word)}
                code = next((w for i, w in enumerate(words) if w in by_code and w not in rows
                             and not (i and words[i - 1] + w in by_code)), None)  # "1", "902" is 1902, not 902
                if code is None:
                    key = next(((w, a) for w in words for a in sorted(areas) if waiting.get((w, a))), None)
                    code = waiting[key].pop(0) if key else None
                if code and code not in rows:
                    price = round(max(written))
                    shown = {round(p) for p in _line_prices(line, seen_only=True)}
                    rows[code] = (price, price not in shown, bool(SOLD_WORDS & set(words)))
    finally:
        document.close()
    return rows


def settle_units(data: bytes, units: list[dict], pages: list[int] | None = None) -> list[str]:
    """What the page shows, over what the AI read: a unit whose price is covered is sold (and its hidden price is
    not kept); a unit the AI left without a price whose row shows one has that price. Returns what was changed."""
    by_code = {unit["code"].upper(): unit for unit in units}
    changed = []
    for code, (price, covered, says_sold) in unit_rows(data, units, pages).items():
        unit = by_code[code]
        if covered:
            if unit["status"] != "vendida" or unit["price"]:
                changed.append(f"{unit['code']}: su precio está tapado en la lista, vendida")
            unit["status"], unit["price"], unit["payment"] = "vendida", None, []
        elif unit["price"] is None:
            unit["price"] = price
            unit["status"] = unit["status"] if says_sold else "disponible"
            changed.append(f"{unit['code']}: precio {price} tomado de su fila")
    return changed


SYNONYMS = {"habitacion": "dorm", "habitaciones": "dorm", "dormitorio": "dorm", "dormitorios": "dorm", "dorm": "dorm",
            "quarto": "dorm", "quartos": "dorm", "suite": "dorm", "suites": "dorm", "jr": "jr", "junior": "jr",
            "oficinas": "oficina", "locales": "local", "salas": "sala", "casas": "casa", "lotes": "lote"}
NAME_FILLER = {"departamento", "departamentos", "depto", "dpto", "apartamento", "tipo", "tipologia", "de", "del", "y",
               "e", "la", "el", "unidad", "unidades"}


def _name_parts(name: str) -> tuple[set[int], set[str]]:
    words = re.findall(r"[a-z]+|\d+", re.sub(r"\d+(?:[.,]\d+)?\s*m(?:2|²|ts)?\b", " ", fold(name)))  # "86 m2": a size
    return ({int(w) for w in words if w.isdigit()},
            {SYNONYMS.get(w, w) for w in words if not w.isdigit() and w not in NAME_FILLER})


def same_typology(listed: str, presented: str) -> bool:
    """ "Departamento Tipo 01" is the brochure's "Tipo 01 y 02"; "2 Dormitorios" its "2 Habitaciones"."""
    (numbers, words), (their_numbers, their_words) = _name_parts(listed), _name_parts(presented)
    return bool(numbers or words) and numbers <= their_numbers and words <= their_words


SIZE_IN_NAME = re.compile(r"\s*\d+(?:[.,]\d+)?\s*(?:m2|m²|mts2?|metros)(?=\W|$)", re.IGNORECASE)


def plain_name(name: str) -> str:
    """ "Residencial 2 dormitorios (niveles 2 al 10)" -> "Residencial 2 dormitorios", "Oficina 86 m2" -> "Oficina":
    where in the building it is, or its size, does not name the typology (units of one typology differ in both)."""
    return SIZE_IN_NAME.sub("", re.sub(r"\s*\([^)]*\)", "", name)).strip(" -·") or name


def unify_typologies(units: list[dict], presented: list[str]) -> dict[str, str | None]:
    """Each unit's typology as the brochure names it, when exactly one of the brochure's matches; otherwise the
    list's own name. Returns {name: the brochure's name it was matched to, or None}."""
    presented = list(dict.fromkeys(plain_name(name) for name in presented))
    for unit in units:
        unit["typology"] = plain_name(unit["typology"])
    names: dict[str, str | None] = {}
    for listed in dict.fromkeys(unit["typology"] for unit in units):
        exact = [p for p in presented if fold(p) == fold(listed)]
        matches = exact or [p for p in presented if same_typology(listed, p)]
        names[listed] = matches[0] if len(matches) == 1 else None
    for unit in units:
        unit["typology"] = names[unit["typology"]] or unit["typology"]
    return {names[n] or n: names[n] for n in names}


# ---------- a price written in the PDF may still not be the unit's price ----------

PAYMENTS_OVER = 1.5      # payments adding up to more than this times the price: it is another figure (a down payment)
PAYMENTS_EXACT = 0.02    # in a list whose payments add up to the price (within 2%) for most of its units
PAID_UP_SHARE = 0.8      # (this share), a unit whose payments do not is doubtful too
NEAR_FLOORS = 2          # a unit's price per m² against its typology's units this many floors up and down,
NEAR_RANGE = (0.6, 1.67)   # in this range (in 47th Tower the floor alone moves it up to 1.3 times its neighbours')
WHOLE_RANGE = (0.5, 2.0)   # without floors, against the whole typology (47th Tower: 0.84 to 1.74 times its median)


def paid(unit: dict) -> float:
    return sum(p["monto"] * (p.get("cantidad") or 1) for p in unit["payment"])


def _area_key(units: list[dict]) -> str:
    """The area a typology's prices are compared by: one all its units give, the total first (a reading may miss the
    total of one row: its own area against the others' total would look like a price 1.5 times theirs)."""
    for key in ("total_m2", "area_m2"):
        if all(u[key] for u in units):
            return key
    return max(("total_m2", "area_m2"), key=lambda k: sum(bool(u[k]) for u in units))


def _per_m2(unit: dict, key: str) -> float | None:
    return unit["price"] / unit[key] if unit["price"] and unit[key] else None


def doubtful_prices(units: list[dict]) -> dict[str, str]:
    """Units whose price, though written in the PDF, may be another figure of their row (the down payment, an
    instalment): {code: why}. Each price is checked against two others the list gives, as an invoice's lines against
    its total: the unit's own payments, and the price per m² of its typology on the floors around it. A sold unit is
    not checked (its price is not shown), only compared with."""
    why = {}
    planned = [u for u in units if u["price"] and u["payment"]]
    exact = len(planned) >= 3 and sum(abs(paid(u) / u["price"] - 1) <= PAYMENTS_EXACT for u in planned) >= (
        PAID_UP_SHARE * len(planned))
    for u in planned:
        ratio = paid(u) / u["price"]
        if u["status"] != "vendida" and (ratio > PAYMENTS_OVER or exact and abs(ratio - 1) > PAYMENTS_EXACT):
            why[u["code"]] = f"sus pagos suman {money(paid(u), u['currency'])}, no {money(u['price'], u['currency'])}"
    for typology in dict.fromkeys(u["typology"] for u in units):
        mine = [u for u in units if u["typology"] == typology and u["price"]]
        area = _area_key(mine)
        per_m2 = {id(u): _per_m2(u, area) for u in mine}
        priced = [u for u in mine if per_m2[id(u)]]
        for u in priced:
            if u["status"] == "vendida" or u["code"] in why:
                continue
            others = [o for o in priced if o is not u]
            near = [o for o in others if u["floor"] is not None and o["floor"] is not None
                    and abs(o["floor"] - u["floor"]) <= NEAR_FLOORS]
            group, (low, high) = (near, NEAR_RANGE) if len(near) >= 3 else (others, WHOLE_RANGE)
            if len(group) < 3:  # with 3, one wrong price does not move the median: it does not drag a right one out
                continue
            reference = statistics.median(per_m2[id(o)] for o in group)
            if not low <= per_m2[id(u)] / reference <= high:
                around = "en los pisos de al lado" if group is near else "en la lista"
                why[u["code"]] = (f"{money(per_m2[id(u)], u['currency'])} el m², y su tipología {around} "
                                  f"{money(reference, u['currency'])}")
    return why


def set_aside(units: list[dict], why: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """(the units to load, the doubtful ones with why): the advisor decides on these (`include`)."""
    return [u for u in units if u["code"] not in why], [u | {"why": why[u["code"]]} for u in units if u["code"] in why]


def include(draft: dict, code: str) -> bool:
    """The advisor checked a doubtful unit against the PDF: it is loaded with the rest."""
    unit = next((u for u in draft.get("doubtful", []) if u["code"] == code), None)
    if unit is None:
        return False
    draft["doubtful"].remove(unit)
    draft["units"].append({k: v for k, v in unit.items() if k != "why"})
    return True


def as_unit(reading) -> dict:
    """A unit as the importer takes it (scripts/price_lists.py)."""
    return {"code": reading.codigo, "floor": reading.piso, "typology": reading.tipologia or "Sin tipología",
            "area_m2": reading.m2, "terrace_m2": reading.terraza_m2, "total_m2": reading.total_m2,
            "orientation": reading.orientacion, "price": reading.precio, "currency": reading.moneda,
            "status": reading.estado,
            "payment": [{"concepto": p.concepto, "monto": p.monto, **({"cantidad": p.cantidad} if p.cantidad else {})}
                        for p in reading.pago], "details": {}}


def _chunks(pages: list[Page]) -> list[list[Page]]:
    chunks, current, size = [], [], 0
    for page in pages:
        if current and size + len(page.text) > LIST_CHUNK_CHARS:
            chunks.append(current)
            current, size = [], 0
        current.append(page)
        size += len(page.text)
    return chunks + ([current] if current else [])


async def read_price_list(reader, files: list[bytes], presented: list[str]) -> dict:
    """All the units of a price list (one file or several: PDF, Excel, CSV or a photo), part by part and in parallel.
    Each part is checked against its own pages: what a PDF page shows settles what the AI read (settle_units), then
    every number must be written there. A part that still does not pass is read again by the careful model, and the
    better reading is kept. A part with no text (a photo, a scanned PDF) cannot be checked: the list is "unverified",
    and its project is loaded without publishing until the advisor checks its prices."""
    async def part(data: bytes, chunk: list[Page]) -> dict:
        text, numbers = " ".join(page.text for page in chunk), [page.number for page in chunk]
        pdf = kind_of(data) == "pdf"
        best = None
        for careful in (False, False, True):
            if careful is False and best is not None:
                continue  # the cheap model answered: a second cheap try only when it did not
            reading = await reader.price_list(chunk, presented, careful=careful)
            if reading is None:
                continue
            units = [as_unit(u) for u in reading.unidades]
            wrong = verify_units(units, text)
            settled = await asyncio.to_thread(settle_units, data, units, numbers) if pdf else []
            skipped, written = skipped_amounts(units, [row for page in chunk for row in page.rows])
            result = {"reading": reading, "units": units, "wrong": wrong, "skipped": skipped, "settled": settled,
                      "by": reader.careful_model if careful else reader.model, "unverified": len(text) < 40}
            if best is None or len(wrong) + skipped < len(best["wrong"]) + best["skipped"]:
                best = result
            if units and len(wrong) <= CAREFUL_WHEN_WRONG * len(units) and skipped <= max(3, 0.15 * written):
                break
        return best or {"reading": None, "units": [], "wrong": [], "skipped": 0, "settled": [], "by": None,
                        "failed": numbers}

    jobs = []
    for data in files:
        pages = await asyncio.to_thread(list_pages, data, LIST_PX)
        jobs += [part(data, chunk) for chunk in _chunks(pages)]
    parts = await asyncio.gather(*jobs)
    units = [unit for result in parts for unit in result["units"]]
    unique_codes(units)
    currency = Counter(u["currency"] for u in units if u["price"]).most_common(1)
    for unit in units:  # a list is in one currency: a row the AI read otherwise follows the rest
        unit["currency"] = currency[0][0] if currency else unit["currency"]
    kept, seen, problems = [], set(), []
    for unit in units:
        if unit["code"] in seen:
            problems.append(f"{unit['code']}: aparece dos veces en la lista")
            continue
        seen.add(unit["code"])
        kept.append(unit)
    for result in parts:
        problems += result["wrong"]
        if result["skipped"]:
            problems.append(f"{result['skipped']} precios de la lista no quedaron en ninguna unidad")
        if result.get("failed"):
            problems.append(f"No pude leer las páginas {', '.join(map(str, result['failed']))} de la lista")
    readings = [r["reading"] for r in parts if r["reading"]]
    return {"units": kept, "problems": problems, "typologies": [t for r in readings for t in r.tipologias],
            "matched": unify_typologies(kept, presented),
            "settled": [line for r in parts for line in r["settled"]],
            "name": next((r.nombre_lista for r in readings if r.nombre_lista), None),
            "validity": next((r.vigencia for r in readings if r.vigencia), None),
            "payment_plan": list(dict.fromkeys(line for r in readings for line in r.forma_pago)),
            "conditions": list(dict.fromkeys(line for r in readings for line in r.condiciones)),
            "read_by": sorted({r["by"] for r in parts if r["by"]}),
            "unverified": any(r.get("unverified") and r["units"] for r in parts)}


# ---------- dates written as people write them ----------

def month_of(text: str | None) -> date | None:
    """ "junio 2028", "jun/2028", "06/2028", "2.º semestre 2027" -> the first day of that month (a semester: its last
    month)."""
    words = fold(text or "")
    year = re.search(r"\b(20\d\d)\b", words)
    if not year:
        return None
    year = int(year.group(1))
    if month := re.search(r"\b(\d{1,2})\s*[/.-]\s*20\d\d\b", words):
        number = int(month.group(1))
        return date(year, number, 1) if 1 <= number <= 12 else None
    for word in re.findall(r"[a-z]+", words):
        if word in MONTHS:
            return date(year, MONTHS[word], 1)
    if re.search(r"\b(1|primer|1er)\w*\s*semestre", words):
        return date(year, 6, 1)
    if re.search(r"\b(2|segundo)\w*\s*semestre", words):
        return date(year, 12, 1)
    return None


def day_of(text: str | None, today: date) -> date | None:
    """ "31/10/2026", "31 de octubre", "fin de mes", "octubre 2026" -> that day (a month alone: its last day)."""
    words = fold(text or "")
    if re.search(r"fin(al)? de(l)? mes", words):
        return _last_day(today.year, today.month)
    if found := re.search(r"\b(\d{1,2})\s*[/.-]\s*(\d{1,2})(?:\s*[/.-]\s*(\d{2,4}))?\b", words):
        day, month, year = int(found.group(1)), int(found.group(2)), found.group(3)
        year = int(year) + (2000 if year and len(year) == 2 else 0) if year else today.year
        try:
            return date(year, month, day)
        except ValueError:
            return None
    found = re.search(r"\b(\d{1,2})\s+de\s+([a-z]+)(?:\s+(?:de\s+)?(20\d\d))?", words)
    if found and found.group(2) in MONTHS:
        try:
            return date(int(found.group(3) or today.year), MONTHS[found.group(2)], int(found.group(1)))
        except ValueError:
            return None
    month = month_of(words)
    return _last_day(month.year, month.month) if month else None


def _last_day(year: int, month: int) -> date:
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


# ---------- the draft: the importer's spec (services/project_import.py) ----------

RESIDENTIAL = ("departamento", "casa", "duplex")


def infer_type(name: str) -> str | None:
    words = fold(name)
    for word, kind in (("oficina", "oficina"), ("local", "local"), ("deposito", "deposito"), ("duplex", "duplex"),
                       ("casa", "casa"), ("terreno", "terreno"), ("lote", "terreno")):
        if word in words:
            return kind
    return "departamento" if re.search(r"dorm|habitac|monoamb|suite|quarto|depto|departamento", words) else None


def infer_bedrooms(name: str) -> int | None:
    words = fold(name)
    if "monoamb" in words or "studio" in words:
        return 0
    found = re.search(r"(\d+)\s*(?:d\b|dorm|habitac|quarto|suite)", words)
    return int(found.group(1)) if found else None


def area_text(low: float | None, high: float | None) -> str | None:
    def show(value: float) -> str:
        return f"{value:g}".replace(".", ",")
    if not low:
        return None
    return f"{show(low)} m²" if not high or round(high, 1) == round(low, 1) else f"{show(low)} a {show(high)} m²"


def _brochure_typology(name: str, brochure, matched: dict | None):
    if brochure is None:
        return None
    target = (matched or {}).get(name) or name
    return next((t for t in brochure.tipologias if fold(plain_name(t.nombre)) == fold(target)), None) or next(
        (t for t in brochure.tipologias if same_typology(name, plain_name(t.nombre))), None)


def build_spec(name: str, brochure, listed: dict | None, photos: list[dict], today: date) -> tuple[dict, list[dict]]:
    """The project as the importer loads it, from what the brochure and the price list say: (spec, units). What
    nobody said stays empty (None or []): the checklist asks for it (services/project_checklist.py)."""
    b = brochure
    units = listed["units"] if listed else []
    name = (b.proyecto if b and b.proyecto else None) or name
    delivery = month_of(b.entrega) if b and b.entrega else None
    stage = (b.etapa if b else None) or ("en_pozo" if delivery and delivery > today else None)
    validity = listed.get("validity") if listed else None
    shared = [p for p in photos if p["muestra"] in ("tapa", "fachada", "amenity", "interior") and not p["tipologia"]]
    shared.sort(key=lambda p: ("fachada", "tapa", "amenity", "interior").index(p["muestra"]))
    spec = {
        "name": name[:160], "developer": b.desarrolladora if b else None,
        "description": (b.descripcion if b else None) or "",
        "payment_plan": list(dict.fromkeys(((b.forma_pago if b else []) or []) + (listed or {}).get("payment_plan", []))),
        "conditions": list(dict.fromkeys(((b.condiciones if b else []) or []) + (listed or {}).get("conditions", []))),
        "extras": (b.extras if b else []) or [], "construction": b.obra if b else None, "agent_notes": "",
        "operation": "venta", "stage": stage, "delivery": delivery.isoformat() if delivery else None,
        "delivery_text": b.entrega if b else None,
        "price_list": {"name": (listed or {}).get("name"), "validity_text": validity,
                       "valid_until": (day_of(validity, today).isoformat() if day_of(validity, today) else None)}
        if units else None,
        "location": {"city": b.ciudad if b else None, "neighborhood": b.barrio if b else None,
                     "address": b.direccion if b else None, "show_exact_address": bool(b and b.direccion),
                     "reference": (b.referencia or b.direccion) if b else None, "latitude": None, "longitude": None,
                     "source": None},
        "amenities": [a for a in ((b.amenities if b else []) or []) if len(a) <= 60][:20],
        "shared_photos": [p["file"] for p in shared[:MAX_SHARED_PHOTOS]],
        "typologies": [],
    }
    names = list(dict.fromkeys(unit["typology"] for unit in units)) or [t.nombre for t in (b.tipologias if b else [])]
    listed_types = {fold(t.nombre): t for t in (listed or {}).get("typologies", [])}
    for typology in names:
        mine = [unit for unit in units if unit["typology"] == typology]
        presented = _brochure_typology(typology, b, (listed or {}).get("matched"))
        in_list = listed_types.get(fold(typology))
        areas = [unit["area_m2"] for unit in mine if unit["area_m2"]]
        low = min(areas) if areas else (presented.m2_desde if presented else None)
        high = max(areas) if areas else (presented.m2_hasta if presented else None)
        kind = ((presented.tipo if presented else None) or (in_list.tipo if in_list else None) or infer_type(typology))
        bedrooms = next((v for v in ((presented.dormitorios if presented else None),
                                     (in_list.dormitorios if in_list else None), infer_bedrooms(typology))
                         if v is not None), None)
        own = [p["file"] for p in photos if p["tipologia"] and p["muestra"] in ("planta", "interior")
               and (same_typology(typology, p["tipologia"]) or (presented and fold(p["tipologia"]) == fold(presented.nombre)))]
        size = area_text(low, high)
        place = ", ".join(x for x in (spec["location"]["neighborhood"], spec["location"]["city"]) if x)
        spec["typologies"].append({
            "list": [typology], "name": typology[:80],
            "title": f"{typology} de {size} en {name}" if size else f"{typology} en {name}",
            "property_type": kind, "bedrooms": bedrooms if kind in RESIDENTIAL else None,
            "bathrooms": (presented.banos if presented else None) or (in_list.banos if in_list else None),
            "amenities": presented.amenities if presented else [],
            "description": f"{typology}{f' de {size}' if size else ''} en {name}{f', {place}' if place else ''}. "
                           f"{spec['description']}".strip()[:1500],
            "photos": own[:MAX_OWN_PHOTOS], "area_m2": high, "price": None, "currency": "USD"})
    return spec, units


async def locate(maps, spec: dict, address: str | None = None) -> bool:
    """The project's exact point, from its address (Google): only a street-level answer counts, not the city's middle."""
    place = spec["location"]
    query = ", ".join(x for x in (address or place["address"], place["neighborhood"], place["city"], "Paraguay") if x)
    if not (address or place["address"]) or maps is None:
        return False
    try:
        found = await maps.geocode_address(query)
    except Exception:  # no key, quota, network: the address is asked or left for the advisor
        logger.warning("could not geocode %r", query, exc_info=True)
        return False
    exact = [f for f in found if not set(f.types) & {"locality", "political", "administrative_area_level_1",
                                                     "administrative_area_level_2", "country"}]
    if not exact:
        return False
    place["latitude"], place["longitude"], place["source"] = exact[0].latitude, exact[0].longitude, "geocoded"
    place["address"] = address or place["address"]
    return True


async def draft_project(reader, maps, offer_id, name: str, brochure: tuple[str, bytes] | None,
                        lists: list[bytes], today: date) -> dict:
    """Everything the PDFs say of the project, checked by the code: the draft kept with the offer."""
    folder, reading, photos, listed = drafts_folder(offer_id), None, [], None
    if brochure:
        pages = await asyncio.to_thread(read_pages, brochure[1], BROCHURE_PX, MAX_BROCHURE_PAGES, PAGE_TEXT_CHARS)
        reading = await reader.brochure(pages, brochure[0])
        if reading:
            labels = {p.pagina: p.model_dump() for p in reading.paginas}
            photos = await asyncio.to_thread(extract_photos, brochure[1], folder, labels)
    if lists:
        listed = await read_price_list(reader, lists, [t.nombre for t in reading.tipologias] if reading else [])
    spec, units = build_spec(name, reading, listed, photos, today)
    units, doubtful = set_aside(units, doubtful_prices(units))
    await locate(maps, spec)
    return {"spec": spec, "units": units, "doubtful": doubtful, "photos": photos,
            "unverified": bool((listed or {}).get("unverified")),
            "problems": (listed or {}).get("problems", []),
            "settled": (listed or {}).get("settled", []), "read_by": (listed or {}).get("read_by", []),
            "brochure_read": reading is not None, "answers": {}, "unknown": [], "asked": {}}
