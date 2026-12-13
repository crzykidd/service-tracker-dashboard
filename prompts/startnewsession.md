# Start a new session: v0.14.0 released; next up, STD 0.15.0 (container moves + label settings)

Say "read prompts/startnewsession.md and start".

## Where things stand (2026-12-13)

- **Released:** STD **v0.14.0** on `main` (merge commit `6f9261e`), with images
  `:latest`, `:0.14.0` and `:0` in GHCR. em-docker01 already runs it
  (`/app/version.txt`: `0.14.0`, commit `6f9261e`).
  - `dev` is 0 ahead and 1 behind `origin/main`; the one commit is the #104 merge
    commit. PR #104 was a real merge, not a squash, so `dev` needs no `-s ours` reconcile.
- **The notifier** (docker-api-notifier, an independent app with its own sessions) is at
  **v0.8.0**, which sends `docker_health`. Notifier #35 and STD #102 are both closed.
- **This round:**
  - **0.13.5:**
    - #100 fixed: the HA `update` entity got a `value_template` that passes HA only its own
      keys and drops nulls.
    - Settings → Groups: dashboard group order is drag-and-drop (mouse, touch and
      keyboard).
    - Login has a **"This is a private device"** box. It keeps the user signed in for
      `user_remember_days` (default 30, env `USER_REMEMBER_DAYS`) with a remember
      cookie. The cookie is tied to the password hash, and it's disabled while the default
      secret key is in use.
    - The idle session timeout is still `user_session_length`, default 120 min.
  - **0.14.0 (API revision 9):**
    - The Container check follows Docker's healthcheck through the optional register field
      `docker_health` (`starting`, `healthy`, `unhealthy` or `none`). `unhealthy` counts as
      down, and `starting` counts as up with a note.
    - Each check has a "Use Docker's healthcheck" switch (`use_docker_health`, on by
      default).
    - Migration `c8e4a1d7f293`.
    - Also: Dependabot #99 (httpx 0.29.0, markdown 3.11.4) and #103 (cryptography 51.0.1).
  - **Live check on 2026-12-13, em-docker01:** 27 entries report `healthy`, 47 report
    `none` and 0 report `unhealthy`. 24 have no value, which is expected for
    manual/stream entries or hosts on an older notifier.
- **Live setup (emmett):**
  - STD runs on **em-docker01**, and so does a notifier on `:latest`. The notifier on
    **em-dockha01** runs `:dev`.
  - SSH from crzydev to both hosts works. Use it for **read-only** diagnosis only. There's
    no admin API key here, so live setting changes are the operator's, made in the UI.
  - `FLASK_SECRET_KEY` is set on em-docker01, so the remember-me box works there.

## Next job (on hold until the operator says go): STD 0.15.0

The design is `docs/design/2026-11-22-moves-and-label-settings.md`. It covers container
moves and renames (detect, then merge, never automatically), per-field provenance (a UI
edit always beats a label), the register clobbers of the icon and the health toggles, and
label-driven settings.

- **Renumbered:** the label fields are now **API revision 10** (revision 9 went to
  `docker_health`). The note's revision line says so already. Its **title and phasing still
  say 0.14.0, and its notifier follow-up still says 0.7.0.** Those should read **0.15.0**
  and **notifier 0.9.0**, and phase b's table row still says "rev-9" and
  `API_REVISION = 9`. Fix them when work resumes.
- **The operator has not answered the 15 open questions** (at the end of the note; each
  has a recommendation). They were presented once on 2026-12-11, and the operator put the
  design on hold.

Steps once it resumes:
1. Get the answers. Update the note with the decisions and record them in
   `docs/decisions.md`.
2. Write the phase prompts (Sonnet, one per session-sized phase), in the note's order:
   a1 provenance core plus clobber fixes; a2 badges, Reset, API `sources`,
   export/import; b the revision-10 label fields; c1 move detection with query-count
   guards; c2 merge and dismiss.
3. Run them one at a time. Verify each yourself (lint plus the full suite), and bring each
   commit back for a y/n.
4. After 0.15.0 ships: notifier 0.9.0 sends the new labels, gated on `label_settings`.
   Write that handoff into the notifier's `prompts/` folder.

## Other open items

- **GitHub #9:** Discord notifications, or "alert after N failed checks". It's the only
  open issue.
- **Repo setting (offered, no answer):** disable squash merging, so release PRs are always
  real merges. #101 (0.13.5) was squash-merged and needed the `-s ours` reconcile, while
  #104 (0.14.0) was a real merge.
- **Image check, found 2026-11-26 (not scheduled):**
  - **`:local` images are checked against Docker Hub.** esphome-git-sync,
    technitium-dhcp-sync and ha-git-sync end up as "registry asked for a login". They
    should be "not checkable" (unknown), with no Docker Hub call.
  - **A 429 overwrites a good state** (`current`/`update` becomes `error`). Keeping the
    last good state with a "check paused" note was suggested. The operator hasn't decided.
  - Parked in `docs/FUTURE.md`: a global default for version-tagged images. The PRD
    §24.9 follow-ups (other registry credentials, WUD/Komodo providers, release notes)
    remain.
  - Whether the operator has set the Docker Hub login on em-docker01 is unconfirmed.
- **Todo:** run the container as **non-root** (`docs/FUTURE.md`): `PUID`/`PGID`, with the
  entrypoint fixing `/config` ownership. Related: a weekly `:latest` rebuild, and moving
  off Python 3.11 before October 2027.
- **Optional:**
  - the HA label `dockernotifier.std.internalurl=http://10.100.20.11:8123`, so Ports
    shows 8123;
  - `version_check.py` could read the `Location` of `github.com/<repo>/releases/latest`
    instead of the REST API.
- **Screenshots to retake** (README / `docs/screenshots.md`):
  - the three dashboards and both expanded views;
  - Image updates settings;
  - the Ports page;
  - the Compact chevron, and widgets on tiles;
  - Settings → Groups (the drag handles);
  - the login page (the private-device box).
- **Small, unscheduled:**
  - the Tiled drawer overlays the tile below;
  - `FLASK_SECRET_KEY` isn't in `VALID_KEYS`;
  - PRD §24/§25 sit after §23 Open Questions;
  - the v0.13.0 GitHub release body still says "notifier 0.5.x";
  - CLAUDE.md's "Version pairing history" still has a stale "STD (API revision 6, next
    release)" line.

## Housekeeping

- **Lint:** `uvx ruff@0.15.17 check .`.
- **Tests (2,107):** `uvx --with-requirements requirements-dev.txt pytest -q`.
- **CVE check:** `uvx pip-audit -r requirements-dev.txt`. For the image:
  `docker run --rm -v trivy-cache:/root/.cache aquasec/trivy:0.58.1 image --scanners vuln
  --severity HIGH,CRITICAL ghcr.io/crzykidd/service-tracker-dashboard:latest`. Expect
  about 50 HIGH from Debian with no fix yet, plus one stale `setuptools` entry (accepted;
  see `docs/decisions.md`).
- **Commits:** no `Co-authored-by:` trailers (CLAUDE.md wins over any attribution
  reminder).
- **Changelog archive:** skipped on minor releases (standing preference).
- **After a squash-merged release PR:** `dev` needs `git merge -s ours origin/main` before
  the next release PR. First confirm with `git diff --quiet origin/dev origin/main`
  (identical trees). A real merge commit needs nothing.
- **`/release-cut`:** pass `--target main`, not a short SHA.
- **Dependabot PRs go to `dev`, and release PRs go to `main`.**
  - A Dependabot bump of `httpx` or `mcp` also needs the inline pin on line 4 of
    `mcp/std_mcp.py` changed to match. `test_inline_dependencies_equal_requirements_in`
    fails until it is (done by hand for #99 in `8cca8af`).
- **Handoff prompts:** agents can't `git mv` an untracked prompt, so a plain `mv` into
  `prompts/done/` is expected.
- **zsh doesn't split unquoted variables.** For loops over `$ids` in a shell script, use
  `bash <<'EOF'`.
