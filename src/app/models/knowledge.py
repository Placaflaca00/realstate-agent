"""What the bot learns from the advisor (services/knowledge.py): the questions it handed her and her answers, and
the answers she chose to keep for the next time someone asks the same."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, IdMixin, TenantMixin, now, one_of

QUESTION_STATUSES = ("abierta", "respondida")
LEARNED_STATUSES = ("activa", "retirada")


class AgentQuestion(IdMixin, TenantMixin, Base):
    """A client's question the data did not answer, handed to the advisor on Telegram: she answers it by replying to
    the bot's message (`prompt_message_id`), and the bot passes her answer to the client."""

    __tablename__ = "agent_questions"
    __table_args__ = (one_of("status", QUESTION_STATUSES),)
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    handoff_id: Mapped[UUID | None] = mapped_column(ForeignKey("handoffs.id", ondelete="SET NULL"))
    property_id: Mapped[UUID | None] = mapped_column(ForeignKey("properties.id", ondelete="SET NULL"))
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"))
    topic: Mapped[str | None] = mapped_column(String(30))  # an agency topic ("comision"…), when not about a listing
    question: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(12), default="abierta")
    prompt_chat: Mapped[str | None] = mapped_column(String(64))
    prompt_message_id: Mapped[int | None] = mapped_column(Integer)
    answer: Mapped[str | None] = mapped_column(String(2000))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LearnedAnswer(IdMixin, TenantMixin, Base):
    """An answer the advisor kept: for a project's (or a listing's) questions, or for an agency topic."""

    __tablename__ = "learned_answers"
    __table_args__ = (one_of("status", LEARNED_STATUSES),)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    property_id: Mapped[UUID | None] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    topic: Mapped[str | None] = mapped_column(String(30))
    question: Mapped[str] = mapped_column(String(500))
    answer: Mapped[str] = mapped_column(String(2000))
    status: Mapped[str] = mapped_column(String(10), default="activa")
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    question_id: Mapped[UUID | None] = mapped_column(ForeignKey("agent_questions.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
