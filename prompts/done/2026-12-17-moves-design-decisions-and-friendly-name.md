---
name: 2026-12-17-moves-design-decisions-and-friendly-name
status: completed
created: 2026-12-17
model: opus
completed: 2026-12-17
result: Design note approved with the 15 operator decisions (Q8, Q14 changed) and a new §4.4 friendly name; phase a3 added; decisions.md and CLAUDE.md updated
---

# Task: record the operator's 0.15.0 decisions in the moves/label-settings design, and add "friendly name"

The operator answered all 15 open questions in
`docs/design/2026-11-22-moves-and-label-settings.md` on 2026-12-17 and added a new concept,
**friendly name**. Fold both into the design note so it is the build-ready spec for STD 0.15.0,
fix its stale version numbers, and log the decisions. **Docs only: no code changes.**

## Before you start

- Read `CLAUDE.md` (Cross-Repo Coordination, Register Contract Rules, Definition of Done).
- Read the whole design note `docs/design/2026-11-22-moves-and-label-settings.md`, and
  `docs/design/2026-11-22-notifier-labels.md` for the label conventions.
- Skim `docs/decisions.md` (format: newest at top, `## YYYY-MM-DD — title`, bullets).
- Where the note and the code disagree, trust the code. Spot-check anything you change
  against the code (`models.py`, `routes_api.py`, `schemas.py`, `api_version.py`,
  `notify_ha.py`, `notify_state.py`, `templates/`, `view_helpers.py`).

## Working tree check

Before making any edits, run `git status --porcelain` and cross-reference the files
this plan needs to modify. If any of those files have uncommitted changes, list them
and stop/report instead of touching them. Surface unrelated dirty files once as
awareness; don't block. This file (the handoff prompt itself) is exempt.

## Operator decisions (2026-12-17, final)

| # | Question | Decision |
|---|---|---|
| 1 | Merge survivor | **B: keep the old entry's (O) id**, re-point it to N's host/Docker data; N soft-deleted. (as recommended) |
| 2 | Merge conflicts | Provenance rules (ties: O for `ui_edit`, N for label/auto) **plus a per-field flip** on the comparison screen. (as recommended) |
| 3 | Auto-flag old row | **No state change** to O while a match is open; notices + badge only. (as recommended) |
| 4 | Removed label clears its value | **Yes**, explicit null from a label-aware producer clears only `explicit_label` values, incl. the existing URL, icon, group and sort keys. (as recommended) |
| 5 | Removed `.health` label | **Keep the current on/off**, drop ownership. (as recommended) |
| 6 | `notifier_wins` | **Deprecate in 0.15.0**, remove later. (as recommended) |
| 7 | Icon backfill | **Yes**, mark a Docker entry's icon `ui_edit` when it differs from the derived icon. (as recommended) |
| 8 | Staleness for candidates | **CHANGED: a separate duplicates-only threshold, default 30 minutes** (not `stale_after_minutes`). An O whose `docker_status` is not `running` (exited/stopped reported) **still counts immediately**; only a silently-quiet O waits the 30 min. Specify the setting: name (e.g. `duplicate_stale_minutes`), where it lives (follow the existing settings precedence used for similar settings: env > UI/DB > settings.yml > default, or whatever the nearest comparable setting uses; check the code), range, and its Settings UI placement (Settings → Duplicates is natural). |
| 9 | Dashboard marker | **Notices + Settings badge only**, no marker in the three views. (as recommended) |
| 10 | Renames | **In scope**, `kind = rename`. (as recommended) |
| 11 | Undo | **No undo**; keep the `snapshot` on the match row. (as recommended) |
| 12 | Export of label-owned values | **Omit**. (as recommended) |
| 13 | Settings badge | **Badge from day one**. (as recommended) |
| 14 | Feature flags | **CHANGED: one feature flag per field** (not a single `label_settings`). Name every flag in the note. **Consequence to design:** Q4's null-clearing of the *existing* label keys (URL, icon, group, sort) needs its own flag too (suggested `label_clear`), so the notifier only sends explicit nulls to an STD that understands them. Decide whether each new field's flag also implies null-clear for that field, and say so. Update everything that referred to `label_settings` (phasing table, §4.2, §4.3 notifier follow-up). |
| 15 | Invalid label value | **400 the whole register**, notifier validates first. (as recommended) |

## New concept: friendly name (operator, 2026-12-17)

An entry can have a **friendly name**; when set, it is the name STD displays. Operator decisions:

- **Field:** new nullable `service_entry.friendly_name` (pick a sensible max length, e.g. 100;
  justify). Applies to all sources (notifier, manual, stream). Empty/whitespace = NULL.
- **Provenance:** a provenance-carrying field like the others in §3 (`friendly_name_source`):
  UI edit always wins, a label writes only when not `ui_edit`, removed label clears (Q4 rule).
- **Set by:** the Add and Edit pages, the management API (entries create/PATCH, `EntryOut`,
  OpenAPI registry `mgmt_openapi.py`), MCP (pass-through), **and** a compose label
  `dockernotifier.std.friendly_name` → register payload key `friendly_name`, revision 10, with
  its own feature flag (per Q14). Validation shared between register and the management API.
- **Display:** where the dashboards (Dashboard, Tiled, Compact, expanded views, detail panel)
  show the entry name, show `friendly_name` when set, else `container_name`. The container
  name still appears as **secondary text or a tooltip** in the views and on the Edit page.
  **Sort and search use the friendly name**; search **also** matches `container_name`.
  Identify the code that sorts/searches (`view_helpers.py`, templates, JS) and list it.
- **HA and MQTT use it too:** HA device name (`notify_ha.py` `entry_device`/name builder,
  keeps the `(host)` suffix) and MQTT `entry_name` (`notify_state.py`). **Identifiers do not
  change** (`<node>_entry_<id>` etc.); only the visible name. Changing it must trigger the
  existing retained-state/discovery resync (check `_ENTRY_ATTRS` in `notify_state.py`).
  Consider other consumers: page titles, flash messages, Ports page, image updates list,
  stream link offers, audit text; say which use it and which keep `container_name`.
- **Identity is unchanged:** `(host, container_name)` stays the register key; move detection
  matches on `container_name`, never friendly name. A merge carries friendly name like any
  provenance field (Q2 rules). Consider: should an identical friendly name be weak/medium move
  evidence? Recommend, and note it as a design call.
- **Export/import:** follow §3.6 (exported only when `ui_edit` for Docker entries; manual and
  stream entries export it when set; import writes `ui_edit`).
- **Duplicate-name rules:** check `entry_rules.find_duplicate` and say whether friendly name
  takes part (recommend not: it is display only, duplicates allowed).
- **Phasing:** column + migration + UI + API + display + HA/MQTT in **phase a2** (it needs the
  a1 provenance core), the register field/label/flag in **phase b**. If a2 gets too big, say
  so and propose a split (e.g. a new phase a3 for friendly name).
- **PRD impact:** list the PRD sections the build phases will need to touch.
- **Notifier follow-up (§4.3):** the notifier sends `friendly_name` from the label, gated on
  its flag.

## What to do

1. **Fix stale numbering throughout the note:** release **0.15.0** (title, phasing, CHANGELOG
   references), notifier follow-up **0.9.0** (was 0.7.0), API revision **10** everywhere
   (phase b row still says "rev-9" and `API_REVISION = 9`; §4.2; "rev 8" references in §3.3
   rule 5 and §4.1 that mean the label-clearing revision should become 10; check each one,
   some "rev 8" may legitimately refer to the existing revision 8). Leave the historical
   "Revision numbering" line accurate.
2. **Set the status line** to "design approved 2026-12-17 (operator answers recorded in §7);
   ready for phase prompts". Update "Code read" with the current `dev` HEAD and
   `API_REVISION` value if you re-checked code.
3. **Rewrite §7** from "Open questions" to "Decisions (2026-12-17)": each question with the
   decision, noting the two that differ from the recommendation (Q8, Q14).
4. **Apply the decisions in the body**: §2.2/§2.3 (Q8 threshold and the exited rule, new
   setting), §4.2/§4.3 (Q14 per-field flags + `label_clear`), §6 phasing table, and anywhere
   else a recommendation was phrased as pending.
5. **Add a friendly-name section** (new §, e.g. "§4.4 Friendly name" or its own top-level
   section; your call, keep the numbering coherent) covering everything above, and add it to
   §1 Goals, §4.1 field table, §6 phasing.
6. **Add an entry to `docs/decisions.md`** (newest at top): "2026-12-17 — 0.15.0 moves and
   label settings: operator decisions, and friendly name", summarising the decisions, the two
   changes from recommendation and why they matter (Q8: fewer false positives during
   restarts; Q14: finer notifier gating, and the `label_clear` consequence), and the friendly
   name scope.
7. **CLAUDE.md "Build Status" "In flight" line:** update it to say the design is approved and
   phase prompts are next (keep it to the one line).
8. Do **not** write the phase prompts; that's the next task. Do **not** touch CHANGELOG, PRD
   or README (no operator-visible change yet); mention that in your report.

## Conventions to honor

- Match the note's existing style: terse, code references as `file.py:line` (re-check line
  numbers you cite), tables for rules.
- Docs-only change: no CHANGELOG entry (CLAUDE.md, Always, item 1); the decisions.md entry is
  the record.
- Commit prefix `docs:`; no `Co-authored-by:` trailers.

## When done

1. Update this file's frontmatter: set `status` (completed/failed), `completed` (the
   date), and `result` (one line).
2. Move this file into `prompts/done/` (on success) or `prompts/failed/` (on failure). It is
   untracked, so use plain `mv`, not `git mv`.
3. Record any non-obvious decisions in `docs/decisions.md` (the entry from step 6; add any
   design calls you made yourself, clearly marked as yours, not the operator's).
4. **You are a spawned agent: do not commit.** Prepare the working tree, then report back:
   the file list, the proposed one-line message (e.g.
   `docs: record 0.15.0 design decisions and add friendly name`), the design calls you made
   on your own that the operator should confirm, and any code/doc contradictions you found.
   Never `git add -A`, never push.
