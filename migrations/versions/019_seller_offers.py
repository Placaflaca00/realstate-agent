"""properties offered by owners through the bot (29/10/2026): the advisor accepts or declines each one in the panel or
on Telegram, and the bot tells the owner"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "019"
down_revision = "018"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "seller_offers",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("lead_id", UUID, sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("agent_id", UUID, sa.ForeignKey("agents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("operation", sa.String(20), nullable=False),
        sa.Column("property_type", sa.String(20), nullable=True),
        sa.Column("city", sa.String(120), nullable=True),
        sa.Column("neighborhood", sa.String(120), nullable=True),
        sa.Column("bedrooms", sa.Integer(), nullable=True),
        sa.Column("area_m2", sa.Float(), nullable=True),
        sa.Column("price", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("summary", sa.String(500), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_via", sa.String(10), nullable=True),
        sa.Column("client_told_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("handoff_id", UUID, sa.ForeignKey("handoffs.id", ondelete="SET NULL"), nullable=True),
        sa.CheckConstraint("status IN ('pendiente', 'aceptada', 'rechazada')", name=op.f("ck_seller_offers_status_allowed")),
        sa.CheckConstraint("operation IN ('venta', 'alquiler')", name=op.f("ck_seller_offers_operation_allowed")),
    )
    op.create_index(op.f("ix_seller_offers_tenant_id"), "seller_offers", ["tenant_id"])
    op.create_index(op.f("ix_seller_offers_lead_id"), "seller_offers", ["lead_id"])


def downgrade():
    op.drop_table("seller_offers")
