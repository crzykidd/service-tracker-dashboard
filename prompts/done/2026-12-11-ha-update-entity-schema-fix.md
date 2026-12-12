---
name: 2026-12-11-ha-update-entity-schema-fix
status: completed        # pending | completed | failed
created: 2026-12-11
model: sonnet
completed: 2026-12-11
result: value_template on the HA update discovery config keeps only HA keys; tests and docs added
---

# Task: Fix the Home Assistant `update` entities that stay unknown (GitHub #100)

Home Assistant drops every message STD publishes on `std/entry/<id>/image`, so each
`update.std_*_image` entity reads `unknown` and HA logs a schema warning on every publish.
Make HA read only its own keys, keep the topic's public payload unchanged, and keep the
entity ids and unique ids.

## Before you start

- Read `CLAUDE.md` (Definition of Done, commit rules) and GitHub issue #100
  (`gh issue view 100`). It has the HA log line and the suggested fix.
- Code: `notify_state.image_payload()` / `image_topic()` (the payload adds `state`, `kind`,
  `checked_at` and `std_entry_id` to HA's keys), and `notify_ha.entry_configs()` (the
  `update` discovery config around line 236: `state_topic`, no `value_template`).
- Docs that describe the topic or the discovery config: PRD §17.3, §17.4 and §24
  (`docs/PRD.md`), and `docs/mqtt-home-assistant.md`.
- Tests: `tests/test_image_update_mqtt.py`, `tests/test_ha_discovery.py`,
  `tests/test_state_publishing.py`.

## Working tree check

Before making any edits, run `git status --porcelain` and cross-reference the files
this plan needs to modify. If any of those files have uncommitted changes, list them
and stop and report back. Surface unrelated dirty files once as awareness; don't block.
This file (the handoff prompt itself) is exempt.

## What to do

1. **Confirm HA's behaviour before you choose a fix.** Read the current
   `homeassistant/components/mqtt/update.py` from the home-assistant/core repo (for
   example `gh api repos/home-assistant/core/contents/homeassistant/components/mqtt/update.py
   -H "Accept: application/vnd.github.raw"`). Check:
   - that `value_template` is applied to the state message before the JSON is parsed and
     validated;
   - that a template rendering a JSON object is accepted;
   - which keys the JSON schema allows. The issue lists them: `installed_version`,
     `latest_version`, `title`, `release_summary`, `release_url`, `entity_picture`,
     `in_progress`, `update_percentage`.
   - Also check how a `null` `installed_version` or `latest_version` is handled, because
     STD sends null for unknown. The rendered JSON must still validate in that case.
2. **Preferred fix:** add a `value_template` to the `update` discovery config that renders a
   JSON object containing only the HA keys present in STD's payload. Build it with Jinja,
   for example `{{ {'installed_version': value_json.installed_version, ...} | tojson }}`.
   Leave out any key HA would reject. Keep the `entry/<id>/image` payload exactly as it is
   (it's a public, documented topic).
   - If HA doesn't accept that, fall back to a separate HA-only state topic, and record why
     in `docs/decisions.md`.
   - Don't change `unique_id` or `default_entity_id`.
3. Make sure the reconcile republishes the changed discovery config to existing channels
   with no operator action. Discovery configs are diffed and reconciled in
   `notify_state.full_sync()`. Verify that a changed config is re-sent, and add a test if
   none covers it.
4. **Tests:**
   - Add a test that fails on the current code and passes after. It should check that the
     `update` discovery config carries a `value_template`, and that rendering it with
     Jinja2 against a real `image_payload()` output gives a dict with only HA-allowed keys.
   - Cover the `update`, `current`, `pinned` and unknown/null states.
   - Keep the existing payload tests green. The payload must not change.
5. **Docs (Definition of Done):**
   - `CHANGELOG.md` `[Unreleased]` → **Fixed**: the HA update entities now show their
     installed and latest versions, and HA no longer logs schema warnings.
   - PRD §17.4 (and §24 if it describes the discovery config): note the `value_template`,
     and add a revision-history row.
   - `docs/mqtt-home-assistant.md`, if it lists the update entity's config.
   - No register-contract change and no `API_REVISION` bump.
6. **Verify:**
   - lint: `uvx ruff@0.15.17 check .`
   - full suite: `uvx --with-requirements requirements-dev.txt pytest -q` (about 2,049
     tests; all must pass)

## Conventions to honor

- Conventional-commit message: `fix: ...`. Put `Fixes #100` in the body. No
  `Co-authored-by:` trailer.
- Doc updates go in the same commit as the code.

## When done

1. Update this file's frontmatter: set `status`, `completed` (the date) and `result` (one
   line).
2. Move this file into `prompts/done/` (or `prompts/failed/`). It's untracked, so use a
   plain `mv`, not `git mv`.
3. Record any non-obvious decisions in `docs/decisions.md` (newest at the top).
4. **You are a spawned agent: do not commit.** Report back:
   - the file list;
   - the proposed commit message;
   - the lint and test results;
   - what you confirmed in HA's source (the commit or date you read).
   Never `git add -A`, never push.
