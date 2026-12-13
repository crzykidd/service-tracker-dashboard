---
name: 2026-12-13-docker-healthcheck-container-check
status: completed        # pending | completed | failed
created: 2026-12-13
model: sonnet
completed: 2026-12-12
result: Container check follows docker_health (API revision 9); migration c8e4a1d7f293; docs, tests (tests/test_docker_health.py) and lint pass; not committed.
---

# Task: Container check honours Docker's healthcheck (GitHub #102), API revision 9

A container that is `running` but whose Docker `HEALTHCHECK` reports `unhealthy` shows
**Up** today. Accept an optional `docker_health` on register, store it, and fail the
Container check on `unhealthy`. STD ships first; notifier 0.8.0 sends the field later,
gated on the new feature flag (CLAUDE.md → Cross-Repo Coordination, ordering rule).

## Operator decisions (2026-12-13, final)

1. `running` + `unhealthy` → the Container check **fails**, so the entry is **Down**
   (existing rollup rule; no new "warn" level).
2. Add a per-entry switch **"Use Docker healthcheck"** on the Container check, default
   **on**. When it's off, health is ignored and the check is today's running-and-fresh test.
3. The healthcheck's last output is **not** in scope. Park it in `docs/FUTURE.md` ("Container
   check: show the Docker healthcheck's last output").
4. This takes **API revision 9**. The 0.14.0 moves/label-settings design
   (`docs/design/2026-11-22-moves-and-label-settings.md`) moves to **revision 10**. Update
   every "revision 9" mention in that design note and in `CLAUDE.md`'s Build Status
   "In flight" line.

## Before you start

- Read `CLAUDE.md` in full: the Register Contract Rules, the Database Rules
  (Alembic, plus an index for any FK) and the Definition of Done.
- PRD §13.8 (Container check), §18.1 (API revision table), §5 (schema).
- Code:
  - `schemas.py`: the register model, `extra="forbid"`;
  - `routes_api.py`: around line 265-280, a `docker_status` change, or a failing container
    check, queues `jobs.request_run`; around line 348 is create;
  - `models.py`: `evaluate_container`, `check_counts`, `CHECK_KIND_CONTAINER`;
  - `jobs.run_container_checks`;
  - `api_version.py`: `API_REVISION`, history, `FEATURES`;
  - `check_form.py`: `container_row_from_entry`, `parse_container`, `apply_container`;
  - the Edit page's Container row template;
  - the detail panel (`/service/<id>/health`) and its Docker pill;
  - `notify_state.py`: the entry state payload;
  - `mgmt_serializers.py`, `mgmt_schemas.py`, `mgmt_openapi.py`: the entries and checks
    responses, and the check update request;
  - `export_format.py` / `importer.py`: the field ownership table, and the checks
    round-trip.

## Working tree check

Run `git status --porcelain` and cross-reference the files this plan needs to modify. If
any have uncommitted changes, list them, stop and report back. Unrelated dirty files are
awareness only. This file is exempt.

## What to do

1. **Register contract (revision 9):**
   - Add optional `docker_health: Literal["starting", "healthy", "unhealthy", "none"] | None
     = None` to the register schema. Any other value is a 400, like every invalid field.
   - `"none"` means "the image has no healthcheck".
   - **Absent or null means "not reported"**: an older notifier sends neither, so leave
     the stored value untouched. Don't collapse that with `"none"`.
   - Bump `API_REVISION` to 9 and add a history row.
   - Add the feature `docker_health` to `FEATURES`, so it appears in `GET /api/v1/meta`.
   - Add a PRD §18.1 row.
2. **Schema:**
   - Alembic migration: `service_entry.docker_health` (nullable string; it's observation,
     overwritten on register, like the capture columns, with no UI editing).
   - `health_check.use_docker_health` (boolean, not null, server default true).
   - Single head; the migration check must pass.
3. **Evaluate** (`evaluate_container`; keep it a pure read, and keep its signature or
   update every caller). Staleness and not-running rules come first and stay unchanged.
   Then, only when the check's `use_docker_health` is true:
   - `unhealthy`: fails with `Container unhealthy`;
   - `starting`: ok, with message `Container running (health: starting)`, or None if the ok
     path must stay None. Pick one, keep it consistent with how ok messages render, and
     say which;
   - `healthy`, `none` or NULL: ok, as today.
4. **Immediate re-run:** a register that changes `docker_health` queues
   `jobs.request_run([container check id])`, exactly like a `docker_status` change.
5. **Per-entry switch:**
   - "Use Docker healthcheck" checkbox on the Edit page's Container row (notifier entries
     only), parsed and applied through `check_form` with the existing stale-page guard.
   - Expose it in the management API check responses and in the check update request.
     The pydantic `extra="forbid"` model must accept it.
   - Add it to OpenAPI and to the MCP tool schema if checks are editable there.
   - It round-trips in backups/export `checks`; an older export without it means true.
6. **Display:**
   - The detail panel shows the Docker health next to the Docker pill: healthy, unhealthy,
     starting, or nothing for `none`/NULL.
   - Add `docker_health` to the entry's MQTT state payload as an additive attribute.
   - Home Assistant needs nothing new, because the check state already flows.
   - The management API entry responses carry `docker_health` (read-only).
7. **Export:** `docker_health` is notifier-owned observation. Follow the field ownership
   table; most likely it's omitted, like the other capture columns. Say what you did.
8. **Tests:**
   - Schema:
     - each value accepted;
     - a bad value gives a 400;
     - absent preserves the stored value;
     - `"none"` stores `none`.
   - `evaluate_container`:
     - the full matrix, with the switch on and off;
     - staleness still wins.
   - The register-time run request when health changes.
   - The rollup: running + unhealthy → Down.
   - The Edit form toggle, including the stale-page guard.
   - The management API field, and the OpenAPI registry test.
   - `/api/v1/meta` lists `docker_health` and reports revision 9.
   - The backup round-trip.
   - The migration upgrade.
9. **Docs (Definition of Done):**
   - `CHANGELOG.md` `[Unreleased]`:
     - **Added**: the Container check follows the Docker healthcheck, needs a notifier
       that sends it, with the per-entry switch; API revision 9.
   - PRD:
     - §13.8 updated (with an "As built" note);
     - §5 schema;
     - §18.1 row;
     - a revision-history row.
   - `docs/register-api.md`: the new field and its absent/`none` semantics.
   - `docs/mqtt-home-assistant.md`: the new attribute.
   - README, where the Container check is described.
   - CLAUDE.md's "Version pairing history": add a line that STD API revision 9 accepts
     `docker_health` (feature `docker_health`) and notifier 0.8.0 sends it. Also fix the
     stale "STD (API revision 6, next release)" wording there to name 0.13.0.
   - `docs/FUTURE.md`: the parked item from decision 3.
   - `docs/decisions.md`: decisions 1-4, `"none"` vs absent, and the revision renumbering.
10. **Verify:**
    - lint: `uvx ruff@0.15.17 check .`
    - full suite: `uvx --with-requirements requirements-dev.txt pytest -q`, run after your
      final change. All must pass.
    - the migration check from `.claude/commands/release-prep.md` Step 6.4 (temp DB only,
      via `bash <<'EOF'`).

## Conventions to honor

- Conventional-commit message: `feat: ...`. Put `Refs #102` in the body; the issue stays
  open until the notifier ships. No `Co-authored-by:` trailer.
- Doc updates go in the same commit as the code.

## When done

1. Update the frontmatter: set `status`, `completed` and `result`.
2. `mv` (not `git mv`) this file into `prompts/done/` or `prompts/failed/`.
3. Record decisions in `docs/decisions.md` (newest at the top).
4. **You are a spawned agent: do not commit.** Report back:
   - the file list;
   - the proposed commit message;
   - the lint, test and migration-check results;
   - the exact wire shape the notifier must send (field name, values, and the
     absent/`none` meaning), and the feature flag name.
   Never `git add -A`, never push.
