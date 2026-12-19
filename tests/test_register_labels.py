"""Register fields from labels, phase b (API revision 10; PRD 18.1, 22, 26).

Every new key is optional and behind its own feature flag; absent leaves the stored value alone,
a value writes `explicit_label` unless the operator set the field (`ui_edit`), an explicit null
clears only an `explicit_label` value.
"""

import pytest

from api_version import API_REVISION, API_REVISION_HISTORY, FEATURES
from extensions import db
from models import ServiceEntry

NEW_FLAGS = ("description", "friendly_name", "image_update_policy", "image_update_scope",
             "image_tag_pattern", "image_repo_url", "url_checks", "attributes", "label_clear")


def _entry():
    return ServiceEntry.query.filter_by(host="host1", container_name="svc1").one()


def _ui_edit(app, **values):
    """Mark fields as operator-set, as the Edit page does."""
    with app.app_context():
        e = _entry()
        for name, value in values.items():
            setattr(e, name, value)
            setattr(e, f"{name}_source", "ui_edit")
        db.session.commit()


# --- the revision and the flags -------------------------------------------------------------


def test_meta_lists_revision_10_and_every_flag(client):
    meta = client.get("/api/v1/meta").get_json()
    assert meta["api_revision"] == API_REVISION == 10
    for flag in NEW_FLAGS:
        assert flag in meta["features"] and flag in FEATURES
    assert any(r[0] == 10 and r[1] == "0.15.0" for r in API_REVISION_HISTORY)


# --- simple fields, row by row ---------------------------------------------------------------

SIMPLE = [
    ("description", "A service", "description", None),
    ("friendly_name", "Pretty", "friendly_name", None),
    ("image_repo_url", "https://example.com/r", "image_repo_url", None),
    ("image_update_policy", "tags", "image_update_policy", "auto"),
    ("image_update_scope", "minor", "image_update_scope", None),
    ("image_tag_pattern", r"^\d+$", "image_tag_pattern", None),
]


@pytest.mark.parametrize("key,value,column,default", SIMPLE)
def test_field_value_writes_explicit_label_and_absent_leaves_it(app, register, key, value, column, default):
    assert register({key: value}).status_code == 200
    with app.app_context():
        e = _entry()
        assert getattr(e, column) == value and getattr(e, f"{column}_source") == "explicit_label"
    register()      # absent: untouched
    with app.app_context():
        assert getattr(_entry(), column) == value


@pytest.mark.parametrize("key,value,column,default", SIMPLE)
def test_ui_edit_blocks_the_label(app, register, key, value, column, default):
    register()
    _ui_edit(app, **{column: "digest" if column == "image_update_policy" else
                     "https://ui.example.com" if column == "image_repo_url" else "ui"})
    register({key: value})
    with app.app_context():
        e = _entry()
        assert getattr(e, f"{column}_source") == "ui_edit" and getattr(e, column) != value


@pytest.mark.parametrize("key,value,column,default", SIMPLE)
def test_null_clears_only_an_explicit_label(app, register, key, value, column, default):
    register({key: value})
    register({key: None})
    with app.app_context():
        e = _entry()
        assert getattr(e, column) == default and getattr(e, f"{column}_source") is None
    # a ui_edit value survives a null
    _ui_edit(app, **{column: "tags" if column == "image_update_policy" else
                     "https://ui.example.com" if column == "image_repo_url" else "ui"})
    register({key: None})
    with app.app_context():
        assert getattr(_entry(), f"{column}_source") == "ui_edit"


def test_null_on_an_auto_value_changes_nothing(app, register):
    register()
    register({"description": None})
    with app.app_context():
        e = _entry()
        assert e.description is None and e.description_source is None


def test_blank_string_is_a_null(app, register):
    register({"description": "x"})
    register({"description": "   "})
    with app.app_context():
        assert _entry().description is None and _entry().description_source is None


@pytest.mark.parametrize("payload,needle", [
    ({"image_update_policy": "sometimes"}, "must be one of"),
    ({"image_update_scope": "huge"}, "must be one of"),
    ({"image_tag_pattern": "(unclosed"}, "regular expression"),
    ({"image_repo_url": "ftp://x"}, "http"),
    ({"image_repo_url": "https://x/" + "a" * 520}, "512"),
    ({"friendly_name": "a\nb"}, "control characters"),
    ({"friendly_name": "x" * 129}, "128"),
    ({"description": "x" * 256}, "255"),
])
def test_invalid_value_is_a_400_for_the_whole_payload(app, register, payload, needle):
    resp = register({"docker_status": "running", **payload})
    assert resp.status_code == 400
    assert needle in str(resp.get_json()["details"])
    with app.app_context():
        assert ServiceEntry.query.count() == 0       # nothing was stored


def test_policy_and_scope_are_case_folded(app, register):
    register({"image_update_policy": " DIGEST ", "image_update_scope": "Patch"})
    with app.app_context():
        e = _entry()
        assert (e.image_update_policy, e.image_update_scope) == ("digest", "patch")


# --- url_checks ------------------------------------------------------------------------------


def _check(which):
    return _entry().url_check(which)


def test_url_checks_write_settings_and_own_the_group(app, register):
    register({"url_checks": {"internal": {"interval_seconds": 120, "mode": "BODY", "verify_tls": "false",
                                          "cert_min_days": 14}}})
    with app.app_context():
        c = _check("internal")
        assert (c.interval_seconds, c.mode, c.verify_tls, c.cert_min_days) == (120, "body", False, 14)
        assert c.settings_source == "explicit_label"
        assert c.enabled_source is None and c.enabled is False        # enabled is not part of it
        assert _check("external").settings_source is None


def test_url_checks_omitted_settings_keep_their_value(app, register):
    register({"url_checks": {"internal": {"interval_seconds": 120, "timeout_seconds": 5}}})
    register({"url_checks": {"internal": {"interval_seconds": 300}}})
    with app.app_context():
        c = _check("internal")
        assert (c.interval_seconds, c.timeout_seconds) == (300, 5)


def test_url_checks_absent_leaves_alone_and_ui_edit_blocks(app, register):
    register({"url_checks": {"external": {"interval_seconds": 90}}})
    register()
    with app.app_context():
        assert _check("external").interval_seconds == 90
        c = _check("external")
        c.settings_source = "ui_edit"
        c.interval_seconds = 600
        db.session.commit()
    register({"url_checks": {"external": {"interval_seconds": 45}}})
    with app.app_context():
        assert _check("external").interval_seconds == 600 and _check("external").settings_source == "ui_edit"


def test_url_checks_null_clears_label_owned_settings_only(app, register):
    register({"url_checks": {"internal": {"interval_seconds": 120}, "external": {"interval_seconds": 90}},
              "internal_health_check_enabled": True})
    register({"url_checks": {"internal": None}})
    with app.app_context():
        assert _check("internal").interval_seconds is None and _check("internal").settings_source is None
        assert _check("internal").enabled is True                    # the toggle is untouched
        assert _check("external").interval_seconds == 90             # a missing key is left alone
    register({"url_checks": None})
    with app.app_context():
        assert _check("external").interval_seconds is None and _check("external").settings_source is None


def test_url_checks_null_leaves_a_ui_edit_group(app, register):
    register()
    with app.app_context():
        c = _check("internal")
        c.interval_seconds, c.settings_source = 200, "ui_edit"
        db.session.commit()
    register({"url_checks": None})
    with app.app_context():
        assert _check("internal").interval_seconds == 200


@pytest.mark.parametrize("payload", [
    {"url_checks": {"internal": {"enabled": True}}},          # enabled is not a label setting
    {"url_checks": {"internal": {"ha_exclude": True}}},
    {"url_checks": {"internal": {"bogus": 1}}},
    {"url_checks": {"middle": {}}},
    {"url_checks": {"internal": {"interval_seconds": 5}}},    # 30..86400
    {"url_checks": {"internal": {"timeout_seconds": 61}}},    # 1..60
    {"url_checks": {"internal": {"cert_min_days": 400}}},     # 1..365
    {"url_checks": {"internal": {"mode": "weird"}}},
])
def test_url_checks_unknown_or_invalid_is_a_400(register, payload):
    assert register(payload).status_code == 400


# --- attributes ------------------------------------------------------------------------------


def test_attributes_overwrite_clear_and_absent(app, register):
    register({"attributes": {"owner": "me", "port": 80, "ok": True}})
    with app.app_context():
        assert _entry().attributes == {"owner": "me", "port": 80, "ok": True}
    register()
    register({"attributes": None})
    with app.app_context():
        assert _entry().attributes == {"owner": "me", "port": 80, "ok": True}
    register({"attributes": {"owner": "you"}})
    with app.app_context():
        assert _entry().attributes == {"owner": "you"}            # replaced, not merged
    register({"attributes": {}})
    with app.app_context():
        assert _entry().attributes is None


@pytest.mark.parametrize("attrs", [
    {"bad key": "x"},
    {f"k{i}": "v" for i in range(33)},
    {"k": "x" * 257},
    {"k": ["list"]},
])
def test_attributes_limits(register, attrs):
    assert register({"attributes": attrs}).status_code == 400


# --- label_clear: the existing keys ----------------------------------------------------------


def test_null_clears_label_owned_urls_and_refills_synthesis(app, register):
    register({"internalurl": "http://a", "externalurl": "http://b"})
    register({"internalurl": None})
    with app.app_context():
        e = _entry()
        assert e.internalurl is None and e.internalurl_source is None
        assert e.externalurl == "http://b" and e.externalurl_source == "explicit_label"


def test_null_leaves_ui_edit_url_and_absent_leaves_label_url(app, register):
    register({"internalurl": "http://a", "externalurl": "http://b"})
    with app.app_context():
        e = _entry()
        e.externalurl, e.externalurl_source = "http://ui", "ui_edit"
        db.session.commit()
    register({"internalurl": None, "externalurl": None})
    register()
    with app.app_context():
        e = _entry()
        assert e.externalurl == "http://ui" and e.externalurl_source == "ui_edit"
        assert e.internalurl is None


def test_null_clears_group_and_sort_but_not_ui_edit(app, register):
    register({"group_name": "G", "sort_priority": 5})
    register({"group_name": None, "sort_priority": None})
    with app.app_context():
        e = _entry()
        assert e.group_id is None and e.group_source is None
        assert e.sort_priority is None and e.sort_priority_source is None
        assert e.notifier_reported_group_name is None and e.notifier_reported_sort_priority is None
    register({"group_name": "G", "sort_priority": 5})
    with app.app_context():
        e = _entry()
        e.sort_priority_source = "ui_edit"
        e.sort_priority = 9
        db.session.commit()
    register({"group_name": None, "sort_priority": None})
    with app.app_context():
        assert _entry().sort_priority == 9 and _entry().sort_priority_source == "ui_edit"


def test_null_icon_label_returns_to_the_derived_icon(app, register, monkeypatch):
    import routes_api

    def fake(image_raw=None, image_icon_override=None, fallback_name=None, **kw):
        return {"registry": None, "owner": None, "image_name": fallback_name, "image_tag": None,
                "image_icon": image_icon_override or f"{fallback_name}.svg", "image_ref": None}

    monkeypatch.setattr(routes_api, "resolve_image_metadata", fake)
    register({"image_icon": "custom.svg"})
    with app.app_context():
        assert _entry().image_icon == "custom.svg" and _entry().image_icon_source == "explicit_label"
    register({"image_icon": None})
    with app.app_context():
        assert _entry().image_icon == "svc1.svg" and _entry().image_icon_source is None


def test_null_toggle_keeps_the_value_and_drops_ownership(app, register):
    register({"internal_health_check_enabled": True})
    with app.app_context():
        assert _check("internal").enabled_source == "explicit_label"
    register({"internal_health_check_enabled": None})
    with app.app_context():
        assert _check("internal").enabled is True and _check("internal").enabled_source is None
    # a ui_edit toggle keeps its source
    with app.app_context():
        _check("internal").enabled_source = "ui_edit"
        db.session.commit()
    register({"internal_health_check_enabled": None})
    with app.app_context():
        assert _check("internal").enabled_source == "ui_edit"


# --- safe degradation ------------------------------------------------------------------------


def test_an_older_notifier_payload_behaves_as_before(app, register):
    """A payload with none of the rev-10 keys never touches the label-driven fields."""
    register({"description": "x", "image_update_policy": "off", "attributes": {"a": "b"},
              "url_checks": {"internal": {"interval_seconds": 60}}})
    old = {"docker_status": "running", "internalurl": "http://a", "group_name": "G", "sort_priority": 3,
           "internal_health_check_enabled": True, "networks": [{"name": "n", "aliases": []}]}
    assert register(old).status_code == 200
    with app.app_context():
        e = _entry()
        assert (e.description, e.image_update_policy, e.attributes) == ("x", "off", {"a": "b"})
        assert _check("internal").interval_seconds == 60 and _check("internal").settings_source == "explicit_label"
        assert e.internalurl == "http://a" and e.sort_priority == 3


def test_unknown_key_is_still_a_400(register):
    r = register({"description": "ok", "no_such_label_field": 1})
    assert r.status_code == 400 and "no_such_label_field" in r.get_json()["unknown_keys"]


def test_a_locked_entry_skips_every_label_field(app, register):
    register()
    with app.app_context():
        e = _entry()
        e.is_static = True
        db.session.commit()
    assert register({"description": "x", "attributes": {"a": 1}}).get_json()["status"] == "skipped"
    with app.app_context():
        assert _entry().description is None and _entry().attributes is None


def test_new_row_gets_label_values_with_sources(app, register):
    register({"description": "d", "friendly_name": "F", "url_checks": {"external": {"timeout_seconds": 7}}})
    with app.app_context():
        e = _entry()
        assert e.description_source == "explicit_label" and e.friendly_name_source == "explicit_label"
        assert _check("external").timeout_seconds == 7 and _check("external").settings_source == "explicit_label"


def test_a_label_policy_recomputes_image_state(app, register, monkeypatch):
    import routes_api

    def fake(image_raw=None, image_icon_override=None, fallback_name=None, **kw):
        return {"registry": None, "owner": None, "image_name": "nginx", "image_tag": "1.25",
                "image_icon": None, "image_ref": "docker.io/library/nginx:1.25"}

    monkeypatch.setattr(routes_api, "resolve_image_metadata", fake)
    register({"image_name": "nginx:1.25"})
    register({"image_update_policy": "off"})
    with app.app_context():
        assert _entry().image_update_policy == "off"
        assert _entry().image_update_state == "off"


def test_docker_entry_edit_page_shows_attributes(app, register, admin_client):
    register({"attributes": {"owner": "media-team"}})
    with app.app_context():
        entry_id = _entry().id
    html = admin_client.get(f"/edit/{entry_id}").get_data(as_text=True)
    assert 'id="docker-attributes"' in html and "media-team" in html
