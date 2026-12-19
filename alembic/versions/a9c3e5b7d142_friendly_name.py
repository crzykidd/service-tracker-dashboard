"""Friendly name: service_entry.friendly_name and friendly_name_source (v0.15.0)

Revision ID: a9c3e5b7d142
Revises: d2a7f5c9e641
Create Date: 2026-12-19 09:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'a9c3e5b7d142'
down_revision: Union[str, None] = 'd2a7f5c9e641'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Two nullable columns, no foreign key (so no index) and no backfill: the field is new,
    every row starts NULL / NULL and the display falls back to `container_name`."""
    with op.batch_alter_table('service_entry') as batch_op:
        batch_op.add_column(sa.Column('friendly_name', sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column('friendly_name_source', sa.String(length=16), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('service_entry') as batch_op:
        batch_op.drop_column('friendly_name_source')
        batch_op.drop_column('friendly_name')
