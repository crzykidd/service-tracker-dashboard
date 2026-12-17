"""Per-field provenance, phase a1 (PRD 8.7, 5.15): register no longer overwrites operator edits."""

import sqlite3

import pytest

import provenance
from extensions import db
from models import Group, HealthCheck, ServiceEntry
from tests.test_entry_sources import _alembic
from tests.test_mgmt_api_keys import _bearer, _key

PREVIOUS_HEAD = "c8e4a1d7f293"


def _entry(name="svc1", host="host1"):
    return ServiceEntry.query.filter_by(host=host, container_name=name).one()


def _form(entry, **extra):
    """An Edit page POST that changes nothing, plus `extra`."""
    data = {"host": entry.host or "", "container_name": entry.container_name, "widget_name": "none",
            "internalurl": entry.internalurl or "", "externalurl": entry.externalurl or "",
            "sort_priority": "" if entry.sort_priority is None else str(entry.sort_priority),
            "group_mode": "existing", "group_id_existing": str(entry.group_id or ""),
            "image_icon": entry.image_icon or ""}
    data.update(extra)
    return data


@pytest.fixture
def derived_icon(monkeypatch):
    """resolve_image_metadata as the real one behaves: the override, else an icon from the name."""
    import routes_api

    def fake(image_raw=None, image_icon_override=None, fallback_name=None, **kw):
        return {"registry": None, "owner": None, "image_name": fallback_name, "image_tag": None,
                "image_icon": image_icon_override or f"{fallback_name}.svg", "image_ref": None}

    monkeypatch.setattr(routes_api, "resolve_image_metadata", fake)


# --- pure helper ---------------------------------------------------------------


def test_helper_rules():
    assert provenance.label_may_write(None) and provenance.label_may_write(provenance.EXPLICIT_LABEL)
    assert not provenance.label_may_write(provenance.UI_EDIT)
    assert provenance.auto_may_write(None) and not provenance.auto_may_write(provenance.EXPLICIT_LABEL)
    assert provenance.rank("ui_edit") > provenance.rank("explicit_label") > provenance.rank("synthesized") \
        > provenance.rank(None) == provenance.rank("bogus")


class _Obj:
    description = None
    description_source = None
    sort_priority = None
    sort_priority_source = None


def test_set_ui_marks_only_real_changes_and_clears_to_auto():
    o = _Obj()
    assert provenance.set_ui(o, "description", "") is False and o.description_source is None
    assert provenance.set_ui(o, "description", "x") is True and o.description_source == "ui_edit"
    assert provenance.set_ui(o, "description", "x") is False
    assert provenance.set_ui(o, "description", None) is True and o.description_source is None
    assert provenance.set_ui(o, "sort_priority", 0) is True and o.sort_priority_source == "ui_edit"  # 0 is a value
    assert provenance.set_ui(o, "sort_priority", 0, ) is False
    o.sort_priority_source = None
    assert provenance.set_ui(o, "sort_priority", None, clear_to_auto=False) is True
    assert o.sort_priority_source == "ui_edit"


# --- icon ----------------------------------------------------------------------


def test_derived_icon_fills_null_source_and_stays_auto(app, register, derived_icon):
    register()
    with app.app_context():
        e = _entry()
        assert e.image_icon == "svc1.svg" and e.image_icon_source is None


def test_label_icon_is_explicit_label_and_follows_the_label(app, register, derived_icon):
    register(image_icon="one.svg")
    register(image_icon="two.svg")
    with app.app_context():
        e = _entry()
        assert (e.image_icon, e.image_icon_source) == ("two.svg", "explicit_label")


def test_icon_chosen_in_ui_survives_registers(app, register, admin_client, derived_icon):
    register()
    with app.app_context():
        e = _entry()
        eid = e.id
        resp = admin_client.post(f"/edit/{eid}", data=_form(e, image_icon="mine.svg"))
        assert resp.status_code == 302
        e = _entry()
        assert (e.image_icon, e.image_icon_source) == ("mine.svg", "ui_edit")
    register()                          # the derived icon does not replace it
    register(image_icon="label.svg")    # nor does a label
    with app.app_context():
        e = _entry()
        assert (e.image_icon, e.image_icon_source) == ("mine.svg", "ui_edit")


def test_clearing_the_icon_in_ui_returns_it_to_auto(app, register, admin_client, derived_icon):
    register(image_icon="label.svg")
    with app.app_context():
        e = _entry()
        admin_client.post(f"/edit/{e.id}", data=_form(e, image_icon=""))
        e = _entry()
        assert e.image_icon == "" and e.image_icon_source is None
    register()
    with app.app_context():
        e = _entry()
        assert (e.image_icon, e.image_icon_source) == ("svc1.svg", None)


def test_saving_the_edit_page_unchanged_sets_no_source(app, register, admin_client, derived_icon):
    register(group_name="Media", sort_priority=4, image_icon="label.svg")
    with app.app_context():
        e = _entry()
        before = {c: getattr(e, c) for c in (
            "image_icon_source", "group_source", "sort_priority_source", "description_source",
            "image_repo_url_source", "image_update_policy_source", "image_update_scope_source",
            "image_tag_pattern_source")}
        checks = {c.kind: (c.enabled_source, c.settings_source) for c in e.checks}
        assert admin_client.post(f"/edit/{e.id}", data=_form(e)).status_code == 302
        e = _entry()
        assert {c: getattr(e, c) for c in before} == before
        assert before["group_source"] == "explicit_label" and before["sort_priority_source"] == "explicit_label"
        assert {c.kind: (c.enabled_source, c.settings_source) for c in e.checks} == checks


# --- toggles ---------------------------------------------------------------------


def test_label_drives_a_null_source_toggle(app, register):
    register()
    with app.app_context():
        c = _entry().url_check("internal")
        assert (c.enabled, c.enabled_source) == (False, None)    # new row, absent toggle: nobody chose
    register(internal_health_check_enabled=True)
    with app.app_context():
        c = _entry().url_check("internal")
        assert (c.enabled, c.enabled_source) == (True, "explicit_label")
    register(internal_health_check_enabled=False)
    with app.app_context():
        assert _entry().url_check("internal").enabled is False


def test_new_row_toggle_in_payload_is_explicit_label(app, register):
    register(external_health_check_enabled=True)
    with app.app_context():
        e = _entry()
        assert (e.url_check("external").enabled, e.url_check("external").enabled_source) == (True, "explicit_label")
        assert e.url_check("internal").enabled_source is None


def test_ui_disabled_check_stays_off_with_label_true(app, register, admin_client):
    register(internal_health_check_enabled=True, internalurl="http://a/")
    with app.app_context():
        e = _entry()
        data = _form(e, checks_form="1", uc_internal_mode="status")   # enabled box left off
        admin_client.post(f"/edit/{e.id}", data=data)
        c = _entry().url_check("internal")
        assert (c.enabled, c.enabled_source) == (False, "ui_edit")
    register(internal_health_check_enabled=True)
    with app.app_context():
        c = _entry().url_check("internal")
        assert (c.enabled, c.enabled_source) == (False, "ui_edit")


def test_ui_check_settings_set_settings_source_only_on_change(app, register, admin_client):
    register(internalurl="http://a/")
    with app.app_context():
        e = _entry()
        admin_client.post(f"/edit/{e.id}", data=_form(e, checks_form="1", uc_internal_mode="status",
                                                       uc_internal_verify="on", uc_external_verify="on"))
        assert _entry().url_check("internal").settings_source is None
        admin_client.post(f"/edit/{e.id}", data=_form(
            e, checks_form="1", uc_internal_mode="body", uc_internal_interval="120", uc_internal_verify="on",
            uc_external_verify="on"))
        c = _entry().url_check("internal")
        assert c.mode == "body" and c.settings_source == "ui_edit" and c.enabled_source is None


def test_api_check_patch_sets_ui_edit(app, client, register):
    register()
    with app.app_context():
        e = _entry()
        cid = e.url_check("external").id
        token = _bearer(_key(app, "w", "write")[1])
    resp = client.patch(f"/api/v1/checks/{cid}", headers=token, json={"enabled": True})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    with app.app_context():
        c = db.session.get(HealthCheck, cid)
        assert (c.enabled, c.enabled_source) == (True, "ui_edit")


# --- group and sort -------------------------------------------------------------


def test_label_group_and_sort_follow_the_label_until_ui_edit(app, register, admin_client):
    register(group_name="first", sort_priority=1)
    register(group_name="second", sort_priority=2)
    with app.app_context():
        e = _entry()
        assert db.session.get(Group, e.group_id).group_name == "second"
        assert (e.group_source, e.sort_priority_source, e.sort_priority) == ("explicit_label",) * 2 + (2,)
        mine = Group(group_name="mine")
        db.session.add(mine)
        db.session.commit()
        admin_client.post(f"/edit/{e.id}", data=_form(e, group_id_existing=str(mine.id), sort_priority="9"))
        e = _entry()
        assert e.group_id == mine.id and e.group_source == "ui_edit"
        assert (e.sort_priority, e.sort_priority_source) == (9, "ui_edit")
    register(group_name="third", sort_priority=3)
    with app.app_context():
        e = _entry()
        assert db.session.get(Group, e.group_id).group_name == "mine" and e.sort_priority == 9
        assert e.notifier_reported_group_name == "third" and e.notifier_reported_sort_priority == 3


def test_no_group_survives_user_wins(app, register, admin_client):
    register(group_name="first")
    with app.app_context():
        e = _entry()
        admin_client.post(f"/edit/{e.id}", data=_form(e, group_id_existing=""))
        e = _entry()
        assert e.group_id is None and e.group_source == "ui_edit"
    register(group_name="second")
    with app.app_context():
        e = _entry()
        assert e.group_id is None and e.notifier_reported_group_name == "second"


def test_notifier_wins_keeps_todays_behaviour(app, register, admin_client):
    register(group_name="first", sort_priority=1)
    with app.app_context():
        e = _entry()
        admin_client.post(f"/edit/{e.id}", data=_form(e, group_mode="new", group_name_new="mine",
                                                       sort_priority="9"))
        assert (_entry().group_source, _entry().sort_priority_source) == ("ui_edit", "ui_edit")
    app.config["register_field_ownership"] = "notifier_wins"
    try:
        register(group_name="second", sort_priority=2)
        with app.app_context():
            e = _entry()
            assert db.session.get(Group, e.group_id).group_name == "second" and e.sort_priority == 2
            assert (e.group_source, e.sort_priority_source) == ("explicit_label", "explicit_label")
    finally:
        app.config["register_field_ownership"] = "user_wins"


def test_notifier_wins_logs_a_deprecation_warning(tmp_path):
    import pathlib
    import subprocess
    import sys

    code = ("import os; os.environ['STD_CONFIG_DIR']=%r; os.environ['REGISTER_FIELD_OWNERSHIP']='notifier_wins'; "
            "import app" % str(tmp_path))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=str(pathlib.Path(__file__).resolve().parent.parent))
    assert "notifier_wins is deprecated" in (out.stdout + out.stderr), out.stderr[-500:]


def test_deleting_a_group_returns_its_entries_to_auto(app, register, admin_client):
    register(group_name="Doomed")
    with app.app_context():
        e = _entry()
        e.group_source = "ui_edit"
        gid = e.group_id
        db.session.commit()
        token = _bearer(_key(app, "w2", "write")[1])
    resp = app.test_client().delete(f"/api/v1/groups/{gid}?force=true", headers=token)
    assert resp.status_code == 200
    with app.app_context():
        e = _entry()
        assert e.group_id is None and e.group_source is None


# --- observed fields: absent leaves alone ------------------------------------------


def test_absent_networks_and_ports_no_longer_clear(app, register):
    register(networks=[{"name": "lan"}], exposed_ports=["80/tcp"],
             published_ports=[{"container_port": 80, "protocol": "tcp", "host_ip": "0.0.0.0", "host_port": 8080}])
    register()                                   # keys absent: no update
    with app.app_context():
        e = _entry()
        assert e.networks and e.exposed_ports == ["80/tcp"] and e.published_ports
    register(networks=[], exposed_ports=None)    # present: replaces (and null clears)
    with app.app_context():
        e = _entry()
        assert e.networks == [] and e.exposed_ports is None and e.published_ports


# --- Add page, adoption, management API -------------------------------------------


def test_add_page_values_are_ui_edit_and_survive_adoption(app, register, admin_client, derived_icon, monkeypatch):
    import entry_rules
    monkeypatch.setattr(entry_rules, "download_icon", lambda *a, **k: None)
    resp = admin_client.post("/add", data={
        "host": "host1", "container_name": "svc1", "description": "mine", "icon_image": "mine.svg",
        "group_mode": "new", "group_name_new": "Home", "sort_priority": "3",
        "image_repo_url": "https://example.com/r"})
    assert resp.status_code == 302
    with app.app_context():
        e = _entry()
        assert e.source == "manual"
        assert (e.description_source, e.image_icon_source, e.group_source, e.sort_priority_source,
                e.image_repo_url_source) == ("ui_edit",) * 5
    register(group_name="Other", sort_priority=8, image_icon="label.svg")
    with app.app_context():
        e = _entry()
        assert e.source == "notifier"
        assert e.image_icon == "mine.svg" and e.sort_priority == 3
        assert db.session.get(Group, e.group_id).group_name == "Home" and e.description == "mine"


def test_add_page_fetched_icon_is_auto(app, admin_client, monkeypatch):
    import routes_dashboard
    monkeypatch.setattr(routes_dashboard, "fetch_icon_if_missing", lambda *a, **k: "svc1.svg")
    admin_client.post("/add", data={"host": "host1", "container_name": "svc1"})
    with app.app_context():
        e = _entry()
        assert e.image_icon == "svc1.svg" and e.image_icon_source is None
        assert e.group_source is None and e.description_source is None


def test_api_writes_set_ui_edit_only_on_change(app, client, register):
    register()
    with app.app_context():
        eid = _entry().id
        token = _bearer(_key(app, "w3", "write")[1])
    resp = client.patch(f"/api/v1/entries/{eid}", headers=token, json={
        "description": "d", "sort_priority": 5, "group": "G", "icon": "x.svg"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    with app.app_context():
        e = _entry()
        assert (e.description_source, e.sort_priority_source, e.group_source, e.image_icon_source) == ("ui_edit",) * 4
    # An identical PATCH after the operator reset a source to auto changes nothing.
    with app.app_context():
        e = _entry()
        e.description_source = None
        db.session.commit()
    client.patch(f"/api/v1/entries/{eid}", headers=token, json={"description": "d"})
    with app.app_context():
        assert _entry().description_source is None
    client.patch(f"/api/v1/entries/{eid}", headers=token, json={"description": None, "group": None})
    with app.app_context():
        e = _entry()
        assert e.description is None and e.description_source is None
        assert e.group_id is None and e.group_source == "ui_edit"      # "No group" is a choice


def test_image_update_edit_sets_sources_on_change_only(app, register, admin_client):
    register(image_name="nginx:1")
    with app.app_context():
        e = _entry()
        data = _form(e, image_update_form="1", image_update_policy="auto", image_update_scope="",
                     image_tag_pattern="")
        admin_client.post(f"/edit/{e.id}", data=data)
        e = _entry()
        assert (e.image_update_policy_source, e.image_update_scope_source, e.image_tag_pattern_source) == (None,) * 3
        data.update(image_update_policy="digest", image_update_scope="minor", image_tag_pattern=r"1\..*")
        admin_client.post(f"/edit/{e.id}", data=data)
        e = _entry()
        assert (e.image_update_policy, e.image_update_policy_source) == ("digest", "ui_edit")
        assert e.image_update_scope_source == "ui_edit" and e.image_tag_pattern_source == "ui_edit"
        data.update(image_update_policy="auto")
        admin_client.post(f"/edit/{e.id}", data=data)
        e = _entry()
        assert (e.image_update_policy, e.image_update_policy_source) == ("auto", None)


# --- migration ---------------------------------------------------------------------


def test_migration_backfill(tmp_path):
    db_path = str(tmp_path / "m.db")
    _alembic(tmp_path, db_path, PREVIOUS_HEAD)
    con = sqlite3.connect(db_path)
    now = "2026-01-01 00:00:00"
    con.execute('INSERT INTO "group" (id, group_name) VALUES (1, \'Media\'), (2, \'Mine\')')
    cols = ("host, container_name, source, last_updated, is_static, health_check_verify_tls, image_name, "
            "image_icon, group_id, sort_priority, notifier_reported_group_name, "
            "notifier_reported_sort_priority, description, image_repo_url, image_update_policy, "
            "image_update_scope, image_tag_pattern")
    rows = [
        # name, source, image_name, icon, group, sort, rep_group, rep_sort, desc, repo, policy, scope, pattern
        ("derived", "notifier", "nginx", "nginx.svg", 1, 5, "Media", 5, None, None, "auto", None, None),
        ("chosen", "notifier", "nginx", "custom.svg", 2, 7, "Media", 5, "about", "https://r/x", "tags", "minor", "1.*"),
        ("noname", "notifier", None, "noname.svg", None, None, None, None, "", "", "auto", None, None),
        ("unreported", "notifier", "nginx", None, 1, 3, None, None, None, None, "auto", None, None),
        ("handmade", "manual", None, "pump.svg", 2, 0, None, None, None, None, "auto", None, None),
        ("bare", "manual", None, None, None, None, None, None, None, None, "auto", None, None),
    ]
    for r in rows:
        con.execute(f"INSERT INTO service_entry ({cols}) VALUES (?, ?, ?, ?, 0, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("h", r[0], r[1], now) + r[2:])
    ids = dict(con.execute("SELECT container_name, id FROM service_entry"))
    checks = [("derived", "internal_url", "status", None, None, 1, None),
              ("derived", "external_url", "body", None, None, 1, None),
              ("chosen", "internal_url", "status", 120, None, 1, None),
              ("chosen", "external_url", "status", None, None, 0, None),
              ("handmade", "internal_url", "status", None, None, 1, 30),
              ("bare", "internal_url", "status", None, None, 1, None),
              ("bare", "service", "body", 60, 5, 0, None)]
    for name, kind, mode, interval, timeout, verify, cert in checks:
        con.execute("INSERT INTO health_check (service_entry_id, kind, mode, interval_seconds, timeout_seconds, "
                    "verify_tls, cert_min_days, enabled, check_type) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 'http')",
                    (ids[name], kind, mode, interval, timeout, verify, cert))
    con.commit()
    con.close()

    _alembic(tmp_path, db_path, "head")

    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    got = {r["container_name"]: dict(r) for r in con.execute("SELECT * FROM service_entry")}
    assert got["derived"]["image_icon_source"] is None                      # equals the derived icon: auto
    assert got["derived"]["group_source"] == "explicit_label"               # equals what the notifier reported
    assert got["derived"]["sort_priority_source"] == "explicit_label"
    assert got["chosen"]["image_icon_source"] == "ui_edit"                  # differs from the derived icon (Q7)
    assert got["chosen"]["group_source"] == "ui_edit" and got["chosen"]["sort_priority_source"] == "ui_edit"
    assert got["chosen"]["description_source"] == "ui_edit" and got["chosen"]["image_repo_url_source"] == "ui_edit"
    assert (got["chosen"]["image_update_policy_source"], got["chosen"]["image_update_scope_source"],
            got["chosen"]["image_tag_pattern_source"]) == ("ui_edit",) * 3
    assert got["noname"]["image_icon_source"] is None                       # derived from the container name
    assert got["noname"]["description_source"] is None and got["noname"]["image_repo_url_source"] is None
    assert got["noname"]["group_source"] is None and got["noname"]["sort_priority_source"] is None
    assert got["unreported"]["group_source"] == "ui_edit"                   # nothing reported: the operator's
    assert got["unreported"]["sort_priority_source"] == "ui_edit"
    assert got["handmade"]["image_icon_source"] == "ui_edit"                # manual: ui_edit where set
    assert got["handmade"]["group_source"] == "ui_edit" and got["handmade"]["sort_priority_source"] == "ui_edit"
    assert all(got["bare"][c] is None for c in got["bare"] if c.endswith("_source"))
    assert got["derived"]["image_update_policy_source"] is None

    chk = {(r["name"], r["kind"]): dict(r) for r in con.execute(
        "SELECT s.container_name AS name, c.* FROM health_check c JOIN service_entry s ON s.id = c.service_entry_id")}
    assert chk[("derived", "internal_url")]["settings_source"] is None
    assert chk[("derived", "external_url")]["settings_source"] == "ui_edit"     # non-default mode
    assert chk[("chosen", "internal_url")]["settings_source"] == "ui_edit"      # interval
    assert chk[("chosen", "external_url")]["settings_source"] == "ui_edit"      # verify off
    assert chk[("handmade", "internal_url")]["settings_source"] == "ui_edit"    # cert days
    assert chk[("bare", "internal_url")]["settings_source"] is None
    assert chk[("bare", "service")]["settings_source"] is None                  # service checks untouched
    assert all(r["enabled_source"] is None for r in chk.values())
    con.close()


def test_migration_on_a_fresh_db_matches_the_models(tmp_path):
    db_path = str(tmp_path / "fresh.db")
    _alembic(tmp_path, db_path, "head")
    con = sqlite3.connect(db_path)
    entry_cols = {r[1] for r in con.execute("PRAGMA table_info(service_entry)")}
    check_cols = {r[1] for r in con.execute("PRAGMA table_info(health_check)")}
    assert {"image_icon_source", "group_source", "sort_priority_source", "description_source",
            "image_repo_url_source", "image_update_policy_source", "image_update_scope_source",
            "image_tag_pattern_source"} <= entry_cols
    assert {"enabled_source", "settings_source"} <= check_cols
    con.close()
