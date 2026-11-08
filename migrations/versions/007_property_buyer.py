"""property buyer and closing date"""
import sqlalchemy as sa
from alembic import op

revision = '007'
down_revision = '006'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('properties', sa.Column('buyer_lead_id', sa.Uuid(), nullable=True))
    op.add_column('properties', sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(op.f('fk_properties_buyer_lead_id_leads'), 'properties', 'leads', ['buyer_lead_id'], ['id'],
                          ondelete='SET NULL')


def downgrade():
    op.drop_constraint(op.f('fk_properties_buyer_lead_id_leads'), 'properties', type_='foreignkey')
    op.drop_column('properties', 'closed_at')
    op.drop_column('properties', 'buyer_lead_id')
