"""The AI reads a project's brochure and price list in full (Captaciones, brochure mode, step 2), to load the project
into the system. It only fills in these forms: the code checks every number against the PDF, decides what is still
missing and asks for it (services/project_draft.py, services/project_checklist.py).

Haiku by default (about USD 0.01 a project, measured on the official PDFs); the code asks Sonnet again only for a part
whose check failed."""
import base64
import logging
from typing import Literal, get_args

import httpx
from pydantic import BaseModel, Field, field_validator

from ..core.config import settings
from .schemas import PropertyType
from .vision import ask_for_json, image_block

logger = logging.getLogger(__name__)

PROPERTY_TYPES = set(get_args(PropertyType))
PAGE_KINDS = ("tapa", "fachada", "interior", "amenity", "planta", "ubicacion", "texto", "otro")
CURRENCIES = {"USD": "USD", "US$": "USD", "U$S": "USD", "$": "USD", "PYG": "PYG", "GS": "PYG", "GS.": "PYG",
              "₲": "PYG", "BRL": "BRL", "R$": "BRL"}

BROCHURE_PROMPT = """Arriba están todas las páginas del brochure de un proyecto inmobiliario de Paraguay (su texto y su
imagen), que su desarrolladora o su dueño le mandó a una asesora para que lo venda. Leelo entero y respondé SOLO con un
objeto JSON:
{"proyecto": string|null, "desarrolladora": string|null,
 "descripcion": "3 o 4 frases para clientes: qué es, dónde, qué tiene; sin precios"|null,
 "etapa": "en_pozo"|"terminada"|null, "entrega": "fecha de entrega, como la escriben"|null,
 "obra": "inicio o duración de la obra, como la escriben"|null,
 "ciudad": string|null, "barrio": string|null, "direccion": "calle y número o esquina, como la escriben"|null,
 "referencia": "cerca de qué queda, como lo escriben"|null,
 "amenities": ["piscina", "gimnasio", ...], "forma_pago": ["15% de entrega", "46 cuotas mensuales", ...],
 "condiciones": ["Los precios incluyen IVA", ...], "extras": ["Cocheras: USD 16.000", ...],
 "tipologias": [{"nombre": "como la llaman", "tipo": "departamento", "dormitorios": number|null, "banos": number|null,
                 "m2_desde": number|null, "m2_hasta": number|null, "amenities": ["balcón", ...], "paginas": [8, 9]}],
 "paginas": [{"pagina": 1, "muestra": "tapa"|"fachada"|"interior"|"amenity"|"planta"|"ubicacion"|"texto"|"otro",
              "tipologia": "nombre de la tipología si es su planta o su interior"|null}]}
- "etapa": "en_pozo" si se vende antes o durante la obra (preventa, lanzamiento, en construcción, entrega futura);
  "terminada" si ya se puede habitar.
- "tipo": casa, departamento, duplex, terreno, local, oficina, deposito, quinta o estancia. Monoambiente: 0 dormitorios.
- "paginas": una entrada por cada página, en orden. "planta": el plano de una tipología.
- Copiá nombres, fechas y números como aparecen. No inventes: lo que no está va null o lista vacía."""

PRICE_LIST_PROMPT = """Arriba está una parte de la lista de precios de un proyecto inmobiliario de Paraguay (el texto de
sus páginas y su imagen). Copiá TODAS las unidades de estas páginas, una por fila, y respondé SOLO con un objeto JSON:
{"nombre_lista": "cómo se llama esta lista o su fecha (Early Investor, octubre 2026)"|null,
 "vigencia": "hasta cuándo valen los precios, como lo escriben"|null,
 "forma_pago": ["15% de entrega", "46 cuotas mensuales", ...], "condiciones": ["Los precios incluyen IVA", ...],
 "tipologias": [{"nombre": "como la lista la llama", "tipo": "departamento", "dormitorios": number|null,
                 "banos": number|null}],
 "unidades": [{"codigo": "como la lista lo escribe (101, 12A, OF-201)", "piso": number|null,
               "tipologia": "su tipología, una de las de arriba", "m2": number|null, "terraza_m2": number|null,
               "total_m2": number|null, "orientacion": string|null, "precio": number|null,
               "moneda": "USD"|"PYG"|"BRL", "estado": "disponible"|"reservada"|"vendida",
               "pago": [{"concepto": "Entrega (15%)", "monto": number, "cantidad": number|null}]}]}
- "codigo": único en todo el edificio. Si la lista separa el piso y la unidad (piso 10, unidad A), juntalos: "10A".
- "tipologia": si el brochure muestra tipologías (abajo), usá exactamente uno de esos nombres.
- "m2": la superficie propia de la unidad (cubierta o privativa); "total_m2": la total si la lista la da.
- "estado": "vendida" si dice vendido o si la fila está tachada, cubierta o en gris; "reservada" si dice reservado.
- "precio": el precio total de la unidad, como número entero (85.100 -> 85100). null si la lista no lo da.
- "pago": solo si la lista da los montos de esa unidad (entrega, cuotas, refuerzos); si no, lista vacía.
- Si la lista no dice la tipología de la unidad, usá la que corresponda según su superficie y su posición.
- Copiá todo como aparece. No inventes ni completes filas que no están."""


def _clip(value, size: int):
    return (str(value).strip()[:size] or None) if value is not None else None


def _number(value):
    """85100.0, "85.100" or "85.100,50" from the model; a number it cannot give is dropped, not the whole reading."""
    if value in (None, ""):
        return None
    if isinstance(value, int | float):
        return value
    text = str(value).strip().replace(" ", "")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    elif text.count(".") > 1 or (text.count(".") == 1 and len(text.split(".")[1]) == 3):
        text = text.replace(".", "")
    try:
        return float(text)
    except ValueError:
        return None


def _lines(value, size: int = 200, most: int = 12) -> list[str]:
    return [line for line in (_clip(v, size) for v in (value or [])) if line][:most]


class TypologyReading(BaseModel):
    nombre: str
    tipo: str | None = None
    dormitorios: int | None = Field(default=None, ge=0, le=20)
    banos: int | None = Field(default=None, ge=0, le=20)
    m2_desde: float | None = Field(default=None, gt=0, le=100_000)
    m2_hasta: float | None = Field(default=None, gt=0, le=100_000)
    amenities: list[str] = Field(default_factory=list)
    paginas: list[int] = Field(default_factory=list)

    @field_validator("nombre", mode="before")
    @classmethod
    def name(cls, value):
        return _clip(value, 80) or "Sin nombre"

    @field_validator("tipo", mode="before")
    @classmethod
    def known_type(cls, value):
        return value if value in PROPERTY_TYPES else None

    @field_validator("dormitorios", "banos", mode="before")
    @classmethod
    def whole(cls, value):
        number = _number(value)
        return int(number) if number is not None else None

    @field_validator("m2_desde", "m2_hasta", mode="before")
    @classmethod
    def area(cls, value):
        return _number(value) or None

    @field_validator("amenities", mode="before")
    @classmethod
    def amenity_lines(cls, value):
        return _lines(value, 60, 20)

    @field_validator("paginas", mode="before")
    @classmethod
    def page_numbers(cls, value):
        return [int(n) for n in (_number(v) for v in (value or [])) if n][:20]


class PageReading(BaseModel):
    pagina: int
    muestra: Literal[PAGE_KINDS] = "otro"
    tipologia: str | None = None

    @field_validator("muestra", mode="before")
    @classmethod
    def known_kind(cls, value):
        return value if value in PAGE_KINDS else "otro"

    @field_validator("tipologia", mode="before")
    @classmethod
    def typology(cls, value):
        return _clip(value, 80)


class BrochureReading(BaseModel):
    proyecto: str | None = None
    desarrolladora: str | None = None
    descripcion: str | None = None
    etapa: Literal["en_pozo", "terminada"] | None = None
    entrega: str | None = None
    obra: str | None = None
    ciudad: str | None = None
    barrio: str | None = None
    direccion: str | None = None
    referencia: str | None = None
    amenities: list[str] = Field(default_factory=list)
    forma_pago: list[str] = Field(default_factory=list)
    condiciones: list[str] = Field(default_factory=list)
    extras: list[str] = Field(default_factory=list)
    tipologias: list[TypologyReading] = Field(default_factory=list)
    paginas: list[PageReading] = Field(default_factory=list)

    @field_validator("proyecto", "desarrolladora", "entrega", "obra", "ciudad", "barrio", mode="before")
    @classmethod
    def short(cls, value):
        return _clip(value, 160)

    @field_validator("direccion", "referencia", mode="before")
    @classmethod
    def place(cls, value):
        return _clip(value, 300)

    @field_validator("descripcion", mode="before")
    @classmethod
    def description(cls, value):
        return _clip(value, 1500)

    @field_validator("etapa", mode="before")
    @classmethod
    def stage(cls, value):
        return value if value in ("en_pozo", "terminada") else None

    @field_validator("amenities", mode="before")
    @classmethod
    def amenity_lines(cls, value):
        return [line.lower() for line in _lines(value, 60, 30)]

    @field_validator("forma_pago", "condiciones", "extras", mode="before")
    @classmethod
    def plain_lines(cls, value):
        return _lines(value)


class PaymentReading(BaseModel):
    concepto: str
    monto: int
    cantidad: int | None = None

    @field_validator("concepto", mode="before")
    @classmethod
    def concept(cls, value):
        return _clip(value, 80) or "Pago"

    @field_validator("monto", "cantidad", mode="before")
    @classmethod
    def whole(cls, value):
        number = _number(value)
        return round(number) if number is not None else None


class UnitReading(BaseModel):
    codigo: str
    piso: int | None = None
    tipologia: str | None = None
    m2: float | None = None
    terraza_m2: float | None = None
    total_m2: float | None = None
    orientacion: str | None = None
    precio: int | None = None
    moneda: Literal["USD", "PYG", "BRL"] = "USD"
    estado: Literal["disponible", "reservada", "vendida"] = "disponible"
    pago: list[PaymentReading] = Field(default_factory=list)

    @field_validator("codigo", mode="before")
    @classmethod
    def code(cls, value):
        return (_clip(value, 20) or "").upper()

    @field_validator("tipologia", "orientacion", mode="before")
    @classmethod
    def text(cls, value):
        return _clip(value, 120)

    @field_validator("piso", "precio", mode="before")
    @classmethod
    def whole(cls, value):
        number = _number(value)
        return round(number) if number is not None else None

    @field_validator("m2", "terraza_m2", "total_m2", mode="before")
    @classmethod
    def area(cls, value):
        return _number(value) or None

    @field_validator("moneda", mode="before")
    @classmethod
    def currency(cls, value):
        return CURRENCIES.get(str(value or "").upper().replace(" ", ""), "USD")

    @field_validator("estado", mode="before")
    @classmethod
    def status(cls, value):
        return value if value in ("disponible", "reservada", "vendida") else "disponible"

    @field_validator("pago", mode="before")
    @classmethod
    def payments(cls, value):
        return [p for p in (value or []) if isinstance(p, dict) and _number(p.get("monto")) is not None][:8]


class PriceListReading(BaseModel):
    nombre_lista: str | None = None
    vigencia: str | None = None
    forma_pago: list[str] = Field(default_factory=list)
    condiciones: list[str] = Field(default_factory=list)
    tipologias: list[TypologyReading] = Field(default_factory=list)
    unidades: list[UnitReading] = Field(default_factory=list)

    @field_validator("nombre_lista", "vigencia", mode="before")
    @classmethod
    def short(cls, value):
        return _clip(value, 160)

    @field_validator("forma_pago", "condiciones", mode="before")
    @classmethod
    def plain_lines(cls, value):
        return _lines(value)

    @field_validator("unidades", mode="before")
    @classmethod
    def with_code(cls, value):
        return [u for u in (value or []) if isinstance(u, dict) and str(u.get("codigo") or "").strip()]


def _pages_content(pages) -> list[dict]:
    """Each page as its text and its image (`pages`: services/project_draft.Page)."""
    content = []
    for page in pages:
        content.append({"type": "text", "text": f"[página {page.number}] {page.text or '(sin texto: mirá la imagen)'}"})
        if page.image:
            content.append(image_block(base64.b64encode(page.image).decode()))
    return content


class ProjectReader:
    def __init__(self, api_key: str, model: str, careful_model: str, base_url: str = "https://api.anthropic.com",
                 http: httpx.AsyncClient | None = None):
        self.api_key, self.model, self.careful_model = api_key, model, careful_model
        self.base_url, self.http = base_url.rstrip("/"), http or httpx.AsyncClient(timeout=240)
        self.meter = None  # records what each reading cost (services/usage.py)

    @classmethod
    def from_settings(cls) -> "ProjectReader | None":
        if not settings.anthropic_api_key or not settings.document_model:
            return None
        return cls(settings.anthropic_api_key, settings.document_model, settings.project_careful_model,
                   settings.anthropic_base_url)

    async def brochure(self, pages, file_name: str) -> BrochureReading | None:
        content = [{"type": "text", "text": f"Archivo: {file_name[:200]} ({len(pages)} páginas)"},
                   *_pages_content(pages), {"type": "text", "text": BROCHURE_PROMPT}]
        return await ask_for_json(self, content, BrochureReading, "brochure reading", max_tokens=8000)

    async def price_list(self, pages, known_typologies: list[str], careful: bool = False) -> PriceListReading | None:
        known = ", ".join(known_typologies[:30]) or "(no se sabe todavía)"
        content = [*_pages_content(pages),
                   {"type": "text", "text": f"Tipologías que muestra el brochure: {known}"},
                   {"type": "text", "text": PRICE_LIST_PROMPT}]
        return await ask_for_json(self, content, PriceListReading, "price list reading", max_tokens=32000,
                                  model=self.careful_model if careful else None)
