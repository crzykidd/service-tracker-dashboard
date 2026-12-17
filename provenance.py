"""Per-field provenance (docs/design/2026-11-22-moves-and-label-settings.md section 3.3).

Every operator-settable field that register can also write carries a `<field>_source`:

    ui_edit         set in the UI or the management API; a label or an auto value never replaces it
    explicit_label  set by a Docker label; a later label may rewrite it
    NULL            auto: a derived icon, the default, nobody chose

(URL fields keep a fourth value, `synthesized`, handled by `synthesizer.py`.)

Pure: no Flask, no database. Register, the Edit/Add forms, the management API and check_form
all go through these functions so the rules live in one place. Ordering, highest first:
`ui_edit` > `explicit_label` > `synthesized` > NULL.
"""

UI_EDIT = "ui_edit"
EXPLICIT_LABEL = "explicit_label"
SYNTHESIZED = "synthesized"

_RANK = {UI_EDIT: 3, EXPLICIT_LABEL: 2, SYNTHESIZED: 1, None: 0}


def rank(source):
    """Ordering weight of a source value (unknown values count as auto)."""
    return _RANK.get(source, 0)


def label_may_write(source):
    """A label writes unless the operator set the field (`ui_edit`)."""
    return source != UI_EDIT


def auto_may_write(source):
    """An auto value (derived icon, default) writes only when nobody chose: source NULL."""
    return source is None


def _norm(value):
    return None if value == "" else value


def set_ui(obj, field, new, *, source_field=None, clear_to_auto=True):
    """Write `new` into `obj.<field>` as an operator edit and keep the source column.

    The source column is `source_field`, default `<field>_source`. Only a value that actually
    changed touches the source (so saving a form unchanged freezes nothing): a new value becomes
    `ui_edit`; clearing it (`new` is None or "") returns the field to auto (source NULL), unless
    `clear_to_auto` is False, where the cleared value stays `ui_edit` (the "No group" choice).
    Returns True when the value changed. The caller commits.
    """
    if _norm(getattr(obj, field)) == _norm(new):
        return False
    setattr(obj, field, new)
    cleared = _norm(new) is None
    setattr(obj, source_field or f"{field}_source", None if cleared and clear_to_auto else UI_EDIT)
    return True
