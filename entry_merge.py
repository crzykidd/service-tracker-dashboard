"""Merge a moved or renamed container into its old entry, or dismiss the match (PRD 26.5, design
docs/design/2026-11-22-moves-and-label-settings.md sections 2.6, 2.7 and 5).

A match is a pair (N, O): N reports now, O went quiet or stopped (`duplicates.py` finds them). The
operator's answer is applied here:

- **Merge keeps O's id** (Q1). O takes N's key (`host`, `container_name`) and every Docker observation,
  keeps its checks, check history, widget, Home Assistant device and MQTT topics, and N is soft-deleted.
  Operator-settable fields (`FIELDS`) are resolved one by one by provenance (`default_side`): the higher
  source wins (`ui_edit` > `explicit_label` > `synthesized` > NULL), a tie on `ui_edit` goes to O, any other
  tie to N, and the operator can flip any field (`choices`, Q2). The winner's value and its source move
  together. The values O loses are stored on the match as `snapshot` (Q11); there is no undo.
- **Dismiss** records "not the same"; that pair is never offered again.

Both run in ONE transaction under `routes_api._UPSERT_LOCK`, database only: nothing here calls MQTT or
Home Assistant. N's `deleted_at` and O's changed `host` are watched by `notify_state`'s commit listener,
which asks the publisher thread for a sync that clears N's topics and discovery configs and republishes
O's. A failure rolls everything back.
"""

import logging
from datetime import datetime

from sqlalchemy import or_

import duplicates
import entry_rules
import image_update
import provenance
import synthesizer
from extensions import db
from models import (
    EntryMatch,
    ServiceExposure,
    ensure_container_check,
    ensure_url_checks,
)

logger = logging.getLogger(__name__)

SIDE_NEW = "new"
SIDE_OLD = "old"
SIDES = (SIDE_NEW, SIDE_OLD)


class MergeError(Exception):
    """A refused merge or dismiss: `status` is the HTTP status the management API answers with."""

    def __init__(self, status, message, details=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.details = details


# --- the operator-settable fields (design 2.7 "by provenance") -----------------------------------


class Field:
    """One field that is resolved by provenance. `value` is what is compared, `show` what is displayed
    and stored (JSON-safe), `source` its provenance and `copy` moves value and source together."""

    def __init__(self, key, label, value, source, copy, show=None, text=None):
        self.key, self.label, self._value, self._source, self._copy = key, label, value, source, copy
        self._show, self._text = show, text

    def value(self, entry):
        return self._value(entry)

    def source(self, entry):
        return self._source(entry)

    def show(self, entry):
        return self._show(entry) if self._show else self._value(entry)

    def text(self, entry):
        if self._text:
            return self._text(entry)
        value = self.show(entry)
        return "" if value is None else str(value)

    def copy(self, dst, src):
        self._copy(dst, src)


def _column_field(key, label, column, source_column):
    def copy(dst, src):
        setattr(dst, column, getattr(src, column))
        setattr(dst, source_column, getattr(src, source_column))

    return Field(key, label, lambda e: getattr(e, column), lambda e: getattr(e, source_column), copy)


def _group_field():
    def copy(dst, src):
        dst.group = src.group           # the relationship keeps `e.group` current before the flush
        dst.group_source = src.group_source

    def show(e):
        return e.group.group_name if e.group else None

    return Field("group", "Group", lambda e: e.group_id, lambda e: e.group_source, copy, show=show)


def _url_field(which):
    attr = f"{which}url"

    def copy(dst, src):
        if getattr(dst, attr) != getattr(src, attr):
            check = dst.url_check(which)
            if check is not None:
                check.last_checked_at = None        # a new target: re-check at the next tick
        setattr(dst, attr, getattr(src, attr))
        setattr(dst, f"{attr}_source", getattr(src, f"{attr}_source"))

    return Field(attr, f"{which.capitalize()} URL", lambda e: getattr(e, attr),
                 lambda e: getattr(e, f"{attr}_source"), copy)


_SETTINGS = ("mode", "interval_seconds", "timeout_seconds", "verify_tls", "cert_min_days")


def _check_enabled_field(which):
    def value(e):
        check = e.url_check(which)
        return None if check is None else bool(check.enabled)

    def copy(dst, src):
        d, s = dst.url_check(which), src.url_check(which)
        if d is not None and s is not None:
            d.enabled, d.enabled_source = s.enabled, s.enabled_source

    return Field(f"{which}_check_enabled", f"{which.capitalize()} URL check on", value,
                 lambda e: getattr(e.url_check(which), "enabled_source", None), copy,
                 text=lambda e: {None: "", True: "on", False: "off"}[value(e)])


def _check_settings_field(which):
    def value(e):
        check = e.url_check(which)
        return None if check is None else {k: getattr(check, k) for k in _SETTINGS}

    def copy(dst, src):
        d, s = dst.url_check(which), src.url_check(which)
        if d is None or s is None:
            return
        for k in _SETTINGS:
            setattr(d, k, getattr(s, k))
        if d.cert_min_days is None:
            d.last_cert_expires_at = None
        d.settings_source = s.settings_source
        d.last_checked_at = None

    def text(e):
        v = value(e)
        if v is None:
            return ""
        parts = [v["mode"] or "status"]
        if v["interval_seconds"]:
            parts.append(f"every {v['interval_seconds']}s")
        if v["timeout_seconds"]:
            parts.append(f"timeout {v['timeout_seconds']}s")
        if v["verify_tls"] is False:
            parts.append("TLS not verified")
        if v["cert_min_days"]:
            parts.append(f"certificate {v['cert_min_days']} days")
        return ", ".join(parts)

    return Field(f"{which}_check_settings", f"{which.capitalize()} URL check settings", value,
                 lambda e: getattr(e.url_check(which), "settings_source", None), copy, text=text)


_LABELS = {
    "friendly_name": "Friendly name", "description": "Description", "icon": "Icon",
    "sort_priority": "Sort priority", "image_repo_url": "Image repository link",
    "image_update_policy": "Image update policy", "image_update_scope": "Image update scope",
    "image_tag_pattern": "Image tag pattern",
}


def _build_fields():
    fields = []
    for name, (column, source_column, _default) in entry_rules.RESET_FIELDS.items():
        if name == "group":
            fields.append(_group_field())
        else:
            fields.append(_column_field(name, _LABELS[name], column, source_column))
    fields.append(_url_field("internal"))
    fields.append(_url_field("external"))
    for which in ("internal", "external"):
        fields.append(_check_enabled_field(which))
        fields.append(_check_settings_field(which))
    return tuple(fields)


FIELDS = _build_fields()
FIELD_KEYS = tuple(f.key for f in FIELDS)

# Docker facts N reports: pure observation, N's are current (design 2.7 row 2). `host` and
# `container_name` are the new key. Stored on O wholesale.
KEY_ATTRS = ("host", "container_name")
OBSERVATION_ATTRS = (
    "container_id", "docker_status", "docker_health", "started_at", "stack_name",
    "image_registry", "image_owner", "image_name", "image_tag", "image_ref",
    "image_running_digest", "image_info", "networks", "exposed_ports", "published_ports",
    "last_api_update", "last_updated", "notifier_reported_group_name", "notifier_reported_sort_priority",
    "attributes",
)


def default_side(new_source, old_source):
    """Which side wins a field by provenance (design 5): the higher source; on a tie `ui_edit` goes to
    the old entry (the long-lived operator choice) and anything else to the new one (what compose says now)."""
    rn, ro = provenance.rank(new_source), provenance.rank(old_source)
    if rn != ro:
        return SIDE_NEW if rn > ro else SIDE_OLD
    return SIDE_OLD if old_source == provenance.UI_EDIT else SIDE_NEW


def _note(side, new_source, old_source):
    winner, loser = (new_source, old_source) if side == SIDE_NEW else (old_source, new_source)
    if winner == provenance.UI_EDIT and loser == provenance.EXPLICIT_LABEL:
        which = "old" if side == SIDE_OLD else "new"
        return (f"Set in the UI on the {which} entry, so it beats the label on the other. "
                "Reset it after the merge to hand it to the label.")
    return None


def plan(match):
    """Every field with both sides' values, sources and the side that wins by default, in a stable order.
    `differs` tells the UI which rows to show (only differing fields can be flipped usefully)."""
    new, old = match.new_entry, match.old_entry
    rows = []
    for f in FIELDS:
        ns, os_ = f.source(new), f.source(old)
        side = default_side(ns, os_)
        rows.append({
            "key": f.key, "label": f.label, "new": f.show(new), "old": f.show(old),
            "new_text": f.text(new), "old_text": f.text(old),
            "new_source": ns, "old_source": os_, "default": side,
            "differs": f.value(new) != f.value(old), "note": _note(side, ns, os_),
        })
    return rows


def plan_out(match):
    """The differing fields as the management API shows them: `{key, label, new, old, new_source, old_source,
    default}`."""
    return [{k: r[k] for k in ("key", "label", "new", "old", "new_source", "old_source", "default")}
            for r in plan(match) if r["differs"]]


def validate_choices(raw):
    """`(choices, errors)`: `{field: 'new'|'old'}` from a request. Unknown fields and values are refused."""
    if raw is None:
        return {}, []
    errors = []
    if not isinstance(raw, dict):
        return {}, [{"field": "choices", "message": "must be an object of field name to 'new' or 'old'"}]
    out = {}
    for key, side in raw.items():
        if key not in FIELD_KEYS:
            errors.append({"field": f"choices.{key}",
                           "message": f"is not a field that can be chosen; use one of: {', '.join(FIELD_KEYS)}"})
        elif side not in SIDES:
            errors.append({"field": f"choices.{key}", "message": "must be 'new' or 'old'"})
        else:
            out[key] = side
    return out, errors


# --- state capture (the snapshot and the audit diff) ---------------------------------------------


def _json(value):
    if isinstance(value, datetime):
        return value.replace(microsecond=0).isoformat()
    return value


def _state(entry):
    """Everything a merge can change on O, as JSON-safe values: the diff of two states is both the
    snapshot (old side) and the audit change list."""
    state = {a: _json(getattr(entry, a)) for a in KEY_ATTRS + OBSERVATION_ATTRS}
    for f in FIELDS:
        state[f.key] = f.show(entry)
        state[f"{f.key}_source"] = f.source(entry)
    state["ha_publish"] = bool(entry.ha_publish)
    state["widget_id"] = entry.widget_id
    state["exposures"] = [
        {"layer": x.layer, "hostname": x.hostname, "tls": x.tls, "path_prefix": x.path_prefix, "auth": x.auth}
        for x in ServiceExposure.query.filter_by(service_entry_id=entry.id).order_by(ServiceExposure.id)]
    state["service_checks"] = [c.name for c in entry.service_checks]
    return state


# --- merge ---------------------------------------------------------------------------------------


def _resolved_by(actor):
    return (actor or "")[:80] or None


def _load_open(match_id):
    match = db.session.get(EntryMatch, match_id)
    if match is None:
        raise MergeError(404, f"No possible move with id {match_id}.")
    if match.status != duplicates.STATUS_OPEN:
        raise MergeError(409, f"This match was already {match.status}.", {"id": match.id, "status": match.status})
    return match


def merge(match_id, choices=None, actor=None, app=None):
    """Merge N into O as described in the module docstring. `choices` is `{field: 'new'|'old'}` (validated
    here). Returns `{id, status, survivor_id, removed_id, changes}`; raises `MergeError` (404 unknown match,
    400 bad choices, 409 already answered or no longer eligible). One transaction, no network."""
    import jobs
    import routes_api
    choices, errors = validate_choices(choices)
    if errors:
        raise MergeError(400, "Invalid request body", errors)
    with routes_api._UPSERT_LOCK:
        try:
            result, container_check_id, nudge = _merge_locked(match_id, choices, actor)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
    logger.info("Entry %s merged into entry %s (match %s) by %s.", result["removed_id"], result["survivor_id"],
                match_id, actor or "unknown")
    if container_check_id is not None:
        jobs.request_run([container_check_id])      # in memory only; the scheduler thread runs it
    if nudge and app is not None:
        image_update.maybe_nudge(app)
    return result


def _merge_locked(match_id, choices, actor):
    match = _load_open(match_id)
    error = duplicates.eligibility_error(match)
    if error:
        raise MergeError(409, error, {"id": match.id})
    new, old = match.new_entry, match.old_entry
    ensure_url_checks(old)
    ensure_url_checks(new)
    ensure_container_check(old)
    db.session.flush()
    before = _state(old)
    sides = {}

    # 1. The new key and the Docker observations: N's are current.
    for attr in KEY_ATTRS + OBSERVATION_ATTRS:
        setattr(old, attr, getattr(new, attr))

    # 2. Operator-settable fields, one by one, by provenance (or the operator's flip).
    for f in FIELDS:
        side = choices.get(f.key) or default_side(f.source(new), f.source(old))
        sides[f.key] = side
        if side == SIDE_NEW:
            f.copy(old, new)

    # 3. Exposures follow N, then the synthesizer refills the URLs that are not label- or UI-owned.
    ServiceExposure.query.filter_by(service_entry_id=old.id).delete(synchronize_session=False)
    ServiceExposure.query.filter_by(service_entry_id=new.id).update(
        {"service_entry_id": old.id}, synchronize_session=False)
    db.session.expire(old, ["exposures"])
    db.session.expire(new, ["exposures"])
    synthesizer.synthesize_for_entry(old)

    # 4. Operator-owned extras: Home Assistant opt-in OR'ed, the widget kept (N's only if O has none),
    #    N's own service checks re-parented. O keeps its check rows, so their ids and history stay.
    old.ha_publish = bool(old.ha_publish or new.ha_publish)
    if old.widget_id is None and new.widget_id is not None:
        old.widget_id, new.widget_id = new.widget_id, None
    for check in list(new.service_checks):
        check.service_entry = old
    container = old.container_check
    container.last_ok = None
    container.last_checked_at = None
    container.last_message = None
    container.consecutive_failures = 0

    # 5. The image update state follows the new image reference (no network).
    db.session.flush()
    ev = image_update.recompute_entry(old)
    nudge = bool(ev.state == "unknown" and ev.reason == image_update.REASON_NOT_CHECKED
                 and image_update.is_enabled())

    # 6. N goes to Settings -> Deleted; the match records the answer and what O lost.
    now = datetime.now()
    new.deleted_at = now
    db.session.flush()
    after = _state(old)
    changes = {k: [before[k], after[k]] for k in after if before[k] != after[k]}
    match.status = duplicates.STATUS_MERGED
    match.resolved_at = now
    match.resolved_by = _resolved_by(actor)
    match.snapshot = {
        "survivor_id": old.id, "removed_id": new.id, "choices": sides,
        "overwritten": {k: before[k] for k in changes},
    }

    # 7. Other open matches: those naming N are gone with it, those naming O are re-evaluated.
    EntryMatch.query.filter(
        EntryMatch.status == duplicates.STATUS_OPEN, EntryMatch.id != match.id,
        or_(EntryMatch.new_entry_id == new.id, EntryMatch.old_entry_id == new.id)
    ).delete(synchronize_session="fetch")
    duplicates.refresh(only_entry_id=old.id)
    db.session.flush()
    result = {"id": match.id, "status": match.status, "survivor_id": old.id, "removed_id": new.id,
              "changes": changes}
    return result, old.container_check.id, nudge


# --- dismiss -------------------------------------------------------------------------------------


def dismiss(match_id, actor=None):
    """"Not the same": the pair is never offered again. Neither entry changes. Returns `{id, status}`;
    raises `MergeError` (404 unknown match, 409 already answered)."""
    import routes_api
    with routes_api._UPSERT_LOCK:
        try:
            match = _load_open(match_id)
            match.status = duplicates.STATUS_DISMISSED
            match.resolved_at = datetime.now()
            match.resolved_by = _resolved_by(actor)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
    logger.info("Match %s dismissed by %s.", match_id, actor or "unknown")
    return {"id": match_id, "status": duplicates.STATUS_DISMISSED}

