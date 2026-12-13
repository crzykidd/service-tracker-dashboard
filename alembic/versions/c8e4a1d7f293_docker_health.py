"""Docker healthcheck on the Container check: service_entry.docker_health, health_check.use_docker_health

Revision ID: c8e4a1d7f293
Revises: b5d9a3f1c7e2
Create Date: 2026-12-13 09:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c8e4a1d7f293'
down_revision: Union[str, None] = 'b5d9a3f1c7e2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """The notifier's last-reported Docker health (NULL = never reported) and the per-check
    switch (true for every existing check: the Container check follows the healthcheck by
    default). Plain columns, no foreign keys, so no index."""
    with op.batch_alter_table('service_entry') as batch_op:
        batch_op.add_column(sa.Column('docker_health', sa.String(length=16), nullable=True))
    with op.batch_alter_table('health_check') as batch_op:
        batch_op.add_column(sa.Column('use_docker_health', sa.Boolean(), server_default=sa.true(), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table('health_check') as batch_op:
        batch_op.drop_column('use_docker_health')
    with op.batch_alter_table('service_entry') as batch_op:
        batch_op.drop_column('docker_health')
