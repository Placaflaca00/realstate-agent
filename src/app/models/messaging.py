"""Channel and reliability tables, carried over almost unchanged from the ice cream backend."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, IdMixin, TenantMixin, now, one_of

HANDOFF_REASONS = ("pide_humano", "negociacion", "reclamo", "documentacion", "no_entendido", "fuera_de_alcance",
                   "coordinar_visita", "captacion", "sin_resultados")


class InboundMessage(IdMixin, TenantMixin, Base):
    __tablename__ = "inbound_messages"
    __table_args__ = (UniqueConstraint("provider", "provider_message_id"),)
    lead_id: Mapped[UUID | None] = mapped_column(ForeignKey("leads.id"), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    provider_message_id: Mapped[str] = mapped_column(String(200))
    conversation: Mapped[str] = mapped_column(String(200), index=True)
    text: Mapped[str] = mapped_column(String(4000), default="")
    media_url: Mapped[str | None] = mapped_column(String(1000))
    latitude: Mapped[float | None]
    longitude: Mapped[float | None]
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ConversationTurn(IdMixin, TenantMixin, Base):
    """One turn of a chat, kept for the quality report (services/quality.py): what the client wrote, what the bot
    answered and how it decided, the problems the code saw in it at once, and the night reviewer's verdict
    (services/turn_review.py)."""

    __tablename__ = "conversation_turns"
    __table_args__ = (Index("ix_conversation_turns_tenant_created", "tenant_id", "created_at"),)
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(32))
    conversation: Mapped[str] = mapped_column(String(200), index=True)
    client_text: Mapped[str] = mapped_column(String(4000), default="")  # empty: the bot wrote on its own (an event)
    reply: Mapped[str] = mapped_column(String(4000), default="")
    intent: Mapped[str | None] = mapped_column(String(32))
    plan: Mapped[str] = mapped_column(String(40), default="")     # which reply the code chose ("resultados"…)
    written: Mapped[str] = mapped_column(String(300), default="")  # "ia", or "plantilla[: why]"
    signals: Mapped[list] = mapped_column(JSON, default=list)      # what the code saw go wrong (quality.SIGNALS)
    resolved: Mapped[list] = mapped_column(JSON, default=list)     # those the advisor marked fixed
    seconds: Mapped[float] = mapped_column(Float, default=0)
    review: Mapped[dict | None] = mapped_column(JSON)  # the night reviewer: {"veredicto", "categoria", "motivo", "modelo"}
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class OutboundMessage(IdMixin, Base):
    __tablename__ = "outbound_messages"
    tenant_id: Mapped[UUID | None] = mapped_column(ForeignKey("tenants.id"))
    lead_id: Mapped[UUID | None] = mapped_column(ForeignKey("leads.id"), index=True)
    channel: Mapped[str] = mapped_column(String(32))
    recipient: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(String(4000))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ChannelStatusEvent(IdMixin, Base):
    __tablename__ = "channel_status_events"
    provider: Mapped[str] = mapped_column(String(32))
    provider_message_id: Mapped[str] = mapped_column(String(200))
    recipient: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(32))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Handoff(IdMixin, TenantMixin, Base):
    """The AI hands the conversation to a human agent. Replaces EscalationRecord."""

    __tablename__ = "handoffs"
    __table_args__ = (one_of("reason", HANDOFF_REASONS),)
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id"), index=True)
    property_id: Mapped[UUID | None] = mapped_column(ForeignKey("properties.id"))
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id"))
    reason: Mapped[str] = mapped_column(String(24))
    summary: Mapped[str] = mapped_column(String(2000))
    status: Mapped[str] = mapped_column(String(20), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IdempotencyKey(IdMixin, TenantMixin, Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("tenant_id", "key"),)
    key: Mapped[str] = mapped_column(String(200))
    fingerprint: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class OutboxEvent(IdMixin, Base):
    __tablename__ = "outbox_events"
    event_type: Mapped[str] = mapped_column(String(100))
    aggregate_id: Mapped[UUID]
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
