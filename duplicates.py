"""Possible moves and renames: detection only (design docs/design/2026-11-22-moves-and-label-settings.md
section 2; PRD 26.5).

Two Docker entries that look like one container are a *pair* (N, O): N is the entry that reports now,
O the entry that went quiet or stopped. This module finds pairs and stores the open ones in
`entry_match`; it never merges, hides, or changes an entry (the operator's merge or dismiss does that,
in `entry_merge.py`, and a suspected move never silences O's checks, Q3).

Layout:

- **Pure rules** (`Facts`, `evaluate_pair`, `find_pairs`): built from plain values, no Flask, no DB.
  `find_pairs` is O(n): it indexes the old side by evidence keys and looks each new side up, so only
  entries that share something are ever compared.
- **The threshold** `duplicate_stale_minutes` (env > Settings > `settings.yml` > default 30, range
  5-1440): `effective_threshold`, `validate_minutes`, `save_threshold`.
- **Storage** (`refresh`, `scan_locked`, `on_register`): DB only, no network. `refresh` upserts open
  `entry_match` rows and drops the ones whose eligibility no longer holds; a dismissed or merged pair is
  never offered again. Callers hold `routes_api._UPSERT_LOCK` (register already does; `scan_locked` takes it).
- **Views** (`open_matches`, `open_count`, `notices_for`, `match_out`): what the Settings page, the Edit
  notices and the management API show. Each is a constant number of queries.
"""

import logging
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import func, or_
from sqlalchemy.orm import aliased, joinedload

import image_ref
import settings_store
from extensions import db
from models import SOURCE_NOTIFIER, EntryMatch, ServiceEntry, ServiceExposure

logger = logging.getLogger(__name__)

SETTING_KEY = "duplicate_stale_minutes"
ENV_NAME = "DUPLICATE_STALE_MINUTES"
DEFAULT_STALE_MINUTES = 30
MIN_STALE_MINUTES = 5
MAX_STALE_MINUTES = 1440

KIND_MOVE = "move"
KIND_RENAME = "rename"
STATUS_OPEN = "open"
STATUS_DISMISSED = "dismissed"
STATUS_MERGED = "merged"

STRONG = "strong"
MEDIUM = "medium"
WEAK = "weak"

_URL_SOURCES = ("ui_edit", "explicit_label")


# --- the threshold (design 2.2, Q8) ---------------------------------------------------------


def valid_minutes(value):
    return (isinstance(value, int) and not isinstance(value, bool)
            and MIN_STALE_MINUTES <= value <= MAX_STALE_MINUTES)


def validate_minutes(raw):
    """`(value, errors)` for a submitted threshold (form string or JSON value). The same rule for the
    Settings page and the management API."""
    if isinstance(raw, bool):
        return None, [_range_error()]
    if isinstance(raw, str):
        text = raw.strip()
        if not re.fullmatch(r"\d+", text):
            return None, [_range_error()]
        raw = int(text)
    if not isinstance(raw, int) or not valid_minutes(raw):
        return None, [_range_error()]
    return raw, []


def _range_error():
    return {"field": "stale_minutes",
            "message": f"must be a whole number of minutes from {MIN_STALE_MINUTES} to {MAX_STALE_MINUTES}"}


_WARNED = set()


def effective_threshold(app=None):
    """`{value, origin, fallback, fallback_origin, env_name}`: env > Settings (`ui`) > `settings.yml`
    (`file`) > default. An out-of-range env or file value logs one warning and falls back to the default."""
    app = app or current_app
    seed = app.config.get(SETTING_KEY)
    if SETTING_KEY in (app.config.get("CONFIG_FROM_ENV") or {}):
        origin = "env"
    elif SETTING_KEY in (app.config.get("CONFIG_FROM_FILE") or {}):
        origin = "file"
    else:
        origin = "default"
    if not valid_minutes(seed):
        if origin != "default" and (origin, seed) not in _WARNED:
            _WARNED.add((origin, seed))
            logger.warning("Invalid %s=%r (from %s); expected a whole number from %d to %d. Using %d.",
                           SETTING_KEY, seed, origin, MIN_STALE_MINUTES, MAX_STALE_MINUTES,
                           DEFAULT_STALE_MINUTES)
        seed, origin = DEFAULT_STALE_MINUTES, "default"
    out = {"value": seed, "origin": origin, "fallback": seed, "fallback_origin": origin,
           "env_name": ENV_NAME if origin == "env" else None}
    stored = settings_store.get_duplicate_stale_minutes()
    if origin != "env" and valid_minutes(stored):
        out["value"], out["origin"] = stored, "ui"
    return out


def threshold_minutes(app=None):
    return effective_threshold(app)["value"]


def save_threshold(value):
    """Store the Settings value, or `None` to reset it (the row is deleted). Caller commits."""
    if value is None:
        settings_store.delete_duplicate_stale_minutes()
    else:
        settings_store.set_duplicate_stale_minutes(value)


# --- pure rules -----------------------------------------------------------------------------


def _norm_name(name):
    return re.sub(r"[-_]", "", (name or "").lower())


def _lower(value):
    value = (value or "").strip().lower()
    return value or None


@dataclass(frozen=True)
class Facts:
    """What the rules read from one entry, as plain values."""
    id: int
    host: str | None
    name: str
    display_name: str
    status: str | None
    last_seen: datetime | None
    stack: str | None = None
    repo: tuple | None = None                       # (registry, repository) of image_ref, tag dropped
    hostnames: frozenset = frozenset()
    urls: frozenset = frozenset()                   # only ui_edit / explicit_label URLs
    friendly: str | None = None                     # lowercased, only when the label set it
    ports: frozenset = frozenset()                  # (host_port, protocol)
    aliases: frozenset = frozenset()
    norm_name: str = field(default="", compare=False)

    def keys(self):
        """Evidence keys: two entries can only form a candidate pair if they share one."""
        out = []
        if self.repo:
            out.append(("name_repo", self.name, self.repo))
            out.append(("norm_repo", self.norm_name, self.repo))
            if self.stack:
                out.append(("stack_repo", self.stack, self.repo))
        out.extend(("hostname", h) for h in self.hostnames)
        out.extend(("url", u) for u in self.urls)
        if self.friendly:
            out.append(("friendly", self.friendly))
        return out


@dataclass(frozen=True)
class Pair:
    new_id: int
    old_id: int
    kind: str
    reasons: tuple

    @property
    def score(self):
        return (sum(1 for r in self.reasons if r["strength"] == STRONG),
                sum(1 for r in self.reasons if r["strength"] == MEDIUM))


def is_stopped(facts):
    """O's notifier reported a status that is not `running` (exited, dead, ...)."""
    return bool(facts.status) and facts.status != "running"


def can_be_new(facts, now, stale_after_minutes):
    """N is reporting now and has not reported itself stopped."""
    if facts.last_seen is None or is_stopped(facts):
        return False
    return (now - facts.last_seen) <= timedelta(minutes=stale_after_minutes)


def can_be_old(facts, now, threshold_minutes):
    """O reported a stop (counts at once) or has been silent for the duplicates threshold."""
    if is_stopped(facts):
        return True
    return facts.last_seen is None or (now - facts.last_seen) >= timedelta(minutes=threshold_minutes)


def _reason(rule, strength, text):
    return {"rule": rule, "strength": strength, "text": text}


def evaluate_pair(n, o):
    """The evidence between N and O, or None when it is not enough (one strong, or two medium)."""
    reasons = []
    same_repo = n.repo is not None and n.repo == o.repo
    if same_repo and n.name == o.name:
        reasons.append(_reason("same_name_image", STRONG, "same container name and image repository"))
    for hostname in sorted(n.hostnames & o.hostnames):
        reasons.append(_reason("shared_hostname", STRONG, f"same hostname {hostname}"))
    for url in sorted(n.urls & o.urls):
        reasons.append(_reason("shared_url", STRONG, f"same URL {url}"))
    if same_repo and n.stack and n.stack == o.stack:
        reasons.append(_reason("same_stack_image", MEDIUM, "same stack and image repository"))
    if same_repo and n.name != o.name and n.norm_name == o.norm_name:
        reasons.append(_reason("same_normalized_name", MEDIUM,
                               "same name apart from case, - and _, and the same image repository"))
    if n.friendly and n.friendly == o.friendly:
        reasons.append(_reason("same_friendly_name", MEDIUM, "same friendly name, both set by a label"))
    strong = sum(1 for r in reasons if r["strength"] == STRONG)
    medium = sum(1 for r in reasons if r["strength"] == MEDIUM)
    if strong < 1 and medium < 2:
        return None
    for port, proto in sorted(n.ports & o.ports):
        reasons.append(_reason("shared_port", WEAK, f"same published port {port}/{proto}"))
    for alias in sorted(n.aliases & o.aliases):
        reasons.append(_reason("shared_alias", WEAK, f"same network alias {alias}"))
    kind = KIND_RENAME if (n.host or "") == (o.host or "") else KIND_MOVE
    return kind, tuple(reasons)


def find_pairs(facts, now, stale_after_minutes, threshold_minutes_):
    """Every eligible pair (N, O), best evidence first. O(n): O is looked up by evidence key."""
    news = [f for f in facts if can_be_new(f, now, stale_after_minutes)]
    olds = [f for f in facts if can_be_old(f, now, threshold_minutes_)]
    index = defaultdict(list)
    for o in olds:
        for key in o.keys():
            index[key].append(o)
    pairs = []
    for n in news:
        seen = set()
        for key in n.keys():
            for o in index.get(key, ()):
                if o.id == n.id or o.id in seen or (o.host, o.name) == (n.host, n.name):
                    continue
                seen.add(o.id)
                result = evaluate_pair(n, o)
                if result is not None:
                    pairs.append(Pair(n.id, o.id, result[0], result[1]))
    pairs.sort(key=lambda p: (p.score, -p.old_id), reverse=True)
    return pairs


# --- facts from rows ------------------------------------------------------------------------


def _alias_set(entry):
    short = (entry.container_id or "")[:12]
    out = set()
    for net in entry.networks or []:
        if not isinstance(net, dict):
            continue
        for alias in net.get("aliases") or []:
            alias = _lower(alias)
            if alias and not (short and short.startswith(alias)):
                out.add(alias)
    return frozenset(out)


def _port_set(entry):
    out = set()
    for p in entry.published_ports or []:
        if isinstance(p, dict) and p.get("host_port"):
            out.add((p["host_port"], (p.get("protocol") or "tcp").lower()))
    return frozenset(out)


def _repo(entry):
    parsed = image_ref.parse(entry.image_ref) if entry.image_ref else None
    return (parsed.registry, parsed.repository) if parsed else None


def facts_from_entry(entry, hostnames):
    urls = set()
    for which in ("internal", "external"):
        value = _lower(getattr(entry, f"{which}url"))
        if value and getattr(entry, f"{which}url_source") in _URL_SOURCES:
            urls.add(value.rstrip("/"))
    friendly = (_lower(entry.friendly_name)
                if entry.friendly_name_source == "explicit_label" else None)
    return Facts(
        id=entry.id, host=entry.host, name=entry.container_name, display_name=entry.display_name,
        status=entry.docker_status, last_seen=entry.last_api_update,
        stack=_lower(entry.stack_name), repo=_repo(entry),
        hostnames=frozenset(hostnames.get(entry.id, ())), urls=frozenset(urls), friendly=friendly,
        ports=_port_set(entry), aliases=_alias_set(entry), norm_name=_norm_name(entry.container_name))


def _stale_after_minutes():
    import models
    return models._stale_after_minutes()


def _hostnames_by_entry(entry_ids=None):
    query = db.session.query(ServiceExposure.service_entry_id, ServiceExposure.hostname).filter(
        ServiceExposure.hostname.isnot(None))
    if entry_ids is not None:
        query = query.filter(ServiceExposure.service_entry_id.in_(list(entry_ids)))
    hostnames = defaultdict(set)
    for entry_id, hostname in query.all():
        value = _lower(hostname)
        if value:
            hostnames[entry_id].add(value)
    return hostnames


def load_facts():
    """Facts of every active, unlocked Docker entry: two queries however many entries there are."""
    entries = (ServiceEntry.active()
               .filter(ServiceEntry.source == SOURCE_NOTIFIER, ServiceEntry.is_static.is_(False)).all())
    hostnames = _hostnames_by_entry()
    return [facts_from_entry(e, hostnames) for e in entries]


def eligibility_error(match, now=None):
    """Why an open match can no longer be merged, or None when it still holds: both entries active,
    unlocked Docker entries, N still reporting (and not stopped), O still stopped or silent for the
    threshold, and the evidence still strong enough. The same rules `refresh` applies; used by merge."""
    now = now or datetime.now()
    new, old = match.new_entry, match.old_entry
    for entry in (new, old):
        if entry.deleted_at is not None:
            return f"'{entry.display_name}' has been deleted."
        if entry.source != SOURCE_NOTIFIER or entry.is_static:
            return f"'{entry.display_name}' is a manual or locked entry; only unlocked Docker entries can be merged."
    hostnames = _hostnames_by_entry((new.id, old.id))
    fn, fo = facts_from_entry(new, hostnames), facts_from_entry(old, hostnames)
    if not can_be_new(fn, now, _stale_after_minutes()):
        return f"'{new.display_name}' is no longer reporting, or reported that it stopped."
    if not can_be_old(fo, now, threshold_minutes()):
        return f"'{old.display_name}' is running and reporting again, so it did not move."
    if evaluate_pair(fn, fo) is None:
        return "The evidence that these two entries are the same container no longer holds."
    return None


# --- storage --------------------------------------------------------------------------------


def refresh(only_entry_id=None, now=None):
    """Find pairs and bring the open `entry_match` rows in line: new pairs are added, changed
    evidence is updated, and an open row that is no longer eligible is dropped. With `only_entry_id`
    only the rows naming that entry are touched. A dismissed or merged pair (either way round) is never
    offered again. Returns `{added, updated, dropped}`. DB only; the caller holds the upsert lock and commits."""
    now = now or datetime.now()
    pairs = find_pairs(load_facts(), now, _stale_after_minutes(), threshold_minutes())
    existing = EntryMatch.query.all()
    by_pair = {(m.new_entry_id, m.old_entry_id): m for m in existing}
    answered = {frozenset((m.new_entry_id, m.old_entry_id)) for m in existing if m.status != STATUS_OPEN}

    def in_scope(new_id, old_id):
        return only_entry_id is None or only_entry_id in (new_id, old_id)

    added = updated = dropped = 0
    found = set()
    for pair in pairs:
        if not in_scope(pair.new_id, pair.old_id) or frozenset((pair.new_id, pair.old_id)) in answered:
            continue
        key = (pair.new_id, pair.old_id)
        found.add(key)
        reasons = list(pair.reasons)
        row = by_pair.get(key)
        if row is None:
            db.session.add(EntryMatch(new_entry_id=pair.new_id, old_entry_id=pair.old_id, kind=pair.kind,
                                      reasons=reasons, status=STATUS_OPEN, created_at=now))
            added += 1
        elif row.status == STATUS_OPEN and (row.kind != pair.kind or row.reasons != reasons):
            row.kind, row.reasons = pair.kind, reasons
            updated += 1
    for row in existing:
        key = (row.new_entry_id, row.old_entry_id)
        if row.status == STATUS_OPEN and key not in found and in_scope(*key):
            db.session.delete(row)
            dropped += 1
    return {"added": added, "updated": updated, "dropped": dropped}


def scan_locked():
    """Settings -> Duplicates and `POST /duplicates/scan`: rescan every active Docker entry under the
    upsert lock, commit, and return the counts."""
    import routes_api
    with routes_api._UPSERT_LOCK:
        result = refresh()
        db.session.commit()
    return result


# Entry id -> monotonic time of its last register-time check (reset on restart; one gunicorn worker).
_LAST_CHECK = {}


def reset_throttle():
    _LAST_CHECK.clear()


def on_register(entry, created):
    """The register-time hook (design 2.3), called inside `_UPSERT_LOCK` after the entry's exposures
    are replaced and before the commit. DB only, no network, and it never fails a register.

    A new row is checked at once. An existing row that has no open match is re-checked at most once
    per `duplicate_stale_minutes` (O is usually not yet stale when N appears). An existing row that
    already has an open match is re-validated every time, so a pair whose old side came back is dropped.
    """
    try:
        if entry.source != SOURCE_NOTIFIER or entry.is_static or entry.deleted_at is not None:
            return
        now_mono = time.monotonic()
        if created:
            _LAST_CHECK[entry.id] = now_mono
            refresh(only_entry_id=entry.id)
            return
        has_open = db.session.query(EntryMatch.id).filter(
            EntryMatch.status == STATUS_OPEN,
            or_(EntryMatch.new_entry_id == entry.id, EntryMatch.old_entry_id == entry.id)).first()
        if has_open is not None:
            refresh(only_entry_id=entry.id)
            return
        last = _LAST_CHECK.get(entry.id)
        if last is None or now_mono - last >= threshold_minutes() * 60:
            _LAST_CHECK[entry.id] = now_mono
            refresh(only_entry_id=entry.id)
    except Exception:  # a detection bug must never fail a register
        logger.exception("Move detection failed for entry %s", getattr(entry, "id", None))


# --- views ----------------------------------------------------------------------------------


def _open_query():
    new, old = aliased(ServiceEntry), aliased(ServiceEntry)
    return new, old, (db.session.query(EntryMatch)
                      .join(new, EntryMatch.new_entry_id == new.id)
                      .join(old, EntryMatch.old_entry_id == old.id)
                      .filter(EntryMatch.status == STATUS_OPEN, new.deleted_at.is_(None),
                              old.deleted_at.is_(None)))


def open_count():
    """The Settings nav badge: one COUNT query."""
    new, old, query = _open_query()
    return query.with_entities(func.count(EntryMatch.id)).scalar() or 0


def open_matches():
    """Open matches between two active entries, best evidence first; the entries are loaded with them."""
    _new, _old, query = _open_query()
    rows = query.options(joinedload(EntryMatch.new_entry), joinedload(EntryMatch.old_entry)).all()
    rows.sort(key=lambda m: (_score(m.reasons), m.id), reverse=True)
    return rows


def resolved_matches(limit=50):
    """Answered matches (dismissed or merged), newest first; read-only history."""
    return (EntryMatch.query.filter(EntryMatch.status != STATUS_OPEN)
            .options(joinedload(EntryMatch.new_entry), joinedload(EntryMatch.old_entry))
            .order_by(EntryMatch.resolved_at.desc(), EntryMatch.id.desc()).limit(limit).all())


def notices_for(entry_id):
    """The open matches that name this entry, with both entries loaded (one query). Each item is
    `{match, other, role}`: `role` is `new` when the entry is the new side (it may have moved from
    `other`) and `old` when it is the old side (it may have moved to `other`)."""
    _new, _old, query = _open_query()
    rows = (query.filter(or_(EntryMatch.new_entry_id == entry_id, EntryMatch.old_entry_id == entry_id))
            .options(joinedload(EntryMatch.new_entry), joinedload(EntryMatch.old_entry)).all())
    rows.sort(key=lambda m: (_score(m.reasons), m.id), reverse=True)
    return [{"match": m, "other": m.old_entry if m.new_entry_id == entry_id else m.new_entry,
             "role": "new" if m.new_entry_id == entry_id else "old"} for m in rows]


def _score(reasons):
    reasons = reasons or []
    return (sum(1 for r in reasons if r.get("strength") == STRONG),
            sum(1 for r in reasons if r.get("strength") == MEDIUM))


def reason_summary(match, limit=3):
    """A short text of the best evidence, for the Edit notice."""
    texts = [r["text"] for r in (match.reasons or []) if r.get("strength") != WEAK]
    return ", ".join(texts[:limit])


def silent_minutes(entry, now=None):
    now = now or datetime.now()
    if entry.last_api_update is None:
        return None
    return max(0, int((now - entry.last_api_update).total_seconds() // 60))


def _iso(dt):
    return dt.replace(microsecond=0).isoformat() if dt else None


def _side(entry):
    return {"id": entry.id, "name": entry.container_name, "display_name": entry.display_name,
            "host": entry.host, "docker_status": entry.docker_status,
            "last_api_update": _iso(entry.last_api_update)}


def match_out(match):
    """One match as the management API returns it."""
    strong, medium = _score(match.reasons)
    return {"id": match.id, "kind": match.kind, "status": match.status,
            "strength": STRONG if strong else MEDIUM if medium else WEAK,
            "reasons": list(match.reasons or []), "new": _side(match.new_entry),
            "old": _side(match.old_entry), "created_at": _iso(match.created_at),
            "resolved_at": _iso(match.resolved_at), "resolved_by": match.resolved_by,
            "snapshot": match.snapshot}
