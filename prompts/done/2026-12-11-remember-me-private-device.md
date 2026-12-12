---
name: 2026-12-11-remember-me-private-device
status: completed
created: 2026-12-11
model: sonnet
completed: 2026-12-11
result: user_remember_days + login checkbox, HMAC-token revocation (no migration); lint and full pytest green
---

# Task: "Keep me signed in on this private device" at login

Today every login is a session that ends after `user_session_length` minutes of idle time
(default 120). Keep that short default. Add a checkbox on the login page so the operator
can stay signed in for days on their own machine.

## Before you start

- Read `CLAUDE.md` (Definition of Done, commit rules, Configuration: settings are loaded
  once at startup, and env overrides `settings.yml`).
- Code:
  - `app.py` around lines 100-110: `secret_key`, `DEFAULT_SECRET_KEY_IN_USE`,
    `PERMANENT_SESSION_LIFETIME`;
  - `routes_auth.py`: `login()` calls `login_user(user)` and sets `session.permanent`;
  - `extensions.py` (`login_manager`) and `templates/login.html`;
  - `settings_loader.py`: the `VALID_KEYS` types and defaults. `user_session_length` is the
    model to copy.
- Docs: README → Configuration table (`user_session_length` row around line 252),
  `settings.example.yml`, PRD (auth/settings sections).

## Working tree check

Run `git status --porcelain` and cross-reference the files this plan needs to modify. If
any have uncommitted changes, list them, stop and report back. Unrelated dirty files are
awareness only. This file is exempt.

## What to do

1. **New setting `user_remember_days`**:
   - env `USER_REMEMBER_DAYS`, int, default **30**;
   - `0` turns the feature off and hides the checkbox;
   - add it to `settings_loader` (types + defaults), `settings.example.yml`, the README
     table, and anywhere `user_session_length` is listed as a known key (the management API
     config/settings views and their tests).
2. **Login page**:
   - Add a checkbox, **"Keep me signed in (private device)"**, unchecked by default, with a
     short helper text: "Stays signed in for N days. Don't use on a shared computer."
   - When checked, call `login_user(user, remember=True,
     duration=timedelta(days=user_remember_days))`.
   - Unchecked keeps today's behaviour exactly: a 120-minute idle session, no remember
     cookie.
3. **Cookie hardening**:
   - Set `REMEMBER_COOKIE_HTTPONLY=True` and `REMEMBER_COOKIE_SAMESITE='Lax'`.
   - Match `REMEMBER_COOKIE_SECURE` to whatever the session cookie does today; don't break
     plain-HTTP LAN installs.
   - Logout must clear the remember cookie. Flask-Login's `logout_user()` does; verify it.
4. **Refuse the feature when the built-in default secret key is in use**
   (`DEFAULT_SECRET_KEY_IN_USE`). A long-lived cookie signed with a public key is
   forgeable. In that case:
   - hide the checkbox;
   - ignore a forged `remember` form field;
   - log a startup warning saying why.
5. **Revocation**:
   - A remember cookie must stop working when the user's password changes or the user is
     deactivated or deleted.
   - Use Flask-Login's alternative-token pattern: `get_id()` returns `<id>:<token>`, and
     `user_loader` checks it. The token can be derived from the password hash, or come from
     a new `session_token` column rotated on password change.
   - Pick the simplest correct approach:
     - If you add a column, it goes through an Alembic migration.
     - Existing sessions may be logged out once on upgrade; that's acceptable. Note it in
       the CHANGELOG.
   - Check that the management API key auth is unaffected.
   - Record the choice in `docs/decisions.md`.
6. **Tests:**
   - unchecked login → no `remember_token` cookie;
   - checked → cookie with about N days expiry;
   - `0` days → no checkbox, and `remember` ignored;
   - default secret key → no checkbox, and `remember` ignored;
   - logout clears the cookie;
   - after a password change, the old remember cookie no longer authenticates;
   - a deactivated user's cookie no longer authenticates.
7. **Docs (Definition of Done):**
   - `CHANGELOG.md` `[Unreleased]` → **Added** (the checkbox + `USER_REMEMBER_DAYS`) and
     **Security** (password change and deactivation revoke remembered logins);
   - README Configuration and the login/auth description;
   - the PRD where auth/settings are described, plus a revision-history row.
   - No register or API contract change, unless the config/settings API lists keys (then
     follow the `API_REVISION` rule in CLAUDE.md and say so).
8. **Verify:**
   - lint: `uvx ruff@0.15.17 check .`
   - full suite: `uvx --with-requirements requirements-dev.txt pytest -q`. All must pass.

## Conventions to honor

- Conventional-commit message: `feat: ...`. No `Co-authored-by:` trailer.
- Doc updates go in the same commit as the code.

## When done

1. Update the frontmatter: set `status`, `completed` and `result`.
2. `mv` (not `git mv`) this file into `prompts/done/` or `prompts/failed/`.
3. Record any non-obvious decisions in `docs/decisions.md` (newest at the top).
4. **You are a spawned agent: do not commit.** Report back:
   - the file list;
   - the proposed commit message;
   - the lint and test results;
   - the revocation approach, and whether there's a migration.
   Never `git add -A`, never push.
