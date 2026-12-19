"""Possible moves: the entry_match table (v0.15.0)

Revision ID: b3e8c1a5d974
Revises: a9c3e5b7d142
Create Date: 2026-12-19 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'b3e8c1a5d974'
down_revision: Union[str, None] = 'a9c3e5b7d142'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """A new table, so nothing to backfill. Both foreign keys get their index here (Database
    Rules); the (new, old) pair is unique so a scan can upsert."""
    op.create_table(
        'entry_match',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('new_entry_id', sa.Integer(), sa.ForeignKey('service_entry.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('old_entry_id', sa.Integer(), sa.ForeignKey('service_entry.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('kind', sa.String(length=8), nullable=False),
        sa.Column('reasons', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False, server_default='open'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('resolved_at', sa.DateTime(), nullable=True),
        sa.Column('resolved_by', sa.String(length=80), nullable=True),
        sa.Column('snapshot', sa.JSON(), nullable=True),
    )
    op.create_index('ix_entry_match_new_entry_id', 'entry_match', ['new_entry_id'])
    op.create_index('ix_entry_match_old_entry_id', 'entry_match', ['old_entry_id'])
    op.create_index('ux_entry_match_pair', 'entry_match', ['new_entry_id', 'old_entry_id'], unique=True)


def downgrade() -> None:
    op.drop_index('ux_entry_match_pair', table_name='entry_match')
    op.drop_index('ix_entry_match_old_entry_id', table_name='entry_match')
    op.drop_index('ix_entry_match_new_entry_id', table_name='entry_match')
    op.drop_table('entry_match')
