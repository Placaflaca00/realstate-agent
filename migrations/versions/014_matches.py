"""matches (RECOMMENDER.md, phase 2): client notes as vectors, client-listing pairs with the code's score and the AI
judge's verdict, and which version of each listing and profile was last matched"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.types import UserDefinedType

revision = "014"
down_revision = "013"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
STATUSES = ("candidate", "suggested", "weak", "rejected", "dismissed", "sent", "expired")


class _Vector(UserDefinedType):
    cache_ok = True

    def get_col_spec(self, **kw):
        return "vector"


def upgrade():
    op.create_table(
        "lead_note_embeddings",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("note_id", UUID, sa.ForeignKey("lead_notes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("vector", _Vector(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("note_id", "model", name=op.f("uq_lead_note_embeddings_note_id_model")),
    )
    op.create_index(op.f("ix_lead_note_embeddings_tenant_id"), "lead_note_embeddings", ["tenant_id"])
    op.create_index(op.f("ix_lead_note_embeddings_lead_id"), "lead_note_embeddings", ["lead_id"])
    op.create_index(op.f("ix_lead_note_embeddings_note_id"), "lead_note_embeddings", ["note_id"])
    op.create_index("ix_lead_note_embeddings_tenant_model", "lead_note_embeddings", ["tenant_id", "model"])
    op.create_table(
        "matches",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("property_id", UUID, sa.ForeignKey("properties.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("taste", sa.Float(), nullable=False),
        sa.Column("code_score", sa.Float(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        sa.Column("listing_version", sa.String(16), nullable=False),
        sa.Column("judge_version", sa.Integer(), nullable=True),
        sa.Column("judge_score", sa.Integer(), nullable=True),
        sa.Column("verdicts", sa.JSON(), nullable=True),
        sa.Column("for_client", sa.String(300), nullable=True),
        sa.Column("for_agent", sa.Text(), nullable=True),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("judged_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("lead_id", "property_id", name=op.f("uq_matches_lead_id_property_id")),
        sa.CheckConstraint(f"status IN ({', '.join(repr(s) for s in STATUSES)})", name=op.f("ck_matches_status_allowed")),
    )
    op.create_index(op.f("ix_matches_tenant_id"), "matches", ["tenant_id"])
    op.create_index(op.f("ix_matches_lead_id"), "matches", ["lead_id"])
    op.create_index(op.f("ix_matches_property_id"), "matches", ["property_id"])
    op.create_index(op.f("ix_matches_status"), "matches", ["status"])
    op.create_table(
        "listing_match_state",
        sa.Column("property_id", UUID, sa.ForeignKey("properties.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("fingerprint", sa.String(16), nullable=False),
        sa.Column("matched_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("lead_profiles", sa.Column("matched_version", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("lead_profiles", "matched_version")
    op.drop_table("listing_match_state")
    op.drop_table("matches")
    op.drop_table("lead_note_embeddings")  # its per-model vector indexes go with it
