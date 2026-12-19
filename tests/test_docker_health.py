"""Container check follows Docker's healthcheck (API revision 9, PRD 13.8, GitHub #102)."""

import re
import sqlite3
from datetime import datetime

import pytest
import yaml

import api_keys
import jobs
from api_version import API_REVISION, API_REVISION_HISTORY, FEATURES
from extensions import db
from health_state import entry_health
from mgmt_openapi import OPERATIONS
from models import ApiKey, HealthCheck, ServiceEntry, evaluate_container
from tests.import_helpers import import_flow
from tests.test_container_check import _alembic, _entry, _post, _tick

HEAD_BEFORE = "b5d9a3f1c7e2"
REV = "c8e4a1d7f293"


def _key(app, scope="write"):
    with app.app_context():
        _, token = api_keys.create_key(f"dh-{scope}-{ApiKey.query.count()}", scope)
        db.session.commit()
    return {"Authorization": f"Bearer {token}"}


def _stored(app, name="svc1"):
    with app.app_context():
        return ServiceEntry.query.filter_by(container_name=name).one().docker_health


# --- register contract -------------------------------------------------------


@pytest.mark.parametrize("value", ["starting", "healthy", "unhealthy", "none"])
def test_register_accepts_each_value(app, register, value):
    r = register(docker_status="running", docker_health=value)
    assert r.status_code in (200, 201), r.get_data(as_text=True)
    assert _stored(app) == value


@pytest.mark.parametrize("bad", ["Healthy", "ok", "", 1, True])
def test_register_rejects_a_bad_value(register, bad):
    assert register(docker_status="running", docker_health=bad).status_code == 400


def test_absent_and_null_preserve_the_stored_value(app, register):
    register(docker_status="running", docker_health="unhealthy")
    register(docker_status="running")
    assert _stored(app) == "unhealthy"
    register(docker_status="running", docker_health=None)
    assert _stored(app) == "unhealthy"


def test_none_is_stored_as_none_not_null(app, register):
    register(docker_status="running", docker_health="healthy")
    register(docker_status="running", docker_health="none")
    assert _stored(app) == "none"


def test_never_reported_is_null(app, register):
    register(docker_status="running")
    assert _stored(app) is None


def test_meta_lists_docker_health_and_revision_9(client):
    meta = client.get("/api/v1/meta").get_json()
    assert meta["api_revision"] == API_REVISION >= 9
    assert "docker_health" in meta["features"] and "docker_health" in FEATURES
    assert any(r[0] == 9 for r in API_REVISION_HISTORY)


# --- evaluate_container ------------------------------------------------------


@pytest.mark.parametrize("health,use,expected", [
    ("unhealthy", True, (False, "Container unhealthy")),
    ("unhealthy", False, (True, None)),
    ("starting", True, (True, "Container running (health: starting)")),
    ("starting", False, (True, None)),
    ("healthy", True, (True, None)),
    ("healthy", False, (True, None)),
    ("none", True, (True, None)),
    ("none", False, (True, None)),
    (None, True, (True, None)),
    (None, False, (True, None)),
])
def test_evaluate_matrix_running(app, health, use, expected):
    with app.app_context():
        e = _entry("m", docker_health=health)
        e.container_check.use_docker_health = use
        db.session.commit()
        assert evaluate_container(e) == expected


@pytest.mark.parametrize("use", [True, False])
def test_staleness_and_not_running_win_over_health(app, use):
    with app.app_context():
        stale = _entry("stale", age_min=12, docker_health="healthy")
        stale.container_check.use_docker_health = use
        assert evaluate_container(stale)[1].startswith("No update from notifier for")
        never = _entry("never", age_min=None, docker_health="unhealthy")
        never.container_check.use_docker_health = use
        assert evaluate_container(never) == (False, "No update from notifier yet")
        exited = _entry("exited", status="exited", docker_health="healthy")
        exited.container_check.use_docker_health = use
        assert evaluate_container(exited) == (False, "Container exited")


def test_rollup_running_and_unhealthy_is_down(app):
    with app.app_context():
        e = _entry("sick", docker_health="unhealthy")
        eid = e.id
    _tick(app)
    with app.app_context():
        e = db.session.get(ServiceEntry, eid)
        assert e.container_check.last_ok is False
        assert e.container_check.last_message == "Container unhealthy"
        assert entry_health(e).state == "down"
        e.container_check.use_docker_health = False
        e.container_check.last_checked_at = None
        db.session.commit()
    _tick(app)
    with app.app_context():
        assert entry_health(db.session.get(ServiceEntry, eid)).state == "up"


# --- register queues a run ---------------------------------------------------


def test_health_change_queues_a_run(app, register):
    register(container_name="q", docker_status="running", docker_health="healthy")
    with app.app_context():
        cid = ServiceEntry.query.filter_by(container_name="q").one().container_check.id
    jobs._clear_run_requests(jobs._pending_run_requests())
    register(container_name="q", docker_status="running", docker_health="healthy")
    assert jobs._pending_run_requests() == set()
    register(container_name="q", docker_status="running", docker_health="unhealthy")
    assert jobs._pending_run_requests() == {cid}
    jobs._clear_run_requests(jobs._pending_run_requests())
    register(container_name="q", docker_status="running")          # absent: nothing changes
    assert jobs._pending_run_requests() == set()


# --- Edit form switch --------------------------------------------------------


def test_edit_shows_the_switch_on_by_default(app, admin_client):
    with app.app_context():
        eid = _entry("n").id
    body = admin_client.get(f"/edit/{eid}").get_data(as_text=True)
    assert "Use Docker healthcheck" in body
    assert re.search(r'name="cc_use_docker_health"[^>]*checked', body)


def test_edit_toggles_and_stale_page_guard(app, admin_client):
    with app.app_context():
        eid = _entry("n").id

    def flag():
        with app.app_context():
            return db.session.get(ServiceEntry, eid).container_check.use_docker_health

    assert _post(admin_client, eid, cc_interval="", cc_enabled="on", cc_docker_seen="1").status_code == 302
    assert flag() is False                                         # seen, box unticked
    _post(admin_client, eid, cc_interval="", cc_enabled="on", cc_docker_seen="1", cc_use_docker_health="on")
    assert flag() is True
    _post(admin_client, eid, cc_interval="", cc_enabled="on", cc_docker_seen="1")
    assert flag() is False
    # A page from before the switch existed (no marker) must not flip it.
    _post(admin_client, eid, cc_interval="", cc_enabled="on")
    assert flag() is False
    _post(admin_client, eid, cc_interval="", cc_enabled="on", cc_docker_seen="1", cc_use_docker_health="on")
    _post(admin_client, eid, cc_interval="", cc_enabled="on")
    assert flag() is True


# --- detail panel and MQTT payload -------------------------------------------


def test_detail_shows_the_health(app, admin_client):
    with app.app_context():
        _entry("u", docker_health="unhealthy")
        _entry("n", docker_health="none")
    body = admin_client.get("/").get_data(as_text=True)
    assert 'data-docker-health="unhealthy"' in body
    assert 'data-docker-health="none"' not in body


def test_entry_state_payload_carries_docker_health(app):
    import notify_state
    with app.app_context():
        e = _entry("p", docker_health="starting")
        payload = notify_state.entry_payload(e, entry_health(e), datetime.utcnow())
        assert payload["docker_health"] == "starting"
        m = _entry("man", source="manual")
        assert notify_state.entry_payload(m, entry_health(m), datetime.utcnow())["docker_health"] is None


# --- management API ----------------------------------------------------------


def test_mgmt_api_exposes_the_field_and_the_switch(app, client):
    headers = _key(app)
    with app.app_context():
        e = _entry("api", docker_health="unhealthy")
        eid, cid = e.id, e.container_check.id
    detail = client.get(f"/api/v1/entries/{eid}", headers=headers).get_json()
    assert detail["notifier"]["docker_health"] == "unhealthy"
    check = [c for c in detail["checks"] if c["kind"] == "container"][0]
    assert check["use_docker_health"] is True
    r = client.patch(f"/api/v1/checks/{cid}", json={"use_docker_health": False}, headers=headers)
    assert r.status_code == 200 and r.get_json()["use_docker_health"] is False
    with app.app_context():
        assert db.session.get(HealthCheck, cid).use_docker_health is False
    assert client.patch(f"/api/v1/checks/{cid}", json={"use_docker_health": None}, headers=headers).status_code == 400


def test_mgmt_api_rejects_the_switch_on_other_checks(app, client):
    headers = _key(app)
    with app.app_context():
        e = _entry("api2")
        url_id = e.url_check("internal").id
    r = client.patch(f"/api/v1/checks/{url_id}", json={"use_docker_health": False}, headers=headers)
    assert r.status_code == 400


def test_docker_health_is_not_patchable_on_an_entry(app, client):
    headers = _key(app)
    with app.app_context():
        eid = _entry("ro").id
    assert client.patch(f"/api/v1/entries/{eid}", json={"docker_health": "healthy"}, headers=headers).status_code == 400


def test_openapi_documents_the_field(client):
    spec = client.get("/api/v1/openapi.json").get_json()
    schemas = spec["components"]["schemas"]
    assert "use_docker_health" in schemas["CheckOut"]["properties"]
    assert "use_docker_health" in schemas["CheckPatch"]["properties"]
    assert "docker_health" in schemas["NotifierOut"]["properties"]
    assert OPERATIONS


# --- backup / export ---------------------------------------------------------


def test_backup_round_trips_the_switch(app, admin_client):
    with app.app_context():
        e = _entry("rt")
        e.container_check.use_docker_health = False
        db.session.commit()
        records = [e.to_dict()]
        assert [c for c in records[0]["checks"] if c["kind"] == "container"][0]["use_docker_health"] is False
        db.session.delete(e)
        db.session.commit()
        _entry("rt")
    records[0]["last_updated"] = "2026-01-01 00:00:00"
    assert import_flow(admin_client, yaml.dump(records).encode(), name="b.yaml").status_code == 200
    with app.app_context():
        assert ServiceEntry.query.filter_by(container_name="rt").one().container_check.use_docker_health is False


def test_older_export_without_the_switch_means_true(app, admin_client):
    import export_format
    rec = export_format.CheckRecord(kind="container", name="Container", check_type="docker", mode="status")
    assert rec.use_docker_health is True
    # A legacy backup record without the key reads as true and leaves a fresh check on.
    with app.app_context():
        e = _entry("old")
        records = [e.to_dict()]
        for c in records[0]["checks"]:
            c.pop("use_docker_health", None)
        db.session.delete(e)
        db.session.commit()
        _entry("old")
    records[0]["last_updated"] = "2026-01-01 00:00:00"
    import_flow(admin_client, yaml.dump(records).encode(), name="b.yaml")
    with app.app_context():
        assert ServiceEntry.query.filter_by(container_name="old").one().container_check.use_docker_health is True


def test_export_omits_docker_health_observation(app):
    import export_format
    with app.app_context():
        _entry("x", docker_health="unhealthy")
        text = export_format.dump(export_format.build_export(), "yaml").decode()
    assert "docker_health" not in text.replace("use_docker_health", "")
    assert "use_docker_health" in text


# --- migration ---------------------------------------------------------------


def test_migration_adds_both_columns(tmp_path):
    db_path = str(tmp_path / "m.db")
    _alembic(tmp_path, db_path, "upgrade", HEAD_BEFORE)

    def columns(table):
        con = sqlite3.connect(db_path)
        try:
            return {r[1]: r for r in con.execute(f"PRAGMA table_info({table})")}
        finally:
            con.close()

    assert "docker_health" not in columns("service_entry")
    con = sqlite3.connect(db_path)
    con.execute("INSERT INTO service_entry (host, container_name, last_updated, is_static, source) "
                "VALUES ('h', 'n', '2026-01-01 00:00:00', 0, 'notifier')")
    con.execute("INSERT INTO health_check (service_entry_id, kind, check_type, mode, verify_tls, enabled, "
                "consecutive_failures) VALUES (1, 'container', 'docker', 'status', 1, 1, 0)")
    con.commit()
    con.close()
    _alembic(tmp_path, db_path, "upgrade", REV)
    assert columns("service_entry")["docker_health"][3] == 0           # nullable
    col = columns("health_check")["use_docker_health"]
    assert col[3] == 1 and col[4] in ("1", "true", "TRUE")             # NOT NULL, default true
    con = sqlite3.connect(db_path)
    assert [r[0] for r in con.execute("SELECT use_docker_health FROM health_check")] == [1]
    assert con.execute("SELECT docker_health FROM service_entry").fetchone() == (None,)
    con.close()
    _alembic(tmp_path, db_path, "downgrade", "-1")
    assert "docker_health" not in columns("service_entry") and "use_docker_health" not in columns("health_check")
    _alembic(tmp_path, db_path, "upgrade", REV)
    assert "use_docker_health" in columns("health_check")
