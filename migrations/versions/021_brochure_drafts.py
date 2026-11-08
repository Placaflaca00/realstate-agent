"""Captaciones, brochure mode step 2 (08/11/2026): the project a brochure presents, drafted by the code and the AI
(services/project_draft.py), completed by asking the sender, and loaded and published when the advisor accepts it"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "021"
down_revision = "020"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.add_column("seller_offers", sa.Column("draft", sa.JSON(), nullable=True))
    op.add_column("seller_offers", sa.Column("draft_status", sa.String(12), nullable=True))
    op.add_column("seller_offers", sa.Column("draft_updated_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("seller_offers", sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="SET NULL"),
                                             nullable=True))
    op.create_check_constraint(
        op.f("ck_seller_offers_draft_status_allowed"), "seller_offers",
        "draft_status IS NULL OR draft_status IN ('leyendo', 'preguntando', 'lista', 'cargada', 'fallo')")
    op.create_index("ix_seller_offers_draft_status", "seller_offers", ["draft_status"])


def downgrade():
    op.drop_index("ix_seller_offers_draft_status", table_name="seller_offers")
    op.drop_constraint(op.f("ck_seller_offers_draft_status_allowed"), "seller_offers", type_="check")
    for column in ("project_id", "draft_updated_at", "draft_status", "draft"):
        op.drop_column("seller_offers", column)
