"""Register API.

Owns the `api` blueprint. Surfaces:
- `/api/v1/register` (v0.5.0+) — canonical-keys-only, pydantic-
  validated. The contract notifier v0.3.0+ targets.

The legacy `/api/register` compat shim that bridged v0.4.x producers
through v0.5.x was removed in v0.6.0. Operators must run notifier
v0.3.0 or later.

Module-level state local to this surface:
- `unauthorized_log_tracker` — rate-limits the unauthorized-access
  WARNING log line to once per IP every 2 minutes.
- `failed_icon_cache` / `RETRY_INTERVAL` — passed through to
  `image_utils.resolve_image_metadata` to throttle repeated icon
  download attempts.
- `_UPSERT_LOCK` — single `threading.Lock` serializing the
  find-or-create + merge + commit critical section in
  `upsert_service`. Coarse (one lock for all keys) and that's
  intentional — see the function docstring.
"""

import hmac
import logging
import threading
from datetime import datetime, timedelta

from flask import Blueprint, current_app, jsonify, request
from pydantic import ValidationError

import duplicates
import image_update
import jobs
import provenance
import synthesizer
from extensions import csrf, db
from image_utils import parse_bool, resolve_image_metadata
from models import (
    CHECK_MODE_STATUS,
    SOURCE_NOTIFIER,
    SOURCE_STREAM,
    Group,
    ServiceEntry,
    ensure_container_check,
    ensure_url_checks,
)
from schemas import RegisterPayload

logger = logging.getLogger(__name__)

api_bp = Blueprint("api", __name__)

unauthorized_log_tracker = {}

# Throttle for repeated icon-download failures. Used by resolve_image_metadata.
failed_icon_cache = {}  # image_icon -> last_failed_time
RETRY_INTERVAL = timedelta(minutes=60)

# User-Agents already logged on register: log each distinct one once per
# restart, never per request. Capped so a hostile client can't grow it.
_SEEN_UAS = set()
_SEEN_UAS_LOCK = threading.Lock()
_SEEN_UAS_MAX = 100


def _log_new_user_agent():
    ua = (request.headers.get("User-Agent") or "")[:200] or "(none)"
    with _SEEN_UAS_LOCK:
        if ua in _SEEN_UAS or len(_SEEN_UAS) >= _SEEN_UAS_MAX:
            return
        _SEEN_UAS.add(ua)
    logger.info("Register client seen: User-Agent %r", ua)


# Serializes the upsert critical section across all register calls.
# See upsert_service docstring for the rationale.
_UPSERT_LOCK = threading.Lock()


def _check_bearer_auth(endpoint_label):
    """Validate the Authorization header against `api_token`.

    Returns None on success, a 503 if no token is configured, or a 401
    Flask Response on failure.
    """
    token = current_app.config.get("api_token")
    if not token:
        response = jsonify({"error": "API token not configured"})
        response.status_code = 503
        return response

    auth_header = request.headers.get("Authorization") or ""
    expected = f"Bearer {token}"
    if hmac.compare_digest(auth_header.encode("utf-8"), expected.encode("utf-8")):
        return None

    client_ip = request.remote_addr
    now = datetime.utcnow()
    logger.info(f"401 - Unauthorized API access from {client_ip} to {endpoint_label}")

    last_log_time = unauthorized_log_tracker.get(client_ip)
    if not last_log_time or (now - last_log_time) > timedelta(minutes=2):
        logger.warning(f"⚠️ Repeated unauthorized access from {client_ip}")
        unauthorized_log_tracker[client_ip] = now

    response = jsonify({"error": "Unauthorized"})
    response.status_code = 401
    return response


# Register fields that carry provenance and are written from labels (API revision 10).
# (payload key, column, value a cleared field returns to). The source column is `<column>_source`.
_LABEL_FIELDS = (
    ("description", "description", None),
    ("friendly_name", "friendly_name", None),
    ("image_repo_url", "image_repo_url", None),
    ("image_update_policy", "image_update_policy", "auto"),
    ("image_update_scope", "image_update_scope", None),
    ("image_tag_pattern", "image_tag_pattern", None),
)


def _apply_label_fields(entry, canonical, sent):
    """Write the rev-10 label fields (design 3.3 rules 2 and 5). A value writes unless the
    operator set the field (`ui_edit`) and records `explicit_label`; an explicit null returns an
    `explicit_label` field to auto; a `ui_edit` or auto field is left alone; an absent key does
    nothing."""
    for key, column, default in _LABEL_FIELDS:
        if not sent(key):
            continue
        source_column = f"{column}_source"
        value = canonical.get(key)
        if value is not None:
            if provenance.label_may_write(getattr(entry, source_column)):
                setattr(entry, column, value)
                setattr(entry, source_column, provenance.EXPLICIT_LABEL)
        elif getattr(entry, source_column) == provenance.EXPLICIT_LABEL:
            setattr(entry, column, default)
            setattr(entry, source_column, None)


def _apply_url_checks(entry, canonical, sent):
    """The nested `url_checks` label object (API revision 10): per URL check, the probe settings
    it carries are written together under one `settings_source`. Omitted settings keep their value;
    `ui_edit` blocks the write; null (the whole object or one check) hands a label-owned check
    back to the defaults. `enabled` is never part of it (the flat toggles own that)."""
    if not sent("url_checks"):
        return
    spec = canonical.get("url_checks")
    for which in ("internal", "external"):
        if spec is not None and which not in spec:
            continue
        item = None if spec is None else spec[which]
        check = entry.url_check(which)
        if check is None:
            continue
        if item is None:
            if check.settings_source == provenance.EXPLICIT_LABEL:
                check.mode = CHECK_MODE_STATUS
                check.interval_seconds = None
                check.timeout_seconds = None
                check.verify_tls = True
                check.cert_min_days = None
                check.last_cert_expires_at = None
                check.settings_source = None
                check.last_checked_at = None
        elif item and provenance.label_may_write(check.settings_source):
            before = (check.mode, check.interval_seconds, check.timeout_seconds, check.verify_tls,
                      check.cert_min_days)
            if "mode" in item:
                check.mode = item["mode"] or CHECK_MODE_STATUS
            if "interval_seconds" in item:
                check.interval_seconds = item["interval_seconds"]
            if "timeout_seconds" in item:
                check.timeout_seconds = item["timeout_seconds"]
            if "verify_tls" in item:
                check.verify_tls = True if item["verify_tls"] is None else item["verify_tls"]
            if "cert_min_days" in item:
                check.cert_min_days = item["cert_min_days"]
                if check.cert_min_days is None:
                    check.last_cert_expires_at = None
            check.settings_source = provenance.EXPLICIT_LABEL
            if before != (check.mode, check.interval_seconds, check.timeout_seconds, check.verify_tls,
                          check.cert_min_days):
                check.last_checked_at = None


def upsert_service(canonical, app, fields_set=None):
    """Apply a canonical register payload to the service_entry row
    for `(host, container_name)`. Returns `(body_dict, http_status)`.

    Caller is responsible for auth and for translating wire-format
    keys to canonical (the pydantic schema does this for
    /api/v1/register).

    `fields_set` is the set of keys the producer actually sent
    (`RegisterPayload.model_fields_set`): `canonical` (a `model_dump()`)
    holds every key, so "absent" can only be told from "null" through it.
    None means "treat every key as sent" (a caller with a plain dict).

    Concurrency
    -----------
    Holds `_UPSERT_LOCK` across the find-or-create + merge + commit.
    Two concurrent register calls — same or different services —
    serialize. Coarse: one lock for all keys, not per-key. Chosen
    because:

    - The homelab-scale workload is one Flask process with a low
      write rate (~50 services, register calls measured in dozens
      per minute peak). Contention on a single lock is negligible.
    - Per-key locking adds a dict-of-locks plus its own outer mutex
      for safe insertion, and the bookkeeping isn't free.

    Image-metadata resolution may issue an HTTP icon download, so
    it runs BEFORE the lock — holding the lock across HTTP would
    serialize every register behind one slow CDN response.

    Caveat: under Gunicorn with multiple workers, this in-process
    lock does not serialize across workers. SQLite's WAL single-
    writer behavior is the actual cross-process safety net. The
    deployment documented in docker-compose.yml is a single-process
    Flask server, so the in-process lock is sufficient there.

    Field ownership
    ---------------
    Observed fields (container_id, stack_name, docker_status,
    docker_health, started_at, image_registry/owner/name/tag, networks,
    exposed_ports, published_ports) are overwritten on update whenever
    the payload carries them. networks/ports have no ownership
    semantics — they're pure observation. A key the payload does not
    carry (`fields_set`) leaves the stored value alone; an explicit
    null or [] on networks/ports clears it.

    Per-field provenance (v0.15.0, provenance.py): the icon, group,
    sort priority and the two URL-check toggles each carry a
    `<field>_source`. A label writes only when the source is not
    `ui_edit` and records `explicit_label`; an auto value (the icon
    derived from the image) writes only when the source is NULL. So an
    operator's UI edit is never overwritten by register.

    Settings from labels (API revision 10, feature flags per key): `description`,
    `friendly_name`, `image_update_policy` / `_scope` / `image_tag_pattern`, `image_repo_url`
    and the nested `url_checks` follow the same rules (`_apply_label_fields`,
    `_apply_url_checks`), and an explicit null from a label-aware producer returns an
    `explicit_label` value to auto (also on the older keys: URLs, icon, group, sort, toggles;
    a toggle keeps its on/off value). `attributes` is observation: replaced when present,
    `{}` clears it.

    Possible moves (PRD 26.5): `duplicates.on_register` runs just before the commit, inside
    the lock, DB only; it records an open `entry_match` for a lookalike old entry and never
    changes either entry. A failure there is logged and never fails the register.

    `register_field_ownership` (group and sort only): "user_wins"
    (default) is the provenance rule above; "notifier_wins" (deprecated)
    lets the label beat a UI edit, as before 0.15.0.

    Regardless of mode, the `notifier_reported_*` capture columns
    record what the notifier actually sent, so a future
    overridden-labels export can compare against the user's value.

    URL provenance (v0.6.0 — exposure interpreter):
    When the payload carries a non-empty `internalurl` or
    `externalurl` it is treated as an explicit label
    (`dockernotifier.std.internalurl` / `.externalurl`). The
    register handler writes the value with `_source =
    "explicit_label"` unless the existing source is `"ui_edit"`
    (an operator UI edit always wins). Synthesizer-set values
    (`_source = "synthesized"`) are happily overwritten by an
    explicit label.

    `exposure_observations` in the payload — when present —
    replaces all `ServiceExposure` rows for this service. After
    the replacement the synthesizer recomputes
    `internalurl` / `externalurl` for any URL whose source is NULL
    or "synthesized". It never touches ui_edit or explicit_label
    URLs.

    Entry source (v0.7.0): a matching `manual` row that is not locked is
    adopted (source -> "notifier") and then updated as usual. New rows are
    created as "notifier". Rows with source "stream" are never matched.

    Locked (is_static) rows short-circuit with a 200 + skipped body — that
    behavior is unchanged from v0.4.x.
    """
    image_meta = resolve_image_metadata(
        image_raw=canonical.get("image_name"),
        image_icon_override=canonical.get("image_icon"),
        fallback_name=canonical.get("container_name"),
        image_dir=app.config['IMAGE_DIR'],
        failed_icon_cache=failed_icon_cache,
        retry_interval=RETRY_INTERVAL,
        logger=logger,
        debug=app.debug,
    )

    # `register_field_ownership` is validated once at startup in
    # create_app(); an invalid setting has already been replaced
    # with "user_wins" before any request hits this function.
    mode = app.config.get("register_field_ownership", "user_wins")

    def sent(key):
        return fields_set is None or key in fields_set

    # An icon from the payload is a label; one fetched from the image name is auto.
    icon_is_label = bool(canonical.get("image_icon")) and sent("image_icon")

    run_container_check = False
    nudge_image_check = False
    created = False
    with _UPSERT_LOCK:
        group_obj = None
        group_name = canonical.get("group_name")
        if group_name:
            group_obj = Group.query.filter_by(group_name=group_name).first()
            if not group_obj:
                group_obj = Group(group_name=group_name)
                db.session.add(group_obj)
                db.session.flush()

        # Soft-deleted rows are visible here on purpose: a register for a
        # deleted (host, container_name) resurrects it. Prefer an active
        # row if both an active and a deleted one exist (deleted_at NULL
        # sorts first via the IS NOT NULL ordering key).
        # Stream entries (source 'stream', PRD 18) belong to an inventory stream and are
        # never matched, adopted or updated by register.
        entry = (
            ServiceEntry.query.filter_by(
                host=canonical['host'],
                container_name=canonical['container_name'],
            )
            .filter(ServiceEntry.source != SOURCE_STREAM)
            .order_by(ServiceEntry.deleted_at.isnot(None), ServiceEntry.id)
            .first()
        )

        old_image_ref = entry.image_ref if entry is not None else None
        if entry is not None:
            if entry.is_static:
                logger.info(
                    f"Skipping update for '{entry.container_name}' on "
                    f"'{entry.host}' — static lock enabled."
                )
                return {"status": "skipped", "reason": "static lock"}, 200

            if entry.is_manual:
                # Pre-staged on the Add page; the notifier now owns it.
                logger.info(
                    f"Adopting manual entry '{entry.container_name}' on "
                    f"'{entry.host}' - source is now 'notifier'."
                )
                entry.source = SOURCE_NOTIFIER
                ensure_container_check(entry)

            if entry.deleted_at is not None:
                logger.info(
                    f"Register for soft-deleted '{entry.container_name}' on "
                    f"'{entry.host}' - restoring it (was deleted {entry.deleted_at})."
                )
                entry.deleted_at = None

            now = datetime.now()
            entry.last_updated = now
            entry.last_api_update = now

            # Notifier-owned fields — always overwrite when payload carries them.
            if canonical.get("container_id"):
                entry.container_id = canonical["container_id"]
            # URLs from the payload are explicit-label provenance. They
            # beat synthesized values and null, but a ui_edit always wins.
            if canonical.get("internalurl"):
                if entry.internalurl_source != synthesizer.SOURCE_UI_EDIT:
                    entry.internalurl = canonical["internalurl"]
                    entry.internalurl_source = synthesizer.SOURCE_EXPLICIT_LABEL
            if canonical.get("externalurl"):
                if entry.externalurl_source != synthesizer.SOURCE_UI_EDIT:
                    entry.externalurl = canonical["externalurl"]
                    entry.externalurl_source = synthesizer.SOURCE_EXPLICIT_LABEL
            # An explicit null from a label-aware notifier (feature `label_clear`) clears a
            # label-owned URL; the synthesizer below may refill it. ui_edit and auto are untouched.
            for which in ("internal", "external"):
                key = f"{which}url"
                if (sent(key) and canonical.get(key) is None
                        and getattr(entry, f"{key}_source") == synthesizer.SOURCE_EXPLICIT_LABEL):
                    setattr(entry, key, None)
                    setattr(entry, f"{key}_source", None)
                    check = entry.url_check(which)
                    if check is not None:
                        check.last_checked_at = None
            if canonical.get("stack_name"):
                entry.stack_name = canonical["stack_name"]
            if canonical.get("docker_status"):
                # A changed status (or a register that ends a failing
                # container check, e.g. after a stale spell) re-evaluates the
                # Container check at the next tick rather than at the interval.
                container = entry.container_check
                run_container_check = container is not None and (
                    entry.docker_status != canonical["docker_status"] or container.last_ok is False
                )
                entry.docker_status = canonical["docker_status"]
            if canonical.get("docker_health"):
                # Absent/null = not reported (an older notifier): the stored value stays.
                # A changed health re-evaluates the Container check at the next tick too.
                container = entry.container_check
                if container is not None and entry.docker_health != canonical["docker_health"]:
                    run_container_check = True
                entry.docker_health = canonical["docker_health"]
            if canonical.get("started_at"):
                entry.started_at = canonical["started_at"]

            # Toggles set `enabled` on the matching URL check row; absent
            # (or unparsable) means no change.
            ensure_url_checks(entry)
            ensure_container_check(entry)
            for which in ("internal", "external"):
                key = f"{which}_health_check_enabled"
                if sent(key):
                    parsed = parse_bool(canonical.get(key))
                    check = entry.url_check(which)
                    # A UI choice for the toggle is never overwritten by a label.
                    if parsed is not None and provenance.label_may_write(check.enabled_source):
                        check.enabled = parsed
                        check.enabled_source = provenance.EXPLICIT_LABEL
                    elif (parsed is None and canonical.get(key) is None
                          and check.enabled_source == provenance.EXPLICIT_LABEL):
                        # A removed toggle label drops ownership but keeps the value (nothing
                        # turns itself off); the next label may drive it again.
                        check.enabled_source = None

            if image_meta["registry"]:
                entry.image_registry = image_meta["registry"]
            if image_meta["owner"]:
                entry.image_owner = image_meta["owner"]
            if image_meta["image_name"]:
                entry.image_name = image_meta["image_name"]
            if (sent("image_icon") and canonical.get("image_icon") is None
                    and entry.image_icon_source == provenance.EXPLICIT_LABEL):
                # A removed icon label: back to auto, refilled from the image name just below.
                entry.image_icon = None
                entry.image_icon_source = None
            if image_meta["image_icon"]:
                if icon_is_label:
                    if provenance.label_may_write(entry.image_icon_source):
                        entry.image_icon = image_meta["image_icon"]
                        entry.image_icon_source = provenance.EXPLICIT_LABEL
                elif provenance.auto_may_write(entry.image_icon_source):
                    entry.image_icon = image_meta["image_icon"]
            if image_meta["image_tag"]:
                entry.image_tag = image_meta["image_tag"]
            if canonical.get("image_name"):
                # Observed: the canonical reference of the image the notifier reported
                # (NULL when it is not a valid reference). Absent image_name leaves it be.
                entry.image_ref = image_meta.get("image_ref")

            # Observed container facts — pure overwrite, no ownership.
            # `key in canonical` (rather than a truthy check) so the
            # notifier can explicitly clear a previously-reported list
            # by sending [] or null.
            if sent("networks"):
                entry.networks = canonical["networks"]
            if sent("exposed_ports"):
                entry.exposed_ports = canonical["exposed_ports"]
            if sent("published_ports"):
                entry.published_ports = canonical["published_ports"]

            # Group and sort priority are provenance fields. Always record what
            # the notifier reported into the capture columns; the live column
            # takes the label unless the operator set it (`notifier_wins`, deprecated,
            # lets the label beat the operator as it did before 0.15.0). A null
            # label is "nothing to say" here; clearing a removed label is a later phase.
            if sent("group_name") and canonical.get("group_name") is not None:
                entry.notifier_reported_group_name = canonical["group_name"]
                if mode == "notifier_wins" or provenance.label_may_write(entry.group_source):
                    entry.group_id = group_obj.id if group_obj else None
                    entry.group_source = provenance.EXPLICIT_LABEL if group_obj else None
            elif sent("group_name") and entry.group_source == provenance.EXPLICIT_LABEL:
                # A removed group label (explicit null): back to ungrouped, auto.
                entry.notifier_reported_group_name = None
                entry.group_id = None
                entry.group_source = None

            if sent("sort_priority") and canonical.get("sort_priority") is not None:
                entry.notifier_reported_sort_priority = canonical["sort_priority"]
                if mode == "notifier_wins" or provenance.label_may_write(entry.sort_priority_source):
                    entry.sort_priority = canonical["sort_priority"]
                    entry.sort_priority_source = provenance.EXPLICIT_LABEL
            elif sent("sort_priority") and entry.sort_priority_source == provenance.EXPLICIT_LABEL:
                entry.notifier_reported_sort_priority = None
                entry.sort_priority = None
                entry.sort_priority_source = None

            # Label-driven settings (API revision 10).
            _apply_label_fields(entry, canonical, sent)
            _apply_url_checks(entry, canonical, sent)
            if sent("attributes") and canonical.get("attributes") is not None:
                entry.attributes = canonical["attributes"] or None     # {} clears; absent leaves alone
        else:
            # New row — every field from the payload, plus the capture columns.
            now = datetime.now()
            new_internalurl = canonical.get('internalurl') or None
            new_externalurl = canonical.get('externalurl') or None
            entry = ServiceEntry(
                host=canonical['host'],
                container_name=canonical['container_name'],
                source=SOURCE_NOTIFIER,
                container_id=canonical.get('container_id'),
                internalurl=new_internalurl,
                externalurl=new_externalurl,
                # If the payload carried a URL on first sight, that's an
                # explicit label. Otherwise leave source NULL — the
                # synthesizer may fill it in below.
                internalurl_source=synthesizer.SOURCE_EXPLICIT_LABEL if new_internalurl else None,
                externalurl_source=synthesizer.SOURCE_EXPLICIT_LABEL if new_externalurl else None,
                stack_name=canonical.get('stack_name'),
                docker_status=canonical.get('docker_status'),
                docker_health=canonical.get('docker_health'),
                group_id=group_obj.id if group_obj else None,
                group_source=provenance.EXPLICIT_LABEL if group_obj else None,
                started_at=canonical.get('started_at'),
                last_updated=now,
                last_api_update=now,
                image_registry=image_meta["registry"],
                image_owner=image_meta["owner"],
                image_name=image_meta["image_name"],
                image_icon=image_meta["image_icon"],
                image_icon_source=(
                    provenance.EXPLICIT_LABEL if icon_is_label and image_meta["image_icon"] else None),
                image_tag=image_meta["image_tag"],
                image_ref=image_meta.get("image_ref"),
                sort_priority=canonical.get('sort_priority'),
                sort_priority_source=(
                    provenance.EXPLICIT_LABEL if canonical.get('sort_priority') is not None else None),
                notifier_reported_group_name=canonical.get('group_name'),
                notifier_reported_sort_priority=canonical.get('sort_priority'),
                networks=canonical.get('networks'),
                exposed_ports=canonical.get('exposed_ports'),
                published_ports=canonical.get('published_ports'),
            )
            ensure_url_checks(entry)
            ensure_container_check(entry)
            for which in ("internal", "external"):
                # Only a toggle the payload carried is a label's choice; an absent one is the
                # default (off) with no source, so nobody is recorded as having chosen it.
                key = f"{which}_health_check_enabled"
                parsed = parse_bool(canonical.get(key)) if sent(key) else None
                check = entry.url_check(which)
                check.enabled = bool(parsed)
                if parsed is not None:
                    check.enabled_source = provenance.EXPLICIT_LABEL
            _apply_label_fields(entry, canonical, sent)
            _apply_url_checks(entry, canonical, sent)
            if canonical.get("attributes"):
                entry.attributes = canonical["attributes"]
            db.session.add(entry)
            created = True
            # Flush so entry.id is available for ServiceExposure FKs
            # before replace_exposures runs below.
            db.session.flush()

        # Exposure observations + synthesizer (v0.6.0). Null in the
        # payload means "no update — leave existing rows alone";
        # an empty list means "clear all rows". The synthesizer runs
        # unconditionally so direction-setting changes that arrived
        # since the last register also take effect here.
        synthesizer.replace_exposures(entry, canonical.get("exposure_observations"))
        synthesizer.synthesize_for_entry(entry)

        # Image update check: store image_info, then recompute this entry's state from the
        # stored reference row (no network). A new row (no previous reference) passes None.
        nudge_image_check = image_update.apply_register(entry, canonical, old_image_ref)

        # Possible move or rename (PRD 26.5): DB only, inside the lock, never fails the register.
        duplicates.on_register(entry, created)

        db.session.commit()
        if nudge_image_check:
            image_update.maybe_nudge(app)
        if run_container_check:
            # In-memory request only; the scheduler thread writes the result.
            jobs.request_run([entry.container_check.id])
        return entry.to_dict(), 200


@api_bp.route('/api/v1/register', methods=['POST'])
@csrf.exempt
def api_v1_register():
    """Canonical register endpoint (v0.5.0+).

    Strict: pydantic validates with `extra="forbid"`, so any key not
    in `RegisterPayload` triggers a 400 with the list of offending
    keys. `host` and `container_name` are required; everything else
    is optional.
    """
    auth_failure = _check_bearer_auth("/api/v1/register")
    if auth_failure is not None:
        return auth_failure

    _log_new_user_agent()

    raw = request.get_json(silent=True)
    if not isinstance(raw, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    try:
        payload = RegisterPayload.model_validate(raw)
    except ValidationError as e:
        # include_context=False: a validator's ValueError sits in `ctx` and is not JSON.
        errors = e.errors(include_context=False)
        unknown_keys = [
            err["loc"][0] for err in errors
            if err.get("type") == "extra_forbidden" and err.get("loc")
        ]
        body = {"error": "Invalid register payload", "details": errors}
        if unknown_keys:
            body["unknown_keys"] = unknown_keys
        return jsonify(body), 400

    if current_app.debug:
        logger.info("🔍 Received /api/v1/register payload:")
        for k, v in payload.model_dump(exclude_none=True).items():
            logger.info(f"    {k}: {v}")

    canonical = payload.model_dump()
    body, status = upsert_service(canonical, current_app._get_current_object(),
                                  fields_set=payload.model_fields_set)
    return jsonify(body), status
