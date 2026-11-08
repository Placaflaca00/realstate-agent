"""Describe photos with the vision model: a client photo that matched none of our listings, so the bot can offer
similar ones; and each listing photo, once, so the recommender can match tastes ("luminoso", "vista al río") against
what the photos show.

The vision model only DESCRIBES what it sees as structured data; it never picks listings. Our own search
(code, filters) finds the similar properties, like any other search."""
import base64
import io
import json
import logging
import re
from typing import Literal

import httpx
from PIL import Image
from pydantic import BaseModel, Field, ValidationError, field_validator

from ..core.config import settings
from .providers import ANTHROPIC_RETRYABLE, json_object
from .schemas import PropertyType

logger = logging.getLogger(__name__)

MAX_SIDE_PX = 1024  # enough to tell a house from a building; keeps each image to ~1k tokens
PROMPT = """Mirá la foto que mandó un cliente de una inmobiliaria en Paraguay y describila para buscar propiedades parecidas.
Respondé SOLO con un objeto JSON:
{"es_propiedad": true|false, "tipo": "casa"|"departamento"|"duplex"|"terreno"|"local"|"oficina"|"deposito"|"quinta"|"estancia"|null,
 "vista": "exterior"|"interior"|"plano"|"otro", "descripcion": "una o dos frases en español de lo que se ve",
 "caracteristicas": ["piscina", "jardín", "dos plantas", ...]}
- "es_propiedad" es false si la foto no muestra una propiedad (personas, comida, capturas de chat, documentos, memes).
- Describí solo lo que se ve. No adivines ciudad, dirección, precio ni medidas.
- "caracteristicas": como máximo 6, en minúsculas."""


LISTING_PROMPT = """Es una foto de una propiedad que publica una inmobiliaria en Paraguay. Describila para que un cliente
la encuentre por sus gustos: estilo, luz, vista, materiales, terminaciones, espacios.
Respondé SOLO con un objeto JSON:
{"ambiente": "fachada"|"living"|"comedor"|"cocina"|"dormitorio"|"baño"|"patio"|"jardín"|"piscina"|"quincho"|"balcón"|"vista"|"amenities"|"plano"|"otro",
 "descripcion": "una o dos frases en español de lo que se ve",
 "caracteristicas": ["mucha luz", "vista al río", "cocina integrada", ...]}
- Describí solo lo que se ve. No adivines ubicación, precio, medidas ni cosas que no estén en la foto.
- "caracteristicas": como máximo 8, en minúsculas."""


class PhotoDescription(BaseModel):
    es_propiedad: bool
    tipo: PropertyType | None = None
    vista: Literal["exterior", "interior", "plano", "otro"] = "otro"
    descripcion: str = ""
    caracteristicas: list[str] = Field(default_factory=list)

    @field_validator("descripcion", mode="before")
    @classmethod
    def clip_description(cls, value):
        return str(value or "")[:400]

    @field_validator("caracteristicas", mode="before")
    @classmethod
    def clip_features(cls, value):
        return [str(v)[:60] for v in (value or [])][:6]


class ListingPhotoDescription(BaseModel):
    ambiente: str = "otro"
    descripcion: str = ""
    caracteristicas: list[str] = Field(default_factory=list)

    @field_validator("ambiente", mode="before")
    @classmethod
    def clip_room(cls, value):
        return str(value or "otro")[:30]

    @field_validator("descripcion", mode="before")
    @classmethod
    def clip_description(cls, value):
        return str(value or "")[:500]

    @field_validator("caracteristicas", mode="before")
    @classmethod
    def clip_features(cls, value):
        return [str(v)[:60] for v in (value or [])][:8]

    def text(self) -> str:
        """ "Cocina: moderna e integrada al living. (mucha luz, mesada de granito)": what is stored and embedded."""
        features = f" ({', '.join(self.caracteristicas)})" if self.caracteristicas else ""
        return f"{self.ambiente.capitalize()}: {self.descripcion}{features}".strip()


def prepare(data: bytes) -> str | None:
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (OSError, Image.DecompressionBombError):
        return None
    image = image.convert("RGB")
    image.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=85)
    return base64.b64encode(buffer.getvalue()).decode()


class PhotoDescriber:
    def __init__(self, api_key: str, model: str, base_url: str = "https://api.anthropic.com",
                 http: httpx.AsyncClient | None = None):
        self.api_key, self.model, self.base_url = api_key, model, base_url.rstrip("/")
        self.http = http or httpx.AsyncClient(timeout=60)
        self.meter = None  # records what each described photo cost (services/usage.py)

    @classmethod
    def from_settings(cls) -> "PhotoDescriber | None":
        if not settings.anthropic_api_key or not settings.anthropic_vision_model:
            return None
        return cls(settings.anthropic_api_key, settings.anthropic_vision_model, settings.anthropic_base_url)

    async def describe(self, data: bytes) -> PhotoDescription | None:
        """None when the photo cannot be read or the model fails; the caller then answers without it."""
        return await self._ask(data, PROMPT, PhotoDescription)

    async def describe_listing(self, data: bytes) -> ListingPhotoDescription | None:
        """A listing photo, for the recommender. None when it cannot be read or the model fails (tried again later)."""
        return await self._ask(data, LISTING_PROMPT, ListingPhotoDescription)

    async def _ask[T: BaseModel](self, data: bytes, prompt: str, schema: type[T]) -> T | None:
        image = prepare(data)
        if image is None:
            return None
        return await ask_for_json(self, [image_block(image), {"type": "text", "text": prompt}], schema, "photo description")


def repaired_json(text: str) -> str:
    """The usual slips of a long JSON answer: commas before a closing bracket, numbers written as people write them
    (85.100 or 85.100,00 after a colon), comments."""
    text = re.sub(r"//[^\n\"]*\n", "\n", text)
    text = re.sub(r",\s*([}\]])", r"\1", text)
    return re.sub(r"(:\s*)(\d{1,3}(?:\.\d{3})+)(?:,(\d{1,2}))?(?=\s*[,}\]])",
                  lambda m: m.group(1) + m.group(2).replace(".", "") + (f".{m.group(3)}" if m.group(3) else ""), text)


def image_block(jpeg_base64: str) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": jpeg_base64}}


async def ask_for_json[T: BaseModel](client, content: list[dict], schema: type[T], what: str, max_tokens: int = 2000,
                                    model: str | None = None) -> T | None:
    """One message to the vision model (`client`: api_key, model, base_url, http, meter), answered with one JSON
    object of `schema`. None when the model fails or answers something else: the caller goes on without it.
    `max_tokens` leaves room for the model's own thinking before the JSON; `model` replaces the client's one."""
    model = model or client.model
    payload = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": content}]}
    for attempt in (1, 2):
        try:
            response = await client.http.post(f"{client.base_url}/v1/messages", json=payload,
                                              headers={"x-api-key": client.api_key, "anthropic-version": "2023-06-01"})
        except (httpx.HTTPError, OSError):  # OSError: a broken TLS read (ssl.SSLError) is not wrapped by httpx
            logger.warning("%s request failed (attempt %s)", what, attempt, exc_info=True)
            continue
        if response.status_code in ANTHROPIC_RETRYABLE:
            logger.warning("%s got %s (attempt %s)", what, response.status_code, attempt)
            continue
        if response.status_code != 200:
            logger.warning("%s rejected: %s %s", what, response.status_code, response.text[:300])
            return None
        body = response.json()
        if client.meter:
            await client.meter(model, body.get("usage") or {})
        text = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
        try:
            return schema.model_validate(json.loads(json_object(text)))
        except (ValueError, ValidationError):
            pass
        try:  # a long answer with a slip: a trailing comma, a number written 85.100,00
            return schema.model_validate(json.loads(repaired_json(json_object(text))))
        except (ValueError, ValidationError) as error:
            logger.warning("%s was not valid JSON (%s, stop %s): %s", what, str(error)[:200], body.get("stop_reason"),
                           text[:300])
            return None
    return None
