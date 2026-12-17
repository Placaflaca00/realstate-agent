"""What a drafted project needs before it can be published (Captaciones, brochure mode, step 2), and the sender's
answers for what the PDFs did not say. The code decides what is missing and in which order it is asked (one question
per message, dialogue/policy.py); the answers are read by the code alone: names, dates, amounts, "en pozo", a
location pin or an address. What the sender does not know ("no sé") or does not manage to answer goes to the advisor,
who fills it in the panel.

A draft (services/project_draft.py): {"spec", "units", "photos", "answers": {key: what they wrote},
"unknown": [keys they did not know], "asked": {key: times}, …}."""
import re
from dataclasses import dataclass
from datetime import date

from .project_draft import RESIDENTIAL, day_of, infer_type, locate, month_of
from .property_search import fold

MAX_ASKS = 2  # a question not answered twice goes to the advisor
DONT_KNOW = re.compile(r"\b(no s[eé]|no lo s[eé]|ni idea|no tengo idea|no sabr[ií]a|desconozco|n[aã]o sei|"
                       r"no tengo (esa|ese) dato|no me acuerdo|pregunt[aá]le|consult[aá]le)\b", re.IGNORECASE)
IN_WORKS = re.compile(r"pozo|construcc|preventa|pre-venta|lanzamiento|en obra|en planos|a entregar|se entrega|futur",
                      re.IGNORECASE)
FINISHED = re.compile(r"terminad|list[oa]s? para|entregad|habitar|ya est[aá]|construid|a estrenar|pront", re.IGNORECASE)
# A payment plan says something: an amount or a share ("30% de entrega"), cash, instalments. "Según política comercial
# vigente" says nothing, and is asked.
PAYMENT_WORDS = re.compile(r"\d|contado|cuota|financ|parcela|entrada|anticipo", re.IGNORECASE)
NO_EXPIRY = re.compile(r"no vence|sin venc|no tiene venc|hasta nuevo aviso|indefinid|no tienen fecha|n[aã]o vence",
                       re.IGNORECASE)
NAME_PREFIX = re.compile(r"^(se llama|el nombre es|el proyecto se llama|la desarrolladora es|la constructora es|"
                         r"es la|es el|es|son|somos|en|queda en|est[aá] en|chama-se|é)\s+", re.IGNORECASE)
WORD_NUMBERS = {"un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "um": 1,
                "dois": 2, "duas": 2, "três": 3, "quatro": 4}

LABELS = {"nombre": "Nombre del proyecto", "desarrolladora": "Desarrolladora", "ciudad": "Ciudad", "barrio": "Barrio",
          "ubicacion": "Ubicación exacta", "etapa": "En pozo o terminado", "entrega": "Fecha de entrega",
          "forma_pago": "Forma de pago", "vigencia": "Hasta cuándo valen los precios", "precio": "Precio desde",
          "tipo": "Tipo", "dormitorios": "Dormitorios", "banos": "Baños", "m2": "m²"}


@dataclass(frozen=True)
class Missing:
    key: str                # "ubicacion", or "banos:1 dormitorio" for a typology's field
    field: str              # "ubicacion", "banos"
    typology: str | None
    label: str              # for the panel: "Baños de «1 dormitorio»"


def _item(field: str, typology: str | None = None) -> Missing:
    label = LABELS[field] + (f" de «{typology}»" if typology else "")
    return Missing(f"{field}:{typology}" if typology else field, field, typology, label)


def missing(draft: dict) -> list[Missing]:
    """What the project still needs, in the order it is asked: the project first, then each typology. A project
    already loaded (its new price list, or its brochure again: services/project_update.py) needs nothing."""
    if draft.get("mode"):
        return []
    spec, units, answers = draft["spec"], draft["units"], draft.get("answers", {})
    place = spec["location"]
    items = []
    for field, empty in (("nombre", not spec.get("name")), ("desarrolladora", not spec.get("developer")),
                         ("ciudad", not place.get("city")), ("barrio", not place.get("neighborhood")),
                         ("ubicacion", place.get("latitude") is None), ("etapa", not spec.get("stage")),
                         ("entrega", spec.get("stage") == "en_pozo" and not spec.get("delivery")),
                         ("forma_pago", not any(PAYMENT_WORDS.search(line) for line in spec.get("payment_plan") or [])),
                         ("vigencia", bool(units) and not (spec.get("price_list") or {}).get("valid_until")
                          and "vigencia" not in answers)):
        if empty:
            items.append(_item(field))
    for typology in spec["typologies"]:
        name = typology["name"]
        mine = [unit for unit in units if unit["typology"] in typology["list"]]
        if not mine and not typology.get("price"):
            items.append(_item("precio", name))
        if not typology["property_type"]:
            items.append(_item("tipo", name))
        if typology["property_type"] in RESIDENTIAL and typology["bedrooms"] is None:
            items.append(_item("dormitorios", name))
        if typology["bathrooms"] is None and typology["property_type"] in RESIDENTIAL:
            items.append(_item("banos", name))
        if not typology.get("area_m2"):
            items.append(_item("m2", name))
    return items


def to_ask(draft: dict) -> list[Missing]:
    """What is still missing and can be asked to the sender (not what they did not know, nor what was asked twice)."""
    unknown, asked = set(draft.get("unknown", [])), draft.get("asked", {})
    return [m for m in missing(draft) if m.key not in unknown and asked.get(m.key, 0) < MAX_ASKS]


def _typology(draft: dict, name: str | None) -> dict | None:
    return next((t for t in draft["spec"]["typologies"] if t["name"] == name), None)


def _name(text: str) -> str | None:
    value = NAME_PREFIX.sub("", text.strip()).strip(" .¡!\"'«»")
    return value[:120] if 2 <= len(value) <= 120 and "?" not in value else None


def _amount(text: str) -> tuple[int, str] | None:
    """ "desde 85 mil", "USD 85.000", "85k", "450 millones de guaraníes" -> (amount, currency)."""
    words = fold(text)
    currency = "PYG" if re.search(r"\bgs\b|guaran|₲", words) else "USD"
    found = re.search(r"(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(mil(?:lones?)?|k|m)?\b", words)
    if not found:
        return None
    number = found.group(1)
    value = float(number.replace(".", "").replace(",", "")) if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", number) \
        else float(number.replace(",", "."))
    value *= {"mil": 1_000, "k": 1_000, "millon": 1_000_000, "millones": 1_000_000, "m": 1_000_000}.get(
        found.group(2) or "", 1)
    return (round(value), currency) if value >= 1000 else None


def _count(text: str, field: str) -> int | None:
    words = fold(text)
    if field == "dormitorios" and re.search(r"monoamb|ninguno|cero|studio", words):
        return 0
    if found := re.search(r"\b(\d{1,2})\b", words):
        return int(found.group(1))
    return next((n for w, n in WORD_NUMBERS.items() if re.search(rf"\b{w}\b", words)), None)


def _kind_word(text: str) -> str | None:
    words = fold(text)
    return next((kind for word, kind in (("depart", "departamento"), ("apart", "departamento"), ("flat", "departamento"),
                                         ("quinta", "quinta"), ("estancia", "estancia"), ("galp", "deposito"))
                 if word in words), None)


def _area(text: str) -> float | None:
    found = re.search(r"(\d+(?:[.,]\d+)?)", text)
    value = float(found.group(1).replace(",", ".")) if found else None
    return value if value and 10 <= value <= 100_000 else None


async def apply_answer(draft: dict, key: str, text: str, today: date, maps=None,
                       location: tuple[float, float] | None = None) -> str:
    """Writes the sender's (or the advisor's) answer for `key` into the draft. Returns "ok", "no_sabe" or "invalido"
    (not something the code can use: the question is asked again, with an example)."""
    field, _, typology_name = key.partition(":")
    spec, place = draft["spec"], draft["spec"]["location"]
    text = (text or "").strip()
    if location is None and DONT_KNOW.search(text):
        draft.setdefault("unknown", []).append(key)
        return "no_sabe"
    typology = _typology(draft, typology_name or None)
    ok = False
    if field in ("nombre", "desarrolladora", "ciudad", "barrio") and (value := _name(text)):
        target = {"nombre": (spec, "name"), "desarrolladora": (spec, "developer"), "ciudad": (place, "city"),
                  "barrio": (place, "neighborhood")}[field]
        target[0][target[1]], ok = value, True
    elif field == "ubicacion" and location:
        place["latitude"], place["longitude"], place["source"], ok = location[0], location[1], "pin", True
    elif field == "ubicacion" and len(text) >= 5:
        ok = await locate(maps, spec, address=text[:300])
        if ok:
            place["show_exact_address"], place["reference"] = True, place.get("reference") or text[:300]
    elif field == "etapa" and (IN_WORKS.search(text) or FINISHED.search(text)):
        spec["stage"], ok = ("en_pozo" if IN_WORKS.search(text) else "terminada"), True
        when = month_of(text)
        if when and spec["stage"] == "en_pozo" and not spec.get("delivery"):
            spec["delivery"], spec["delivery_text"] = when.isoformat(), text[:120]
    elif field == "entrega":
        year = re.search(r"\b(20\d\d)\b", text)
        when = month_of(text) or (date(int(year.group(1)), 12, 1) if year else None)
        if when:
            spec["delivery"], spec["delivery_text"], ok = when.isoformat(), text[:120], True
            spec["stage"] = spec.get("stage") or ("en_pozo" if when > today else "terminada")
    elif field == "forma_pago":
        lines = [line.strip(" .-•") for line in re.split(r"\n|;|,(?!\d)|\s+y\s+(?=\d)", text)]
        lines = [line[:1].upper() + line[1:] for line in lines if 3 <= len(line) <= 160]
        if lines and PAYMENT_WORDS.search(text):
            spec["payment_plan"], ok = lines[:8], True
    elif field == "vigencia" and spec.get("price_list") is not None:
        if NO_EXPIRY.search(text):
            ok = True
        elif until := day_of(text, today):
            spec["price_list"]["valid_until"], spec["price_list"]["validity_text"], ok = until.isoformat(), text[:120], True
    elif field == "precio" and typology is not None and (amount := _amount(text)):
        typology["price"], typology["currency"], ok = amount[0], amount[1], True
    elif field == "tipo" and typology is not None and (kind := infer_type(text) or _kind_word(text)):
        typology["property_type"], ok = kind, True
    elif field in ("dormitorios", "banos") and typology is not None and (count := _count(text, field)) is not None:
        typology["bedrooms" if field == "dormitorios" else "bathrooms"], ok = count, count <= 20
    elif field == "m2" and typology is not None and (area := _area(text)):
        typology["area_m2"], ok = area, True
    if ok:
        draft.setdefault("answers", {})[key] = text[:300] if text else "📍 ubicación"
        return "ok"
    return "invalido"


async def carry_answers(draft: dict, earlier: dict, today: date) -> None:
    """The project read again because a file came later (the price list of a brochure read without it): what its
    sender already answered, or said they do not know, stays. An answer only fills what the new reading still misses,
    since the files come first; a location is kept as it was found (a pin, or an address already located)."""
    still = {item.key for item in missing(draft)}
    for key, text in earlier.get("answers", {}).items():
        if key not in still:
            continue
        if key == "ubicacion":
            place, found = draft["spec"]["location"], earlier["spec"]["location"]
            for name in ("latitude", "longitude", "source", "address", "show_exact_address", "reference"):
                place[name] = found.get(name)
            draft.setdefault("answers", {})[key] = text
        else:
            await apply_answer(draft, key, text, today)
    draft["unknown"] = [key for key in earlier.get("unknown", []) if key in still]
    draft["asked"] = {key: times for key, times in earlier.get("asked", {}).items() if key in still}
