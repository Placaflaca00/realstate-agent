"""PDFs people send to the bot (Captaciones, brochure mode): a developer or an owner sends a project's brochure and/or
its price list so the advisor sells it. The code opens the PDF on our own server (pypdfium2: its text, how many
prices it shows, small images of its pages); the AI only reads what it is about (ai/documents.py); the code decides
what it is (`decide`) and the dialogue what to ask next (dialogue/policy.py, `from_documents`).

Only brochures and price lists are kept, for the advisor (`store`). Anything else (a contract, an ID, an invoice) is
never written to disk. A price list may also come as an Excel or CSV file (`inspect_sheet`: its cells are read by the
code, so its numbers are exact) or as a photo or screenshot (`inspect_image`: only the AI can read it, so its prices
are checked by the advisor before it is published). The Bot API lets a bot download files up to 20 MB; heavier ones come through MTProto
(channels/telegram_files.py). One that cannot be downloaded is not read here, but it still reaches the advisor
(Telegram sends it on by its file id)."""
import csv
import hashlib
import io
import re
import secrets
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from zipfile import BadZipFile

import openpyxl
import pypdfium2 as pdfium
from openpyxl.utils.exceptions import InvalidFileException
from PIL import Image, UnidentifiedImageError

from ..core.config import settings

ROOT = Path(__file__).resolve().parents[3]
MAX_READ_BYTES = 20 * 1024 * 1024  # what the Bot API lets a bot download
PDF_LINE = "Te mando un PDF: "  # how a PDF shows in the chat history (the worker writes it, the dialogue skips it)
# What the advisor gets. Not kept: "otro" (not sales material), "protegido" (password), "danado" (cannot be opened),
# "no_pdf" (a Word, Excel or image file).
KEPT = ("brochure", "lista_precios", "brochure_con_precios", "sin_leer")
WITH_PRICES = ("lista_precios", "brochure_con_precios")
MATERIAL = ("brochure", "brochure_con_precios", "sin_leer")  # what presents the project (or might: unread)

# A price: "USD 85.100", "U$S 342.160,00", "$ 7.277", "Gs. 450.000.000", "R$ 1.200.000".
MONEY = re.compile(r"(?:USD|U\$S|US\$|R\$|\$|Gs\.?|₲)\s?(\d{1,3}(?:[.,]\d{3})+)", re.IGNORECASE)
# A list may write the currency once, in its header ("Precio USD"), and only the amounts in each row.
PRICE_HEADER = re.compile(r"\b(precio|precios|valor|valores|pre[cç]o|tabela)\b", re.IGNORECASE)
BARE_AMOUNT = re.compile(r"(?<![\d.,])(\d{2,3}\.\d{3}(?:,\d{2})?)(?![\d.,]|\s?m[²2])")
PRICE_LIST_AMOUNTS = 5  # different prices from which a PDF has a price list, not just a "desde USD 85.000"
TEXT_PAGE_CHARS = 40     # a page with less text is an image (a scanned or exported brochure)
EXCERPT_CHARS = 9000     # text the AI reads (~2.5k tokens), from the first pages on
COVER_PX, PAGE_PX, MAX_PAGE_IMAGES = 1024, 400, 24


@dataclass
class PdfFacts:
    """What the code found in a PDF, before any AI."""

    status: str  # "ok" | "protegido" | "danado"
    pages: int = 0
    text_pages: int = 0          # pages with text (the rest are images)
    prices: int = 0              # different prices written in it
    excerpt: str = ""            # its text, page by page, cut to EXCERPT_CHARS
    cover: bytes | None = None   # the first page as a JPEG
    page_images: list[tuple[int, bytes]] = field(default_factory=list)  # (page number, JPEG) of pages without text

    @property
    def price_list(self) -> bool:
        return self.prices >= PRICE_LIST_AMOUNTS

    def counts(self) -> dict:
        return {"paginas": self.pages, "paginas_con_texto": self.text_pages, "precios_contados": self.prices}


@dataclass
class ReceivedDocument:
    """A file someone sent, with what the code decided it is (`kind`)."""

    file_name: str
    size_bytes: int
    kind: str                      # KEPT, or why it was not kept
    telegram_file_id: str | None = None
    caption: str = ""              # what they wrote with it
    pages: int | None = None
    reading: dict = field(default_factory=dict)  # what the AI read (DocumentReading) and what the code counted
    read_by: str | None = None     # "ia" | "codigo" (the AI could not read it)
    some_prices: bool = False      # a loose price or two ("desde USD 85.000"), not a price list
    data: bytes | None = field(default=None, repr=False)  # the file, until it is stored for the advisor
    stored_as: str | None = None   # its name in the documents folder, once stored
    sha256: str | None = None      # the file's fingerprint, once stored: the same PDF is not read twice
    suffix: str = ".pdf"           # how it is stored: ".pdf", ".xlsx", ".csv", ".jpg"…

    @property
    def project(self) -> str | None:
        return self.reading.get("proyecto") or None


def is_pdf(file_name: str | None, mime: str | None) -> bool:
    return mime == "application/pdf" or (file_name or "").lower().endswith(".pdf")


SHEET_MIMES = {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
               "application/vnd.ms-excel.sheet.macroenabled.12", "text/csv", "text/comma-separated-values"}
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
ROWS_PER_PAGE = 60  # a spreadsheet is read in "pages" of this many rows


def file_format(file_name: str | None, mime: str | None) -> str | None:
    """ "pdf", "hoja" (an Excel .xlsx or a CSV), "foto" (an image sent as a file), or None (a Word, an old .xls…)."""
    name, mime = (file_name or "").lower(), (mime or "").lower()
    if is_pdf(file_name, mime):
        return "pdf"
    if name.endswith((".xlsx", ".xlsm", ".csv")) or mime in SHEET_MIMES:
        return "hoja"
    if name.endswith(IMAGE_SUFFIXES) or mime.startswith("image/"):
        return "foto"
    return None


def suffix_for(file_name: str | None, form: str) -> str:
    name = (file_name or "").lower()
    if form == "hoja":
        return ".csv" if name.endswith(".csv") else ".xlsx"
    if form == "foto":
        return next((s for s in IMAGE_SUFFIXES if name.endswith(s)), ".jpg")
    return ".pdf"


def cell_text(value) -> str:
    """A cell as a Paraguayan list writes it, so the code finds its numbers as in a PDF: 85100 -> "85.100",
    52.3 -> "52,30"."""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int | float):
        if float(value).is_integer():
            return f"{int(value):,}".replace(",", ".")
        return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    if isinstance(value, datetime | date):
        return value.strftime("%d/%m/%Y")
    return re.sub(r"\s+", " ", str(value)).strip()


def sheet_rows(data: bytes) -> list[tuple[str, list[str]]]:
    """Each sheet's non-empty rows as text, cells joined by " | ": an Excel (.xlsx, its values, not its formulas) or
    a CSV (comma, semicolon or tab)."""
    if data[:2] == b"PK":
        book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            return [(sheet.title, [line for line in (" | ".join(cell_text(v) for v in row if v not in (None, ""))
                                                    for row in sheet.iter_rows(values_only=True)) if line])
                    for sheet in book.worksheets]
        finally:
            book.close()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [" | ".join(cell.strip() for cell in row if cell.strip()) for row in csv.reader(io.StringIO(text), dialect)]
    return [("CSV", [row for row in rows if row])]


def inspect_sheet(data: bytes) -> PdfFacts:
    """A spreadsheet read by the code: each sheet is a "page" of text (CPU-bound: run it in a thread)."""
    try:
        sheets = sheet_rows(data)
    except (BadZipFile, InvalidFileException, KeyError, ValueError, OSError, csv.Error):  # a broken one
        return PdfFacts("danado")
    texts = ["\n".join(rows) for _, rows in sheets]
    return PdfFacts("ok", pages=len(sheets), text_pages=sum(bool(t.strip()) for t in texts),
                    prices=count_prices("\n".join(texts)), excerpt=_excerpt(texts))


def inspect_image(data: bytes) -> PdfFacts:
    """A photo or a screenshot: only its picture, for the AI (CPU-bound: run it in a thread)."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image = image.convert("RGB")
            image.thumbnail((COVER_PX * 2, COVER_PX * 2))  # a list's rows must stay readable
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=80)
    except (UnidentifiedImageError, OSError):
        return PdfFacts("danado")
    return PdfFacts("ok", pages=1, cover=buffer.getvalue())


def decide_file(facts: PdfFacts, reading) -> tuple[str, bool]:
    """What a spreadsheet or an image is: only a price list is kept (a brochure is asked for in PDF)."""
    kind, _ = decide(facts, reading)
    if kind in ("protegido", "danado", "otro"):
        return kind, False
    if kind in WITH_PRICES or facts.price_list or (reading and (reading.tipo in WITH_PRICES or reading.precios == "lista")):
        return "lista_precios", False
    return ("no_pdf" if facts.cover else "sin_leer"), False


def count_prices(text: str) -> int:
    amounts = {m.group(1) for m in MONEY.finditer(text)}
    if PRICE_HEADER.search(text):
        amounts |= {m.group(1) for m in BARE_AMOUNT.finditer(text)}
    return len(amounts)


def _jpeg(page, longest_px: int) -> bytes:
    width, height = page.get_size()
    image = page.render(scale=longest_px / max(width, height, 1)).to_pil().convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=70)
    return buffer.getvalue()


def _excerpt(texts: list[str]) -> str:
    parts, used = [], 0
    for number, text in enumerate(texts, start=1):
        clean = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip()  # 𝐔𝐒𝐃 -> USD
        if len(clean) < TEXT_PAGE_CHARS:
            continue
        clean = clean[:1500 if number <= 2 else 600]
        if used + len(clean) > EXCERPT_CHARS:
            parts.append(f"(… {len(texts) - number + 1} páginas más)")
            break
        parts.append(f"[página {number}] {clean}")
        used += len(clean)
    return "\n".join(parts)


def inspect(data: bytes) -> PdfFacts:
    """Opens the PDF and reads what the code can (CPU-bound: run it in a thread)."""
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as error:
        return PdfFacts("protegido" if getattr(error, "err_code", None) == pdfium.raw.FPDF_ERR_PASSWORD else "danado")
    try:
        pages = len(document)
        if not pages:
            return PdfFacts("danado")
        texts, without_text = [], []
        for index in range(pages):
            page = document[index]
            text = page.get_textpage().get_text_bounded()
            texts.append(text)
            if len(text.strip()) < TEXT_PAGE_CHARS and index:
                without_text.append(index)
        if len(without_text) > MAX_PAGE_IMAGES:  # spread over the whole PDF: a price list is often at the end
            step = len(without_text) / MAX_PAGE_IMAGES
            without_text = [without_text[int(i * step)] for i in range(MAX_PAGE_IMAGES)]
        full = "\n".join(texts)
        return PdfFacts("ok", pages=pages, text_pages=sum(len(t.strip()) >= TEXT_PAGE_CHARS for t in texts),
                        prices=count_prices(unicodedata.normalize("NFKC", full)), excerpt=_excerpt(texts),
                        cover=_jpeg(document[0], COVER_PX),
                        page_images=[(index + 1, _jpeg(document[index], PAGE_PX)) for index in without_text])
    except pdfium.PdfiumError:
        return PdfFacts("danado")
    finally:
        document.close()


def decide(facts: PdfFacts, reading) -> tuple[str, bool]:
    """What the PDF is: (kind, has a loose price or two). The AI says what kind of document it is; whether it has a
    price list is counted by the code in the text, or seen by the AI in the pages that are images. Without the AI
    (no key, or it failed) the code decides alone from the text, and what it cannot tell goes to the advisor unread."""
    if facts.status != "ok":
        return facts.status, False
    if reading is None:
        return _without_ai(facts), False
    if reading.tipo == "otro":
        return "otro", False
    prices = facts.price_list or reading.precios == "lista"
    some = not prices and (facts.prices > 0 or reading.precios == "algunos")
    if reading.tipo == "lista_precios":
        return "lista_precios", False
    return ("brochure_con_precios" if prices else "brochure"), some


UNIT_WORDS = re.compile(r"\b(unidad|unidades|piso|depto|dpto|departamento|tipolog[ií]a|dormitorios?|disponible|"
                        r"vendido|reservado|m²|m2)\b", re.IGNORECASE)
PRESENTATION_WORDS = re.compile(r"\b(amenities|ubicaci[oó]n|proyecto|torre|entrega|piscina|gimnasio|quincho|"
                                r"desarrolla\w*|living|suites?|cocheras?|terraza|lobby|seguridad)\b", re.IGNORECASE)


def _without_ai(facts: PdfFacts) -> str:
    text = facts.excerpt
    presents = len({m.group(1).lower() for m in PRESENTATION_WORDS.finditer(text)}) >= 3
    if facts.price_list and UNIT_WORDS.search(text):
        return "brochure_con_precios" if presents and facts.pages > 3 else "lista_precios"
    return "brochure" if presents else "sin_leer"


def folder() -> Path:
    path = Path(settings.documents_dir)
    return path if path.is_absolute() else ROOT / path


def store(document: ReceivedDocument) -> None:
    """Writes a kept file to the documents folder, under a random name (the sender's file name is only shown)."""
    if document.data is None:
        return
    name = f"{secrets.token_hex(12)}{document.suffix}"
    folder().mkdir(parents=True, exist_ok=True)
    (folder() / name).write_bytes(document.data)
    document.sha256 = hashlib.sha256(document.data).hexdigest()
    document.stored_as, document.data = name, None


def stored_file(name: str | None) -> Path | None:
    """The file of a stored document, only inside the documents folder."""
    if not name:
        return None
    base = folder().resolve()
    path = (base / name).resolve()
    return path if path.parent == base and path.is_file() else None
