"""member_sync_records.file_modified_at

Revision ID: b7e3c19d5f20
Revises: a4c9e17b3d52
Create Date: 2026-10-31 20:00:00.000000

When the applied membership file was downloaded, as the browser reported it.
Tells apart two files with the same date in the name. NULL on every existing
record.

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b7e3c19d5f20'
down_revision = 'a4c9e17b3d52'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('member_sync_records',
                  sa.Column('file_modified_at', sa.DateTime(), nullable=True))


def downgrade():
    with op.batch_alter_table('member_sync_records') as batch_op:
        batch_op.drop_column('file_modified_at')
