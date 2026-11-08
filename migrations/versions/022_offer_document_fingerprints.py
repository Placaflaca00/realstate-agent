"""Captaciones, brochure mode step 2 (08/11/2026): each kept PDF's fingerprint (SHA-256 of the file), so the same
files sent again are not read again (services/project_update.py, `earlier_reading`)"""
import sqlalchemy as sa
from alembic import op

revision = "022"
down_revision = "021"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("offer_documents", sa.Column("sha256", sa.String(64), nullable=True))
    op.create_index("ix_offer_documents_tenant_sha256", "offer_documents", ["tenant_id", "sha256"])


def downgrade():
    op.drop_index("ix_offer_documents_tenant_sha256", table_name="offer_documents")
    op.drop_column("offer_documents", "sha256")
