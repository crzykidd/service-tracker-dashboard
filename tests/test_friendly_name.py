"""Friendly name, phase a3 (PRD 5.16, 8.7, 14.3, 17.3, 17.4, 20.2): display only, never identity."""

import json
import sqlite3
from datetime import datetime, timezone

import pytest
from sqlalchemy import event

import entry_rules
import export_format
import notify
import view_helpers
from extensions import db
from models import ServiceEntry
from tests.test_ha_discovery import _cfg, _node, _setup
from tests.test_import_engine import do_apply, docker_rec, manual_rec, minimal, parse
from tests.test_mgmt_api_keys import _bearer, _key
from tests.test_notifications import Factory, _alembic
from tests.test_provenance import _entry, _form
from tests.test_state_publishing import _entry as _base_entry
from tests.test_state_publishing import _sync

VIEWS = ("/", "/tiled_dash", "/compact_dash")
PREVIOUS_HEAD = "d2a7f5c9e641"


@pytest.fixture
def writer(app):
    with app.app_context():
        return _bearer(_key(app, "w-a3", "write")[1])


@pytest.fixture
def reader(app):
    with app.app_context():
        return _bearer(_key(app, "r-a3", "read")[1])


@pytest.fixture
def factory():
    fake = Factory()
    notify.set_client_factory(fake)
    return fake


def _manual(name="nas", friendly=None, source="ui_edit", host=None):
    e = ServiceEntry(host=host, container_name=name, source="manual", last_updated=datetime.now(),
                     internalurl="http://i", friendly_name=friendly,
                     friendly_name_source=source if friendly else None)
    db.session.add(e)
    db.session.commit()
    return e.id


# --- validator and property -----------------------------------------------------------------


@pytest.mark.parametrize("raw,value", [(None, None), ("", None), ("   ", None), ("  Media  ", "Media"),
                                       ("a" * 128, "a" * 128)])
def test_validate_accepts(raw, value):
    assert entry_rules.validate_friendly_name(raw) == (value, [])


@pytest.mark.parametrize("raw", ["a" * 129, "two\nlines", "tab\there", "bell\x07", 5])
def test_validate_refuses(raw):
    value, errors = entry_rules.validate_friendly_name(raw)
    assert value is None and errors and errors[0]["field"] == "friendly_name"


def test_display_name_falls_back_to_container_name(app):
    with app.app_context():
        a, b = _manual("raw"), _manual("nas", "Storage")
        assert db.session.get(ServiceEntry, a).display_name == "raw"
        assert db.session.get(ServiceEntry, b).display_name == "Storage"


# --- Add / Edit pages ------------------------------------------------------------------------


def test_add_page_sets_a_ui_edit_friendly_name(app, admin_client):
    assert 'name="friendly_name"' in admin_client.get("/add").get_data(as_text=True)
    resp = admin_client.post("/add", data={"container_name": "nas", "friendly_name": "  My NAS  "})
    assert resp.status_code == 302
    with app.app_context():
        e = ServiceEntry.query.filter_by(container_name="nas").one()
        assert (e.friendly_name, e.friendly_name_source) == ("My NAS", "ui_edit")
    admin_client.post("/add", data={"container_name": "plain", "friendly_name": "  "})
    with app.app_context():
        e = ServiceEntry.query.filter_by(container_name="plain").one()
        assert (e.friendly_name, e.friendly_name_source) == (None, None)


def test_add_page_refuses_a_bad_friendly_name(app, admin_client):
    resp = admin_client.post("/add", data={"container_name": "nas", "friendly_name": "x" * 129})
    assert resp.status_code == 200 and "Friendly name" in resp.get_data(as_text=True)
    with app.app_context():
        assert ServiceEntry.query.filter_by(container_name="nas").first() is None


def test_edit_page_sets_clears_and_resets(app, register, admin_client):
    register()
    with app.app_context():
        e = _entry()
        eid = e.id
        assert admin_client.post(f"/edit/{eid}", data=_form(e, friendly_name="Pretty")).status_code == 302
        e = _entry()
        assert (e.friendly_name, e.friendly_name_source) == ("Pretty", "ui_edit")
    html = admin_client.get(f"/edit/{eid}").get_data(as_text=True)
    assert 'data-prov="ui_edit" data-prov-field="friendly_name"' in html
    assert f"/edit/{eid}/reset/friendly_name" in html
    assert 'value="Pretty"' in html
    # Saving unchanged keeps it; clearing returns it to unset (NULL / NULL, rule 6).
    with app.app_context():
        admin_client.post(f"/edit/{eid}", data=_form(_entry(), friendly_name="Pretty"))
        assert _entry().friendly_name_source == "ui_edit"
        admin_client.post(f"/edit/{eid}", data=_form(_entry(), friendly_name=" "))
        e = _entry()
        assert (e.friendly_name, e.friendly_name_source) == (None, None)
        e.friendly_name, e.friendly_name_source = "Pretty", "ui_edit"
        db.session.commit()
    assert admin_client.post(f"/edit/{eid}/reset/friendly_name").status_code == 302
    with app.app_context():
        e = _entry()
        assert (e.friendly_name, e.friendly_name_source) == (None, None)
        assert (e.host, e.container_name) == ("host1", "svc1")      # identity untouched


def test_edit_page_refuses_a_bad_friendly_name_and_changes_nothing(app, register, admin_client):
    register()
    with app.app_context():
        e = _entry()
        eid = e.id
        resp = admin_client.post(f"/edit/{eid}", data=_form(e, friendly_name="a\nb", sort_priority="3"))
        assert resp.status_code == 200
        e = _entry()
        assert e.friendly_name is None and e.sort_priority is None
    assert admin_client.get(f"/edit/{eid}").status_code == 200


def test_edit_page_without_the_field_leaves_it_alone(app, register, admin_client):
    register()
    with app.app_context():
        e = _entry()
        e.friendly_name, e.friendly_name_source = "Keep", "explicit_label"
        db.session.commit()
        admin_client.post(f"/edit/{e.id}", data=_form(e))
        e = _entry()
        assert (e.friendly_name, e.friendly_name_source) == ("Keep", "explicit_label")


def test_edit_page_badge_for_a_label_value_has_no_reset(app, register, admin_client):
    register()
    with app.app_context():
        e = _entry()
        e.friendly_name, e.friendly_name_source = "From label", "explicit_label"
        db.session.commit()
        eid = e.id
    html = admin_client.get(f"/edit/{eid}").get_data(as_text=True)
    assert 'data-prov="explicit_label" data-prov-field="friendly_name"' in html
    assert "/reset/friendly_name" not in html
    assert "readonly" in html        # the container name of a Docker entry is read-only


# --- display sites ---------------------------------------------------------------------------


@pytest.mark.parametrize("view", VIEWS)
def test_views_show_the_friendly_name_with_the_container_name_as_tooltip_or_search(app, admin_client, view):
    with app.app_context():
        _manual("rawname", "Shiny Name")
    html = admin_client.get(view).get_data(as_text=True)
    assert "Shiny Name" in html
    # search text carries both names, lowercased
    assert 'data-names="shiny name rawname"' in html
    if view != "/":
        assert 'title="rawname"' in html


def test_a_plain_entry_shows_its_container_name_once(app, admin_client):
    with app.app_context():
        _manual("plainname")
    html = admin_client.get("/tiled_dash").get_data(as_text=True)
    assert 'data-names="plainname"' in html


def test_compact_details_subtitle(app, admin_client):
    with app.app_context():
        eid = _manual("rawname", "Shiny Name")
    html = admin_client.get(f"/service/{eid}/details").get_data(as_text=True)
    assert "Shiny Name" in html and "compact-details-subtitle" in html and "rawname" in html


def test_sort_uses_the_friendly_name(app):
    with app.app_context():
        entries = []
        for name, friendly in (("aaa", "Zulu"), ("mmm", None), ("zzz", "Alpha")):
            entries.append(ServiceEntry(host=None, container_name=name, friendly_name=friendly,
                                        source="manual", last_updated=datetime.now()))
        ordered = sorted(entries, key=lambda e: view_helpers._within_bucket_sort_key(e, "alphabetical"))
        assert [e.container_name for e in ordered] == ["zzz", "mmm", "aaa"]


def test_host_label_rule_uses_the_display_name(app):
    def e(i, name, friendly, host):
        return ServiceEntry(id=i, host=host, container_name=name, friendly_name=friendly,
                            source="notifier", last_updated=datetime.now())
    same_looking = [e(1, "db1", "Database", "a"), e(2, "db2", "database", "b")]
    assert view_helpers.duplicate_name_ids(same_looking) == {1, 2}
    different = [e(1, "db", "Primary", "a"), e(2, "db", "Replica", "b")]
    assert view_helpers.duplicate_name_ids(different) == set()


def test_duplicate_friendly_names_are_allowed_and_find_duplicate_ignores_them(app):
    with app.app_context():
        _manual("one", "Same")
        _manual("two", "Same")
        assert entry_rules.find_duplicate(None, "Same") is None
        assert ServiceEntry.query.filter_by(friendly_name="Same").count() == 2


def test_settings_lists_show_the_display_name(app, admin_client):
    with app.app_context():
        eid = _manual("rawname", "Shiny Name")
        e = db.session.get(ServiceEntry, eid)
        e.deleted_at = datetime.now()
        db.session.commit()
    html = admin_client.get("/settings?section=deleted").get_data(as_text=True)
    assert "Shiny Name" in html


@pytest.mark.parametrize("view", VIEWS)
def test_query_count_is_flat_with_friendly_names(app, admin_client, view):
    def count():
        statements = []

        def hook(conn, cursor, statement, params, context, many):
            statements.append(statement)

        with app.app_context():
            event.listen(db.engine, "before_cursor_execute", hook)
            try:
                assert admin_client.get(view).status_code == 200
            finally:
                event.remove(db.engine, "before_cursor_execute", hook)
        return len(statements)

    def add(n, start):
        with app.app_context():
            for i in range(start, start + n):
                _manual(f"bulk-{i}", f"Friendly {i}")

    add(3, 0)
    admin_client.get(view)
    few = count()
    add(30, 100)
    assert count() == few


# --- management API --------------------------------------------------------------------------


def test_api_create_patch_clear_reset_and_sources(app, client, writer):
    resp = client.post("/api/v1/entries", headers=writer,
                       json={"name": "nas", "friendly_name": "  Storage  "})
    assert resp.status_code == 201, resp.get_data(as_text=True)
    body = resp.get_json()
    eid = body["id"]
    assert (body["name"], body["friendly_name"], body["display_name"]) == ("nas", "Storage", "Storage")
    assert body["sources"]["friendly_name"] == "ui_edit"

    out = client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"friendly_name": "Disk"}).get_json()
    assert (out["name"], out["display_name"]) == ("nas", "Disk")
    out = client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"friendly_name": ""}).get_json()
    assert out["friendly_name"] is None and out["display_name"] == "nas"
    assert out["sources"]["friendly_name"] is None
    client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"friendly_name": "Again"})
    out = client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"reset": ["friendly_name"]}).get_json()
    assert out["friendly_name"] is None and out["sources"]["friendly_name"] is None
    out = client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"friendly_name": None}).get_json()
    assert out["friendly_name"] is None
    both = client.patch(f"/api/v1/entries/{eid}", headers=writer,
                        json={"friendly_name": "x", "reset": ["friendly_name"]})
    assert both.status_code == 400


def test_api_refuses_bad_friendly_names(client, writer):
    for bad in ("x" * 129, "a\nb"):
        r = client.post("/api/v1/entries", headers=writer, json={"name": "nas", "friendly_name": bad})
        assert r.status_code == 400, r.get_data(as_text=True)
    ok = client.post("/api/v1/entries", headers=writer, json={"name": "nas"}).get_json()
    r = client.patch(f"/api/v1/entries/{ok['id']}", headers=writer, json={"friendly_name": "x" * 129})
    assert r.status_code == 400
    # Duplicates are fine (display only).
    client.post("/api/v1/entries", headers=writer, json={"name": "b", "friendly_name": "Same"})
    assert client.post("/api/v1/entries", headers=writer,
                       json={"name": "c", "friendly_name": "Same"}).status_code == 201


def test_api_docker_entry_takes_a_friendly_name_and_audits_it(app, register, client, writer):
    register()
    with app.app_context():
        eid = _entry().id
    out = client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"friendly_name": "Pretty"})
    assert out.status_code == 200, out.get_data(as_text=True)
    assert out.get_json()["name"] == "svc1" and out.get_json()["display_name"] == "Pretty"
    # name is still not editable on a Docker entry
    assert client.patch(f"/api/v1/entries/{eid}", headers=writer, json={"name": "x"}).status_code == 400
    with app.app_context():
        from models import ApiAudit
        rows = [a.changes for a in ApiAudit.query.filter_by(method="PATCH").all()]
        assert any(r and r.get("friendly_name") == [None, "Pretty"] for r in rows)


def test_api_search_matches_friendly_and_container_name(app, client, reader):
    with app.app_context():
        _manual("rawname", "Shiny Thing")
        _manual("other", None)
    for q in ("shiny", "rawname"):
        items = client.get(f"/api/v1/entries?q={q}", headers=reader).get_json()["items"]
        assert [i["name"] for i in items] == ["rawname"]


def test_ports_page_shows_the_display_name_and_the_api_keeps_its_shape(app, admin_client, client, reader):
    with app.app_context():
        eid = _manual("rawname", "Shiny")
        e = db.session.get(ServiceEntry, eid)
        e.source, e.host, e.docker_status = "notifier", "h", "running"
        e.published_ports = [{"host_port": 8080, "container_port": 80, "protocol": "tcp", "host_ip": "0.0.0.0"}]
        db.session.commit()
    html = admin_client.get("/ports").get_data(as_text=True)
    assert 'title="rawname">Shiny</a>' in html
    assert "Shiny" in admin_client.get("/ports?q=shiny").get_data(as_text=True)
    rows = client.get("/api/v1/ports", headers=reader).get_json()["ports"]
    mine = [r for r in rows if r["entry_id"] == eid]
    assert mine and mine[0]["name"] == "rawname" and "display_name" not in mine[0]


def test_openapi_and_mcp_know_the_field(client, reader):
    schemas = client.get("/api/v1/openapi.json", headers=reader).get_json()["components"]["schemas"]
    for name in ("EntryCreate", "EntryPatch"):
        assert "friendly_name" in schemas[name]["properties"]
    assert {"friendly_name", "display_name"} <= set(schemas["EntryOut"]["properties"])


# --- export / import -------------------------------------------------------------------------


def _export(app):
    with app.app_context():
        return export_format.build_export(now=datetime(2026, 12, 19, tzinfo=timezone.utc))


def _rec(doc, name):
    return [e for e in doc.entries if e.identity.container_name == name][0]


def test_export_follows_the_provenance_rule(app, register):
    register(container_name="ui")
    register(container_name="label")
    register(container_name="locked")
    with app.app_context():
        for name, friendly, source, locked in (("ui", "Mine", "ui_edit", False),
                                               ("label", "Theirs", "explicit_label", False),
                                               ("locked", "Frozen", "explicit_label", True)):
            e = ServiceEntry.query.filter_by(container_name=name).one()
            e.friendly_name, e.friendly_name_source, e.is_static = friendly, source, locked
        _manual("handmade", "Hand", source="ui_edit")
        db.session.commit()
    doc = _export(app)
    assert _rec(doc, "ui").friendly_name == "Mine"
    assert _rec(doc, "label").friendly_name is None
    assert _rec(doc, "locked").friendly_name == "Frozen"      # register never refreshes a locked entry
    assert _rec(doc, "handmade").friendly_name == "Hand"


def test_import_writes_ui_edit_and_validates(app, register):
    register()
    doc = minimal(entries=[docker_rec("svc1", "host1", friendly_name="From file"),
                           manual_rec("shelf", friendly_name="Top shelf")])
    do_apply(app, parse(doc), mode="overwrite")
    with app.app_context():
        e = _entry()
        assert (e.friendly_name, e.friendly_name_source) == ("From file", "ui_edit")
        s = ServiceEntry.query.filter_by(container_name="shelf").one()
        assert (s.friendly_name, s.friendly_name_source) == ("Top shelf", "ui_edit")
    parsed = parse(minimal(entries=[manual_rec("bad", friendly_name="x" * 200)]))
    assert [i["label"] for i in parsed.invalid] == ["bad"]


def test_an_older_file_without_the_field_writes_nothing(app, register):
    register()
    with app.app_context():
        e = _entry()
        e.friendly_name, e.friendly_name_source = "Mine", "ui_edit"
        db.session.commit()
    do_apply(app, parse(minimal(entries=[docker_rec("svc1", "host1", description="d")])), mode="overwrite")
    with app.app_context():
        assert _entry().friendly_name == "Mine"


def test_round_trip(app, register):
    with app.app_context():
        _manual("shelf", "Top shelf")
    text = export_format.dump(_export(app), "json")
    with app.app_context():
        ServiceEntry.query.delete()
        db.session.commit()
    do_apply(app, parse(text.encode() if isinstance(text, str) else text))
    with app.app_context():
        e = ServiceEntry.query.filter_by(container_name="shelf").one()
        assert (e.friendly_name, e.friendly_name_source) == ("Top shelf", "ui_edit")


# --- register leaves it alone, stream snapshots too -------------------------------------------


def test_register_never_touches_the_friendly_name(app, register):
    register()
    with app.app_context():
        e = _entry()
        e.friendly_name, e.friendly_name_source = "Mine", "ui_edit"
        db.session.commit()
    register(group_name="Media")
    register()
    with app.app_context():
        e = _entry()
        assert (e.friendly_name, e.friendly_name_source) == ("Mine", "ui_edit")


# --- Home Assistant and MQTT -------------------------------------------------------------------


def test_ha_device_name_uses_the_display_name_and_keeps_identifiers(app, factory):
    pub, client = _setup(app, factory)
    node = _node(app)
    with app.app_context():
        eid, _cid = _base_entry("web")
        db.session.get(ServiceEntry, eid).ha_publish = True
        db.session.commit()
        _sync(pub, app)
        before = _cfg(client, node, "sensor", f"entry_{eid}_state")
        client.published.clear()
        db.session.get(ServiceEntry, eid).friendly_name = "Front Door"
        db.session.commit()
        assert pub.sync_pending()                       # a friendly-name change requests a sync
        pub.run_sync_now(app)
    after = _cfg(client, node, "sensor", f"entry_{eid}_state")
    assert before["device"]["name"] == "STD web" and after["device"]["name"] == "STD Front Door"
    assert after["unique_id"] == before["unique_id"]
    assert after["device"]["identifiers"] == before["device"]["identifiers"]
    topics = {t: json.loads(p) for t, p, *_x in client.published if t.startswith("std/entry/") and p}
    state = topics[f"std/entry/{eid}/state"]
    assert state["name"] == "Front Door" and state["container_name"] == "web"
    checks = [v for t, v in topics.items() if "/check/" in t]
    assert checks and all(c["entry_name"] == "Front Door" and c["container_name"] == "web" for c in checks)


def test_payloads_carry_both_names_without_a_friendly_name(app, factory):
    pub, client = _setup(app, factory)
    with app.app_context():
        eid, _cid = _base_entry("web")
        _sync(pub, app)
    state = json.loads(dict((t, p) for t, p, *_x in client.published)[f"std/entry/{eid}/state"])
    assert state["name"] == "web" and state["container_name"] == "web"


# --- migration -------------------------------------------------------------------------------


def test_migration_adds_the_columns_and_downgrades(tmp_path):
    db_path = str(tmp_path / "m.db")
    _alembic(tmp_path, db_path, "upgrade", PREVIOUS_HEAD)
    con = sqlite3.connect(db_path)
    con.execute("INSERT INTO service_entry (container_name, last_updated, source, is_static) "
                "VALUES ('keep', '2026-01-01 00:00:00', 'manual', 0)")
    con.commit()
    con.close()
    _alembic(tmp_path, db_path, "upgrade", "head")
    con = sqlite3.connect(db_path)
    try:
        cols = {r[1]: r for r in con.execute("PRAGMA table_info(service_entry)")}
        assert cols["friendly_name"][3] == 0 and cols["friendly_name_source"][3] == 0      # nullable
        assert con.execute("SELECT friendly_name, friendly_name_source FROM service_entry").fetchall() \
            == [(None, None)]
    finally:
        con.close()
    _alembic(tmp_path, db_path, "downgrade", PREVIOUS_HEAD)
    con = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(service_entry)")}
        assert "friendly_name" not in cols and "friendly_name_source" not in cols
        assert con.execute("SELECT container_name FROM service_entry").fetchall() == [("keep",)]
    finally:
        con.close()
