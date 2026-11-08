"""projects sold by units (the agency's official listings, 28/10/2026): a project, one listing per typology, and the
units of each typology with their floor, size, price, payment and status; price history per unit"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "018"
down_revision = "017"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "projects",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("developer", sa.String(160), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("payment_plan", sa.JSON(), nullable=False),
        sa.Column("conditions", sa.JSON(), nullable=False),
        sa.Column("extras", sa.JSON(), nullable=False),
        sa.Column("price_list", sa.String(200), nullable=True),
        sa.Column("price_valid_until", sa.Date(), nullable=True),
        sa.Column("construction", sa.String(300), nullable=True),
        sa.Column("agent_notes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name=op.f("uq_projects_tenant_id_name")),
    )
    op.create_index(op.f("ix_projects_tenant_id"), "projects", ["tenant_id"])
    op.add_column("properties", sa.Column("project_id", UUID, sa.ForeignKey(
        "projects.id", ondelete="SET NULL", name=op.f("fk_properties_project_id_projects")), nullable=True))
    op.add_column("properties", sa.Column("typology", sa.String(80), nullable=True))
    op.create_index(op.f("ix_properties_project_id"), "properties", ["project_id"])
    op.create_table(
        "property_units",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("property_id", UUID, sa.ForeignKey("properties.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("floor", sa.Integer(), nullable=True),
        sa.Column("area_m2", sa.Float(), nullable=True),
        sa.Column("terrace_m2", sa.Float(), nullable=True),
        sa.Column("total_m2", sa.Float(), nullable=True),
        sa.Column("orientation", sa.String(120), nullable=True),
        sa.Column("price", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("payment", sa.JSON(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("property_id", "code", name=op.f("uq_property_units_property_id_code")),
        sa.CheckConstraint("status IN ('disponible', 'reservada', 'vendida')",
                           name=op.f("ck_property_units_status_allowed")),
    )
    op.create_index(op.f("ix_property_units_property_id"), "property_units", ["property_id"])
    op.add_column("property_price_history", sa.Column("unit_code", sa.String(20), nullable=True))


def downgrade():
    op.drop_column("property_price_history", "unit_code")
    op.drop_table("property_units")
    op.drop_index(op.f("ix_properties_project_id"), "properties")
    op.drop_column("properties", "typology")
    op.drop_column("properties", "project_id")
    op.drop_table("projects")
