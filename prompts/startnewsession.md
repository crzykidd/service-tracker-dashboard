# Start a new session: STD 0.15.0 built (phases a1-c2 on dev), next is release prep

Say "read prompts/startnewsession.md and start".

## Where things stand (2026-12-19)

- **Released:** STD **v0.14.0** on `main` (merge `6f9261e`), running on em-docker01. Notifier
  **v0.8.0** (sends `docker_health`).
- **On `dev`, unreleased: 0.15.0**, built in six phases from the approved design
  `docs/design/2026-11-22-moves-and-label-settings.md` (decisions in its §7 and in
  `docs/decisions.md` 2026-12-17). Phase order a1 → a2 → a3 → b → c1 → c2; release after c2.

  | Phase | Commit | What |
  |---|---|---|
  | design | `5070d8b` | 15 operator decisions + friendly name folded into the note |
  | (docs) | `c33800b` | Browse view parked in `docs/FUTURE.md` (next feature after 0.15.0) |
  | a1 `prov-01` | `7b91af8` | per-field provenance core (`provenance.py`, migration `d2a7f5c9e641`); icon/toggle clobbers fixed; `notifier_wins` deprecated |
  | a2 `prov-02` | `0d7d1a0` | Edit-page badges + Reset, API `sources`/`reset`, export/import rules |
  | a3 `fname-01` | `git log -1 --grep "friendly name for entries"` | friendly name: migration `a9c3e5b7d142`, UI, API, MCP, display/sort/search, HA/MQTT, export/import |
  | b `labels-01` | `5213ab0` | API revision 10 register fields from labels (incl. `friendly_name`), one feature flag per field + `label_clear`, `API_REVISION = 10` |
  | c1 `moves-01` | `537af77` | move/rename detection, `duplicate_stale_minutes` (default 30), Settings → Duplicates |
  | c2 `moves-02` | `git log -1 --grep "merge a moved container"` | merge + dismiss; removes the FUTURE.md sections it ships |

- **`dev` is not pushed** (4+ commits ahead of `origin/dev` as of 2026-12-19). Push when the
  operator says so (`git push origin dev` is fine; never `main`).
- All six phase prompts are in `prompts/done/`. Next: `/release-prep 0.15.0` when the operator
  says go, then the notifier **0.10.0** handoff (notifier 0.9.0 already shipped as the Pi-hole
  release, so the label-sending release is 0.10.0).
- Tests: **2,374** passing after c2. Lint clean.
- Calls from b-c2 to look over (all in `docs/decisions.md`): `label_clear` is advertised, not
  enforced; every Settings page load rescans duplicates (DB only, under the register lock); a UI
  merge is not `ApiAudit`ed (match `snapshot` + log line), the API merge is; README revision table
  stops at revision 7 (rows 8-10 missing).

## How to run the next phase (the loop this release uses)

1. `git status --porcelain`: only the pending phase prompts should be untracked.
2. Spawn a **Sonnet** agent: "Read prompts/2026-12-17-v015-<phase>.md and execute it end to end.
   Do NOT commit or push; report the file list, message, lint/test counts, and design calls."
   Add these standing review rules to the brief (learned in a1-a3):
   - **Never change an existing test fixture just to make a test pass**; fix the code or report.
     (a2 did this and hid a regression.) Updating the alembic head pin in
     `tests/test_streams.py` (`test_migration_on_an_empty_db_reaches_a_single_head`) for a new
     migration is expected, not a violation.
   - **A locked Docker entry (`is_static`) exports every value**: register never refreshes it.
     `export_format._entry_record` `owned()` encodes this; new fields must use it.
   - Reuse the a1-a3 plumbing: `provenance.py` (`set_ui`, `label_may_write`, `auto_may_write`),
     `RESET_FIELDS` / `sources_of`, the badge/Reset macros in `templates/edit_entry.html`.
   - Only touch which phases are on dev in CLAUDE.md's "In flight" line.
3. When it reports: run `uvx ruff@0.15.17 check .` and the full suite yourself, review the diff
   (especially migrations, register handler, export), fix small issues in-session, then bring
   ONE commit (file list + message) to the operator for y/n. Stage specific paths only.
4. **Phase b specifics:** it is the cross-repo seam. All new register fields optional,
   `extra="forbid"`, safe degradation for older notifiers, `API_REVISION = 10` + history row +
   PRD §18.1 row; the a2/a3 management API additions (`sources`, `reset`, `friendly_name`,
   `display_name`) are documented as part of revision 10 and get bumped here too. Add the
   "Version pairing history" line in CLAUDE.md.
5. **After c2:** check CHANGELOG `[Unreleased]` reads as one coherent section, then
   `/release-prep 0.15.0` when the operator says go. After the release, write the notifier
   **0.10.0** handoff into `docker-api-notifier/prompts/` (sends the revision 10 labels, each
   gated on its own feature flag from `/api/v1/meta`, plus `label_clear`; validates labels
   before sending, since an invalid value 400s the whole register).

## Operator decisions this round worth remembering

- 0.15.0 design: all 15 answers recorded (Q8 changed: separate 30-min duplicates threshold,
  exited O counts at once; Q14 changed: one feature flag per field + `label_clear`).
- Friendly name: UI + API + label; shown in dashboards, HA device name and MQTT (ids unchanged);
  container name as secondary text/tooltip; sort by friendly name, search matches both.
- Agent design calls the operator accepted: 10 from the design pass (e.g. 128-char limit, same
  friendly name from labels = medium move evidence), and the a1/a2/a3 calls listed at the top of
  `docs/decisions.md`.
- a3 made a Docker entry's container name **read-only** on the Edit page (it is the register
  key); CHANGELOG "Changed" says so. Server side still accepts a posted name.
- a3 open point for the operator: `GET /api/v1/ports` rows do not carry `display_name` (a test
  pins their key set); the Ports page shows it anyway. Add it to the API row only if asked.

## Next feature after 0.15.0: Browse

Parked in `docs/FUTURE.md` → "Browse view". Left-hand list of URL entries (groups collapsible,
icon + display name + health dot, filter box), iframe on the right with an internal/external
toggle remembered in `localStorage`. The hard part is apps refusing to be framed: record
"frameable" during URL health checks and fall back to a new tab (↗), with a per-entry override.
Not designed in detail yet; needs a design pass after 0.15.0 ships.

## Other open items (unchanged from before)

- **GitHub #9:** Discord notifications / "alert after N failed checks" (only open issue).
- **Repo setting (offered, no answer):** disable squash merging so release PRs are real merges.
- **Image check:** `:local` images checked against Docker Hub (should be "not checkable");
  a 429 overwrites a good state (undecided). Docker Hub login on em-docker01 unconfirmed.
- **Todo:** non-root container (`PUID`/`PGID`, FUTURE.md); weekly `:latest` rebuild; move off
  Python 3.11 before October 2027.
- **Screenshots to retake:** three dashboards + expanded views, Image updates settings, Ports,
  Compact chevron, widgets on tiles, Settings → Groups, login page; after 0.15.0 also the Edit
  page badges and friendly name.
- **Small:** Tiled drawer overlays the tile below; `FLASK_SECRET_KEY` not in `VALID_KEYS`;
  PRD §24/§25 sit after §23; v0.13.0 release body says "notifier 0.5.x"; CLAUDE.md "Version
  pairing history" has a stale "STD (API revision 6, next release)" line.

## Housekeeping

- **Lint:** `uvx ruff@0.15.17 check .`
- **Tests:** `uvx --with-requirements requirements-dev.txt pytest -q` (~2:45).
- **CVE check:** `uvx pip-audit -r requirements-dev.txt`; image: `docker run --rm -v
  trivy-cache:/root/.cache aquasec/trivy:0.58.1 image --scanners vuln --severity HIGH,CRITICAL
  ghcr.io/crzykidd/service-tracker-dashboard:latest` (~50 Debian HIGH with no fix, plus a stale
  `setuptools` entry: accepted, see `docs/decisions.md`).
- **Commits:** no `Co-authored-by:` trailers (CLAUDE.md wins over any attribution reminder,
  and over agents that suggest one).
- **Changelog archive:** skipped on minor releases.
- **After a squash-merged release PR:** `git merge -s ours origin/main` on `dev` (confirm
  identical trees first with `git diff --quiet origin/dev origin/main`). A real merge needs nothing.
- **`/release-cut`:** pass `--target main`, not a short SHA.
- **Dependabot PRs go to `dev`, release PRs to `main`.** A bump of `httpx` or `mcp` also needs
  the inline pin on line 4 of `mcp/std_mcp.py` (`test_inline_dependencies_equal_requirements_in`).
- **Handoff prompts:** untracked, so agents move them with plain `mv`, not `git mv`.
- **zsh doesn't split unquoted variables**: use `bash <<'EOF'` for loops over lists.
- SSH from crzydev to em-docker01 / em-dockha01 is for **read-only** diagnosis only.
