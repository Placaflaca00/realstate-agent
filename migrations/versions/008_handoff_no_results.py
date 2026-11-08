"""allow sin_resultados handoff reason"""
from alembic import op

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None

OLD = ("pide_humano", "negociacion", "reclamo", "documentacion", "no_entendido", "fuera_de_alcance",
       "coordinar_visita", "captacion")
NEW = OLD + ("sin_resultados",)


def _replace(values: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_handoffs_reason_allowed"), "handoffs", type_="check")
    allowed = ", ".join(f"'{value}'" for value in values)
    op.create_check_constraint(op.f("ck_handoffs_reason_allowed"), "handoffs", f"reason IN ({allowed})")


def upgrade():
    _replace(NEW)


def downgrade():
    _replace(OLD)
