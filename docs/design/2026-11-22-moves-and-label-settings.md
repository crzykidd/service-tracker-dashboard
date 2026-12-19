# Design: container moves and duplicates, label-driven settings with provenance, and friendly name (0.15.0)

**Status:** design approved 2026-12-17 (operator answers recorded in §7); ready for phase prompts.
No code has changed.
**Author:** Claude (design session, 2026-11-22), from
`prompts/2026-11-22-design-moves-and-label-settings.md`; decisions and friendly name (§4.4) added
2026-12-17 from `prompts/2026-12-17-moves-design-decisions-and-friendly-name.md`.
**Code read:** first pass STD `dev` at `de5c42d` (v0.13.0 prepared, `API_REVISION = 6`);
docker-api-notifier `main` at `ed3274e` (v0.5.1) plus its queued 0.6.0 prompt
`prompts/2026-11-22-std-network-details-and-label-hardening.md`. Re-checked 2026-12-17 against STD
`dev` at `302b160` (v0.14.0 shipped, `API_REVISION = 9`): the line numbers in the sections touched
that day (§2, §3.1-3.5 `routes_api.py`, §4, §6) are current; older citations elsewhere may have
drifted a few lines. Where this
note and the code disagree, trust the code.
**Revision numbering:** the label fields are API revision 10: revision 7 went to the 0.13.1 Ports fix (`ports_unknown`), revision 8 to the 0.13.4 Docker Hub login and revision 9 to `docker_health` (the Container check follows Docker's healthcheck, GitHub #102).
**Builds on:** `docs/design/2026-11-22-notifier-labels.md` (the label list and pitfalls),
`docs/FUTURE.md` → "Service identity and duplicate detection" and "Register overwrites some
operator edits".

**One root cause, two symptoms:** operator settings live on a row that register either
abandons (a move creates a new row) or overwrites (a clobber). Provenance fixes the second and
is what makes a safe merge possible for the first.

---

## 1. Goals and non-goals

Goals:

- **Per-field provenance** for every operator-settable field register can write, so a UI edit
  always wins and a label can own a value without freezing it.
- **Fix the existing clobbers:** the icon and the URL-check toggles (§3.5).
- **New label-driven register fields** (API revision 10): `description`, the three image-update
  fields, `image_repo_url`, URL-check settings, and a display-only `attributes` pass-through.
- **Move and rename detection** with an operator-confirmed merge or dismiss.
- **Friendly name** (§4.4): an optional display name per entry, set in the UI, the management API
  or a compose label, shown on the dashboards and in HA/MQTT instead of `container_name`. Display
  only: identity stays `(host, container_name)`.

Non-goals:

- **No auto-merge, ever.** Not at register time, not by a job, not with a "high confidence"
  bypass (FUTURE.md:188-191 still holds).
- **No auto-flagging of the old row's state.** A suspected move never silences checks, changes
  `docker_status`, or suppresses an HA/MQTT "down". The operator wants to see that the old side
  is dead until they say it moved (Q3).
- No move-aware API (`/api/v1/move`) for orchestrators: still deferred (FUTURE.md:241-245).
  The merge endpoint (§2.7) covers "after the fact".
- No new labels for `ha_publish`, widgets, service checks, group icon/sort, `locked`, name or
  host (notifier-labels §2 says why); `friendly_name` (§4.4) is not "name", it is not the register
  key. Service checks from labels stay parked (FUTURE.md:274-281).
- Nothing the 0.6.0 notifier prompt already does: `std.skip`, reserved-key stripping, bool/int
  label warnings, the per-feature gate (its tasks 1, 3, 4).

## 2. Move and duplicate detection

### 2.1 Today (from the code)

- Register matches on `(host, container_name)` only, stream rows excluded, soft-deleted rows
  included and resurrected (`routes_api.py:214-252`). A move creates a fresh row
  (`routes_api.py:337-381`).
- The old row goes stale: the notifier's refresh loop lists running containers only
  (`docker-api-notifier/main.py:99`), so an exited container stops reporting. The Container
  check then reads "Container exited", later "No update from notifier for N min"
  (`models.py:439-460`, threshold `stale_after_minutes`, default 5, `models.py:480-489`;
  settings.yml/env only, `settings_loader.py:31`).
- MQTT state and HA discovery are keyed by **entry id**: topics `entry/<id>/…`
  (`notify_state.py:76-85`), HA device `<node>_entry_<id>` and check entities
  `<node>_check_<check_id>` (`notify_ha.py:92`, `notify_ha.py:226`).
- **FUTURE.md is out of date here (trust the code):** delete is a soft delete now
  (`models.py:164-168`), hard delete keeps the widget (`models.py:827-836`), and the threshold
  is `stale_after_minutes`, not the 2 h of FUTURE.md:162.

### 2.2 Candidate rules

A pair is **(N, O)**: N the new row, O the possible old twin.

**Eligibility (all must hold):**

| Rule | Why |
|---|---|
| Both `source = notifier`, both active (`deleted_at IS NULL`), neither locked (`is_static`) | Manual rows are already adopted by key (`routes_api.py:234-241`); stream rows have their own link offers; a locked row gets no registers, so "stale" means nothing. |
| Keys differ: different `host` (move) or same host, different `container_name` (rename) | |
| N is fresh (`not is_docker_status_stale`, `models.py:365-377`, on `stale_after_minutes`) | |
| O's `docker_status` is reported and is not `running` (exited, stopped, dead, ...) **or** O has been silent (`now - last_api_update`) for at least `duplicate_stale_minutes` (default 30, below) | A reported stop counts at once: at register time O is often still fresh but just sent `die`/`stop`. Only a silently quiet O waits (Q8). |
| The pair has no `dismissed` record (§2.6) | |

**The duplicates threshold `duplicate_stale_minutes` (Q8, operator 2026-12-17).** Separate from
`stale_after_minutes` (5 min, which drives the Container check): a notifier restart, a host reboot or
a slow refresh makes O quiet for a few minutes without anything having moved, and offering a merge
then is a false positive. 30 minutes is long enough to ride those out and short enough that a real
move is offered the same session.

| Aspect | Rule |
|---|---|
| Name | `duplicate_stale_minutes` (int, minutes) |
| Default | 30 |
| Range | 5-1440 (5 = never tighter than the Container check's default; 1440 = one day). Out of range: the UI and API refuse it; a bad env/settings.yml value logs a warning and falls back to the default. |
| Precedence | env `DUPLICATE_STALE_MINUTES` > Settings (DB, `settings_store` key `duplicate_stale_minutes`) > `settings.yml` key > default. Same layering and origin reporting as the backup settings (`backups.effective_settings`, `backups.py:107-146`): an env-pinned value shows read-only with its variable name. Add the key to `settings_loader.VALID_KEYS` / `DEFAULT_VALUES` (`settings_loader.py:19-75`). `stale_after_minutes` itself stays settings.yml/env only. |
| UI | Settings → Duplicates, one number field above the open matches ("Offer a match when the old entry has been silent for N minutes; a stopped or exited container counts at once"). |
| API | `GET` / `PUT /api/v1/settings/duplicates` `{stale_minutes, origin}` (rev 10, `duplicates` feature); MCP passes through. |
| Change takes effect | at the next register or scan; existing open matches are re-evaluated then (§2.3, last bullet). |

**Evidence (at least one strong, or two medium):**

| Evidence | Strength | Notes |
|---|---|---|
| Same `container_name` and same image repository (`image_ref` minus tag, via `image_ref.parse()`) | strong | The plain move. Tag may differ (moved and upgraded). |
| A shared exposure `hostname` (`service_exposure.hostname`) | strong | Covers moves and renames. |
| A shared URL whose source is `ui_edit` or `explicit_label` | strong | Same as FUTURE.md. |
| Same `stack_name` and same image repository | medium | The compose-service rename. |
| Same normalized `container_name` (lowercase, `-`/`_` stripped) and same image repository | medium | `homeassistant` ↔ `home-assistant`. |
| Same `friendly_name` (case-insensitive) with `explicit_label` source on **both** rows | medium | Design call (§4.4): a compose label travels with the stack, so it is real evidence, but names like "Database" repeat across stacks, so never strong alone. A `ui_edit` friendly name on N is rare (N is minutes old) and does not count. |
| Same published host port + protocol, or same network alias | weak | Shown in the comparison only; never a trigger (ports differ by host, aliases repeat across stacks). |

`image_name` alone (`models.py:92`) is not used: it is the short repo name and collides
(`postgres`). `image_ref` (`models.py:97`) is the canonical form. Several O for one N: all are
listed, ranked by evidence; the notice shows the best one.

**Active-active** (both sides fresh and running) is never a candidate. When one side dies it
becomes one; that is the FUTURE.md "useful false positive", answered by Dismiss.

### 2.3 When it is computed

- **At register time when a new row is created** (the `else` branch, `routes_api.py:337-381`),
  after the flush, inside `_UPSERT_LOCK`. DB only, no network. One query over active notifier rows
  (tens to hundreds; no index needed, but the query is bounded to `source = notifier AND
  deleted_at IS NULL`). The result is stored, not recomputed per page.
- **Later registers of a row with no match yet (design call, 2026-12-17):** with a 30-minute
  threshold, an O that is merely silent is usually *not* yet stale when N is created, so the
  create-time check alone would miss the plain "docker01 went away" move until someone opened
  Settings. A register of an existing notifier row that has no `entry_match` row re-runs the same
  check, throttled in memory to once per entry per `duplicate_stale_minutes` (a dict of entry id →
  last check time, reset on restart; the single gunicorn worker makes that safe). Same query,
  same lock, no network. The badge then lights up about 30 minutes after the move.
- **On demand:** opening Settings → Duplicates, and `POST /api/v1/duplicates/scan`, rescan all
  active notifier rows (dict buckets by name, image repo, hostname: O(n), not O(n²)) and
  upsert open matches. This catches O going stale after N was created (notifier on docker01
  down, not "exited").
- **No background job.** The triggers above cover it; a job would only find pairs nobody looks at.
- A match whose eligibility no longer holds (O came back and is running, or either row was
  deleted) is dropped on the next scan or register of either row.

### 2.4 Storage: table `entry_match`

Same shape as `stream_link_offer` (`models.py:963`):

| Column | Notes |
|---|---|
| `id` | |
| `new_entry_id` FK `service_entry.id` ON DELETE CASCADE, indexed | |
| `old_entry_id` FK `service_entry.id` ON DELETE CASCADE, indexed | |
| `kind` | `move` / `rename` |
| `reasons` JSON | evidence list, for the notice and comparison |
| `status` | `open` / `merged` / `dismissed` |
| `created_at`, `resolved_at`, `resolved_by` (username or API key name) | |
| `snapshot` JSON | on merge: the losing values of every field that changed (§2.7, Q11) |

Unique `(new_entry_id, old_entry_id)`. FK indexes in the same migration (CLAUDE.md Database
Rules). Rows survive as the record of merges and dismissals.

### 2.5 Where it surfaces

- **Notice on N's Edit page**, the link-offer shape (`templates/edit_entry.html:10-30`):
  "Looks like `foo` on docker01 (stale since 10:42): same image, same hostname. **Move here** /
  **Not the same**". O's Edit page gets the mirror notice ("may have moved to docker02").
- **Settings → Duplicates** (new section in `settings_sections.py`): open matches, side-by-side
  comparison (§2.7 table, differing fields only), Merge, Not the same; a "Resolved" list below.
- **Count badge** on the Settings nav, as the streams section does for offers
  (`templates/settings.html:32-36`). One `COUNT(*)` of open matches per Settings render.
- **Dashboard views:** no marker in 0.15.0 (Q9): the Edit notices and the Settings badge only.
  If a marker is added later, it comes from **one** query of open-match entry ids per page, never
  per row (parked in FUTURE.md when c1 ships).
- **Management API / MCP:** `GET /duplicates`, `POST /duplicates/scan`,
  `POST /duplicates/{id}/merge`, `POST /duplicates/{id}/dismiss`, `GET`/`PUT
  /settings/duplicates` (the threshold, §2.2). MQTT: none (no new topic).

### 2.6 Dismiss

"Not the same" sets `status = dismissed`. That pair is never offered again (the scan skips
it). A third host appearing is a new pair. No "intentionally replicated" flag (still YAGNI,
FUTURE.md:205-208).

### 2.7 Merge: keep O's id, absorb N (decided, Q1)

**Two options:**

| | A: merge into N, soft-delete O | **B: O survives, takes N's key and observations; N soft-deleted** |
|---|---|---|
| HA device / entity ids | change (device `<node>_entry_<id>`): HA automations and history break | **unchanged** |
| MQTT topics | move to N's id | **unchanged** |
| Health history, uptime bars | re-parent O's checks to N (history follows the check FK, `models.py:591-594`) | **stays put** (O's checks) |
| Widget, widget values | re-point `widget_id` | **stays put** |
| Work | re-parent many rows | update one row, move N's few rows |
| Loser | O (old key) soft-deleted: a later register for docker01/foo **resurrects it** (`routes_api.py:243-248`) | N (same key as the survivor): register prefers the active row (`routes_api.py:221`); a restore of N is refused by the clash check (`routes_mgmt_api.py:884-890`, `routes_dashboard.py:2063-2069`) |

**B, decided 2026-12-17** (Q1). N is minutes old and holds almost nothing the operator made; O holds
everything. Both options soft-delete the loser, so Settings → Deleted keeps it until the purge.

**Field by field (B), in one transaction under `_UPSERT_LOCK`:**

| Field(s) | Survivor (O) gets | Rule |
|---|---|---|
| `host`, `container_name` | N's | The new key. |
| Observation: `container_id`, `docker_status`, `started_at`, `stack_name`, `image_registry/owner/name/tag/ref`, `image_running_digest`, `image_info`, `networks`, `exposed_ports`, `published_ports`, `last_api_update`, `last_updated`, `notifier_reported_*`, `attributes` | N's | Pure observation; N's is current. |
| Exposures (`service_exposure`) | N's rows re-parented, O's deleted | Then `synthesizer.synthesize_for_entry` (`synthesizer.py:148`). |
| URLs | by provenance (§5) | O's `ui_edit` kept; otherwise N's `explicit_label`/synthesized value. |
| `group`, `sort_priority`, `image_icon`, `description`, `image_repo_url`, `image_update_policy/scope`, `image_tag_pattern`, `friendly_name` | by provenance (§5) | |
| Image update state (`image_update_state/latest/kind/since/provider/detail`) | recomputed | `image_update.apply_register(entry, …, old_ref)` (`image_update.py:327`) with O's old ref, then nudge. |
| `ha_publish` | O's, OR'ed with N's | Operator-owned, register never writes it (`models.py:191-193`). |
| Widget | O's; N's only if O has none | A losing widget stays on N and detaches at purge (`models.py:857`). |
| URL checks (rows) | O's rows; enabled/settings by provenance per check (§5) | Keeps check ids, history, HA entities. |
| Container check | O's row; `last_ok` reset, run requested (`jobs.request_run`) | |
| Service checks | O's kept; N's (if the operator added any) re-parented to O | |
| N's check history | dropped with N | Minutes of data. |
| `is_static`, `source` | unchanged | Both unlocked notifier rows by eligibility. |
| Other open matches | those naming N deleted; those naming O re-evaluated | |

**MQTT / Home Assistant:** nothing special to call. O's `host` change is in `_ENTRY_ATTRS`
(`notify_state.py:60`), so the commit listener requests a sync that republishes O's payloads; N's
`deleted_at` takes it out of `_active_entries()` (`notify_state.py:301`), so `full_sync`
clears its state topics and `sync_discovery` clears its discovery configs
(`notify_state.py:493-560`), which removes N's HA device if it had `ha_publish`. A test asserts
both.

**Audit:** the management API merge/dismiss writes an `ApiAudit` row via `audit()`
(`routes_mgmt_api.py:293-309`) with the changed fields. UI writes are not audited today (the log
is API-only, `templates/partials/settings/audit_log.html:3`); the `entry_match` row
(`resolved_by`, `snapshot`) plus an INFO log line is the UI record. Not a new audit mechanism.

**Undo:** none beyond the soft-deleted N. `snapshot` keeps O's overwritten values for manual
repair (Q11).

### 2.8 Rename

Same flow, `kind = rename`: same host, different name, evidence from stack + image, hostname or
URL (§2.2). The merge rewrites O's `container_name`. In scope (Q10, decided); it costs one rule
row. A friendly name (§4.4) keeps the dashboards showing the same name across the rename.

## 3. Per-field provenance

### 3.1 Which fields

| Field | Where | Label today | Label in rev 10 |
|---|---|---|---|
| `internalurl`, `externalurl` | `service_entry` | yes | unchanged (already have provenance, `models.py:167-168`) |
| `image_icon` | `service_entry` | yes (`.icon`) | |
| `group_id`, `sort_priority` | `service_entry` | yes | (replaces `register_field_ownership`, §3.4) |
| `description` | `service_entry` | | yes |
| `image_update_policy`, `image_update_scope`, `image_tag_pattern` | `service_entry` | | yes |
| `image_repo_url` | `service_entry` | | yes |
| URL check `enabled` | `health_check` (internal/external rows) | yes (`.internal.health`) | |
| URL check settings (`mode`, `interval_seconds`, `timeout_seconds`, `verify_tls`, `cert_min_days`) | `health_check` | | yes |
| `friendly_name` (new column, §4.4) | `service_entry` | | yes |

Not given provenance: `ha_publish`, `ha_exclude`, `is_static`, widget, service checks (operator
only, register never writes them); observation columns (no ownership, CLAUDE.md).

### 3.2 Storage: `<field>_source` columns

- `service_entry`: `image_icon_source`, `group_source`, `sort_priority_source`,
  `description_source`, `image_repo_url_source`, `image_update_policy_source`,
  `image_update_scope_source`, `image_tag_pattern_source` (String(16), nullable).
- `health_check`: `enabled_source`, `settings_source` (the five settings travel as one object
  from a label and one form from the UI, so one source covers them).
- `friendly_name_source` arrives with the `friendly_name` column in its own migration (phase a3,
  §4.4, §6); no backfill (the column is new, every row starts NULL / NULL).
- Values: `ui_edit`, `explicit_label`, NULL (auto). URLs keep `synthesized` too.

**Why columns, not one JSON map:** the existing pattern is columns (`internalurl_source`,
`externalurl_source`, `name_source`, `models.py:167-168`, `210`), the field set is closed and
small, the export already models a source per value (`UrlValue`, `export_format.py:135-137`),
and a JSON column needs reassign-on-write to be tracked. A JSON map would only win if label
fields arrived without migrations; every rev-10 field except `friendly_name` already has its value
column, and that one needs a migration anyway.

**Migration (one, phase a), with backfill:**

| Column | Backfill |
|---|---|
| `description_source`, `image_repo_url_source` | `ui_edit` where the value is non-NULL (register never wrote them) |
| `image_update_*_source` | `ui_edit` where policy ≠ `auto` / scope or pattern non-NULL |
| `group_source` / `sort_priority_source` | Docker rows: `explicit_label` if equal to `notifier_reported_*`, `ui_edit` if different or nothing reported; manual/stream rows: `ui_edit` where set |
| `image_icon_source` | Docker rows: `ui_edit` if the icon ≠ the derived `<image name>.svg` (`image_utils.py:128-133`, `safe_icon_filename`), else NULL; manual/stream: `ui_edit` where set (Q7) |
| `settings_source` | `ui_edit` where any setting is non-default (register never wrote them) |
| `enabled_source` | NULL: no record of what the notifier sent, and today's register overwrites it anyway |

### 3.3 The rules

One helper (`provenance.py`, pure) used by register, UI, management API, importer and merge:

1. **A UI edit wins.** UI and management API writes set `ui_edit`, **only for fields whose
   value actually changed** (the `entry_rules.set_url` pattern, `entry_rules.py:153-166`).
   Today the Edit form rewrites the icon on every save (`routes_dashboard.py:1566-1576`); with a
   blanket rule, saving a description would freeze the icon.
2. **A label writes only when the source is not `ui_edit`**, and sets `explicit_label`.
3. **Auto** (derived icon, synthesized URL, default) writes only when the source is NULL (or
   `synthesized` for URLs).
4. **Absent means leave alone.** Detected with `payload.model_fields_set`, never `in canonical`:
   `canonical = payload.model_dump()` (`routes_api.py:443`) puts every key in the dict.
   - Today `key in canonical` at `routes_api.py:294` is always true; it only works because
     `parse_bool(None)` is None (`image_utils.py:94-99`).
   - **Flag (trust the code):** `routes_api.py:318-323` therefore clears `networks` /
     `exposed_ports` / `published_ports` when a payload omits them, despite the comment.
     Harmless with today's notifier (it always sends them) and consistent with the
     safe-degradation rule, but phase (a) switches these to `model_fields_set` too and a test
     pins it.
5. **Explicit `null` from a label-aware producer clears a label-owned value** (rev 10, decided
   Q4): when the field is in `model_fields_set`, the value is null, and the source is
   `explicit_label`, the field returns to auto (source NULL, value NULL / default / re-derived).
   A `ui_edit` value is untouched; a NULL-source value is untouched. This fixes "a removed URL
   label sticks forever" (notifier-labels §4) without guessing. It covers the new rev-10 keys
   (each behind its own feature flag, §4.2) **and** the existing label keys `internalurl`,
   `externalurl`, `image_icon`, `group_name`, `sort_priority` and the two toggles, behind the
   `label_clear` flag (§4.2), so a notifier only sends those nulls to an STD that understands them.
   - **Exception, toggles:** a removed `.health` label drops ownership (source NULL) but keeps
     the current `enabled` value, so no check turns itself off (Q5).
6. **Clearing a field in the UI resets it to auto** (source NULL), as URLs already do (PRD
   §8.7). The one exception is group: the Edit page gets "No group (keep ungrouped)", which
   stores NULL with `ui_edit`. That fixes the FUTURE.md "deliberately ungrouped" bug.
7. **Reset to label/auto:** each provenance-carrying field on the Edit page shows a small badge
   (`set in UI` / `from label` / `auto`) and, when `ui_edit`, a **Reset** link. Reset = rule 6
   (source NULL, value cleared); the next register refills it from the label or auto. The
   management API takes `"reset": ["icon", "description", …]` on `PATCH /entries/{id}` (and
   `reset: true` on the URL check settings), and `EntryOut` / `CheckOut` gain a `sources` map.
8. **Locked entries** stay as today: register skips them entirely (`routes_api.py:227-232`).

### 3.4 `register_field_ownership`

Today it governs only group and sort (`routes_api.py:328-336`, validated at `app.py:134-145`).
Under provenance:

- `user_wins` (default) = the rules above. Behaviour change: a NULL group no longer means
  "unset" when the operator chose "No group".
- `notifier_wins` = labels beat `ui_edit` for group and sort only (today's behaviour).
  **Deprecated** in 0.15.0 with a startup warning; removed in a later minor (Q6, decided). The importer
  warning at `importer.py:1399` stays until removal.
- The `notifier_reported_*` capture columns stay (the importer reads them,
  `importer.py:756-764`).

### 3.5 Fixing the existing clobbers

- **Icon** (`routes_api.py:305-306`, the derived icon from `image_utils.py:128-133`): write
  `image_icon` only when `image_icon_source` is not `ui_edit`. A payload `image_icon` (label)
  sets `explicit_label`; a derived icon writes only when the source is NULL. The icon download
  in `resolve_image_metadata` still runs before the lock (cached on disk); skipping it for
  `ui_edit` rows is an optimisation, not required.
- **Toggles** (`routes_api.py:292-297`): write `enabled` only when the check's `enabled_source`
  is not `ui_edit`; set `explicit_label` when written. UI toggles (`check_form.apply_rows`,
  `check_form.py:527`) and the API (`check_form.apply_check_values`, `check_form.py:565`) set
  `ui_edit` on change.
- **New rows** (`routes_api.py:376-377`): an absent toggle produces `enabled = False`, which is
  the same as `ensure_url_checks`' default (`models.py:395-412`); the value is fine, but it must
  record source NULL, not `explicit_label`, so a merge (§5) or a later label treats it as
  "nobody chose". Only a toggle in `model_fields_set` gets `explicit_label`.
- **Adopted manual rows** (`routes_api.py:234-241`): their operator values are `ui_edit` by
  the backfill (manual rows) or by the Add page, so adoption no longer lets labels overwrite
  them. This is a behaviour change (today labels overwrite an adopted row's toggles and icon);
  CHANGELOG says so.

### 3.6 Export and import (PRD §20.2)

- **Entry fields:** keep the existing rule, made general: a Docker entry exports a field only
  when its source is `ui_edit` (today URLs, `export_format.py:270-280`; the icon only when
  locked, `export_format.py:300`). Manual and stream entries export every set field, as today.
  Label-owned values are not exported: compose re-supplies them at the next register, and
  importing them would turn them into `ui_edit` and freeze them.
- **Import writes `ui_edit`** for every entry field it sets (it is operator state), including
  the icon, now that an imported icon survives register.
- Decided (Q12): label-owned values are omitted, as URLs already are. `friendly_name` follows the
  same rule (§4.4).
- **Checks** are exported whole (`CheckRecord`, `export_format.py:155-170`). Add optional
  `enabled_source` / `settings_source` to `CheckRecord`; import restores them, so a label-owned
  toggle stays label-owned. Older files lack them: import treats them as `ui_edit` when the value
  differs from the default, else NULL.
- Format stays `format_version: 1`: the readers are lenient (`extra="allow"`,
  `export_format.py:11-13`), additions are optional. Legacy (format 0) import unchanged.
- `entry_match` rows are not exported (they describe this install's rows).

## 4. New register fields and labels (API revision 10)

### 4.1 Fields

All optional, all non-strict like the rest of `RegisterPayload` (labels arrive as strings), all
validated by the same functions the management API uses. Provenance per §3.3.

| Label | Payload key | Type | Validation (shared with) | Clear (rev 10 null) resets to | Feature flag |
|---|---|---|---|---|---|
| `dockernotifier.std.description` | `description` | str | ≤ 255 (`entry_rules.validate_basic`, `entry_rules.py:35-47`) | NULL | `description` |
| `dockernotifier.std.image_update.policy` | `image_update_policy` | str | `auto`/`tags`/`digest`/`off` (`image_tags.POLICIES`, `image_tags.py:15`; API at `routes_mgmt_api.py:734-742`) | `auto` | `image_update_policy` |
| `dockernotifier.std.image_update.scope` | `image_update_scope` | str | `any`/`minor`/`patch` (`image_tags.SCOPES`, `image_tags.py:16`) | NULL (global default) | `image_update_scope` |
| `dockernotifier.std.image_update.tag_pattern` | `image_tag_pattern` | str | `image_tags.validate_tag_pattern` (`image_tags.py:154`) | NULL | `image_tag_pattern` |
| `dockernotifier.std.image_repo_url` | `image_repo_url` | str | http(s), ≤ 512 (`entry_rules.validate_image_repo_url`, `entry_rules.py:70-78`) | NULL (derived link) | `image_repo_url` |
| `dockernotifier.std.internal.check.<setting>` / `.external.check.<setting>`, settings `mode`, `interval`, `timeout`, `verify_tls`, `cert_min_days` | `url_checks: {internal: {...}, external: {...}}` | nested model, `extra="forbid"`, fields as `mgmt_schemas.UrlCheckSettings` (`mgmt_schemas.py:137-146`) **minus `enabled` and `ha_exclude`** | ranges via `check_form.validate_url_check_settings` (`check_form.py:281-306`): interval 30-86400, timeout 1-60, cert 1-365 | each setting NULL / default | `url_checks` |
| `dockernotifier.std.attr.<k>` | `attributes` | dict | `streams.check_attributes` (`streams.py:145`): ≤ 32 keys `^[A-Za-z0-9_.-]{1,64}$`, scalar values ≤ 256 chars | n/a: observation, overwritten when present | `attributes` |
| `dockernotifier.std.friendly_name` | `friendly_name` | str | trimmed; empty/whitespace = null; ≤ 128 (`entry_rules.validate_friendly_name`, new, shared with the management API and the forms; §4.4) | NULL (display falls back to `container_name`) | `friendly_name` |

Notes:

- **Validation failure is a 400 for the whole payload** (decided, Q15), like every register field
  today and consistent with `extra="forbid"`. The notifier must therefore validate before sending
  (§4.3), or one bad label stops that container registering. (Rejected: STD drops an invalid field
  with a warning; it would make the contract lenient in one place only.)
- `enabled` stays on the existing flat keys (`internal_health_check_enabled`), not inside
  `url_checks`: no second way to say the same thing.
- `url_checks.<which>` as a unit owns `settings_source`; a label object that sets only
  `interval` still owns the whole settings group (the other settings keep their values).
- `attributes` reuses the existing column (`models.py:206`, stream entries today). Display
  only, never read in logic (the stream rule). Docker entries show it in the details panel.
  No provenance: pure observation. Absent leaves it alone; `{}` clears it.
- `image_update_*` written by a label nudges the image check as a policy change does today.

### 4.2 Revision and feature flags (Q14: one flag per field)

- `API_REVISION = 10` (today 9, `api_version.py:9`), one row in `API_REVISION_HISTORY` and the PRD
  §18.1 table: the register fields above (including `friendly_name`), the null-clearing semantics,
  `friendly_name` / `display_name` / `sources` / `reset` in the management API (§3.3, §4.4), the
  duplicates endpoints and the duplicates threshold setting (§2.2, §2.5). One row for the release,
  as revisions 5 and 6 did (`docs/decisions.md`, 2026-11-22 entry).
- **One feature flag per register field** in `FEATURES` (`api_version.py:48-49`), decided Q14
  (changed from the recommended single `label_settings`). Each flag is named after its payload key,
  as `image_info`, `network_details` and `docker_health` already are:

| Flag | Gates (register) | Null for that key |
|---|---|---|
| `description` | `description` | clears an `explicit_label` value (§3.3 rule 5) |
| `image_update_policy` | `image_update_policy` | idem (back to `auto`) |
| `image_update_scope` | `image_update_scope` | idem |
| `image_tag_pattern` | `image_tag_pattern` | idem |
| `image_repo_url` | `image_repo_url` | idem |
| `url_checks` | the nested `url_checks` object (one key, one flag; its five settings travel together, §4.1) | `url_checks.<which>: null` clears that check's label-owned settings |
| `attributes` | `attributes` | n/a: observation; `{}` clears, absent leaves alone |
| `friendly_name` | `friendly_name` (§4.4) | clears an `explicit_label` value |
| `label_clear` | no new key: explicit `null` on the **existing** label keys `internalurl`, `externalurl`, `image_icon`, `group_name`, `sort_priority`, `internal_health_check_enabled`, `external_health_check_enabled` clears an `explicit_label` value (toggles: drop ownership, keep the value, Q5) | that is the whole flag |

  Plus `duplicates` for the management API side (§2.5).
- **A new field's flag implies null-clear for that field (design call).** Every rev-10 key ships
  with its null semantics on day one, so no STD can accept the key without understanding its null;
  a second flag per key would gate nothing. `label_clear` exists only because the **existing** keys
  predate the semantics: on STD ≤ 0.14.0 a null on them reads as "absent" (`routes_api.py:259-266`,
  `294-297`, `328-336`), so it is harmless there, but the notifier must not *rely* on a clear until
  STD advertises it.
- **Why per field matters:** a later STD can add one field (or retire one) and the notifier gates
  exactly that key; a 400 that blames one key marks only that flag rejected (§4.3), instead of
  turning off every label field at once.
- A producer that advertises nothing new (older notifier) never sends null for these keys
  (`_to_canonical` only copies present labels, `notifiers/service_tracker_dashboard.py:112-152`),
  so absent stays "leave alone" (safe degradation).

### 4.3 Notifier 0.10.0 follow-up (ships after STD 0.15.0)

Consumer leads, producer follows (CLAUDE.md ordering rule). Notifier 0.8.0 is `docker_health`
(already queued); this is a notifier prompt for 0.10.0, written when STD 0.15.0 is tagged:

- **Gate per key:** send each rev-10 key only when `feature_supported("<key>")` for its own flag
  (§4.2 table; the per-feature gate 0.6.0 added). Unsupported: drop that key with one log line, as
  for `network_details`.
- **Map labels:** add the keys to `_PASSTHROUGH` / `_LEGACY_TO_CANONICAL`
  (`notifiers/service_tracker_dashboard.py:20-57`); build `url_checks` from
  `internal.check.*` / `external.check.*`; build `attributes` from `attr.*`; map
  `dockernotifier.std.friendly_name` → `friendly_name`.
- **Validate locally** with the same limits (§4.1); an invalid label is dropped with a warning,
  never sent (STD 400s the whole register, Q15).
- **Send null for a removed label:**
  - a rev-10 key: when its own flag is advertised, send the value, or `null` when the label is
    absent (`attributes`: `{}` when no `attr.*` label is present);
  - the existing keys (`internalurl`, `externalurl`, `image_icon`, the two toggles, `group_name`,
    `sort_priority`): send `null` for an absent label **only when `label_clear` is advertised**;
    otherwise keep today's behaviour (omit).
  That is what lets STD clear a label-owned value (§3.3 rule 5).
- **Rejection retry:** a 400 blaming a rev-10 key marks **that key's** flag rejected, per the 0.6.0
  mechanism; the other keys keep flowing.

### 4.4 Friendly name (operator, 2026-12-17)

An entry can have a **friendly name**; when set, it is the name STD **displays**. It is never the
identity: `(host, container_name)` stays the register key, move detection matches on
`container_name`, and every id (HA, MQTT, API) is unchanged.

**Field and validation**

| Aspect | Rule |
|---|---|
| Column | `service_entry.friendly_name` String(128), nullable; `friendly_name_source` String(16), nullable (§3.2). All sources (notifier, manual, stream). |
| Max length | 128, design call (the operator suggested ~100): equal to `NAME_MAX` (`entry_rules.py:23`, = `container_name`), so a friendly name is never shorter than the name it replaces and a long stream item name can be copied in whole. |
| Normalisation | trimmed; empty or whitespace-only = NULL; control characters (newline, tab) refused (it is one line in tiles, HA device names and MQTT payloads). |
| Validator | `entry_rules.validate_friendly_name(raw) -> (value, errors)` (new), the one function used by register (§4.1), the management API, the Add/Edit forms and the importer. |
| Uniqueness | none. `entry_rules.find_duplicate` (`entry_rules.py:81-88`) keeps matching `(host, container_name)` only; two entries may share a friendly name (display only). |
| Provenance | §3.3 rules: UI/API edit sets `ui_edit` (only on change); a label writes only when the source is not `ui_edit` and sets `explicit_label`; explicit null from a `friendly_name`-flagged producer clears an `explicit_label` value (Q4 rule); clearing in the UI = NULL/NULL (rule 6); Reset as rule 7. No "auto" value: unset means "show `container_name`". |
| Stream entries | the snapshot contract does not change (§18.5 stays as is); a stream snapshot never writes `friendly_name`, so it survives every snapshot. `name_source` (`models.py:210`) keeps governing `container_name` only. |

**Set by**

| Where | Change |
|---|---|
| Add page (`templates/add_entry.html`) | optional "Friendly name" field under Name. |
| Edit page (`templates/edit_entry.html:49`) | "Friendly name" field with the §3.3 badge and Reset. Docker entries: the container name stays shown, read-only, as secondary text under it. Manual/stream entries keep their editable Name (the key) next to it. |
| Management API | `EntryCreate` / `EntryPatch` (`mgmt_schemas.py:172`, `:188`) gain optional `friendly_name` (null or "" clears); `EntryOut` (`mgmt_schemas.py:620`, serializer `mgmt_serializers.py:150-154`) gains `friendly_name` and `display_name` (friendly name or `container_name`); `name` stays `container_name` (no contract change for clients); `sources.friendly_name`; `reset: ["friendly_name"]`. `GET /entries?q=` (`routes_mgmt_api.py:571-575`) matches `friendly_name` too. `mgmt_openapi.py` `OPERATIONS` updated (its test enforces it). |
| MCP (`mcp/std_mcp.py`) | pass-through: `create_manual_entry` / `update_entry` take `friendly_name`; `get_entry` / `list_entries` return what the API returns. |
| Register | `dockernotifier.std.friendly_name` → payload `friendly_name`, rev 10, flag `friendly_name` (§4.1, §4.2). Phase b. |
| Import | §3.6: `EntryRecord` (`export_format.py:174`) gains optional `friendly_name`; Docker entries export it only when `ui_edit`, manual and stream entries when set; import writes `ui_edit`. Older files lack it: nothing is written. The import matcher keeps matching on identity. |

**Display: one helper.** `ServiceEntry.display_name` (property: `friendly_name or container_name`)
is the only way templates, serializers and HA/MQTT builders get the shown name.

| Code | Today | Change |
|---|---|---|
| `templates/dashboard.html:95`, `:99` | name cell = `container_name` | `display_name`; `container_name` as secondary text when a friendly name is set |
| `templates/tiled_dash.html:85` (icon alt), `:94` (name + `title`) | `container_name` | `display_name`; the `title` tooltip carries `container_name` |
| `templates/compact_dash.html:33`, `:41` | `container_name` (+ tooltip) | `display_name`, tooltip `container_name` |
| `templates/partials/compact_details.html:12` (detail panel title) | `container_name` | `display_name`, container name as subtitle |
| Delete confirms: `data-container-name` in `dashboard.html:243`, `tiled_dash.html:191`, `:239`, `compact_details.html:39`, `edit_entry.html:230`; aria labels `tiled_dash.html:202` | `container_name` | `display_name` (what the operator recognises) |
| Settings → Deleted (`partials/settings/deleted.html`), Home Assistant (`partials/settings/home_assistant.html`, sort at `routes_dashboard.py:509`), Widgets attach list (`partials/settings/widgets.html`, order at `routes_dashboard.py:654`) | `container_name` | `display_name` shown and sorted on; container name secondary |
| Flash messages on add/edit/restore/convert/unlink (`routes_dashboard.py:1364`, `1646`, `2076`, `2366`, `2411`) | `container_name` | `display_name`; the duplicate message (`entry_rules.duplicate_message`) keeps `container_name` (it is about the key) |

**Sort and search** use the friendly name; search also matches `container_name`:

- Sort: `view_helpers._within_bucket_sort_key` (`view_helpers.py:158-163`) sorts on
  `display_name.lower()`; that covers all three views (`group_and_sort_services`).
- Search: `static/js/dashboard.js:118-158` (`initFilter`). Today the Dashboard branch reads
  `data-container` (`dashboard.html:56`) and Compact/Tiled read the `.container-name` text. Each
  row/tile gets one `data-names` attribute (display name and container name, lowercased); all
  three branches match on it (plus the group/stack/host they match today).
- Host label for same names (`view_helpers.duplicate_name_ids`, `view_helpers.py:277-290`, the
  `tile_show_host: duplicates` mode): design call, compute it on `display_name`: the point is to
  tell apart tiles that *look* the same.

**Home Assistant and MQTT** (identifiers never change: `<node>_entry_<id>`, `entry/<id>/…`):

- HA device name: `notify_ha.device_name` (`notify_ha.py:68-73`) uses `display_name`, keeping the
  `(host)` suffix. `entry_device` (`notify_ha.py:95`) is otherwise unchanged.
- MQTT: `notify_state.entry_payload` `name` (`notify_state.py:226`) and `check_payload`
  `entry_name` (`notify_state.py:139`) carry `display_name`. Design call: both payloads gain an
  additive `container_name` key, so an automation that matched on the container name has a stable
  field. The image-update payload `title` fallback (`notify_state.py:208`) uses `display_name`.
- Resync: add `friendly_name` to `_ENTRY_ATTRS` (`notify_state.py:60-62`); the commit listener then
  requests the sync that republishes the state payloads and the discovery configs (new device name).
  A test asserts a friendly-name change republishes and keeps every id.

**Other consumers**

| Consumer | Uses | Why |
|---|---|---|
| Ports page and `GET /ports` (`ports.py:145`) | `container_name`, plus `display_name` as a tooltip / additive field | It is the Docker view of who holds a port. |
| Image updates (`GET /image-updates`, `image_update.py:921`; Settings list) | UI shows `display_name`; API rows keep `name`, add `display_name` | Operator-facing list; API stays compatible. |
| Health summary failing list (`routes_mgmt_api.py:1084`) | keeps `name`, adds `display_name` | Same. |
| Stream link offers | `container_name` | Offers match a stream item to a manual entry **by name** (the key). |
| Audit (`ApiAudit`) | `container_name` | Identity. A friendly-name change audits as `{"friendly_name": [old, new]}`. |
| Logs, `entry_rules.duplicate_message`, restore clash messages | `container_name` | They are about the key. |
| Page titles | n/a | `templates/base.html:7` is a fixed title; nothing per entry. |

**Moves and merge**

- Candidates match on `container_name` (§2.2), never on friendly name as identity.
- Design call: an identical friendly name is **medium** evidence only when both rows hold it as
  `explicit_label` (a label that travelled with the compose file); never strong, so it needs a
  second medium to trigger (§2.2 table). A friendly name is also shown in the comparison.
- Merge carries `friendly_name` like any provenance field (§5, Q2 rules with the per-field flip).

**PRD impact** (for the build phases): §5 (new schema subsection, after §5.14), §8.7 (provenance
generalised), the dashboard views (§9.4/§9.5/§13.6 or a consolidated note in the new §26), §14.3
(entries API fields), §14.7 (MCP), §15.5 (host label on duplicate names now uses the display
name), §17.3 (MQTT payload `name`/`entry_name`/`container_name`), §17.4 (HA device name), §18.1
(revision 10 row), §20.2 (export field), §22 (contract and the per-field flags), new §26.

## 5. How the two parts interact

**Merge applies provenance field by field** (§2.7 rows "by provenance"):

1. The higher source wins: `ui_edit` > `explicit_label` > `synthesized` > NULL.
2. Tie on `ui_edit`: **O's** value (the long-lived operator choice), unless the operator flips it
   on the comparison screen.
3. Tie on `explicit_label` or NULL: **N's** value (it is what compose says now).
4. The survivor's `<field>_source` becomes the winner's source.

So **a label on N does not beat a UI value on O**: that would break "a UI edit always wins".
The comparison screen shows it ("label on docker02 says `Media`; your UI edit `Apps` is kept;
Reset after the merge to hand it to the label"). The comparison preselects each differing
field's winner by these rules and lets the operator flip any of them (only differing,
operator-settable fields are listed; usually 0-3 rows). Decided 2026-12-17 (Q2).

Labels also shrink the problem: settings kept in compose follow the container, so after a
move N already carries them and the merge has little to decide.

## 6. Phasing

Each phase is one Sonnet build prompt, one session, one commit with its docs. Phases
a1→a2→a3→b→c1→c2 in that order; the release is **0.15.0** after c2. The notifier **0.10.0** prompt
follows the tag (notifier 0.8.0 is `docker_health`).

**Sizing: friendly name is its own phase a3.** a2 was already a full session (badges + Reset on
every field, `sources`/`reset` in the API, export/import rules); friendly name adds a migration, a
validator, two forms, the API/OpenAPI/MCP, every display site, sort/search JS and HA/MQTT. Folding
it into a2 would make one prompt too large to review, so it follows a2 (it needs the a1 provenance
core and a2's badge/Reset/`sources` plumbing). Its register field still lands in b with the other
rev-10 keys.

| Phase | Scope | Tests (highlights) | CHANGELOG / PRD |
|---|---|---|---|
| **a1 `prov-01`** provenance core | Migration (columns + backfill + nothing else); `provenance.py`; register rules incl. `model_fields_set`; icon and toggle fixes; group/sort onto provenance, `notifier_wins` deprecation warning; UI/API writes set `ui_edit` on change only | Icon chosen in UI survives N registers; derived icon still fills NULL; UI-disabled check stays off with label `true`; label still drives a NULL-source toggle; new-row absent toggle has NULL source; saving the Edit page unchanged sets no source; "No group" survives `user_wins`; `notifier_wins` keeps today's behaviour; absent `networks` no longer clears; migration backfill cases (incl. the Q7 icon rule); adopted manual row keeps its icon | Fixed: icon and toggles no longer overwritten; Changed: adopted manual entries keep their settings; Deprecated: `notifier_wins`. PRD: §8.7 generalized to all provenance fields, new schema subsection §5.15, new §26 |
| **a2 `prov-02`** provenance surfaces | Edit page badges + Reset; `sources` in `EntryOut`/`CheckOut`; `reset` on PATCH; export rule and `CheckRecord` sources; import writes `ui_edit`; MCP passes through | Reset then register refills from label; API `sources` values; export omits label-owned values, keeps `ui_edit`; round trip of check sources; old export file defaults; OpenAPI registry lists the change (`mgmt_openapi.py` test) | Added: "set in UI / from label" badges and Reset. PRD: §20.2, §14.3, §26 |
| **a3 `fname-01`** friendly name (§4.4) | Migration (`friendly_name`, `friendly_name_source`); `entry_rules.validate_friendly_name`; `ServiceEntry.display_name`; Add/Edit fields with badge + Reset; management API create/PATCH/`EntryOut` (`friendly_name`, `display_name`), `?q=`, OpenAPI registry, MCP; every display site in the §4.4 table; sort (`view_helpers`) and search (`dashboard.js` `data-names`); host label on display name; HA device name, MQTT `name`/`entry_name` + additive `container_name`, `_ENTRY_ATTRS`; export/import of the field | Display falls back to `container_name`; empty/whitespace = NULL; 128 limit and control chars refused (form, API); duplicate friendly names allowed, `find_duplicate` unchanged; sort order uses friendly name; search finds by either name (JS test or template attribute test); HA device name changes, identifiers do not; MQTT payloads carry both names; a friendly-name change requests a sync; export: Docker only when `ui_edit`, manual/stream when set; import writes `ui_edit`; **query-count guard unchanged for the three views** | Added: friendly name for entries (UI, API, HA/MQTT). PRD: §5 schema subsection, §14.3, §14.7, §15.5, §17.3, §17.4, §20.2, §26 |
| **b `labels-01`** rev-10 register fields | Schema fields (incl. `friendly_name`) + nested `url_checks` model (`extra="forbid"`); shared validators; null clearing (§3.3 rule 5) for the new keys and, behind `label_clear`, the existing keys; `API_REVISION = 10`; the per-field flags of §4.2 in `FEATURES`; docs/register-api.md label table | Each field: absent leaves alone, value writes `explicit_label`, `ui_edit` blocks it, null clears only `explicit_label`; existing keys: null clears an `explicit_label` URL/icon/group/sort; toggle null keeps value and drops ownership; unknown nested key 400; invalid policy/pattern/URL/interval/friendly name 400 with the API's message; `attributes` limits; `/meta` lists every flag of §4.2; older-notifier payload unchanged behaviour (safe degradation) | Added: description, image update, repo link, check settings, friendly name and attributes from labels; removed labels now clear their value (needs notifier 0.10.0). PRD: §18.1 row 10, §22 contract, §26 |
| **c1 `moves-01`** detection | `entry_match` table + migration (FK indexes); `duplicate_stale_minutes` setting (env > UI > settings.yml > default, §2.2) and `GET`/`PUT /settings/duplicates`; rules engine (pure, from rows); register-time hook (create + throttled re-check, §2.3); Settings → Duplicates list (read-only) + threshold field + nav badge; notices on both Edit pages; `GET /duplicates`, `POST /duplicates/scan` | Each evidence rule (incl. the friendly-name medium rule); eligibility (locked, manual, stream, deleted, active-active excluded); exited-but-fresh O counts at once; silent O counts only after `duplicate_stale_minutes`; setting precedence and range; throttled re-check finds a pair ~threshold after N appeared; dismissed pair not re-offered; scan is O(n) (bucket test); **query-count guard: Dashboard, Tiled and Compact issue a constant number of queries for 10 vs 50 entries with open matches**; Settings badge is one query; register with no twin adds no match | Added: possible-move detection and its threshold setting. PRD: §26, §19 sections list, §4 configuration (new key) |
| **c2 `moves-02`** merge and dismiss | Merge (option B) per §2.7 + §5 with per-field flips; dismiss; `snapshot`; MQTT/HA effects; `POST /duplicates/{id}/merge`, `/dismiss`; MCP tools; FUTURE.md sections removed, dashboard marker (Q9) parked | Field table row by row (incl. `friendly_name`); survivor keeps id, check ids, history, widget; N soft-deleted and restore refused; N's service checks re-parented; exposures re-synthesized; image state recomputed; HA: N's configs cleared, O's republished with new host (publisher stub); audit row via API; merge refused when eligibility no longer holds (409) | Added: merge a moved container into its old entry, keeping history and HA devices. PRD: §26, §17 note, §18.1 (already in row 10) |

Sizing note: if a1 runs long, split the group/sort move to `notifier_wins` into its own prompt.

## 7. Decisions (2026-12-17)

The operator answered all fifteen questions on 2026-12-17. Thirteen follow the recommendation;
**Q8 and Q14 differ** (marked).

| # | Question | Decision |
|---|---|---|
| 1 | Merge survivor | **B: keep the old entry's (O) id**, re-point it to N's host/Docker data; N soft-deleted (§2.7). HA devices, MQTT topics, check history and the widget stay intact. |
| 2 | Merge conflicts | Provenance order, ties to O for `ui_edit` and to N for label/auto, **plus a per-field flip** on the comparison screen (§5). |
| 3 | Auto-flag the old row | **No state change** to O while a match is open (checks, HA "down" stay real); notices + badge only (§1). |
| 4 | Removed label clears its value | **Yes.** Explicit null from a label-aware producer clears only `explicit_label` values, including the existing URL, icon, group and sort keys (§3.3 rule 5; the existing keys behind `label_clear`, §4.2). |
| 5 | Removed `.health` label | **Keep the current on/off**, drop ownership (§3.3 rule 5). |
| 6 | `register_field_ownership: notifier_wins` | **Deprecate in 0.15.0** with a startup warning, remove in a later minor (§3.4). |
| 7 | Icon backfill | **Yes:** mark a Docker entry's icon `ui_edit` when it differs from the derived icon (§3.2). |
| 8 | Staleness for candidates | **Changed from the recommendation** (reuse `stale_after_minutes`): a **separate duplicates-only threshold `duplicate_stale_minutes`, default 30**. An O whose reported `docker_status` is not `running` still counts at once; only a silently quiet O waits the 30 minutes. Fewer false positives during notifier restarts and host reboots (§2.2, §2.3). |
| 9 | Dashboard marker | **Notices + Settings badge only**, no marker in the three views (§2.5). |
| 10 | Renames | **In scope**, `kind = rename` (§2.8). |
| 11 | Undo | **No undo**; the `snapshot` of overwritten values stays on the match row (§2.7). |
| 12 | Export of label-owned values | **Omit** (§3.6). |
| 13 | Settings badge | **Badge from day one** (§2.5). |
| 14 | Feature flags | **Changed from the recommendation** (one `label_settings`): **one feature flag per register field**, plus `label_clear` for null-clearing the existing label keys (§4.2). Finer notifier gating; each new field's flag also covers its own null. |
| 15 | Invalid label value | **400 the whole register**; the notifier validates first (§4.1, §4.3). |

**Added the same day: friendly name** (§4.4), an optional display name for every entry, settable
in the UI, the management API/MCP and by the `dockernotifier.std.friendly_name` label; shown on the
dashboards and in HA/MQTT; identity unchanged. Phase a3 (and b for the label).

**Design calls made by Claude on 2026-12-17, for the operator to confirm** (not operator
decisions): the `duplicate_stale_minutes` name, range 5-1440, env name and Settings → Duplicates
placement (§2.2); the throttled register-time re-check so a silent O is found without a job
(§2.3); flag names = payload key names, and a new field's flag implying its null-clear (§4.2);
friendly name max 128 (not ~100) and control characters refused; `display_name` in API responses
with `name` unchanged; an additive MQTT `container_name` key; the host label for same names
computed on the display name; friendly name as medium move evidence only when label-owned on both
rows; Ports, stream link offers and audit keep `container_name`; friendly name as its own phase a3.
