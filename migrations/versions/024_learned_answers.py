"""What the bot learns from the advisor (08/11/2026, services/knowledge.py): the questions it hands her on Telegram
with her answers, and the answers she keeps for the next time someone asks the same"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "024"
down_revision = "023"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "agent_questions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("handoff_id", UUID, sa.ForeignKey("handoffs.id", ondelete="SET NULL")),
        sa.Column("property_id", UUID, sa.ForeignKey("properties.id", ondelete="SET NULL")),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="SET NULL")),
        sa.Column("topic", sa.String(30)),
        sa.Column("question", sa.String(500), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("prompt_chat", sa.String(64)),
        sa.Column("prompt_message_id", sa.Integer()),
        sa.Column("answer", sa.String(2000)),
        sa.Column("answered_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('abierta', 'respondida')", name=op.f("ck_agent_questions_status_allowed")),
    )
    for column in ("tenant_id", "lead_id"):
        op.create_index(op.f(f"ix_agent_questions_{column}"), "agent_questions", [column])
    op.create_table(
        "learned_answers",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE")),
        sa.Column("property_id", UUID, sa.ForeignKey("properties.id", ondelete="CASCADE")),
        sa.Column("topic", sa.String(30)),
        sa.Column("question", sa.String(500), nullable=False),
        sa.Column("answer", sa.String(2000), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("agent_id", UUID, sa.ForeignKey("agents.id", ondelete="SET NULL")),
        sa.Column("question_id", UUID, sa.ForeignKey("agent_questions.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('activa', 'retirada')", name=op.f("ck_learned_answers_status_allowed")),
    )
    for column in ("tenant_id", "project_id", "property_id"):
        op.create_index(op.f(f"ix_learned_answers_{column}"), "learned_answers", [column])


def downgrade():
    op.drop_table("learned_answers")
    op.drop_table("agent_questions")
