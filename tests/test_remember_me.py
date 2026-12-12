"""Login page 'Keep me signed in (private device)' and remember-cookie revocation."""

from datetime import datetime, timezone

import pytest

from extensions import db
from models import User
from tests.conftest import ADMIN_PASSWORD, ADMIN_USER


@pytest.fixture
def user(app):
    with app.app_context():
        u = User(username=ADMIN_USER, email="admin@example.com", is_admin=True, is_active=True)
        u.set_password(ADMIN_PASSWORD)
        db.session.add(u)
        db.session.commit()
        return u.id


@pytest.fixture
def keyed(app, monkeypatch):
    """A real secret key (the test app runs on the built-in default)."""
    monkeypatch.setitem(app.config, "DEFAULT_SECRET_KEY_IN_USE", False)


def _login(client, remember=True):
    data = {"username": ADMIN_USER, "password": ADMIN_PASSWORD}
    if remember:
        data["remember"] = "on"
    return client.post("/login", data=data)


def _cookie(client):
    return client.get_cookie("remember_token")


def _forget_session(client):
    """Drop the session cookie, keeping only the remember cookie (a browser restart)."""
    client.delete_cookie("session")


def test_unchecked_login_sets_no_remember_cookie(app, user, keyed):
    c = app.test_client()
    assert _login(c, remember=False).status_code == 302
    assert _cookie(c) is None


def test_checked_login_sets_cookie_with_n_day_expiry(app, user, keyed):
    c = app.test_client()
    assert _login(c).status_code == 302
    cookie = _cookie(c)
    assert cookie is not None
    days = (cookie.expires - datetime.now(timezone.utc)).total_seconds() / 86400
    assert 29.9 < days < 30.1
    assert cookie.http_only and cookie.same_site == "Lax"


def test_remember_cookie_authenticates_without_session(app, user, keyed):
    c = app.test_client()
    _login(c)
    _forget_session(c)
    assert c.get("/", follow_redirects=False).status_code != 302


def test_zero_days_hides_checkbox_and_ignores_field(app, user, keyed, monkeypatch):
    monkeypatch.setitem(app.config, "user_remember_days", 0)
    c = app.test_client()
    assert b'name="remember"' not in c.get("/login").data
    _login(c)
    assert _cookie(c) is None


def test_default_secret_key_hides_checkbox_and_ignores_field(app, user, monkeypatch):
    monkeypatch.setitem(app.config, "DEFAULT_SECRET_KEY_IN_USE", True)
    c = app.test_client()
    assert b'name="remember"' not in c.get("/login").data
    _login(c)
    assert _cookie(c) is None


def test_checkbox_shown_with_helper_text(app, user, keyed):
    html = app.test_client().get("/login").get_data(as_text=True)
    assert 'name="remember"' in html
    assert "Keep me signed in (private device)" in html
    assert "Stays signed in for 30 days." in html


def test_logout_clears_remember_cookie(app, user, keyed):
    c = app.test_client()
    _login(c)
    assert c.post("/logout").status_code == 302
    assert _cookie(c) is None
    assert c.get("/", follow_redirects=False).status_code == 302


def test_password_change_revokes_remember_cookie(app, user, keyed):
    c = app.test_client()
    _login(c)
    _forget_session(c)
    with app.app_context():
        u = db.session.get(User, user)
        u.set_password("a-brand-new-password")
        db.session.commit()
    resp = c.get("/", follow_redirects=False)
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]


def test_deactivated_user_cookie_stops_working(app, user, keyed):
    c = app.test_client()
    _login(c)
    _forget_session(c)
    with app.app_context():
        db.session.get(User, user).is_active = False
        db.session.commit()
    assert c.get("/", follow_redirects=False).status_code == 302


def test_deleted_user_cookie_stops_working(app, user, keyed):
    c = app.test_client()
    _login(c)
    _forget_session(c)
    with app.app_context():
        db.session.delete(db.session.get(User, user))
        db.session.commit()
    assert c.get("/", follow_redirects=False).status_code == 302


def test_changing_own_password_keeps_you_signed_in(app, user, keyed):
    c = app.test_client()
    _login(c)
    assert c.post(f"/settings/users/{user}/set_password", data={"new_password": "longenough1"}).status_code == 302
    assert c.get("/", follow_redirects=False).status_code != 302
    _forget_session(c)
    assert c.get("/", follow_redirects=False).status_code != 302  # remember cookie was reissued
