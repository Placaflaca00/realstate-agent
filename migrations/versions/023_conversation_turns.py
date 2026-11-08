"""Quality (08/11/2026): every chat turn kept with the problems the code saw in it and the night reviewer's verdict
(services/quality.py, services/turn_review.py); the reviewer's batches go in judge_batches with their purpose"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "023"
down_revision = "022"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "conversation_turns",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("conversation", sa.String(200), nullable=False),
        sa.Column("client_text", sa.String(4000), nullable=False),
        sa.Column("reply", sa.String(4000), nullable=False),
        sa.Column("intent", sa.String(32)),
        sa.Column("plan", sa.String(40), nullable=False),
        sa.Column("written", sa.String(300), nullable=False),
        sa.Column("signals", sa.JSON(), nullable=False),
        sa.Column("resolved", sa.JSON(), nullable=False),
        sa.Column("seconds", sa.Float(), nullable=False),
        sa.Column("review", sa.JSON()),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    for column in ("tenant_id", "lead_id", "conversation"):
        op.create_index(op.f(f"ix_conversation_turns_{column}"), "conversation_turns", [column])
    op.create_index("ix_conversation_turns_tenant_created", "conversation_turns", ["tenant_id", "created_at"])
    op.add_column("judge_batches", sa.Column("purpose", sa.String(12), nullable=False, server_default="juez"))


def downgrade():
    op.drop_column("judge_batches", "purpose")
    op.drop_table("conversation_turns")  # its indexes go with it
