"""Vectors for the recommender (RECOMMENDER.md). One row per piece of text and per embedding model, so the model can be
changed later by embedding everything again in the background, without touching the schema."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from .base import Base, IdMixin, TenantMixin, now, one_of

# candidate: scored by code; suggested / weak: judged by the AI above / below the bar; rejected: the AI found a
# dealbreaker or a must-have the listing lacks; dismissed: an agent said no; sent: offered to the client (phase 3);
# expired: the listing or the client's taste changed and it no longer qualifies.
MATCH_STATUSES = ("candidate", "suggested", "weak", "rejected", "dismissed", "sent", "expired")
# Messages to quiet clients (RECOMMENDER.md, phase 3). bajo_precio: a listing they looked at got cheaper; parecida: a new
# one like what they liked; recordatorio: nothing new fits, a reminder of what they saw or asked for.
OPPORTUNITY_KINDS = ("bajo_precio", "parecida", "recordatorio")
# pending: waiting for an agent (or for its hour, when automatic); queued: to be sent within a minute; sent; failed
# (the channel refused it); dismissed: an agent said no; expired: no longer true or no longer wanted.
OPPORTUNITY_STATUSES = ("pending", "queued", "sent", "failed", "dismissed", "expired")
OUTCOMES = ("respondio", "pidio_fotos", "pidio_visita", "baja", "sin_respuesta", "bloqueado")
AGENT_LABELS = ("up", "down")  # an agent's 👍 / 👎 on a suggestion
# A trained ranker (phase 5). shadow: scored and measured, not used; active: orders candidates instead of the hand
# weights; retired: replaced, or no longer better than the hand weights on newer cases.
RANKER_STATUSES = ("shadow", "active", "retired")


class Vector(UserDefinedType):
    """pgvector's `vector`, without a fixed size: rows of different models live in one column, and each model gets
    its own index on `vector::vector(N)` (see services/listing_vectors.ensure_index). Sent and read as text
    ("[0.1,0.2]"), which needs no extra driver codec."""

    cache_ok = True

    def get_col_spec(self, **kw) -> str:
        return "vector"

    def bind_processor(self, dialect):
        def process(value):
            return None if value is None else "[" + ",".join(f"{float(v):.7g}" for v in value) + "]"
        return process

    def result_processor(self, dialect, coltype):
        def process(value):
            if value is None or isinstance(value, list):
                return value
            return [float(v) for v in value.strip("[]").split(",")] if value.strip("[]") else []
        return process


class ListingEmbedding(IdMixin, TenantMixin, Base):
    """One piece of a listing ("datos", "descripcion", "comodidades", "foto:<id>") as a vector. `content_hash` tells
    when the text changed and must be embedded again. Photos themselves (phase 5) are pieces too ("imagen:<id>"), made
    by the image model: its own `model`, so they are never compared with text vectors."""

    __tablename__ = "listing_embeddings"
    __table_args__ = (
        UniqueConstraint("property_id", "chunk", "model"),
        Index("ix_listing_embeddings_tenant_model", "tenant_id", "model"),
    )
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    chunk: Mapped[str] = mapped_column(String(60))
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(80))  # e.g. "voyage-4:1024": provider model and size
    vector: Mapped[list[float]] = mapped_column(Vector)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LeadNoteEmbedding(IdMixin, TenantMixin, Base):
    """A client's taste note as a vector, embedded as a query (what they look for). Deleted with the note."""

    __tablename__ = "lead_note_embeddings"
    __table_args__ = (
        UniqueConstraint("note_id", "model"),
        Index("ix_lead_note_embeddings_tenant_model", "tenant_id", "model"),
    )
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    note_id: Mapped[UUID] = mapped_column(ForeignKey("lead_notes.id", ondelete="CASCADE"), index=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(80))
    vector: Mapped[list[float]] = mapped_column(Vector)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Match(IdMixin, TenantMixin, Base):
    """A client and a listing that may suit them (RECOMMENDER.md, steps 3 to 5): the code's score with its parts, and
    the AI judge's verdict per note once judged. Recomputed when the client's profile or the listing changes; the
    judge's verdict is kept while both versions stay the same."""

    __tablename__ = "matches"
    __table_args__ = (UniqueConstraint("lead_id", "property_id"), one_of("status", MATCH_STATUSES))
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(12), default="candidate", index=True)
    taste: Mapped[float] = mapped_column(Float, default=0.0)
    code_score: Mapped[float] = mapped_column(Float, default=0.0)
    details: Mapped[dict] = mapped_column(JSON, default=dict)  # the score's parts and the closest notes
    profile_version: Mapped[int] = mapped_column(Integer, default=0)
    listing_version: Mapped[str] = mapped_column(String(16), default="")
    judge_version: Mapped[int | None] = mapped_column(Integer)
    judge_score: Mapped[int | None] = mapped_column(Integer)
    verdicts: Mapped[list | None] = mapped_column(JSON)  # [{"note_id", "text", "category", "meets", "proof"}]
    for_client: Mapped[str | None] = mapped_column(String(300))
    for_agent: Mapped[str | None] = mapped_column(Text)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    judged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    agent_label: Mapped[str | None] = mapped_column(String(4))  # 👍 "up" (may be offered) / 👎 "down" (never)
    agent_reason: Mapped[str | None] = mapped_column(String(300))
    # The trained ranker's score (0–1, phase 5) and which version gave it; used instead of `code_score` to order
    # candidates once a ranker is active.
    rank_score: Mapped[float | None] = mapped_column(Float)
    rank_model: Mapped[int | None] = mapped_column(Integer)


class ListingMatchState(Base):
    """Which version of a listing (status, price, texts) its clients were last matched against."""

    __tablename__ = "listing_match_state"
    property_id: Mapped[UUID] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(16))
    matched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Opportunity(IdMixin, TenantMixin, Base):
    """One message for a client who went quiet: what kind, about which listing (and which one they liked before), the
    text, and what happened. Built by the system or by an agent from a match; sent by an agent or automatically."""

    __tablename__ = "opportunities"
    __table_args__ = (one_of("kind", OPPORTUNITY_KINDS), one_of("status", OPPORTUNITY_STATUSES))
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(12))
    property_id: Mapped[UUID | None] = mapped_column(ForeignKey("properties.id", ondelete="CASCADE"), index=True)
    reference_property_id: Mapped[UUID | None] = mapped_column(ForeignKey("properties.id", ondelete="SET NULL"))
    match_id: Mapped[UUID | None] = mapped_column(ForeignKey("matches.id", ondelete="SET NULL"))
    text: Mapped[str] = mapped_column(Text)
    follow_up: Mapped[str | None] = mapped_column(String(20))  # what "sí" means in the reply: ofrecer_fotos / ofrecer_visita
    facts: Mapped[dict] = mapped_column(JSON, default=dict)  # the data the text was built from
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    created_by: Mapped[str] = mapped_column(String(10), default="sistema")  # sistema | asesor
    edited: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_by: Mapped[str | None] = mapped_column(String(20))  # automatico | panel
    outcome: Mapped[str | None] = mapped_column(String(14))
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OutreachSettings(Base):
    """The agency's rules for messages to quiet clients, set in the panel (RECOMMENDER.md, phase 3)."""

    __tablename__ = "outreach_settings"
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    automatic: Mapped[bool] = mapped_column(Boolean, default=False)  # off: an agent sends each message from the panel
    silence_days: Mapped[int] = mapped_column(Integer, default=30)    # days without a client message before writing
    gap_days: Mapped[int] = mapped_column(Integer, default=30)        # at least this between two messages
    retry_days: Mapped[int] = mapped_column(Integer, default=60)      # after one with no answer
    max_unanswered: Mapped[int] = mapped_column(Integer, default=2)   # in a row: then stop, the client is "frío"
    answer_days: Mapped[int] = mapped_column(Integer, default=14)     # a reply within this counts as an answer
    start_hour: Mapped[int] = mapped_column(Integer, default=9)       # automatic messages only within these hours
    end_hour: Mapped[int] = mapped_column(Integer, default=20)
    daily_cap: Mapped[int] = mapped_column(Integer, default=30)       # automatic messages per day, all clients
    min_score: Mapped[int] = mapped_column(Integer, default=85)       # the judge's score to offer a similar listing
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class RecommendationLog(IdMixin, TenantMixin, Base):
    """What the system decided and what happened, one row per decision (RECOMMENDER.md, phase 4): a pair judged by the
    AI, or a message sent. `features` is a snapshot of everything the decision used, taken at that moment (the match
    itself changes later); `judge_input` is exactly what the judge saw, to replay it in the exam. The labels come
    later: an agent's 👍/👎 and the client's outcome. These rows are what calibration and, later, a trained ranker
    learn from."""

    __tablename__ = "recommendation_log"
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    property_id: Mapped[UUID | None] = mapped_column(ForeignKey("properties.id", ondelete="SET NULL"), index=True)
    match_id: Mapped[UUID | None] = mapped_column(ForeignKey("matches.id", ondelete="SET NULL"), index=True)
    opportunity_id: Mapped[UUID | None] = mapped_column(ForeignKey("opportunities.id", ondelete="SET NULL"),
                                                        index=True)
    stage: Mapped[str] = mapped_column(String(8))  # "judged" | "sent"
    features: Mapped[dict] = mapped_column(JSON, default=dict)
    judge_input: Mapped[dict | None] = mapped_column(JSON)
    agent_label: Mapped[str | None] = mapped_column(String(4))
    agent_reason: Mapped[str | None] = mapped_column(String(300))
    outcome: Mapped[str | None] = mapped_column(String(14))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    labeled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AiUsage(IdMixin, Base):
    """One AI call: what for, which model, its tokens and what it cost (at list prices; half for batches)."""

    __tablename__ = "ai_usage"
    purpose: Mapped[str] = mapped_column(String(20), index=True)  # chat, writer, photos, notes, judge, ...
    model: Mapped[str] = mapped_column(String(80))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float | None] = mapped_column(Float)  # None: no known price for this model
    batch: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class JudgeBatch(IdMixin, TenantMixin, Base):
    """Judgments sent at night through the Batch API (half price, back within hours): which matches, in which versions,
    so a match that changed meanwhile is not given an old verdict. The night reviewer of chats sends its batches here
    too (`purpose` "revisor": which turns)."""

    __tablename__ = "judge_batches"
    batch_id: Mapped[str] = mapped_column(String(100), unique=True)
    purpose: Mapped[str] = mapped_column(String(12), default="juez")  # juez | revisor (services/turn_review.py)
    status: Mapped[str] = mapped_column(String(12), default="in_progress")  # in_progress | ended | failed
    requests: Mapped[dict] = mapped_column(JSON)  # custom_id -> {"match_id", "profile_version", "listing_version"}
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RankerModel(IdMixin, TenantMixin, Base):
    """A ranker trained on the decision log (RECOMMENDER.md, phase 5): what it learned from, how it did on the newest
    cases it did not learn from compared with the hand weights, and the model itself. Only this process writes `blob`
    (a pickled scikit-learn model, loaded only with the same scikit-learn version)."""

    __tablename__ = "ranker_models"
    __table_args__ = (UniqueConstraint("tenant_id", "version"), one_of("status", RANKER_STATUSES))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(8), default="shadow", index=True)
    kind: Mapped[str] = mapped_column(String(20))  # lineal | arboles
    features: Mapped[list] = mapped_column(JSON)    # the input names, in order
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")  # why it is active or in the shadow, for the panel
    library: Mapped[str] = mapped_column(String(40))  # "scikit-learn 1.9.1"
    blob: Mapped[bytes] = mapped_column(LargeBinary)
    trained_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
