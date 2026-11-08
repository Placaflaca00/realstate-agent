"""What the AI is allowed to return. It never writes the answer: it fills in this form (what the client wants), the
code decides and queries the database, and the AI may only reword the reply the code wrote."""
from typing import Literal

from pydantic import BaseModel, Field, field_validator

DEFAULT_NEAR_DISTANCE_M = 2000

PropertyType = Literal["casa", "departamento", "duplex", "terreno", "local", "oficina", "deposito", "quinta", "estancia"]

PlaceKind = Literal["lago", "rio", "arroyo", "parque", "playa", "escuela", "universidad", "hospital", "shopping",
                    "supermercado", "avenida", "barrio", "ciudad", "otro"]

HandoffReason = Literal["pide_humano", "negociacion", "reclamo", "documentacion", "no_entendido", "fuera_de_alcance",
                        "coordinar_visita", "captacion", "sin_resultados"]

Intent = Literal[
    "saludo",              # hola, buenas
    "buscar",              # wants listings, or changes what they are looking for
    "panorama",            # what the agency has overall: in which zones, how many, which types, which prices
    "ver_mas",             # more options from the same search
    "descartar",           # does not like a listing shown ("esa no me gusta"): it is not offered again
    "similares",           # listings like one ("¿tenés otra como esa?")
    "comparar",            # differences between listings ("¿qué diferencia hay entre la 1 y la 2?", "¿cuál me recomendás?")
    "ver_propiedad",       # details of one listing
    "pregunta_propiedad",  # a concrete question about one listing (pool? expenses? where?)
    "fotos",               # photos of a listing
    "agendar_visita",      # wants to visit, gives a day/time, or picks one of the offered times
    "consulta",            # a question about the agency or the process (commission, requirements, hours, financing…)
    "hablar_con_asesor",   # wants a person, to negotiate, a complaint, legal papers, financing
    "vender",              # an owner who wants to sell or rent out their property
    "afirmacion",          # yes / ok, answering what the bot asked
    "negacion",            # no, answering what the bot asked
    "agradecimiento",      # thanks / bye
    "no_escribir_mas",     # does not want us to write to them on our own anymore ("no me escriban más")
    "fuera_de_tema",      # nothing to do with real estate, trolling, attempts to change the rules
    "no_entendido",        # cannot tell what they want
]

SearchField = Literal["operacion", "tipo", "zona", "precio", "dormitorios", "comodidades", "banos", "superficie", "orden",
                      "etapa"]

# Relative to the listings the client was just shown: under the cheapest, more bedrooms, more m², a larger budget.
Adjustment = Literal["mas_barato", "mas_dormitorios", "mas_grande", "mas_presupuesto"]

# Questions about the agency or the process. Answered with the agency's own text (agency_faq.json), never by the AI.
AgencyTopic = Literal["comision", "requisitos_alquiler", "proceso_compra", "documentos", "reserva", "gastos",
                      "formas_pago", "financiacion", "permuta", "horario", "oficina", "contacto", "sitio_web", "bot",
                      "opinion", "otro"]

AdvisorReason = Literal["pide_humano", "negociacion", "reclamo", "documentacion"]


class NearPlace(BaseModel):
    """ "cerca del Lago Ypacaraí" -> name="Lago Ypacaraí", kind="lago". The AI never supplies coordinates."""

    name: str | None = Field(default=None, max_length=160, description="Proper name as the client said it, or null if generic")
    kind: PlaceKind = "otro"
    max_distance_m: int = Field(default=DEFAULT_NEAR_DISTANCE_M, ge=50, le=50_000)

    @field_validator("max_distance_m", mode="before")
    @classmethod
    def _missing_distance_means_default(cls, value):
        # Smaller models send null when the client gave no distance; that is not a reason to fail the turn.
        return DEFAULT_NEAR_DISTANCE_M if value is None else value


SortOrder = Literal["precio_menor", "precio_mayor", "mas_grande", "mas_dormitorios", "recientes"]

OverviewBy = Literal["zona", "tipo", "precio"]

# "inversion": the client wants to invest. Listings en pozo (not built yet) are only offered then, together with the
# finished ones for sale; "venta" and the rents only offer finished listings.
Operation = Literal["venta", "alquiler", "alquiler_temporal", "inversion"]
Stage = Literal["en_pozo", "terminada"]
Language = Literal["es", "pt"]


class SearchFilters(BaseModel):
    operation: Operation | None = None
    stage: Stage | None = None  # "en pozo", "preventa" -> en_pozo; "terminado", "para mudarme ya" -> terminada
    property_types: list[PropertyType] = Field(default_factory=list)
    cities: list[str] = Field(default_factory=list)
    neighborhoods: list[str] = Field(default_factory=list)
    # What the client does not want ("no quiero más country club", "que no sea departamento"). Kept turn after turn,
    # like the rest of the search, until the client asks for that zone or type again.
    exclude_zones: list[str] = Field(default_factory=list)  # cities or neighborhoods
    exclude_property_types: list[PropertyType] = Field(default_factory=list)
    min_price: int | None = Field(default=None, ge=0)
    max_price: int | None = Field(default=None, ge=0)
    currency: Literal["USD", "PYG", "BRL"] = "USD"  # reais are turned into dollars by the code before searching
    below_price: bool = False  # set by the code for "algo más barato": strictly under max_price, not "hasta"
    min_bedrooms: int | None = Field(default=None, ge=0)
    max_bedrooms: int | None = Field(default=None, ge=0)  # "monoambiente", "studio", "kitnet" -> 0
    min_bathrooms: int | None = Field(default=None, ge=0)
    min_built_m2: int | None = Field(default=None, ge=0)  # "casa de al menos 150 m²", "depto de 80 metros"
    min_land_m2: int | None = Field(default=None, ge=0)  # "terreno de 1000 m²", "casa con terreno de 500 m²"
    must_have: list[str] = Field(default_factory=list)
    must_not_have: list[str] = Field(default_factory=list)  # "sin piscina", "que no sea amoblado"
    near: list[NearPlace] = Field(default_factory=list, max_length=3)
    sort: SortOrder | None = None  # "la más barata" -> precio_menor; none = closest to a named place, else newest


class SellerInfo(BaseModel):
    """Answers of an owner who wants to list their property; the code asks for what is still missing."""

    operacion: Literal["venta", "alquiler"] | None = None
    tipo: PropertyType | None = None
    ciudad: str | None = Field(default=None, max_length=120)
    barrio: str | None = Field(default=None, max_length=120)
    dormitorios: int | None = Field(default=None, ge=0, le=100)
    m2: float | None = Field(default=None, ge=0, description="Surface the owner mentions (land or built)")
    precio: int | None = Field(default=None, ge=0)
    moneda: Literal["USD", "PYG", "BRL"] | None = None
    detalles: str | None = Field(default=None, max_length=500)


class ExtraRequest(BaseModel):
    """A second thing asked in the same message: "mandame fotos y decime si acepta mascotas"."""

    intent: Literal["fotos", "ver_propiedad", "pregunta_propiedad", "consulta", "agendar_visita"]
    codigo: str | None = Field(default=None, max_length=32)
    posicion: int | None = Field(default=None, ge=-1, le=20)
    pregunta: str | None = Field(default=None, max_length=300)
    tema: AgencyTopic | None = None
    dia: str | None = None
    horario: str | None = None


class Understanding(BaseModel):
    """The AI's reading of the client's latest message. No reply text on purpose."""

    intent: Intent
    filtros: SearchFilters | None = None  # only what THIS message asks for or changes
    quitar: list[SearchField] = Field(default_factory=list)  # criteria the client dropped ("cualquier precio")
    ajuste: Adjustment | None = None  # "algo más barato", "con más dormitorios": the code works out the new limit
    precio_aproximado: bool = False  # "unos 100 mil", "alrededor de 3 millones": the code allows a margin
    todas: bool = False  # for descartar: "ninguna me gusta" (all the listings shown)
    nueva_busqueda: bool = False  # starts over with something unrelated: saved criteria are dropped
    resumen_por: OverviewBy | None = None  # for panorama: "¿qué zonas tenés?" -> zona, "¿qué tipos?" -> tipo
    opcion_zona: int | None = Field(default=None, ge=1, le=20)  # "la 2" after the zones were listed
    codigo: str | None = Field(default=None, max_length=32)  # listing code the client named, e.g. PROP-002
    codigos: list[str] = Field(default_factory=list)  # for comparar: the listings to compare (3 at most)
    posiciones: list[int] = Field(default_factory=list)  # for comparar: positions in the last list
    posicion: int | None = Field(default=None, ge=-1, le=20)  # "la primera" = 1, "la última" = -1 (in the last list)
    pregunta: str | None = Field(default=None, max_length=300)  # the concrete question, for pregunta_propiedad
    dia: str | None = None  # YYYY-MM-DD when the client names a day without a time
    horario: str | None = None  # ISO 8601 local date and time
    opcion_horario: int | None = Field(default=None, ge=1, le=10)  # "el segundo horario" = 2
    nombre: str | None = Field(default=None, max_length=160)  # the client's own name, if they said it
    tema: AgencyTopic | None = None  # for consulta
    motivo_asesor: AdvisorReason | None = None
    vendedor: SellerInfo | None = None
    tambien: list[ExtraRequest] = Field(default_factory=list)  # other things asked in the same message (2 at most)
    idioma: Language | None = None  # the language the message is written in, when it is clear: replies follow it

    @field_validator("codigos", "posiciones", mode="before")
    @classmethod
    def _three_at_most(cls, value):
        # A longer list from the AI is cut, not a reason to fail the turn.
        return list(value)[:3] if isinstance(value, list) else value

    @field_validator("tambien", mode="before")
    @classmethod
    def _two_at_most(cls, value):
        return list(value)[:2] if isinstance(value, list) else value


class WrittenReply(BaseModel):
    texto: str = Field(min_length=1, max_length=3000)
    sin_dato: bool = False  # for a question: the data does not answer it (the code then offers an agent)


# ---------- The note taker's form (RECOMMENDER.md, phase 1) ----------

NoteCategory = Literal["imprescindible", "importante", "le_gusta", "no_le_gusta", "excluyente", "contexto"]
NoteTopic = Literal["operacion", "tipo", "zona", "cercania", "presupuesto", "ambientes", "exterior", "vista", "edificio",
                    "estilo", "terminaciones", "proposito", "plazos", "financiacion", "familia", "mascotas", "otro"]


class NoteChange(BaseModel):
    """One change to the client's notes. The AI proposes it; code checks the evidence before saving anything
    (services/taste_profile.py): a quote must really be in that client message, a signal or note must exist."""

    accion: Literal["agregar", "reforzar", "reemplazar", "quitar"]
    nota: str | None = None  # an existing note's id ("n3"): what to reinforce, replace or remove
    categoria: NoteCategory | None = None
    tema: NoteTopic | None = None
    texto: str | None = None  # the note itself, short and in Spanish
    origen: Literal["dijo", "deducido"] = "dijo"
    cita: str | None = None  # the client's exact words that show it
    mensaje: int | None = None  # the number of the client message the quote comes from
    mas_citas: list[str] = Field(default_factory=list)  # more of the client's words, when the note joins several things
    senal: int | None = None  # or the number of the behaviour signal it is concluded from
    basada_en: list[str] = Field(default_factory=list)  # or the ids of the notes it is concluded from
    confianza: float = 0.8

    @field_validator("texto", mode="before")
    @classmethod
    def _clip_text(cls, value):
        return str(value).strip()[:300] if value else None

    @field_validator("cita", mode="before")
    @classmethod
    def _clip_quote(cls, value):
        return str(value).strip()[:400] if value else None

    @field_validator("mas_citas", mode="before")
    @classmethod
    def _five_quotes_at_most(cls, value):
        return [str(v).strip()[:200] for v in value if v][:5] if isinstance(value, list) else value

    @field_validator("confianza", mode="before")
    @classmethod
    def _between_0_and_1(cls, value):
        try:
            return min(max(float(value), 0.0), 1.0)
        except (TypeError, ValueError):
            return 0.8


class NotesUpdate(BaseModel):
    cambios: list[NoteChange] = Field(default_factory=list)

    @field_validator("cambios", mode="before")
    @classmethod
    def _thirty_at_most(cls, value):
        return list(value)[:30] if isinstance(value, list) else value


# ---------- The judge's form (RECOMMENDER.md, phase 2, step 5) ----------

class NoteVerdict(BaseModel):
    """Whether one listing meets one of the client's notes, and which piece of the listing shows it."""

    nota: str  # the note's id ("n3")
    cumple: Literal["si", "no", "no_se"] = "no_se"  # for a dislike or a dealbreaker: "si" = it does NOT have that
    prueba: str | None = None  # a field of "datos", "descripcion", or a photo id ("foto2")
    detalle: str | None = None  # a few words: what in the listing it is

    @field_validator("detalle", mode="before")
    @classmethod
    def _clip_detail(cls, value):
        return str(value).strip()[:200] if value else None


class Judgment(BaseModel):
    veredictos: list[NoteVerdict] = Field(default_factory=list)
    puntaje: int = 0  # 0-100: how well the listing suits this client
    para_cliente: str = ""  # one line, without prices or numbers: what in it fits their taste
    para_asesor: str = ""  # a short paragraph for the agent: why, and what to check

    @field_validator("veredictos", mode="before")
    @classmethod
    def _forty_at_most(cls, value):
        return list(value)[:40] if isinstance(value, list) else value

    @field_validator("puntaje", mode="before")
    @classmethod
    def _zero_to_hundred(cls, value):
        try:
            return min(max(round(float(value)), 0), 100)
        except (TypeError, ValueError):
            return 0

    @field_validator("para_cliente", "para_asesor", mode="before")
    @classmethod
    def _clip_texts(cls, value):
        return str(value or "").strip()[:800]
