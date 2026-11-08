"""learn (RECOMMENDER.md, phase 5): the trained ranker's score on each match, and the rankers trained on the decision
log. Photo vectors and "clients like you" need no new table: photos are pieces of `listing_embeddings` with the image
model's name, and the similar clients are computed from the notes' vectors and the signals."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "017"
down_revision = "016"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.add_column("matches", sa.Column("rank_score", sa.Float(), nullable=True))
    op.add_column("matches", sa.Column("rank_model", sa.Integer(), nullable=True))
    op.create_table(
        "ranker_models",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("features", sa.JSON(), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("library", sa.String(40), nullable=False),
        sa.Column("blob", sa.LargeBinary(), nullable=False),
        sa.Column("trained_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "version", name=op.f("uq_ranker_models_tenant_id_version")),
        sa.CheckConstraint("status IN ('shadow', 'active', 'retired')", name=op.f("ck_ranker_models_status_allowed")),
    )
    op.create_index(op.f("ix_ranker_models_tenant_id"), "ranker_models", ["tenant_id"])
    op.create_index(op.f("ix_ranker_models_status"), "ranker_models", ["status"])


def downgrade():
    op.drop_table("ranker_models")
    op.drop_column("matches", "rank_model")
    op.drop_column("matches", "rank_score")
