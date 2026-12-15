"""Building photos (08/11/2026, services/photo_sets.py): a building's photos are kept once, on its project, instead of a
copy in each typology; each photo has its sets (fachada, piscina, plano…), a ⭐ for the main ones and a hide switch,
and the panel records when the advisor checked them. scripts/split_building_photos.py moves the loaded ones."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "025"
down_revision = "024"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.alter_column("property_media", "property_id", nullable=True)
    op.add_column("property_media", sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE")))
    op.create_index(op.f("ix_property_media_project_id"), "property_media", ["project_id"])
    op.create_check_constraint(op.f("ck_property_media_one_owner"), "property_media",
                               "(property_id IS NULL) <> (project_id IS NULL)")
    op.add_column("property_media", sa.Column("tags", sa.JSON(), nullable=False, server_default="[]"))
    op.add_column("property_media", sa.Column("featured", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("property_media", sa.Column("hidden", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("projects", sa.Column("photos_reviewed_at", sa.DateTime(timezone=True)))
    op.add_column("properties", sa.Column("photos_reviewed_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("properties", "photos_reviewed_at")
    op.drop_column("projects", "photos_reviewed_at")
    op.drop_column("property_media", "hidden")
    op.drop_column("property_media", "featured")
    op.drop_column("property_media", "tags")
    op.drop_constraint(op.f("ck_property_media_one_owner"), "property_media", type_="check")
    op.drop_index(op.f("ix_property_media_project_id"), "property_media")
    op.drop_column("property_media", "project_id")
    op.execute("DELETE FROM property_media WHERE property_id IS NULL")
    op.alter_column("property_media", "property_id", nullable=False)
