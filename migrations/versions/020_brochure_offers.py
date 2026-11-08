"""Captaciones, brochure mode (07/11/2026): a developer or owner sends a project's brochure and/or price list in PDF;
the bot reads what it is and files it for the advisor, with the PDFs"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "020"
down_revision = "019"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.add_column("seller_offers", sa.Column("kind", sa.String(12), nullable=False, server_default="propiedad"))
    op.add_column("seller_offers", sa.Column("project", sa.String(160), nullable=True))
    op.add_column("seller_offers", sa.Column("asked_for", sa.String(12), nullable=True))
    op.add_column("seller_offers", sa.Column("has_none", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_check_constraint(op.f("ck_seller_offers_kind_allowed"), "seller_offers", "kind IN ('propiedad', 'brochure')")
    op.create_table(
        "offer_documents",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("offer_id", UUID, sa.ForeignKey("seller_offers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("telegram_file_id", sa.String(255), nullable=True),
        sa.Column("stored_as", sa.String(80), nullable=True),
        sa.Column("reading", sa.JSON(), nullable=False),
        sa.Column("read_by", sa.String(10), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('brochure', 'lista_precios', 'brochure_con_precios', 'sin_leer')",
                           name=op.f("ck_offer_documents_kind_allowed")),
    )
    op.create_index(op.f("ix_offer_documents_tenant_id"), "offer_documents", ["tenant_id"])
    op.create_index(op.f("ix_offer_documents_offer_id"), "offer_documents", ["offer_id"])


def downgrade():
    op.drop_table("offer_documents")
    op.drop_constraint(op.f("ck_seller_offers_kind_allowed"), "seller_offers", type_="check")
    for column in ("has_none", "asked_for", "project", "kind"):
        op.drop_column("seller_offers", column)
