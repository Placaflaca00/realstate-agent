"""recommender base: pgvector, listing vectors, listing photo descriptions, the client's answer about recommendations

pgvector must be installed on the server (brew install pgvector / the Docker image) and, outside Docker, enabled once
by a superuser: psql -U postgres -d realestate -c "CREATE EXTENSION vector" (same for realestate_test)."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.types import UserDefinedType

revision = "012"
down_revision = "011"
branch_labels = None
depends_on = None


class _Vector(UserDefinedType):
    cache_ok = True

    def get_col_spec(self, **kw):
        return "vector"


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "listing_embeddings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("property_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("properties.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("chunk", sa.String(60), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("vector", _Vector(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("property_id", "chunk", "model", name=op.f("uq_listing_embeddings_property_id_chunk_model")),
    )
    op.create_index(op.f("ix_listing_embeddings_tenant_id"), "listing_embeddings", ["tenant_id"])
    op.create_index(op.f("ix_listing_embeddings_property_id"), "listing_embeddings", ["property_id"])
    op.create_index("ix_listing_embeddings_tenant_model", "listing_embeddings", ["tenant_id", "model"])
    op.add_column("property_media", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("property_media", sa.Column("description_model", sa.String(80), nullable=True))
    op.add_column("leads", sa.Column("consent_asked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("leads", sa.Column("consent_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("leads", sa.Column("consent_evidence", sa.String(300), nullable=True))


def downgrade():
    op.drop_column("leads", "consent_evidence")
    op.drop_column("leads", "consent_at")
    op.drop_column("leads", "consent_asked_at")
    op.drop_column("property_media", "description_model")
    op.drop_column("property_media", "description")
    op.drop_table("listing_embeddings")  # its per-model vector indexes go with it
