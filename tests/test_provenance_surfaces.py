"""Per-field provenance, phase a2 (PRD 8.7, 14.3, 20.2): badges, Reset, API sources, export/import."""

import json
from datetime import datetime, timezone

import pytest

import export_format
from extensions import db
from models import HealthCheck, ServiceEntry
from tests.test_import_engine import do_apply, docker_rec, manual_rec, minimal, parse
from tests.test_mgmt_api_keys import _bearer, _key
from tests.test_provenance import _entry, _form


@pytest.fixture
def derived_icon(monkeypatch):
    """resolve_image_metadata as the real one behaves: the override, else an icon from the name."""
    import routes_api

    def fake(image_raw=None, image_icon_override=None, fallback_name=None, **kw):
        return {"registry": None, "owner": None, "image_name": fallback_name, "image_tag": None,
                "image_icon": image_icon_override or f"{fallback_name}.svg", "image_ref": None}

    monkeypatch.setattr(routes_api, "resolve_image_metadata", fake)


def _export(app):
    with app.app_context():
        return export_format.build_export(now=datetime(2026, 12, 17, tzinfo=timezone.utc))


def _rec(doc, name):
    return [e for e in doc.entries if e.identity.container_name == name][0]


@pytest.fixture
def writer(app):
    with app.app_context():
        return _bearer(_key(app, "w-a2", "write")[1])


# --- Edit page: badges and Reset -----------------------------------------------------------


def test_edit_page_shows_where_each_value_came_from(app, register, admin_client, derived_icon):
    register(group_name="Media", sort_priority=4, image_icon="label.svg")
    with app.app_context():
        e = _entry()
        eid = e.id
        admin_client.post(f"/edit/{eid}", data=_form(e, sort_priority="9"))
    html = admin_client.get(f"/edit/{eid}").get_data(as_text=True)
    assert 'data-prov="explicit_label" data-prov-field="group"' in html
    assert 'data-prov="explicit_label" data-prov-field="icon"' in html
    assert 'data-prov="ui_edit" data-prov-field="sort_priority"' in html
    assert 'data-prov="auto" data-prov-field="image_repo_url"' in html
    # Reset is offered only for the value the UI owns.
    assert f"/edit/{eid}/reset/sort_priority" in html
    assert f"/edit/{eid}/reset/group" not in html and f"/edit/{eid}/reset/icon" not in html


def test_edit_page_shows_url_check_sources(app, register, admin_client):
    register(internal_health_check_enabled=True)
    with app.app_context():
        eid = _entry().id
    html = admin_client.get(f"/edit/{eid}").get_data(as_text=True)
    assert 'data-prov-field="internal_enabled"' in html and 'data-prov-field="external_settings"' in html
    assert "/reset/internal" not in html
    with app.app_context():
        c = _entry().url_check("internal")
        c.settings_source, c.mode = "ui_edit", "body"
        db.session.commit()
    html = admin_client.get(f"/edit/{eid}").get_data(as_text=True)
    assert f"/edit/{eid}/reset/internal" in html


def test_manual_entries_show_no_badges(app, admin_client):
    with app.app_context():
        e = ServiceEntry(host=None, container_name="nas", source="manual", last_updated=datetime.now(),
                         description="d", description_source="ui_edit")
        db.session.add(e)
        db.session.commit()
        eid = e.id
    html = admin_client.get(f"/edit/{eid}").get_data(as_text=True)
    assert "data-prov-field" not in html and "/reset/" not in html


def test_reset_icon_then_register_refills_from_the_label(app, register, admin_client, derived_icon):
    register()
    with app.app_context():
        e = _entry()
        eid = e.id
        admin_client.post(f"/edit/{eid}", data=_form(e, image_icon="mine.svg"))
        assert _entry().image_icon_source == "ui_edit"
    resp = admin_client.post(f"/edit/{eid}/reset/icon")
    assert resp.status_code == 302
    with app.app_context():
        e = _entry()
        assert e.image_icon is None and e.image_icon_source is None
    register(image_icon="label.svg")
    with app.app_context():
        e = _entry()
        assert (e.image_icon, e.image_icon_source) == ("label.svg", "explicit_label")


def test_reset_group_sort_and_unknown_field(app, register, admin_client):
    register(group_name="Media", sort_priority=4)
    with app.app_context():
        e = _entry()
        eid = e.id
        admin_client.post(f"/edit/{eid}", data=_form(e, sort_priority="9", group_mode="existing",
                                                     group_id_existing=""))      # "No group"
        e = _entry()
        assert (e.group_source, e.sort_priority_source) == ("ui_edit", "ui_edit")
    assert admin_client.post(f"/edit/{eid}/reset/group").status_code == 302
    assert admin_client.post(f"/edit/{eid}/reset/sort_priority").status_code == 302
    with app.app_context():
        e = _entry()
        assert (e.group_id, e.group_source, e.sort_priority, e.sort_priority_source) == (None, None, None, None)
    register(group_name="Media", sort_priority=4)       # the label refills both
    with app.app_context():
        e = _entry()
        assert (e.group.group_name, e.group_source, e.sort_priority) == ("Media", "explicit_label", 4)
    assert admin_client.post(f"/edit/{eid}/reset/name").status_code == 404
    assert admin_client.post("/edit/99999/reset/icon").status_code == 404


def test_reset_url_check_keeps_the_switch_and_drops_ownership(app, register, admin_client):
    register()
    with app.app_context():
        e = _entry()
        eid = e.id
        c = e.url_check("external")
        c.enabled, c.enabled_source = True, "ui_edit"
        c.mode, c.interval_seconds, c.settings_source = "body", 120, "ui_edit"
        db.session.commit()
    assert admin_client.post(f"/edit/{eid}/reset/external").status_code == 302
    with app.app_context():
        c = _entry().url_check("external")
        assert (c.mode, c.interval_seconds, c.settings_source, c.enabled_source) == ("status", None, None, None)
        assert c.enabled is True                    # nobody turns a check off by resetting it
    register(external_health_check_enabled=False)                 # a NULL-source toggle follows the label again
    with app.app_context():
        assert _entry().url_check("external").enabled is False


def test_reset_requires_csrf_and_login(app, register, client):
    register()
    with app.app_context():
        eid = _entry().id
    assert client.post(f"/edit/{eid}/reset/icon").status_code in (302, 400, 401, 403)


# --- management API: sources and reset ------------------------------------------------------


def test_entry_and_check_out_carry_sources(app, client, register, writer, derived_icon):
    register(group_name="Media", image_icon="label.svg", internal_health_check_enabled=True)
    with app.app_context():
        eid = _entry().id
    assert client.patch(f"/api/v1/entries/{eid}", headers=writer,
                        json={"description": "mine", "sort_priority": 3}).status_code == 200
    body = client.get(f"/api/v1/entries/{eid}", headers=writer).get_json()
    s = body["sources"]
    assert (s["group"], s["icon"], s["description"], s["sort_priority"]) == (
        "explicit_label", "explicit_label", "ui_edit", "ui_edit")
    assert s["image_repo_url"] is None and set(s) >= {
        "internalurl", "externalurl", "image_update_policy", "image_update_scope", "image_tag_pattern"}
    internal = [c for c in body["checks"] if c["kind"] == "internal_url"][0]
    assert internal["sources"] == {"enabled": "explicit_label", "settings": None}
    container = [c for c in body["checks"] if c["kind"] == "container"][0]
    assert container["sources"] is None


def test_patch_reset_hands_fields_back(app, client, register, writer, derived_icon):
    register(group_name="Media")
    with app.app_context():
        eid = _entry().id
    client.patch(f"/api/v1/entries/{eid}", headers=writer,
                 json={"description": "d", "icon": "mine.svg", "image_update_policy": "off",
                       "image_tag_pattern": "v\\d+"})
    resp = client.patch(f"/api/v1/entries/{eid}", headers=writer,
                        json={"reset": ["description", "icon", "image_update_policy", "image_tag_pattern"]})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    out = resp.get_json()
    assert out["description"] is None and out["icon"] is None
    assert out["image_update"]["policy"] == "auto" and out["image_update"]["tag_pattern"] is None
    assert out["sources"]["description"] is None and out["sources"]["icon"] is None
    assert out["sources"]["image_update_policy"] is None
    # reset may sit beside other fields
    resp = client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"description": "e", "reset": ["icon"]})
    assert resp.status_code == 200 and resp.get_json()["description"] == "e"


def test_patch_reset_errors(app, client, register, writer):
    register()
    with app.app_context():
        eid = _entry().id
    resp = client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"reset": ["name"]})
    assert resp.status_code == 400
    resp = client.patch(f"/api/v1/entries/{eid}", headers=writer,
                        json={"description": "x", "reset": ["description"]})
    assert resp.status_code == 400 and "same request" in json.dumps(resp.get_json())
    resp = client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"reset": "icon"})
    assert resp.status_code == 400


def test_patch_reset_url_returns_it_to_synthesis(app, client, register, writer):
    register()
    with app.app_context():
        eid = _entry().id
    client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"externalurl": "https://x.example"})
    out = client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"reset": ["externalurl"]}).get_json()
    assert out["externalurl"] is None and out["externalurl_source"] is None
    assert out["sources"]["externalurl"] is None


def test_check_reset(app, client, register, writer):
    register(internal_health_check_enabled=True)
    with app.app_context():
        cid = _entry().url_check("internal").id
    client.patch(f"/api/v1/checks/{cid}", headers=writer, json={"mode": "body", "interval_seconds": 90})
    resp = client.patch(f"/api/v1/checks/{cid}", headers=writer, json={"reset": True})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["mode"] == "status" and body["interval_seconds"] is None
    assert body["sources"] == {"enabled": None, "settings": None} and body["enabled"] is True
    assert client.patch(f"/api/v1/checks/{cid}", headers=writer,
                        json={"reset": True, "mode": "body"}).status_code == 400
    assert client.patch(f"/api/v1/checks/{cid}", headers=writer, json={"reset": False}).status_code == 400
    with app.app_context():
        container = _entry().container_check
        ccid = container.id if container else None
    if ccid:
        assert client.patch(f"/api/v1/checks/{ccid}", headers=writer, json={"reset": True}).status_code == 400


def test_openapi_documents_sources_and_reset(client, writer):
    spec = client.get("/api/v1/openapi.json", headers=writer).get_json()
    schemas = spec["components"]["schemas"]
    assert "reset" in schemas["EntryPatch"]["properties"] and "reset" in schemas["CheckPatch"]["properties"]
    assert "sources" in schemas["EntryOut"]["properties"] and "sources" in schemas["CheckOut"]["properties"]


# --- export ---------------------------------------------------------------------------------


def test_export_omits_label_owned_and_keeps_ui_edit(app, register, derived_icon):
    register(group_name="Media", sort_priority=4, image_icon="label.svg", internal_health_check_enabled=True)
    register(container_name="svc2", group_name="Media")
    with app.app_context():
        e = ServiceEntry.query.filter_by(container_name="svc2").one()
        e.sort_priority, e.sort_priority_source = 7, "ui_edit"
        e.description, e.description_source = "mine", "ui_edit"
        e.image_icon, e.image_icon_source = "mine.svg", "ui_edit"
        e.image_update_scope, e.image_update_scope_source = "minor", "ui_edit"
        db.session.commit()
    doc = _export(app)
    label_owned = _rec(doc, "svc1")
    assert label_owned.group is None and label_owned.sort_priority is None and label_owned.image_icon is None
    mine = _rec(doc, "svc2")
    assert (mine.sort_priority, mine.description, mine.image_icon, mine.image_update_scope) == (
        7, "mine", "mine.svg", "minor")
    assert mine.group is None                    # that one came from the label


def test_export_writes_check_sources_with_auto_explicit(app, register):
    register(internal_health_check_enabled=True)
    with app.app_context():
        e = _entry()
        c = e.url_check("external")
        c.mode, c.settings_source = "body", "ui_edit"
        db.session.commit()
    doc = _export(app)
    checks = {c.kind: c for c in _rec(doc, "svc1").checks}
    assert (checks["internal_url"].enabled_source, checks["internal_url"].settings_source) == ("explicit_label", "auto")
    assert (checks["external_url"].enabled_source, checks["external_url"].settings_source) == ("auto", "ui_edit")
    assert checks["container"].enabled_source is None
    text = export_format.dump(doc, "yaml").decode()
    assert "enabled_source: explicit_label" in text and "settings_source: auto" in text


def test_manual_entries_export_everything_they_hold(app):
    with app.app_context():
        db.session.add(ServiceEntry(host=None, container_name="nas", source="manual", description="d",
                                    sort_priority=2, last_updated=datetime.now()))
        db.session.commit()
    nas = _rec(_export(app), "nas")
    assert nas.description == "d" and nas.sort_priority == 2


def test_check_sources_round_trip(app, register):
    register(internal_health_check_enabled=True)
    with app.app_context():
        c = _entry().url_check("external")
        c.mode, c.settings_source = "body", "ui_edit"
        db.session.commit()
    text = export_format.dump(_export(app), "json")
    with app.app_context():
        db.session.delete(_entry())
        db.session.commit()
    register(internal_health_check_enabled=False)       # same entry again, fresh checks
    with app.app_context():
        db.session.query(HealthCheck).filter_by(kind="internal_url").update(
            {"enabled": False, "enabled_source": None})
        db.session.commit()
    do_apply(app, parse(text), mode="overwrite")
    with app.app_context():
        e = _entry()
        assert (e.url_check("internal").enabled, e.url_check("internal").enabled_source) == (True, "explicit_label")
        assert (e.url_check("external").mode, e.url_check("external").settings_source) == ("body", "ui_edit")


def test_old_file_without_sources_defaults(app, register):
    register()
    doc = minimal(entries=[docker_rec("svc1", "host1", checks=[
        {"kind": "internal_url", "check_type": "http", "mode": "status", "enabled": True},
        {"kind": "external_url", "check_type": "http", "mode": "body", "interval_seconds": 60},
    ])])
    do_apply(app, parse(doc))
    with app.app_context():
        e = _entry()
        i, x = e.url_check("internal"), e.url_check("external")
        assert i.enabled and i.enabled_source == "ui_edit" and i.settings_source is None
        assert x.mode == "body" and x.settings_source == "ui_edit" and x.enabled_source is None


# --- import writes ui_edit --------------------------------------------------------------------


def test_import_writes_ui_edit_and_survives_register(app, register, derived_icon):
    register()
    doc = minimal(groups=[{"name": "Media"}], entries=[docker_rec(
        "svc1", "host1", description="from file", image_icon="file", group="Media", sort_priority=8,
        image_repo_url="https://example.com/r", image_update_policy="off", image_update_scope="minor",
        image_tag_pattern="v\\d+")])
    do_apply(app, parse(doc), mode="overwrite")
    with app.app_context():
        e = _entry()
        assert (e.description_source, e.image_icon_source, e.group_source, e.sort_priority_source) == (
            "ui_edit",) * 4
        assert (e.image_repo_url_source, e.image_update_policy_source, e.image_update_scope_source,
                e.image_tag_pattern_source) == ("ui_edit",) * 4
        icon = e.image_icon
    register(group_name="Other", sort_priority=1, image_icon="label.svg")
    with app.app_context():
        e = _entry()
        assert e.image_icon == icon and e.group.group_name == "Media" and e.sort_priority == 8


def test_import_of_a_manual_entry_sets_ui_edit(app):
    doc = minimal(entries=[manual_rec("shelf", description="top", sort_priority=1)])
    do_apply(app, parse(doc))
    with app.app_context():
        e = ServiceEntry.query.filter_by(container_name="shelf").one()
        assert (e.description_source, e.sort_priority_source) == ("ui_edit", "ui_edit")
