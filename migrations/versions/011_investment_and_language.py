"""listings en pozo (stage + delivery month), the client's language, and searches for investors and monoambientes"""
import sqlalchemy as sa
from alembic import op

revision = "011"
down_revision = "010"
branch_labels = None
depends_on = None

OLD_INTENTS = ("comprar", "alquilar", "vender", "poner_en_alquiler", "tasar", "desconocido")
NEW_INTENTS = ("comprar", "alquilar", "invertir", "vender", "poner_en_alquiler", "tasar", "desconocido")


def _intents(values: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_leads_intent_allowed"), "leads", type_="check")
    allowed = ", ".join(f"'{value}'" for value in values)
    op.create_check_constraint(op.f("ck_leads_intent_allowed"), "leads", f"intent IN ({allowed})")


def upgrade():
    op.add_column("properties", sa.Column("stage", sa.String(20), nullable=False, server_default="terminada"))
    op.add_column("properties", sa.Column("delivery_date", sa.Date(), nullable=True))
    op.create_check_constraint(op.f("ck_properties_stage_allowed"), "properties", "stage IN ('terminada', 'en_pozo')")
    op.add_column("leads", sa.Column("language", sa.String(2), nullable=False, server_default="es"))
    op.add_column("lead_search_criteria", sa.Column("max_bedrooms", sa.Integer(), nullable=True))
    op.add_column("lead_search_criteria", sa.Column("stage", sa.String(20), nullable=True))
    _intents(NEW_INTENTS)


def downgrade():
    op.execute("UPDATE leads SET intent = 'comprar' WHERE intent = 'invertir'")
    _intents(OLD_INTENTS)
    op.drop_column("lead_search_criteria", "stage")
    op.drop_column("lead_search_criteria", "max_bedrooms")
    op.drop_column("leads", "language")
    op.drop_constraint(op.f("ck_properties_stage_allowed"), "properties", type_="check")
    op.drop_column("properties", "delivery_date")
    op.drop_column("properties", "stage")
