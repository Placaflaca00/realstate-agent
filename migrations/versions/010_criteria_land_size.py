"""lead search criteria remember a minimum land size"""
import sqlalchemy as sa
from alembic import op

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("lead_search_criteria", sa.Column("min_land_area_m2", sa.Float(), nullable=True))


def downgrade():
    op.drop_column("lead_search_criteria", "min_land_area_m2")
