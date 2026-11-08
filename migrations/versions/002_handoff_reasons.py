"""allow coordinar_visita and captacion handoff reasons"""
from alembic import op

revision = "002"
down_revision = "001"
branch_labels = None
depends_on = None

OLD = ("pide_humano", "negociacion", "reclamo", "documentacion", "no_entendido", "fuera_de_alcance")
NEW = OLD + ("coordinar_visita", "captacion")


def _replace(values: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_handoffs_reason_allowed"), "handoffs", type_="check")
    allowed = ", ".join(f"'{value}'" for value in values)
    op.create_check_constraint(op.f("ck_handoffs_reason_allowed"), "handoffs", f"reason IN ({allowed})")


def upgrade():
    _replace(NEW)


def downgrade():
    _replace(OLD)
