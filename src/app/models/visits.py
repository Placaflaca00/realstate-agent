from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, IdMixin, TenantMixin, TimestampMixin, now, one_of

VISIT_STATUSES = ("solicitada", "confirmada", "reprogramada", "cancelada", "realizada", "no_asistio")
OFFER_STATUSES = ("enviada", "contraoferta", "aceptada", "rechazada", "retirada")


class Visit(IdMixin, TenantMixin, TimestampMixin, Base):
    """A property showing. Replaces Order: the thing the conversation is trying to produce."""

    __tablename__ = "visits"
    __table_args__ = (
        UniqueConstraint("agent_id", "starts_at"),
        one_of("status", VISIT_STATUSES),
    )
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id"), index=True)
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id"), index=True)
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id"), index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="solicitada")
    meeting_point: Mapped[str | None] = mapped_column(String(300))
    notes: Mapped[str] = mapped_column(Text, default="")
    feedback_rating: Mapped[int | None] = mapped_column(Integer)
    feedback_text: Mapped[str | None] = mapped_column(String(1000))
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    calendar_event_id: Mapped[str | None] = mapped_column(String(300))
    reschedule_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    version: Mapped[int] = mapped_column(Integer, default=1)


class VisitStatusHistory(IdMixin, Base):
    __tablename__ = "visit_status_history"
    visit_id: Mapped[UUID] = mapped_column(ForeignKey("visits.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str] = mapped_column(String(20))
    actor: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Offer(IdMixin, TenantMixin, TimestampMixin, Base):
    """Only created by a human agent from the panel; the AI never makes or accepts offers."""

    __tablename__ = "offers"
    __table_args__ = (one_of("status", OFFER_STATUSES),)
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id"), index=True)
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id"), index=True)
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("agents.id"))
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(20), default="enviada")
    conditions: Mapped[str | None] = mapped_column(Text)
