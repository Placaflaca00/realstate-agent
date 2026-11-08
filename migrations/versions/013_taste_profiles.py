"""taste profiles (RECOMMENDER.md, phase 1): notes about what each client likes, what they did with each listing, and the
note taker's bookkeeping. Replaces the unused lead_preferences table."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
CATEGORIES = ("imprescindible", "importante", "le_gusta", "no_le_gusta", "excluyente", "contexto")
TOPICS = ("operacion", "tipo", "zona", "cercania", "presupuesto", "ambientes", "exterior", "vista", "edificio", "estilo",
          "terminaciones", "proposito", "plazos", "financiacion", "familia", "mascotas", "otro")
SIGNALS = ("mostrada", "detalle", "fotos", "pregunta", "parecidas", "visita", "descartada", "web", "foto_cliente")


def _one_of(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade():
    op.drop_table("lead_preferences")  # never written: the notes below replace it
    op.create_table(
        "lead_notes",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("category", sa.String(20), nullable=False),
        sa.Column("topic", sa.String(20), nullable=False),
        sa.Column("text", sa.String(300), nullable=False),
        sa.Column("quote", sa.String(400), nullable=True),
        sa.Column("message_id", UUID, sa.ForeignKey("inbound_messages.id", ondelete="SET NULL"), nullable=True),
        sa.Column("origin", sa.String(12), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("replaced_by_id", UUID, sa.ForeignKey("lead_notes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("times_confirmed", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_one_of("category", CATEGORIES), name=op.f("ck_lead_notes_category_allowed")),
        sa.CheckConstraint(_one_of("topic", TOPICS), name=op.f("ck_lead_notes_topic_allowed")),
        sa.CheckConstraint(_one_of("origin", ("dijo", "deducido", "asesor")), name=op.f("ck_lead_notes_origin_allowed")),
        sa.CheckConstraint(_one_of("status", ("activa", "reemplazada", "quitada")),
                           name=op.f("ck_lead_notes_status_allowed")),
    )
    op.create_index(op.f("ix_lead_notes_lead_id"), "lead_notes", ["lead_id"])
    op.create_index(op.f("ix_lead_notes_status"), "lead_notes", ["status"])
    op.create_table(
        "lead_signals",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("property_id", UUID, sa.ForeignKey("properties.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("detail", sa.String(300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_one_of("kind", SIGNALS), name=op.f("ck_lead_signals_kind_allowed")),
    )
    op.create_index(op.f("ix_lead_signals_lead_id"), "lead_signals", ["lead_id"])
    op.create_index(op.f("ix_lead_signals_property_id"), "lead_signals", ["property_id"])
    op.create_table(
        "lead_profiles",
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("processed_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes_since_reflection", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(80), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("lead_profiles")
    op.drop_table("lead_signals")
    op.drop_table("lead_notes")
    op.create_table(
        "lead_preferences",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("value", sa.String(160), nullable=False),
        sa.Column("sentiment", sa.String(20), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("evidence", sa.String(240), nullable=True),
        sa.Column("last_confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("lead_id", "kind", "value", name=op.f("uq_lead_preferences_lead_id_kind_value")),
    )
    op.create_index(op.f("ix_lead_preferences_lead_id"), "lead_preferences", ["lead_id"])
