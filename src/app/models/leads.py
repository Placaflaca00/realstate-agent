from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, IdMixin, TenantMixin, TimestampMixin, now, one_of
from .properties import CURRENCIES

LEAD_INTENTS = ("comprar", "alquilar", "invertir", "vender", "poner_en_alquiler", "tasar", "desconocido")
LEAD_STAGES = ("nuevo", "contactado", "calificado", "visita_agendada", "negociando", "ganado", "perdido")
CONSENT = ("unknown", "opted_in", "opted_out")
# Messages to quiet clients (RECOMMENDER.md, phase 3): as the agency decides, always sent on their own, or never on
# their own (an agent sends them from the panel).
OUTREACH_MODES = ("agencia", "automatico", "manual")
INTEREST_STATUSES = ("sugerida", "vista", "favorita", "descartada")
# Taste notes (RECOMMENDER.md, phase 1). "excluyente": a dealbreaker; "contexto": who they are, not a taste.
NOTE_CATEGORIES = ("imprescindible", "importante", "le_gusta", "no_le_gusta", "excluyente", "contexto")
NOTE_TOPICS = ("operacion", "tipo", "zona", "cercania", "presupuesto", "ambientes", "exterior", "vista", "edificio",
               "estilo", "terminaciones", "proposito", "plazos", "financiacion", "familia", "mascotas", "otro")
NOTE_ORIGINS = ("dijo", "deducido", "asesor")  # their words / concluded from words and signals / written by an agent
NOTE_STATUSES = ("activa", "reemplazada", "quitada")
# What a client did with a listing, recorded by code every time it happens (the "likes" of this system).
SIGNAL_KINDS = ("mostrada", "detalle", "fotos", "pregunta", "parecidas", "visita", "descartada", "web", "foto_cliente")


class Lead(IdMixin, TenantMixin, TimestampMixin, Base):
    """A person who contacted the agency. Replaces Customer from the ice cream backend."""

    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("tenant_id", "phone"),
        UniqueConstraint("tenant_id", "telegram_user_id"),
        one_of("intent", LEAD_INTENTS),
        one_of("stage", LEAD_STAGES),
        one_of("marketing_consent", CONSENT),
        one_of("outreach_mode", OUTREACH_MODES),
    )
    name: Mapped[str | None] = mapped_column(String(160))
    phone: Mapped[str | None] = mapped_column(String(40))
    email: Mapped[str | None] = mapped_column(String(200))
    telegram_user_id: Mapped[str | None] = mapped_column(String(120))
    language: Mapped[str] = mapped_column(String(2), default="es", server_default="es")  # es | pt: replies in it
    source_channel: Mapped[str] = mapped_column(String(20), default="whatsapp")
    intent: Mapped[str] = mapped_column(String(24), default="desconocido")
    stage: Mapped[str] = mapped_column(String(20), default="nuevo", index=True)
    score: Mapped[int] = mapped_column(Integer, default=0)
    assigned_agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id"), index=True)
    # Recommendations (RECOMMENDER.md): the client is asked once whether we may write later with listings that fit
    # what they look for. Their answer, when, and their own words are kept as proof; "no me escriban más" opts out.
    marketing_consent: Mapped[str] = mapped_column(String(20), default="unknown")
    consent_asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_evidence: Mapped[str | None] = mapped_column(String(300))
    outreach_mode: Mapped[str] = mapped_column(String(12), default="agencia", server_default="agencia")
    outreach_cold_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # did not answer twice: stop
    lost_reason: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str] = mapped_column(Text, default="")
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # last message FROM the client
    version: Mapped[int] = mapped_column(Integer, default=1)


class LeadSearchCriteria(IdMixin, TimestampMixin, Base):
    """What a lead is looking for, as structured filters. Drives matching and new-listing alerts."""

    __tablename__ = "lead_search_criteria"
    __table_args__ = (one_of("currency", CURRENCIES),)
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    operation: Mapped[str | None] = mapped_column(String(20))
    property_types: Mapped[list] = mapped_column(JSON, default=list)
    cities: Mapped[list] = mapped_column(JSON, default=list)
    neighborhoods: Mapped[list] = mapped_column(JSON, default=list)
    min_price: Mapped[int | None] = mapped_column(BigInteger)
    max_price: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    min_bedrooms: Mapped[int | None] = mapped_column(Integer)
    max_bedrooms: Mapped[int | None] = mapped_column(Integer)  # 0 = monoambiente
    stage: Mapped[str | None] = mapped_column(String(20))  # "en_pozo" | "terminada" when the client said so
    min_bathrooms: Mapped[int | None] = mapped_column(Integer)
    min_built_area_m2: Mapped[float | None] = mapped_column(Float)
    min_land_area_m2: Mapped[float | None] = mapped_column(Float)
    must_have: Mapped[list] = mapped_column(JSON, default=list)
    # What the client said they do not want ("no quiero más country club"), so it is not offered again next time.
    excluded_zones: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    excluded_property_types: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    center_latitude: Mapped[float | None] = mapped_column(Float)
    center_longitude: Mapped[float | None] = mapped_column(Float)
    radius_m: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(20), default="conversation")


class LeadNote(IdMixin, Base):
    """One thing we know about what the client likes or needs ("sacada con vista al río"), with the client's own words
    and the message they come from, so every note can be checked. Written by the note taker (an AI whose changes code
    verifies) or by an agent in the panel. A note that changes is replaced, not edited: the history stays."""

    __tablename__ = "lead_notes"
    __table_args__ = (one_of("category", NOTE_CATEGORIES), one_of("topic", NOTE_TOPICS), one_of("origin", NOTE_ORIGINS),
                      one_of("status", NOTE_STATUSES))
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    category: Mapped[str] = mapped_column(String(20))
    topic: Mapped[str] = mapped_column(String(20), default="otro")
    text: Mapped[str] = mapped_column(String(300))
    quote: Mapped[str | None] = mapped_column(String(400))  # the client's words, or what it was concluded from
    message_id: Mapped[UUID | None] = mapped_column(ForeignKey("inbound_messages.id", ondelete="SET NULL"))
    origin: Mapped[str] = mapped_column(String(12), default="dijo")
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    status: Mapped[str] = mapped_column(String(12), default="activa", index=True)
    replaced_by_id: Mapped[UUID | None] = mapped_column(ForeignKey("lead_notes.id", ondelete="SET NULL"))
    # post_update: the new note is inserted first, then the old one points to it
    replaced_by: Mapped["LeadNote | None"] = relationship(remote_side="LeadNote.id", post_update=True)
    times_confirmed: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    last_confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LeadSignal(IdMixin, Base):
    """What a client did with a listing, one row each time: it was shown, they asked for details, photos, a question,
    something similar, a visit, or discarded it (with their words). Counted by code; recent ones weigh more."""

    __tablename__ = "lead_signals"
    __table_args__ = (one_of("kind", SIGNAL_KINDS),)
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    detail: Mapped[str | None] = mapped_column(String(300))  # the question asked, the words of a discard
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LeadProfile(Base):
    """The note taker's bookkeeping for one client: up to which message it has read, and the readable summary of their
    active notes (written by code from the notes, never by the AI)."""

    __tablename__ = "lead_profiles"
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), primary_key=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    processed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes_since_reflection: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=0)  # +1 each time the notes change (phase 2 caches by it)
    matched_version: Mapped[int | None] = mapped_column(Integer)  # the version its matches were last computed for
    model: Mapped[str | None] = mapped_column(String(80))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class PropertyInterest(IdMixin, TimestampMixin, Base):
    """Which listings a lead has been shown and how they reacted, so the agent never re-suggests a discarded one."""

    __tablename__ = "property_interests"
    __table_args__ = (UniqueConstraint("lead_id", "property_id"), one_of("status", INTEREST_STATUSES))
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="sugerida")
    feedback: Mapped[str | None] = mapped_column(String(500))
    source: Mapped[str] = mapped_column(String(20), default="conversation")


SELLER_OFFER_STATUSES = ("pendiente", "aceptada", "rechazada")
# "propiedad": an owner answered the bot's questions; "brochure": a developer or owner sent its brochure and/or price
# list in PDF (offer_documents) for the advisor to sell the project.
SELLER_OFFER_KINDS = ("propiedad", "brochure")
DRAFT_STATUSES = ("leyendo", "preguntando", "lista", "cargada", "fallo")
OFFER_DOCUMENT_KINDS = ("brochure", "lista_precios", "brochure_con_precios", "sin_leer")


class SellerOffer(IdMixin, TenantMixin, Base):
    """A property an owner offers through the bot. The advisor accepts it (the bot tells the owner and puts them in
    touch) or declines it (the bot thanks them). The bot asked for what the advisor needs to decide."""

    __tablename__ = "seller_offers"
    __table_args__ = (one_of("status", SELLER_OFFER_STATUSES), one_of("operation", ("venta", "alquiler")),
                      one_of("kind", SELLER_OFFER_KINDS), one_of("draft_status", DRAFT_STATUSES))
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    operation: Mapped[str] = mapped_column(String(20), default="venta")
    property_type: Mapped[str | None] = mapped_column(String(20))
    city: Mapped[str | None] = mapped_column(String(120))
    neighborhood: Mapped[str | None] = mapped_column(String(120))
    bedrooms: Mapped[int | None] = mapped_column(Integer)
    area_m2: Mapped[float | None] = mapped_column(Float)
    price: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str | None] = mapped_column(String(3))
    details: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(String(500))  # "una casa, para vender, en Luque, 3 dormitorios, 450 m²"
    status: Mapped[str] = mapped_column(String(12), default="pendiente")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_via: Mapped[str | None] = mapped_column(String(10))       # "panel" | "telegram"
    client_told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # the owner was told the decision
    handoff_id: Mapped[UUID | None] = mapped_column(ForeignKey("handoffs.id", ondelete="SET NULL"))  # accepted: the contact
    kind: Mapped[str] = mapped_column(String(12), default="propiedad")
    project: Mapped[str | None] = mapped_column(String(160))  # brochure: the project's name, as its PDF writes it
    # Brochure: what the bot asked the sender for, once ("precios": the brochure has no price list; "brochure": only
    # the price list came), and whether they said they do not have it.
    asked_for: Mapped[str | None] = mapped_column(String(12))
    has_none: Mapped[bool] = mapped_column(Boolean, default=False)
    # Brochure, step 2: the project drafted from its PDFs (services/project_draft.py: the importer's spec, its units,
    # photos and what was asked), and where it stands: "leyendo" (being read), "preguntando" (asking the sender what
    # is missing), "lista" (the advisor has it to decide), "cargada" (accepted: loaded and published), "fallo".
    draft: Mapped[dict | None] = mapped_column(JSON)
    draft_status: Mapped[str | None] = mapped_column(String(12), index=True)
    draft_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # the last question or answer
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))  # once loaded


class OfferDocument(IdMixin, TenantMixin, Base):
    """A PDF of a brochure offer, kept for the advisor: the file (services/documents.py) and what was read in it."""

    __tablename__ = "offer_documents"
    __table_args__ = (one_of("kind", OFFER_DOCUMENT_KINDS), Index("ix_offer_documents_tenant_sha256", "tenant_id", "sha256"))
    offer_id: Mapped[UUID] = mapped_column(ForeignKey("seller_offers.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    file_name: Mapped[str] = mapped_column(String(255))  # as the sender named it
    size_bytes: Mapped[int] = mapped_column(Integer)
    pages: Mapped[int | None] = mapped_column(Integer)
    telegram_file_id: Mapped[str | None] = mapped_column(String(255))  # Telegram sends it on to the advisor by this
    stored_as: Mapped[str | None] = mapped_column(String(80))  # in the documents folder; None: too heavy to download
    reading: Mapped[dict] = mapped_column(JSON, default=dict)  # what the AI read (ai/documents.py) and the code counted
    read_by: Mapped[str | None] = mapped_column(String(10))  # "ia" | "codigo" (the AI could not); None: not read
    # SHA-256 of the file: the same PDF sent again is not read again (services/project_update.py); None: not downloaded
    sha256: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
