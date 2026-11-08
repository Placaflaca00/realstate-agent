"""messages to quiet clients (RECOMMENDER.md, phase 3): opportunities, the agency's rules, and each client's mode"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
KINDS = ("bajo_precio", "parecida", "recordatorio")
STATUSES = ("pending", "queued", "sent", "failed", "dismissed", "expired")


def _one_of(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade():
    op.create_table(
        "opportunities",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("property_id", UUID, sa.ForeignKey("properties.id", ondelete="CASCADE"), nullable=True),
        sa.Column("reference_property_id", UUID, sa.ForeignKey("properties.id", ondelete="SET NULL"), nullable=True),
        sa.Column("match_id", UUID, sa.ForeignKey("matches.id", ondelete="SET NULL"), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("follow_up", sa.String(20), nullable=True),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("created_by", sa.String(10), nullable=False),
        sa.Column("edited", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_by", sa.String(20), nullable=True),
        sa.Column("outcome", sa.String(14), nullable=True),
        sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(_one_of("kind", KINDS), name=op.f("ck_opportunities_kind_allowed")),
        sa.CheckConstraint(_one_of("status", STATUSES), name=op.f("ck_opportunities_status_allowed")),
    )
    for column in ("tenant_id", "lead_id", "property_id", "status"):
        op.create_index(op.f(f"ix_opportunities_{column}"), "opportunities", [column])
    op.create_table(
        "outreach_settings",
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("automatic", sa.Boolean(), nullable=False),
        sa.Column("silence_days", sa.Integer(), nullable=False),
        sa.Column("gap_days", sa.Integer(), nullable=False),
        sa.Column("retry_days", sa.Integer(), nullable=False),
        sa.Column("max_unanswered", sa.Integer(), nullable=False),
        sa.Column("answer_days", sa.Integer(), nullable=False),
        sa.Column("start_hour", sa.Integer(), nullable=False),
        sa.Column("end_hour", sa.Integer(), nullable=False),
        sa.Column("daily_cap", sa.Integer(), nullable=False),
        sa.Column("min_score", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("leads", sa.Column("outreach_mode", sa.String(12), nullable=False, server_default="agencia"))
    op.add_column("leads", sa.Column("outreach_cold_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(op.f("ck_leads_outreach_mode_allowed"), "leads",
                               _one_of("outreach_mode", ("agencia", "automatico", "manual")))


def downgrade():
    op.drop_constraint(op.f("ck_leads_outreach_mode_allowed"), "leads", type_="check")
    op.drop_column("leads", "outreach_cold_at")
    op.drop_column("leads", "outreach_mode")
    op.drop_table("outreach_settings")
    op.drop_table("opportunities")
