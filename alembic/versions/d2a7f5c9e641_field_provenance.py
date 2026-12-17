"""Per-field provenance: <field>_source columns on service_entry and health_check (v0.15.0)

Revision ID: d2a7f5c9e641
Revises: c8e4a1d7f293
Create Date: 2026-12-17 12:00:00.000000

"""
import re
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'd2a7f5c9e641'
down_revision: Union[str, None] = 'c8e4a1d7f293'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UI_EDIT = 'ui_edit'
EXPLICIT_LABEL = 'explicit_label'

ENTRY_COLUMNS = (
    'image_icon_source', 'group_source', 'sort_priority_source', 'description_source',
    'image_repo_url_source', 'image_update_policy_source', 'image_update_scope_source',
    'image_tag_pattern_source',
)
CHECK_COLUMNS = ('enabled_source', 'settings_source')

_ICON_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def _derived_icon(name):
    """The `<name>.svg` register derives from the image name (a copy of
    image_utils.safe_icon_filename: a migration must not import app code)."""
    if not isinstance(name, str):
        return None
    name = name.strip().lower()
    if name.endswith('.svg'):
        name = name[:-4]
    if not name or len(name) + 4 > 100 or '..' in name or not _ICON_RE.match(name):
        return None
    return f'{name}.svg'


def upgrade() -> None:
    """Nullable plain String(16) columns (no foreign keys, so no index), then a backfill so
    nothing the operator already set loses protection (docs/design/2026-11-22 section 3.2)."""
    with op.batch_alter_table('service_entry') as batch_op:
        for col in ENTRY_COLUMNS:
            batch_op.add_column(sa.Column(col, sa.String(length=16), nullable=True))
    with op.batch_alter_table('health_check') as batch_op:
        for col in CHECK_COLUMNS:
            batch_op.add_column(sa.Column(col, sa.String(length=16), nullable=True))

    bind = op.get_bind()

    # description / repo link: register never wrote them, so any value is the operator's.
    bind.execute(sa.text(
        "UPDATE service_entry SET description_source = :ui WHERE description IS NOT NULL AND description != ''"),
        {'ui': UI_EDIT})
    bind.execute(sa.text(
        "UPDATE service_entry SET image_repo_url_source = :ui "
        "WHERE image_repo_url IS NOT NULL AND image_repo_url != ''"), {'ui': UI_EDIT})
    # image update settings: register never wrote them either.
    bind.execute(sa.text(
        "UPDATE service_entry SET image_update_policy_source = :ui "
        "WHERE image_update_policy IS NOT NULL AND image_update_policy != 'auto'"), {'ui': UI_EDIT})
    bind.execute(sa.text(
        "UPDATE service_entry SET image_update_scope_source = :ui WHERE image_update_scope IS NOT NULL"),
        {'ui': UI_EDIT})
    bind.execute(sa.text(
        "UPDATE service_entry SET image_tag_pattern_source = :ui WHERE image_tag_pattern IS NOT NULL"),
        {'ui': UI_EDIT})

    # group / sort / icon: Docker rows can tell a label from an operator choice, the rest cannot.
    rows = bind.execute(sa.text(
        "SELECT e.id, e.source, e.container_name, e.image_name, e.image_icon, e.group_id, "
        "e.sort_priority, e.notifier_reported_group_name, e.notifier_reported_sort_priority, "
        "g.group_name FROM service_entry e LEFT JOIN \"group\" g ON g.id = e.group_id")).fetchall()
    for (eid, source, cname, image_name, icon, group_id, sort_priority,
         rep_group, rep_sort, group_name) in rows:
        docker = (source or 'notifier') == 'notifier'
        values = {}
        if group_id is not None:
            if docker and rep_group is not None and group_name == rep_group:
                values['group_source'] = EXPLICIT_LABEL
            else:
                values['group_source'] = UI_EDIT
        if sort_priority is not None:
            if docker and rep_sort is not None and sort_priority == rep_sort:
                values['sort_priority_source'] = EXPLICIT_LABEL
            else:
                values['sort_priority_source'] = UI_EDIT
        if icon:
            if docker:
                # Differs from the icon register derives from the image name: an operator
                # choice (or a label, which cannot be told apart; decision Q7).
                if icon != _derived_icon(image_name or cname):
                    values['image_icon_source'] = UI_EDIT
            else:
                values['image_icon_source'] = UI_EDIT
        if values:
            sets = ', '.join(f'{k} = :{k}' for k in values)
            bind.execute(sa.text(f'UPDATE service_entry SET {sets} WHERE id = :id'), {**values, 'id': eid})

    # URL check settings: register never wrote them, so a non-default value is the operator's.
    # `enabled_source` stays NULL: nothing records what the notifier sent, and today's register
    # overwrites the toggle anyway.
    bind.execute(sa.text(
        "UPDATE health_check SET settings_source = :ui WHERE kind IN ('internal_url', 'external_url') AND ("
        "mode != 'status' OR interval_seconds IS NOT NULL OR timeout_seconds IS NOT NULL "
        "OR verify_tls = 0 OR cert_min_days IS NOT NULL)"), {'ui': UI_EDIT})


def downgrade() -> None:
    with op.batch_alter_table('health_check') as batch_op:
        for col in CHECK_COLUMNS:
            batch_op.drop_column(col)
    with op.batch_alter_table('service_entry') as batch_op:
        for col in ENTRY_COLUMNS:
            batch_op.drop_column(col)
