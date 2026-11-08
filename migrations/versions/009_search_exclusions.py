"""lead search criteria remember excluded zones and property types"""
import sqlalchemy as sa
from alembic import op

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("lead_search_criteria", sa.Column("excluded_zones", sa.JSON(), server_default="[]", nullable=False))
    op.add_column("lead_search_criteria",
                  sa.Column("excluded_property_types", sa.JSON(), server_default="[]", nullable=False))


def downgrade():
    op.drop_column("lead_search_criteria", "excluded_property_types")
    op.drop_column("lead_search_criteria", "excluded_zones")
