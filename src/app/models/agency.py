from datetime import date, time
from uuid import UUID

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, String, Time, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, IdMixin, TenantMixin, TimestampMixin, one_of

AGENT_ROLES = ("agent", "manager", "admin")


class Tenant(IdMixin, TimestampMixin, Base):
    """An agency (inmobiliaria). Every other row belongs to exactly one tenant."""

    __tablename__ = "tenants"
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    default_currency: Mapped[str] = mapped_column(String(3), default="USD")
    timezone: Mapped[str] = mapped_column(String(80), default="America/Asuncion")


class Office(IdMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "offices"
    __table_args__ = (UniqueConstraint("tenant_id", "slug"),)
    slug: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(160))
    phone: Mapped[str | None] = mapped_column(String(40))
    address: Mapped[str | None] = mapped_column(String(300))
    city: Mapped[str | None] = mapped_column(String(120))
    latitude: Mapped[float | None]
    longitude: Mapped[float | None]
    opening_hours: Mapped[dict] = mapped_column(JSON, default=dict)


class Agent(IdMixin, TenantMixin, TimestampMixin, Base):
    """A human real estate agent: owns listings, receives leads, attends visits."""

    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("tenant_id", "email"), one_of("role", AGENT_ROLES))
    office_id: Mapped[UUID | None] = mapped_column(ForeignKey("offices.id"))
    name: Mapped[str] = mapped_column(String(160))
    email: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(40))
    telegram_user_id: Mapped[str | None] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(20), default="agent")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    accepts_new_leads: Mapped[bool] = mapped_column(Boolean, default=True)
    service_cities: Mapped[list] = mapped_column(JSON, default=list)
    specialties: Mapped[list] = mapped_column(JSON, default=list)
    max_active_leads: Mapped[int] = mapped_column(Integer, default=50)
    calendar_id: Mapped[str | None] = mapped_column(String(300))


class AgentAvailability(IdMixin, Base):
    """Weekly recurring slots in which an agent can show properties."""

    __tablename__ = "agent_availability"
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id"), index=True)
    weekday: Mapped[int] = mapped_column(Integer)
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)


class AgentTimeOff(IdMixin, Base):
    __tablename__ = "agent_time_off"
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id"), index=True)
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date] = mapped_column(Date)
    reason: Mapped[str | None] = mapped_column(String(200))
