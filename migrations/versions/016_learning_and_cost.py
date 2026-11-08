"""measure and learn (RECOMMENDER.md, phase 4): every decision with a snapshot and its labels, agents' 👍/👎 on matches,
what each AI call cost, and the judgments sent at night through the Batch API"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "016"
down_revision = "015"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.add_column("matches", sa.Column("agent_label", sa.String(4), nullable=True))
    op.add_column("matches", sa.Column("agent_reason", sa.String(300), nullable=True))
    op.create_table(
        "recommendation_log",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("property_id", UUID, sa.ForeignKey("properties.id", ondelete="SET NULL"), nullable=True),
        sa.Column("match_id", UUID, sa.ForeignKey("matches.id", ondelete="SET NULL"), nullable=True),
        sa.Column("opportunity_id", UUID, sa.ForeignKey("opportunities.id", ondelete="SET NULL"), nullable=True),
        sa.Column("stage", sa.String(8), nullable=False),
        sa.Column("features", sa.JSON(), nullable=False),
        sa.Column("judge_input", sa.JSON(), nullable=True),
        sa.Column("agent_label", sa.String(4), nullable=True),
        sa.Column("agent_reason", sa.String(300), nullable=True),
        sa.Column("outcome", sa.String(14), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("labeled_at", sa.DateTime(timezone=True), nullable=True),
    )
    for column in ("tenant_id", "lead_id", "property_id", "match_id", "opportunity_id"):
        op.create_index(op.f(f"ix_recommendation_log_{column}"), "recommendation_log", [column])
    op.create_table(
        "ai_usage",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_read_tokens", sa.Integer(), nullable=False),
        sa.Column("cache_write_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("batch", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(op.f("ix_ai_usage_purpose"), "ai_usage", ["purpose"])
    op.create_index(op.f("ix_ai_usage_created_at"), "ai_usage", ["created_at"])
    op.create_table(
        "judge_batches",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("batch_id", sa.String(100), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("requests", sa.JSON(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("batch_id", name=op.f("uq_judge_batches_batch_id")),
    )
    op.create_index(op.f("ix_judge_batches_tenant_id"), "judge_batches", ["tenant_id"])


def downgrade():
    op.drop_table("judge_batches")
    op.drop_table("ai_usage")
    op.drop_table("recommendation_log")
    op.drop_column("matches", "agent_reason")
    op.drop_column("matches", "agent_label")
