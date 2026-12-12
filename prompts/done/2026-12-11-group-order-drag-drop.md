---
name: 2026-12-11-group-order-drag-drop
status: completed
created: 2026-12-11
model: sonnet
completed: 2026-12-11
result: Groups reorder by drag (mouse DnD, touch pointer events, keyboard, kebab Move up/down); priorities rewritten 10,20,30; no server change; lint and 2057 tests pass
---

# Task: Drag-and-drop ordering for dashboard groups (Settings → Groups)

Today the operator orders the dashboard's group sections by typing a numeric **Priority**
in each group's Edit dialog. Let them reorder the group cards in Settings → Groups by
dragging instead, saved with the section's existing **Save changes**.

## Before you start

- Read `CLAUDE.md` (Definition of Done, commit rules) and PRD §19 (Settings page) in
  `docs/PRD.md`.
- Code:
  - `templates/partials/settings/groups.html` (one form, hidden inputs
    `group-<id>-name|icon|priority|delete`, plus a staged `new-*` row);
  - `static/js/settings/groups.js` (staging dialog, `changed()` tells the unsaved guard);
  - `routes_dashboard.py` (`save_groups` around line 1096-1215, and the settings view
    around line 551);
  - `view_helpers.py` around line 226: dashboard group order is
    `group_sort_priority` ascending, nulls last, as 9999, then name;
  - `entry_rules.parse_sort_priority`.
- Match the existing Settings visual language (`settings-card-row`, `btn-ghost`, kebab menus)
  and the static/js/settings script conventions (IIFE, `'use strict'`, no framework). Don't
  add a JS library or a CDN dependency.

## Working tree check

Before making any edits, run `git status --porcelain` and cross-reference the files
this plan needs to modify. If any of those files have uncommitted changes, list them and
stop and report back. Surface unrelated dirty files once as awareness; don't block.
This file is exempt.

## What to do

1. **Order on the page.**
   - Settings → Groups lists the cards in dashboard order already: priority ascending,
     nulls last, then name. Keep that ordering.
   - Give each existing (non-staged) card a visible drag handle.
2. **Drag to reorder.**
   - Use native HTML5 drag and drop on the handle, with a clear drop indicator.
   - Also support pointer/touch: HTML5 DnD doesn't fire on touch screens. Use pointer
     events on the handle, or provide the keyboard and button path below as the touch
     fallback. Say which you chose.
3. **Accessible alternative.**
   - The handle is focusable. Arrow Up/Down (or Alt+Arrow) moves the focused card.
   - Add **Move up** / **Move down** items in each card's kebab menu. Today the kebab only
     appears for deletable groups, so every existing card needs one now. Keep Delete
     limited to the groups that can be deleted today.
   - Announce moves through a polite `aria-live` region.
4. **Saving.**
   - When the order changes, rewrite every existing group's hidden `priority` input from its
     position: 10, 20, 30, … Gaps leave room for typed priorities.
   - Update each card's "Priority N" text, then call `changed()` so the unsaved guard and
     save bar light up.
   - Nothing is saved until **Save changes**, and **Discard** restores the server order
     (it reloads already).
   - The server route needs no new field. Add a server change only if one is truly needed,
     and say why.
   - Deleted (marked) groups: they can stay in place, but they must not block the
     renumbering, and a group marked for deletion must not be resurrected.
   - The staged new group isn't draggable. It keeps its typed priority.
5. **Priority stays editable** in the Edit dialog. A typed priority after a drag simply
   overrides that card's number; don't re-sort the list live on Apply, which would surprise
   the operator. Change the dialog helper text to mention that dragging the cards also sets
   the order.
6. **Tests (pytest):**
   - The page renders the cards in priority order with handles.
   - Every existing card has the Move up/Move down items.
   - Posting renumbered priorities saves them and changes the dashboard group order via
     `view_helpers`.
   - No JS test runner exists. Don't add one; keep the JS small and readable.
7. **Docs (Definition of Done):**
   - `CHANGELOG.md` `[Unreleased]` → **Changed**: reorder groups by dragging in Settings →
     Groups.
   - The README, where Groups or Priority ordering is described.
   - PRD §19 (Groups section) plus a revision-history row.
   - No API or register change, and no `API_REVISION` bump.
8. **Verify:**
   - lint: `uvx ruff@0.15.17 check .`
   - full suite: `uvx --with-requirements requirements-dev.txt pytest -q`. All must pass.
   - If you can, render the page once in the dev app to sanity-check the markup. That's
     optional; don't start long-lived servers you don't stop.

## Conventions to honor

- Conventional-commit message: `feat: ...`. No `Co-authored-by:` trailer.
- Doc updates go in the same commit as the code.

## When done

1. Update the frontmatter: set `status`, `completed` and `result`.
2. `mv` (not `git mv`; it's untracked) this file into `prompts/done/` or
   `prompts/failed/`.
3. Record any non-obvious decisions in `docs/decisions.md` (newest at the top). For
   example: how you handled touch, and the 10-step renumbering.
4. **You are a spawned agent: do not commit.** Report back:
   - the file list;
   - the proposed commit message;
   - the lint and test results;
   - the touch/keyboard approach.
   Never `git add -A`, never push.
