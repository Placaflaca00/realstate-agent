"""The AI reads a PDF someone sent (Captaciones, brochure mode): what kind of document it is and which project it
presents. It only fills in this form; the code decides what the PDF is and what the bot answers
(services/documents.py, `decide`).

It never gets the whole PDF: the code sends it the text of the first pages, the cover and small images of the pages
that are images (a scanned or exported brochure has no text). ~8k tokens at most: about USD 0.001 with Haiku."""
import base64
import logging
from typing import Literal, get_args

import httpx
from pydantic import BaseModel, Field, field_validator

from ..core.config import settings
from ..services.documents import PdfFacts
from .schemas import PropertyType
from .vision import ask_for_json, image_block

logger = logging.getLogger(__name__)

PROMPT = """Alguien le mandó un PDF por Telegram a una asesora inmobiliaria de Paraguay. Puede ser el brochure de un
proyecto o de una propiedad que quiere que ella venda, su lista de precios, o cualquier otra cosa. Arriba tenés el
nombre del archivo, lo que escribió al mandarlo, el texto de sus primeras páginas y las imágenes de la tapa y de las
páginas que no tienen texto.
Respondé SOLO con un objeto JSON:
{"tipo": "brochure"|"lista_precios"|"brochure_con_precios"|"otro", "que_es": "qué es, en minúscula y con artículo: «un contrato de alquiler», «una factura»",
 "precios": "ninguno"|"algunos"|"lista", "proyecto": "nombre del edificio, proyecto o propiedad"|null,
 "desarrolladora": string|null, "ciudad": string|null, "barrio": string|null,
 "tipos": ["departamento", "oficina", ...], "operacion": "venta"|"alquiler"|null, "unidades": number|null,
 "precio_desde": number|null, "precio_hasta": number|null, "moneda": "USD"|"PYG"|"BRL"|null,
 "entrega": "fecha de entrega, como la escriben"|null, "resumen": "una o dos frases para la asesora"}
- "brochure": material para vender un edificio, proyecto, loteamiento o propiedad (fotos, descripción, amenities,
  ubicación, plantas). "lista_precios": una tabla o lista de unidades o tipologías con su precio o disponibilidad, sin
  la presentación. "brochure_con_precios": las dos cosas en el mismo PDF. "otro": no es material para vender una
  propiedad (contrato, factura, documento de identidad, currículum, extracto, menú…).
- "precios": "lista" solo si ves el precio de cada unidad o tipología; "algunos" si hay un precio suelto ("desde USD
  85.000", una cuota); "ninguno" si no hay precios.
- "tipos": de casa, departamento, duplex, terreno, local, oficina, deposito, quinta, estancia.
- Copiá nombres y números como aparecen. No inventes: lo que no está va null."""

DocumentKind = Literal["brochure", "lista_precios", "brochure_con_precios", "otro"]
PROPERTY_TYPES = set(get_args(PropertyType))


class DocumentReading(BaseModel):
    tipo: DocumentKind
    que_es: str = ""
    precios: Literal["ninguno", "algunos", "lista"] = "ninguno"
    proyecto: str | None = None
    desarrolladora: str | None = None
    ciudad: str | None = None
    barrio: str | None = None
    tipos: list[str] = Field(default_factory=list)
    operacion: Literal["venta", "alquiler"] | None = None
    unidades: int | None = Field(default=None, ge=0, le=10_000)
    precio_desde: int | None = Field(default=None, ge=0)
    precio_hasta: int | None = Field(default=None, ge=0)
    moneda: Literal["USD", "PYG", "BRL"] | None = None
    entrega: str | None = None
    resumen: str = ""

    @field_validator("proyecto", "desarrolladora", "ciudad", "barrio", "entrega", mode="before")
    @classmethod
    def clip_name(cls, value):
        return (str(value).strip()[:120] or None) if value is not None else None

    @field_validator("que_es", "resumen", mode="before")
    @classmethod
    def clip_text(cls, value, info):
        return str(value or "").strip()[:80 if info.field_name == "que_es" else 500]

    @field_validator("tipos", mode="before")
    @classmethod
    def known_types(cls, value):
        return [t for t in (value or []) if t in PROPERTY_TYPES][:6]

    @field_validator("unidades", "precio_desde", "precio_hasta", mode="before")
    @classmethod
    def whole_number(cls, value):
        # 85100.0 or "85.100" from the model: a number it cannot give is dropped, not a reason to lose the reading
        if isinstance(value, int | float):
            return int(value)
        try:
            return int(float(str(value).replace(".", "").replace(",", "."))) if value not in (None, "") else None
        except ValueError:
            return None


class DocumentReader:
    def __init__(self, api_key: str, model: str, base_url: str = "https://api.anthropic.com",
                 http: httpx.AsyncClient | None = None):
        self.api_key, self.model, self.base_url = api_key, model, base_url.rstrip("/")
        self.http = http or httpx.AsyncClient(timeout=90)
        self.meter = None  # records what each PDF read cost (services/usage.py)

    @classmethod
    def from_settings(cls) -> "DocumentReader | None":
        if not settings.anthropic_api_key or not settings.document_model:
            return None
        return cls(settings.anthropic_api_key, settings.document_model, settings.anthropic_base_url)

    async def read(self, facts: PdfFacts, file_name: str, caption: str) -> DocumentReading | None:
        """None when the model fails: the code then decides from the text alone."""
        about = (f"Archivo: {file_name[:200]}\nLo que escribió al mandarlo: {caption[:500] or '(nada)'}\n"
                 f"Páginas: {facts.pages} ({facts.text_pages} con texto)\n\n"
                 f"Texto de las primeras páginas:\n{facts.excerpt or '(no tiene texto: mirá las imágenes)'}")
        content = [{"type": "text", "text": about}]
        if facts.cover:
            content += [{"type": "text", "text": "Tapa (página 1):"}, image_block(base64.b64encode(facts.cover).decode())]
        if facts.page_images:
            content.append({"type": "text", "text": "Páginas sin texto, en orden: "
                                                    + ", ".join(str(number) for number, _ in facts.page_images)})
            content += [image_block(base64.b64encode(jpeg).decode()) for _, jpeg in facts.page_images]
        content.append({"type": "text", "text": PROMPT})
        # Room for the model's thinking and its JSON: with 2000, a long list's reading was cut before its end.
        return await ask_for_json(self, content, DocumentReading, "document reading", max_tokens=6000)
