from datetime import date, datetime
from uuid import UUID

from geoalchemy2 import Geography, WKBElement
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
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

OPERATIONS = ("venta", "alquiler", "alquiler_temporal")
PROPERTY_TYPES = ("casa", "departamento", "duplex", "terreno", "local", "oficina", "deposito", "quinta", "estancia")
PROPERTY_STATUSES = ("borrador", "disponible", "reservada", "vendida", "alquilada", "retirada")
CURRENCIES = ("USD", "PYG")
# "en_pozo": sold before or during construction (preventa, en construcción). It cannot be lived in or rented yet, so
# the bot offers it only to clients who want to invest; "terminada" listings are offered to everyone.
STAGES = ("terminada", "en_pozo")
MEDIA_KINDS = ("photo", "video", "floor_plan", "tour_360", "document")
UNIT_STATUSES = ("disponible", "reservada", "vendida")
LOCATION_SOURCES = ("pin", "geocoded", "import")
LOCATION_SQL = (
    "CASE WHEN latitude IS NOT NULL AND longitude IS NOT NULL "
    "THEN ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)::geography END"
)


class Project(IdMixin, TenantMixin, TimestampMixin, Base):
    """A building sold by units (a development en pozo, a tower). Each typology (monoambiente, 1 dormitorio, oficina…)
    is one listing of the project, with its units inside: clients search and the recommender matches by typology,
    and the units say which floors, sizes and prices are left. What the project shares lives here: the developer,
    the payment plan, the extras sold apart, the price list and how long it is valid."""

    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    name: Mapped[str] = mapped_column(String(160))
    developer: Mapped[str | None] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")  # what every typology shares, for clients
    # One line each, as clients are told: "15% de entrega", "46 cuotas mensuales". The amounts of each unit are on
    # the unit; these are the shape of the plan.
    payment_plan: Mapped[list] = mapped_column(JSON, default=list)
    conditions: Mapped[list] = mapped_column(JSON, default=list)  # "Los precios incluyen IVA", "Financiación sujeta…"
    extras: Mapped[list] = mapped_column(JSON, default=list)      # sold apart: "Cocheras del 1.er nivel: USD 16.000"
    price_list: Mapped[str | None] = mapped_column(String(200))   # "Early Investor, octubre 2026"
    price_valid_until: Mapped[date | None] = mapped_column(Date)  # after it, prices are confirmed by an agent
    construction: Mapped[str | None] = mapped_column(String(300))  # "36 meses de obra; inicio a definir"
    agent_notes: Mapped[str] = mapped_column(Text, default="")    # for agents only: never shown to clients or the AI
    # When the advisor last checked the building's photos in the panel (sections, sets, main photos): a photo added
    # after it is "sin revisar" again.
    photos_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Property(IdMixin, TenantMixin, TimestampMixin, Base):
    """A listing. Replaces Product + BranchProduct from the ice cream backend. A listing of a project is one of its
    typologies: its price is "from" its cheapest available unit and its status follows its units (services/units.py)."""

    __tablename__ = "properties"
    __table_args__ = (
        UniqueConstraint("tenant_id", "reference_code"),
        UniqueConstraint("tenant_id", "slug"),
        one_of("operation", OPERATIONS),
        one_of("property_type", PROPERTY_TYPES),
        one_of("status", PROPERTY_STATUSES),
        one_of("currency", CURRENCIES),
        one_of("stage", STAGES),
        one_of("location_source", LOCATION_SOURCES),
        CheckConstraint("(latitude IS NULL) = (longitude IS NULL)", name="coordinates_pair"),
        CheckConstraint("latitude BETWEEN -90 AND 90", name="latitude_range"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="longitude_range"),
        Index("ix_properties_search", "tenant_id", "status", "operation", "property_type", "city"),
        Index("ix_properties_location", "location", postgresql_using="gist"),
    )
    reference_code: Mapped[str] = mapped_column(String(32))
    slug: Mapped[str] = mapped_column(String(200))
    office_id: Mapped[UUID | None] = mapped_column(ForeignKey("offices.id"))
    listing_agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id"), index=True)

    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    operation: Mapped[str] = mapped_column(String(20))
    property_type: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="borrador")

    price: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    monthly_expenses: Mapped[int | None] = mapped_column(BigInteger)
    price_negotiable: Mapped[bool] = mapped_column(Boolean, default=True)

    bedrooms: Mapped[int | None] = mapped_column(Integer)
    bathrooms: Mapped[int | None] = mapped_column(Integer)
    parking_spaces: Mapped[int | None] = mapped_column(Integer)
    built_area_m2: Mapped[float | None] = mapped_column(Float)
    land_area_m2: Mapped[float | None] = mapped_column(Float)
    year_built: Mapped[int | None] = mapped_column(Integer)
    furnished: Mapped[bool | None] = mapped_column(Boolean)
    pets_allowed: Mapped[bool | None] = mapped_column(Boolean)
    amenities: Mapped[list] = mapped_column(JSON, default=list)
    stage: Mapped[str] = mapped_column(String(20), default="terminada", server_default="terminada")
    delivery_date: Mapped[date | None] = mapped_column(Date)  # en pozo: month the units are handed over (day 1)

    city: Mapped[str] = mapped_column(String(120))
    neighborhood: Mapped[str | None] = mapped_column(String(120))
    address: Mapped[str | None] = mapped_column(String(300))
    show_exact_address: Mapped[bool] = mapped_column(Boolean, default=False)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    # Derived by Postgres from latitude/longitude; never written by the app.
    location: Mapped[WKBElement | None] = mapped_column(
        Geography("POINT", srid=4326, spatial_index=False), Computed(LOCATION_SQL, persisted=True)
    )
    location_source: Mapped[str | None] = mapped_column(String(20))
    # What the public sees: a text reference written by the agency and a shifted point drawn as a circle.
    # The exact latitude/longitude above never leave the server.
    location_reference: Mapped[str | None] = mapped_column(String(300))
    public_latitude: Mapped[float | None] = mapped_column(Float)
    public_longitude: Mapped[float | None] = mapped_column(Float)
    public_radius_m: Mapped[int] = mapped_column(Integer, default=600, server_default="600")

    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the agent marks it sold/rented in the panel: who closed it, for the history and the client record.
    buyer_lead_id: Mapped[UUID | None] = mapped_column(ForeignKey("leads.id", ondelete="SET NULL"))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=1)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), index=True)
    typology: Mapped[str | None] = mapped_column(String(80))  # "Monoambiente Jr", "1 dormitorio", "Oficina"
    photos_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # a listing of no building
    # Loaded with the listing: the bot's facts are built from them without another trip to the database.
    project: Mapped[Project | None] = relationship(lazy="selectin")
    units: Mapped[list["PropertyUnit"]] = relationship(lazy="selectin", cascade="all, delete-orphan",
                                                       order_by="(PropertyUnit.sort_order, PropertyUnit.code)")


class PropertyUnit(IdMixin, Base):
    """One unit of a typology: its floor, size, orientation, price and payment, and whether it is still for sale."""

    __tablename__ = "property_units"
    __table_args__ = (UniqueConstraint("property_id", "code"), one_of("status", UNIT_STATUSES))
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(20))  # as the developer names it: "12A", "OF-201", "1001"
    floor: Mapped[int | None] = mapped_column(Integer)
    area_m2: Mapped[float | None] = mapped_column(Float)     # its own area, as the developer gives it
    terrace_m2: Mapped[float | None] = mapped_column(Float)
    total_m2: Mapped[float | None] = mapped_column(Float)
    orientation: Mapped[str | None] = mapped_column(String(120))
    price: Mapped[int | None] = mapped_column(BigInteger)    # None when the list gives none (sold, reserved)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    status: Mapped[str] = mapped_column(String(10), default="disponible")
    # Its own amounts: [{"concepto": "Entrega (15%)", "monto": 7956}, {"concepto": "Cuotas", "monto": 692, "cantidad": 46}]
    payment: Mapped[list] = mapped_column(JSON, default=list)
    details: Mapped[dict] = mapped_column(JSON, default=dict)  # other areas: {"cochera_m2": 25, "comunes_m2": 60.11}
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class PropertyMedia(IdMixin, Base):
    """A photo of one listing, or of a building: the building's (its facade, pool, amenities) are kept once, on the
    project, and every typology shows them (services/photo_sets.py). `tags` are the photo's sets ("fachada",
    "piscina", "plano"…): the bot picks photos by what they show."""

    __tablename__ = "property_media"
    __table_args__ = (one_of("kind", MEDIA_KINDS),
                      CheckConstraint("(property_id IS NULL) <> (project_id IS NULL)", name="one_owner"))
    property_id: Mapped[UUID | None] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="photo")
    url: Mapped[str] = mapped_column(String(1000))
    object_key: Mapped[str | None] = mapped_column(String(1000), unique=True)
    mime_type: Mapped[str | None] = mapped_column(String(100))
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    alt_text: Mapped[str] = mapped_column(String(300), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_cover: Mapped[bool] = mapped_column(Boolean, default=False)
    phash: Mapped[str | None] = mapped_column(String(16))  # perceptual fingerprint, for recognizing client photos
    # What the photo shows ("Cocina: moderna, mesada de granito, mucha luz"), written once by the vision model, so
    # tastes can be matched against the photos and not only against the text the agency wrote.
    description: Mapped[str | None] = mapped_column(Text)
    description_model: Mapped[str | None] = mapped_column(String(80))
    tags: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    featured: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # ⭐ one of the main 3
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")    # never shown to clients
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PropertyStatusHistory(IdMixin, Base):
    __tablename__ = "property_status_history"
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20))
    actor: Mapped[str] = mapped_column(String(80))
    reason: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class PropertyPriceHistory(IdMixin, Base):
    """Feeds "price dropped" alerts to leads whose criteria match. For a project's typology, one row per unit whose own
    price changed (`unit_code`): its "from" price also moves when a unit is sold, and that is not a price drop."""

    __tablename__ = "property_price_history"
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    unit_code: Mapped[str | None] = mapped_column(String(20))
    old_price: Mapped[int | None] = mapped_column(BigInteger)
    new_price: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
